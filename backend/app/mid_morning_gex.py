"""Mid-Morning GEX Desk (M1 10:00 CST Pos-GEX Bear Call Ceiling + M2 10:30 CST Euro-Close 3d-VIX-Crush Bull Put).

Standalone incubation desk (strictly separate from frozen 3K Challenge Rank #1-#5):
  - Tranche M1 (10:00 CST): Net GEX > 0 AND SPX <= Open(08:30) - 0.20% -> Sell ~25Δ (or 18Δ Safe) 10pt 0DTE Bear Call -> 15:00 CST Cash Settle ($0 exit cost).
  - Tranche M2 (10:30 CST): Net GEX > 0 AND prior 3-day VIX change <= -2.0 -> Sell ~25Δ 10pt 0DTE Bull Put -> 15:00 CST Cash Settle ($0 exit cost).
  - Strictly causal t:00 alignment (bars.open[m] paired with chains[m], prior-day VIX closes for dvix_3d).
  - Independent Rolling 8-Trade Edge-Decay Kill Switch per tranche (< -$1,200 Natural OR < 65% WR, min 4 trades).
"""

from __future__ import annotations

import json
import math
import pickle
import threading
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from app.last30m import DEFAULT_FEE_PER_LEG, _fmt_gex
from app.models import (
    AlertEvent,
    Last30mEquityPoint,
    Last30mPeriodPnl,
    MidMorningBacktestRequest,
    MidMorningBacktestResponse,
    MidMorningBacktestSummary,
    MidMorningCandidate,
    MidMorningGateItem,
    MidMorningGexLiveResponse,
    MidMorningKillSwitchStatus,
    MidMorningReadinessState,
    MidMorningSimFrame,
    MidMorningSimRequest,
    MidMorningSimResponse,
    MidMorningTradeRecord,
    MidMorningTrancheId,
    MidMorningTrancheKillSwitch,
    MidMorningTrancheLiveView,
    MidMorningTriggeredAlert,
    RawMarketSnapshot,
)
from app.quant_engine import compute_gex_metrics

CENTRAL_TZ = ZoneInfo("America/Chicago")

M1_WINDOW_START_MINS = 10 * 60       # 10:00 CST
M1_WINDOW_END_MINS = 10 * 60 + 1     # 10:00–10:01:59 CST
M2_WINDOW_START_MINS = 10 * 60 + 30  # 10:30 CST (European Close)
M2_WINDOW_END_MINS = 10 * 60 + 31    # 10:30–10:31:59 CST

MIN_NAT_CREDIT = 0.15
KS_WINDOW_SIZE = 8
KS_MIN_TRADES = 4
KS_PNL_FLOOR_USD = -1200.0
KS_WR_FLOOR_PCT = 65.0

_INDEX_LOCK = threading.Lock()
_INDEX_MEM: dict[str, dict[str, Any]] = {}
_VIX_CACHE_LOCK = threading.Lock()
_VIX_DAILY_MEM: dict[str, tuple[int, str, dict[str, float]]] = {}


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


# ---------------------------------------------------------------------------
# Strictly Causal Prior-Day VIX Close Map (for M2 3-Day VIX Crush Gate)
# ---------------------------------------------------------------------------


def list_mid_morning_dates(ticker: str, cache_dir: Path) -> list[str]:
    prefix = f"{ticker.upper()}_"
    if not cache_dir.exists():
        return []
    dates: list[str] = []
    for d in cache_dir.iterdir():
        if d.is_dir() and d.name.startswith(prefix) and d.name.endswith("_1m"):
            parts = d.name.split("_")
            if len(parts) >= 3:
                dates.append(parts[1])
    return sorted(dates)


def _load_daily_vix_closes(cache_dir: Path, ticker: str = "SPX") -> dict[str, float]:
    tkr = ticker.upper()
    dates = list_mid_morning_dates(tkr, cache_dir)
    latest = dates[-1] if dates else ""
    with _VIX_CACHE_LOCK:
        cached = _VIX_DAILY_MEM.get(tkr)
        if cached is not None and cached[0] == len(dates) and cached[1] == latest:
            return cached[2]
        vix_map: dict[str, float] = {}
        for d_str in dates:
            bp = cache_dir / f"{tkr}_{d_str}_1m" / "bars.parquet"
            if not bp.exists():
                continue
            try:
                b = pl.read_parquet(bp, columns=["bar_epoch", "vix"]).sort("bar_epoch")
                if b.height > 0:
                    v = float(b["vix"][-1])
                    if not math.isnan(v) and v > 0.0:
                        vix_map[d_str] = v
            except Exception:
                continue
        _VIX_DAILY_MEM[tkr] = (len(dates), latest, vix_map)
        return vix_map


def get_live_dvix_3d(cache_dir: Path, session_date: str, ticker: str = "SPX") -> Optional[float]:
    """Strictly causal prior 3-day VIX close change: VIX_close[d-1] - VIX_close[d-4]."""
    vix_map = _load_daily_vix_closes(cache_dir, ticker)
    prior_dates = sorted(d for d in vix_map.keys() if d < session_date)
    if len(prior_dates) < 4:
        return None
    return round(vix_map[prior_dates[-1]] - vix_map[prior_dates[-4]], 3)


# ---------------------------------------------------------------------------
# Persistent Per-Tranche Rolling 8-Trade Edge-Decay Kill Switch
# ---------------------------------------------------------------------------


class MidMorningGexKillSwitchManager:
    """Independent rolling 8-trade kill switch for M1 (10:00 BCS) and M2 (10:30 BPS)."""

    def __init__(self, state_path: Path) -> None:
        self._path = state_path
        self._lock = threading.Lock()
        self._records: dict[MidMorningTrancheId, list[dict[str, Any]]] = {
            "M1_1000_BCS": [],
            "M2_1030_BPS": [],
        }
        self._updated_at: dict[MidMorningTrancheId, Optional[str]] = {
            "M1_1000_BCS": None,
            "M2_1030_BPS": None,
        }
        self._load()

    def _load(self) -> None:
        from app.safety_utils import safe_read_json

        raw = safe_read_json(self._path, context="MidMorningGexKillSwitchManager")
        if isinstance(raw, dict):
            for tr in ("M1_1000_BCS", "M2_1030_BPS"):
                t_raw = raw.get(tr, {})
                if isinstance(t_raw, dict):
                    self._records[tr] = list(t_raw.get("records", []))[-KS_WINDOW_SIZE:]
                    self._updated_at[tr] = t_raw.get("updated_at")

    def _save(self) -> None:
        from app.safety_utils import atomic_write_json

        try:
            payload = {
                tr: {
                    "records": self._records[tr][-KS_WINDOW_SIZE:],
                    "updated_at": self._updated_at[tr],
                }
                for tr in ("M1_1000_BCS", "M2_1030_BPS")
            }
            atomic_write_json(self._path, payload)
        except Exception:
            pass

    def record_trade(
        self, tranche: MidMorningTrancheId, session_date: str, natural_pnl: float
    ) -> MidMorningKillSwitchStatus:
        with self._lock:
            recs = [r for r in self._records[tranche] if r.get("date") != session_date]
            recs.append({"date": session_date, "pnl": round(float(natural_pnl), 2)})
            self._records[tranche] = recs[-KS_WINDOW_SIZE:]
            self._updated_at[tranche] = datetime.now(timezone.utc).isoformat()
            self._save()
            return self._build_status_unlocked()

    def reset(self, target: str = "ALL") -> MidMorningKillSwitchStatus:
        with self._lock:
            t = target.strip().upper()
            targets: list[MidMorningTrancheId] = (
                ["M1_1000_BCS", "M2_1030_BPS"]
                if t == "ALL"
                else ([t] if t in ("M1_1000_BCS", "M2_1030_BPS") else [])  # type: ignore[list-item]
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            for tr in targets:
                self._records[tr] = []
                self._updated_at[tr] = now_iso
            self._save()
            return self._build_status_unlocked()

    def get_status(self) -> MidMorningKillSwitchStatus:
        with self._lock:
            return self._build_status_unlocked()

    def _build_one(self, tranche: MidMorningTrancheId) -> MidMorningTrancheKillSwitch:
        pnls = [float(r["pnl"]) for r in self._records[tranche][-KS_WINDOW_SIZE:]]
        n = len(pnls)
        wins = sum(1 for p in pnls if p > 0.0)
        wr = (wins / n * 100.0) if n > 0 else 0.0
        tot = round(sum(pnls), 2)
        active = False
        reason: Optional[str] = None
        if n >= KS_MIN_TRADES:
            if tot < KS_PNL_FLOOR_USD:
                active = True
                reason = f"Rolling {n}-trade Natural P&L (${tot:,.0f}) < ${KS_PNL_FLOOR_USD:,.0f}"
            elif wr < KS_WR_FLOOR_PCT:
                active = True
                reason = f"Rolling {n}-trade Win Rate ({wr:.1f}%) < {KS_WR_FLOOR_PCT:.0f}%"
        return MidMorningTrancheKillSwitch(
            tranche=tranche,
            active=active,
            reason=reason,
            rolling_trades=n,
            rolling_wins=wins,
            rolling_wr_pct=round(wr, 1),
            rolling_natural_pnl=tot,
            recent_pnls=pnls,
            updated_at=self._updated_at[tranche],
        )

    def _build_status_unlocked(self) -> MidMorningKillSwitchStatus:
        m1 = self._build_one("M1_1000_BCS")
        m2 = self._build_one("M2_1030_BPS")
        return MidMorningKillSwitchStatus(
            any_tripped=bool(m1.active or m2.active),
            all_tripped=bool(m1.active and m2.active),
            m1=m1,
            m2=m2,
        )


# ---------------------------------------------------------------------------
# Candidate Builders (Plain Sell / Buy Wording)
# ---------------------------------------------------------------------------


def _build_credit_candidate(
    chain_0dte: pl.DataFrame,
    session_date: str,
    tranche: MidMorningTrancheId,
    width_pts: float = 10.0,
    target_delta: float = 0.25,
) -> Optional[MidMorningCandidate]:
    if chain_0dte.is_empty():
        return None
    is_call = tranche == "M1_1000_BCS"
    r_ch = "C" if is_call else "P"
    sub = chain_0dte.filter(
        (pl.col("right").str.to_uppercase().str.slice(0, 1) == r_ch)
        & pl.col("bid").cast(pl.Float64).is_finite()
        & pl.col("ask").cast(pl.Float64).is_finite()
        & pl.col("delta").cast(pl.Float64).is_finite()
        & (pl.col("ask") > 0.05)
        & (pl.col("bid") > 0.05)
        & (pl.col("ask") >= pl.col("bid"))
    )
    if sub.is_empty():
        return None

    by_k: dict[float, dict[str, float]] = {}
    for row in sub.iter_rows(named=True):
        k = float(row["strike"])
        b, a = float(row["bid"]), float(row["ask"])
        m = float(row["mid"]) if float(row.get("mid", 0.0) or 0.0) > 0.0 else 0.5 * (b + a)
        by_k[k] = {"bid": b, "ask": a, "mid": m, "delta": float(row["delta"])}

    lo_d = max(0.10, target_delta - 0.08)
    hi_d = min(0.42, target_delta + 0.08)
    best_k: Optional[float] = None
    best_err = 999.0
    for k, q in by_k.items():
        ad = abs(q["delta"])
        kl_cand = k + width_pts if is_call else k - width_pts
        if lo_d <= ad <= hi_d and kl_cand in by_k:
            err = abs(ad - target_delta)
            if err < best_err:
                best_err = err
                best_k = k
    if best_k is None:
        return None

    kl = best_k + width_pts if is_call else best_k - width_pts
    qs, ql = by_k[best_k], by_k[kl]
    cr_mid = qs["mid"] - ql["mid"]
    cr_nat = qs["bid"] - ql["ask"]
    sp_ent = max(0.0, qs["ask"] - qs["bid"]) + max(0.0, ql["ask"] - ql["bid"])
    cr_cob = max(cr_nat, cr_mid - min(0.10 * sp_ent, 0.15))
    cr_harsh = max(cr_nat, cr_mid - 0.25 * sp_ent)
    if cr_nat < MIN_NAT_CREDIT or cr_cob <= 0.15:
        return None

    t_label = "M1 · 10:00 Pos-GEX Bear Call Ceiling" if is_call else "M2 · 10:30 Euro-Close VIX-Crush Bull Put"
    ticket = (
        f"Sell 1 {_fk(best_k)}{r_ch} / Buy 1 {_fk(kl)}{r_ch} @ "
        f"${cr_cob:.2f} CR COB (${cr_nat:.2f} Nat) — Hold to 15:00 CST Cash Settle"
    )
    return MidMorningCandidate(
        tranche=tranche,
        tranche_label=t_label,
        option_type="CALL" if is_call else "PUT",
        direction="BEARISH" if is_call else "BULLISH",
        expiration=session_date,
        short_strike=best_k,
        long_strike=kl,
        width_pts=width_pts,
        short_delta=round(qs["delta"], 4),
        short_bid=round(qs["bid"], 2),
        short_ask=round(qs["ask"], 2),
        short_mid=round(qs["mid"], 2),
        long_bid=round(ql["bid"], 2),
        long_ask=round(ql["ask"], 2),
        long_mid=round(ql["mid"], 2),
        credit_mid=round(cr_mid, 2),
        credit_cob=round(cr_cob, 2),
        credit_harsh=round(cr_harsh, 2),
        credit_nat=round(cr_nat, 2),
        credit_cob_usd=round(cr_cob * 100.0, 2),
        credit_nat_usd=round(cr_nat * 100.0, 2),
        max_risk_cob_usd=round(max(50.0, (width_pts - cr_cob) * 100.0), 2),
        max_risk_nat_usd=round(max(50.0, (width_pts - cr_nat) * 100.0), 2),
        order_ticket_text=ticket,
    )


# ---------------------------------------------------------------------------
# Live Evaluation & Alert Formatting
# ---------------------------------------------------------------------------


def evaluate_mid_morning_gex_live(
    snapshot: RawMarketSnapshot,
    open_spot: float,
    dvix_3d: Optional[float],
    kill_switch_status: MidMorningKillSwitchStatus,
    triggered_by_tranche: Optional[dict[str, MidMorningTriggeredAlert]] = None,
    m1_dip_threshold_pct: float = -0.20,
    m1_target_delta: float = 0.25,
    m2_dvix3d_threshold: float = -2.0,
    m2_target_delta: float = 0.25,
    width_pts: float = 10.0,
) -> MidMorningGexLiveResponse:
    dt_utc = snapshot.timestamp
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    dt_cst = dt_utc.astimezone(CENTRAL_TZ)
    session_date = dt_cst.date().isoformat()
    time_cst = dt_cst.strftime("%H:%M:%S CST")
    cur_mins = dt_cst.hour * 60 + dt_cst.minute

    spot = float(snapshot.spot or 0.0)
    ref_open = open_spot if open_spot > 0.0 else spot
    ret_open = ((spot - ref_open) / ref_open * 100.0) if ref_open > 0.0 else 0.0
    vix = float(snapshot.vix or 0.0)
    gex_m = compute_gex_metrics(snapshot.chain, spot) if (not snapshot.chain.is_empty() and spot > 0.0) else None
    net_gex = float(gex_m.net_gex) if gex_m is not None else 0.0
    pos_gex = net_gex > 0.0

    chain_0dte = (
        snapshot.chain.filter(pl.col("expiration").cast(pl.Utf8) == session_date)
        if not snapshot.chain.is_empty()
        else pl.DataFrame()
    )
    trig_map = triggered_by_tranche or {}

    def _eval_tranche(
        tr_id: MidMorningTrancheId,
        label: str,
        win_start: int,
        win_end: int,
        win_label: str,
        ks: MidMorningTrancheKillSwitch,
        primary_gate: MidMorningGateItem,
        target_d: float,
    ) -> MidMorningTrancheLiveView:
        in_win = win_start <= cur_mins <= win_end
        cand = _build_credit_candidate(chain_0dte, session_date, tr_id, width_pts=width_pts, target_delta=target_d)
        fired = trig_map.get(tr_id)
        gates = [
            MidMorningGateItem(key="window", label="Entry Window", passed=in_win, value=time_cst, requirement=win_label),
            MidMorningGateItem(key="net_gex", label="Dealer Gamma Pin (Net GEX)", passed=pos_gex, value=_fmt_gex(net_gex), requirement="Net GEX > 0"),
            primary_gate,
            MidMorningGateItem(
                key="candidate",
                label="0DTE Spread Quote",
                passed=cand is not None,
                value=(f"${cand.credit_nat:.2f} Nat / ${cand.credit_cob:.2f} COB" if cand else "No valid quote"),
                requirement=f"Nat >= ${MIN_NAT_CREDIT:.2f}",
            ),
            MidMorningGateItem(
                key="kill_switch",
                label="Rolling 8-Trade KS",
                passed=not ks.active,
                value=("HALTED" if ks.active else f"OK ({ks.rolling_trades}/{ks.window_size})"),
                requirement=">= -$1,200 Nat & >= 65% WR",
            ),
        ]

        if fired is not None:
            st: MidMorningReadinessState = "TRIGGERED"
            st_lbl = f"Triggered @ {fired.triggered_time_cst}"
            rat = f"{fired.candidate.order_ticket_text}"
        elif ks.active:
            st = "LOCKED_KILL_SWITCH"
            st_lbl = "Kill Switch Halted"
            rat = ks.reason or "Rolling 8-trade edge-decay kill switch active."
        elif cur_mins < win_start:
            st = "WAITING_WINDOW"
            st_lbl = f"Waiting for {win_label}"
            rat = f"Monitoring live gates ahead of {win_label}."
        elif cur_mins > win_end:
            st = "CLOSED" if cur_mins >= 15 * 60 else "SKIPPED"
            st_lbl = "Session Closed" if st == "CLOSED" else "Window Passed — Skipped"
            rat = f"{win_label} entry window passed without triggering."
        elif pos_gex and primary_gate.passed and cand is not None:
            st = "ARMED"
            st_lbl = "SIGNAL READY — Triggering"
            rat = f"All causal gates passed at {time_cst}. Ready to {cand.order_ticket_text}."
        else:
            st = "SCANNING"
            missing = [g.label for g in gates if g.key in ("net_gex", primary_gate.key, "candidate") and not g.passed]
            st_lbl = "In Window — Gates Not Met"
            rat = f"Missing: {', '.join(missing) or 'quote confirmation'}."

        return MidMorningTrancheLiveView(
            tranche=tr_id,
            label=label,
            window_label=win_label,
            state=st,
            state_label=st_lbl,
            in_window=in_win,
            gates=gates,
            candidate=cand,
            triggered_today=fired,
            kill_switch=ks,
            rationale=rat,
        )

    m1_gate = MidMorningGateItem(
        key="morning_dump",
        label="Morning Dump Trigger",
        passed=ret_open <= m1_dip_threshold_pct,
        value=f"{ret_open:+.2f}%",
        requirement=f"<= {m1_dip_threshold_pct:+.2f}% vs 08:30 Open",
    )
    m2_passed = (dvix_3d is not None) and (dvix_3d <= m2_dvix3d_threshold)
    m2_gate = MidMorningGateItem(
        key="dvix_3d",
        label="Prior 3-Day VIX Crush",
        passed=m2_passed,
        value=(f"{dvix_3d:+.2f}v" if dvix_3d is not None else "Warmup"),
        requirement=f"<= {m2_dvix3d_threshold:+.1f}v (prior 3d closes)",
    )

    t1 = _eval_tranche("M1_1000_BCS", "M1 · 10:00 Pos-GEX Bear Call Ceiling", M1_WINDOW_START_MINS, M1_WINDOW_END_MINS, "10:00 CST", kill_switch_status.m1, m1_gate, m1_target_delta)
    t2 = _eval_tranche("M2_1030_BPS", "M2 · 10:30 Euro-Close VIX-Crush Bull Put", M2_WINDOW_START_MINS, M2_WINDOW_END_MINS, "10:30 CST", kill_switch_status.m2, m2_gate, m2_target_delta)

    states = [t1.state, t2.state]
    if "TRIGGERED" in states:
        overall: MidMorningReadinessState = "TRIGGERED"
    elif "ARMED" in states:
        overall = "ARMED"
    elif "SCANNING" in states:
        overall = "SCANNING"
    elif "WAITING_WINDOW" in states:
        overall = "WAITING_WINDOW"
    elif kill_switch_status.all_tripped:
        overall = "LOCKED_KILL_SWITCH"
    elif "CLOSED" in states:
        overall = "CLOSED"
    else:
        overall = "SKIPPED"

    return MidMorningGexLiveResponse(
        ticker=snapshot.ticker.upper(),
        timestamp=dt_utc.isoformat(),
        time_cst=time_cst,
        session_date=session_date,
        overall_state=overall,
        open_spot=round(ref_open, 2),
        spot=round(spot, 2),
        ret_open_pct=round(ret_open, 3),
        dvix_3d=dvix_3d,
        net_gex=round(net_gex, 2),
        vix=round(vix, 2),
        m1_dip_threshold_pct=m1_dip_threshold_pct,
        m1_target_delta=m1_target_delta,
        m2_dvix3d_threshold=m2_dvix3d_threshold,
        m2_target_delta=m2_target_delta,
        width_pts=width_pts,
        tranches=[t1, t2],
        kill_switch=kill_switch_status,
    )


def format_mid_morning_alert_event(triggered: MidMorningTriggeredAlert, alert_id: int = 0) -> AlertEvent:
    c = triggered.candidate
    r_ch = "C" if c.option_type == "CALL" else "P"
    strat = "BEAR_CALL_SPREAD" if c.option_type == "CALL" else "BULL_PUT_SPREAD"
    return AlertEvent(
        id=alert_id or None,
        timestamp=triggered.triggered_at,
        ticker=triggered.ticker,
        event_type="NEW_TICKET",
        strategy=strat,
        title=f"{c.tranche_label}: Sell {_fk(c.short_strike)}{r_ch} / Buy {_fk(c.long_strike)}{r_ch}",
        message=(
            f"{c.order_ticket_text} | RetOpen {triggered.ret_open_pct:+.2f}% | "
            f"Net GEX {_fmt_gex(triggered.net_gex)} | "
            f"dVIX3d {f'{triggered.dvix_3d:+.2f}v' if triggered.dvix_3d is not None else 'n/a'} | "
            f"Max Risk ${c.max_risk_nat_usd:,.0f}"
        ),
        details={
            "strategy_id": "MID_MORNING_GEX",
            "source_tag": "MID_MORNING_GEX",
            "tranche": triggered.tranche,
            "tranche_label": c.tranche_label,
            "session_date": triggered.session_date,
            "triggered_cst": triggered.triggered_time_cst,
            "spot": triggered.spot_at_trigger,
            "short_strike": c.short_strike,
            "long_strike": c.long_strike,
            "credit_cob": c.credit_cob,
            "credit_nat": c.credit_nat,
            "max_risk_nat_usd": c.max_risk_nat_usd,
        },
    )


# ---------------------------------------------------------------------------
# Fast Cached Historical Index (10:00 & 10:30 CST Causal t:00 Snapshots)
# ---------------------------------------------------------------------------


def _index_path(cache_dir: Path, ticker: str) -> Path:
    return cache_dir / f".mid_morning_gex_index_v1_{ticker.upper()}.pkl"


def _extract_slot(bars: pl.DataFrame, chains: pl.DataFrame, d_str: str, target_cst_mins: int, right_ch: str) -> Optional[dict[str, Any]]:
    epochs = bars["bar_epoch"].to_list()
    idx_by_min: dict[int, int] = {}
    for i, ep_val in enumerate(epochs):
        dt_c = datetime.fromtimestamp(int(ep_val), tz=CENTRAL_TZ)
        idx_by_min[dt_c.hour * 60 + dt_c.minute] = i
    m_idx = idx_by_min.get(target_cst_mins)
    if m_idx is None or m_idx < 1 or m_idx + 1 >= bars.height:
        return None
    ep0 = int(bars["bar_epoch"][m_idx])
    ep1 = int(bars["bar_epoch"][m_idx + 1])
    spot = float(bars["open"][m_idx])
    vix = float(bars["vix"][m_idx - 1])
    open_spot = float(bars["open"][0])
    ret_open = (spot - open_spot) / open_spot * 100.0 if open_spot > 0.0 else 0.0

    g0 = chains.filter(pl.col("bar_epoch") == ep0)
    if g0.is_empty():
        return None
    valid = g0.filter(
        (pl.col("expiration").cast(pl.Utf8) == d_str)
        & (pl.col("gamma") > 0.0)
        & (pl.col("open_interest") > 0.0)
    )
    net_gex = 0.0
    if not valid.is_empty():
        gs = valid["gamma"].to_numpy().astype(np.float64)
        ois = valid["open_interest"].to_numpy().astype(np.float64)
        rs = np.array([1.0 if str(x).upper().startswith("C") else -1.0 for x in valid["right"].to_list()])
        net_gex = float(np.sum(rs * gs * ois * 100.0 * spot * spot * 0.01))

    def _qmap(grp: pl.DataFrame) -> dict[float, tuple[float, float, float, float]]:
        sub = grp.filter(
            (pl.col("expiration").cast(pl.Utf8) == d_str)
            & (pl.col("right").str.to_uppercase().str.slice(0, 1) == right_ch)
            & (pl.col("ask") > 0.0)
        )
        out: dict[float, tuple[float, float, float, float]] = {}
        for k, b, a, md, dl in zip(sub["strike"].to_numpy(), sub["bid"].to_numpy(), sub["ask"].to_numpy(), sub["mid"].to_numpy(), sub["delta"].to_numpy()):
            bf, af = float(b), float(a)
            out[float(k)] = (bf, af, float(md) if float(md) > 0.0 else 0.5 * (bf + af), float(dl))
        return out

    q0 = _qmap(g0)
    q1 = _qmap(chains.filter(pl.col("bar_epoch") == ep1))
    return {"spot": spot, "vix": vix, "ret_open": ret_open, "net_gex": net_gex, "q0": q0, "q1": q1}


def _build_session_record(day_dir: Path, d_str: str) -> Optional[dict[str, Any]]:
    bp, cp = day_dir / "bars.parquet", day_dir / "chains.parquet"
    if not bp.exists() or not cp.exists():
        return None
    try:
        bars = pl.read_parquet(bp).sort("bar_epoch")
        chains = pl.read_parquet(cp)
    except Exception:
        return None
    if bars.height < 130 or chains.is_empty():
        return None
    dt0 = datetime.fromtimestamp(int(bars["bar_epoch"][0]), tz=CENTRAL_TZ)
    if dt0.hour != 8 or dt0.minute != 30:
        return None

    m1 = _extract_slot(bars, chains, d_str, 10 * 60, "C")       # 10:00 CST
    m2 = _extract_slot(bars, chains, d_str, 10 * 60 + 30, "P")  # 10:30 CST
    return {
        "date": d_str,
        "open_spot": float(bars["open"][0]),
        "eod_spot": float(bars["close"][-1]),
        "vix_close": float(bars["vix"][-1]),
        "m1": m1,
        "m2": m2,
    }


def _load_or_build_index(cache_dir: Path, ticker: str = "SPX") -> dict[str, dict[str, Any]]:
    tkr = ticker.upper()
    with _INDEX_LOCK:
        dates = list_mid_morning_dates(tkr, cache_dir)
        mem = _INDEX_MEM.get(tkr)
        if mem is not None and len(mem) >= len(dates) and (not dates or dates[-1] in mem):
            return mem
        idx_file = _index_path(cache_dir, tkr)
        cached: dict[str, dict[str, Any]] = {}
        if idx_file.exists():
            try:
                with idx_file.open("rb") as f:
                    obj = pickle.load(f)
                if isinstance(obj, dict):
                    cached = obj
            except Exception:
                cached = {}
        missing = [d for d in dates if d not in cached]
        if missing:
            for d_str in missing:
                rec = _build_session_record(cache_dir / f"{tkr}_{d_str}_1m", d_str)
                if rec is not None:
                    cached[d_str] = rec
            try:
                with idx_file.open("wb") as f:
                    pickle.dump(cached, f, protocol=pickle.HIGHEST_PROTOCOL)
            except Exception:
                pass
        _INDEX_MEM[tkr] = cached
        return cached


def _eval_slot_trade(
    rec: dict[str, Any],
    tranche: MidMorningTrancheId,
    dvix_3d: Optional[float],
    width_pts: float,
    target_delta: float,
    fee_per_leg: float,
) -> Optional[MidMorningTradeRecord]:
    is_call = tranche == "M1_1000_BCS"
    slot = rec.get("m1" if is_call else "m2")
    if not slot or not slot["q0"]:
        return None
    q0, q1 = slot["q0"], slot["q1"]
    lo_d, hi_d = max(0.10, target_delta - 0.08), min(0.42, target_delta + 0.08)
    best_k, best_err = None, 999.0
    for k, (b, a, m, dl) in q0.items():
        kl_c = k + width_pts if is_call else k - width_pts
        if lo_d <= abs(dl) <= hi_d and b > 0.05 and kl_c in q0:
            err = abs(abs(dl) - target_delta)
            if err < best_err:
                best_err, best_k = err, k
    if best_k is None:
        return None

    kl = best_k + width_pts if is_call else best_k - width_pts
    bs, as_, ms, ds = q0[best_k]
    bl, al, ml, _ = q0[kl]
    cr_mid = ms - ml
    cr_nat = bs - al
    sp = max(0.0, as_ - bs) + max(0.0, al - bl)
    cr_cob = max(cr_nat, cr_mid - min(0.10 * sp, 0.15))
    cr_har = max(cr_nat, cr_mid - 0.25 * sp)
    if cr_nat < MIN_NAT_CREDIT or cr_cob <= 0.15:
        return None

    eod = float(rec["eod_spot"])
    settle_db = (max(0.0, eod - best_k) - max(0.0, eod - kl)) if is_call else (max(0.0, best_k - eod) - max(0.0, kl - eod))
    ent_fee = 2.0 * fee_per_leg
    cob_pnl = (cr_cob - settle_db) * 100.0 - ent_fee
    har_pnl = (cr_har - settle_db) * 100.0 - ent_fee
    nat_pnl = (cr_nat - settle_db) * 100.0 - ent_fee

    d1_nat: Optional[float] = None
    if q1 and best_k in q1 and kl in q1:
        cr1 = q1[best_k][0] - q1[kl][1]
        if cr1 >= MIN_NAT_CREDIT:
            d1_nat = round((cr1 - settle_db) * 100.0 - ent_fee, 2)

    return MidMorningTradeRecord(
        date=rec["date"],
        tranche=tranche,
        tranche_label=("M1 · 10:00 Pos-GEX Bear Call Ceiling" if is_call else "M2 · 10:30 Euro-Close VIX-Crush Bull Put"),
        option_type="CALL" if is_call else "PUT",
        direction="BEARISH" if is_call else "BULLISH",
        entry_time_cst="10:00 CST" if is_call else "10:30 CST",
        open_spot=round(float(rec["open_spot"]), 2),
        entry_spot=round(float(slot["spot"]), 2),
        eod_spot=round(eod, 2),
        ret_open_pct=round(float(slot["ret_open"]), 3),
        dvix_3d=dvix_3d,
        net_gex=round(float(slot["net_gex"]), 2),
        vix=round(float(slot["vix"]), 2),
        short_strike=best_k,
        long_strike=kl,
        width_pts=width_pts,
        short_delta=round(ds, 4),
        credit_cob_usd=round(cr_cob * 100.0, 2),
        credit_nat_usd=round(cr_nat * 100.0, 2),
        max_risk_nat_usd=round(max(50.0, (width_pts - cr_nat) * 100.0), 2),
        cob_pnl=round(cob_pnl, 2),
        harsh_pnl=round(har_pnl, 2),
        natural_pnl=round(nat_pnl, 2),
        delay1m_natural_pnl=d1_nat,
    )


# ---------------------------------------------------------------------------
# Historical Backtest & Single-Day Simulation
# ---------------------------------------------------------------------------


def run_mid_morning_gex_backtest(
    req: MidMorningBacktestRequest,
    cache_dir: Path,
) -> MidMorningBacktestResponse:
    idx = _load_or_build_index(cache_dir, req.ticker)
    all_dates = sorted(idx.keys())

    # Precompute strictly causal prior 3-day VIX close change across all cached dates
    dvix3d_map: dict[str, Optional[float]] = {}
    vix_hist: list[float] = []
    for d in all_dates:
        dvix3d_map[d] = round(vix_hist[-1] - vix_hist[-4], 3) if len(vix_hist) >= 4 else None
        vc = float(idx[d].get("vix_close", 0.0) or 0.0)
        if vc > 0.0:
            vix_hist.append(vc)

    dates = [d for d in all_dates if req.start_date <= d <= req.end_date]
    trades: list[MidMorningTradeRecord] = []
    rolling: dict[MidMorningTrancheId, list[float]] = {"M1_1000_BCS": [], "M2_1030_BPS": []}
    ks_halts = 0

    def _is_halted(tr: MidMorningTrancheId) -> bool:
        if not req.enable_kill_switch or len(rolling[tr]) < KS_MIN_TRADES:
            return False
        win = rolling[tr][-KS_WINDOW_SIZE:]
        wr = sum(1 for p in win if p > 0.0) / len(win) * 100.0
        return sum(win) < KS_PNL_FLOOR_USD or wr < KS_WR_FLOOR_PCT

    for d_str in dates:
        rec = idx[d_str]
        dv3 = dvix3d_map.get(d_str)

        if req.tranche_mode in ("BOTH", "M1_ONLY") and rec.get("m1"):
            s1 = rec["m1"]
            if s1["net_gex"] > 0.0 and s1["ret_open"] <= req.m1_dip_threshold_pct:
                t1 = _eval_slot_trade(rec, "M1_1000_BCS", dv3, req.width_pts, req.m1_target_delta, req.fee_per_leg)
                if t1 is not None:
                    if _is_halted("M1_1000_BCS"):
                        ks_halts += 1
                    else:
                        trades.append(t1)
                    rolling["M1_1000_BCS"].append(t1.natural_pnl)

        if req.tranche_mode in ("BOTH", "M2_ONLY") and rec.get("m2") and dv3 is not None:
            s2 = rec["m2"]
            if s2["net_gex"] > 0.0 and dv3 <= req.m2_dvix3d_threshold:
                t2 = _eval_slot_trade(rec, "M2_1030_BPS", dv3, req.width_pts, req.m2_target_delta, req.fee_per_leg)
                if t2 is not None:
                    if _is_halted("M2_1030_BPS"):
                        ks_halts += 1
                    else:
                        trades.append(t2)
                    rolling["M2_1030_BPS"].append(t2.natural_pnl)

    n = len(trades)
    nat_p = [t.natural_pnl for t in trades]
    cob_p = [t.cob_pnl for t in trades]
    har_p = [t.harsh_pnl for t in trades]
    d1_p = [t.delay1m_natural_pnl for t in trades if t.delay1m_natural_pnl is not None]
    wins = sum(1 for p in nat_p if p > 0.0)

    def _pf(vals: list[float]) -> float:
        gp = sum(v for v in vals if v > 0.0)
        gl = sum(-v for v in vals if v < 0.0)
        return round(gp / gl, 2) if gl > 0.0 else (99.0 if gp > 0.0 else 0.0)

    eq_curve: list[Last30mEquityPoint] = []
    cum_nat = cum_cob = peak_nat = max_dd = 0.0
    by_year: dict[str, list[MidMorningTradeRecord]] = defaultdict(list)
    by_month: dict[str, list[MidMorningTradeRecord]] = defaultdict(list)
    for t in trades:
        cum_nat += t.natural_pnl
        cum_cob += t.cob_pnl
        peak_nat = max(peak_nat, cum_nat)
        max_dd = min(max_dd, cum_nat - peak_nat)
        eq_curve.append(
            Last30mEquityPoint(
                date=t.date,
                daily_limit_pnl=round(t.cob_pnl, 2),
                cumulative_limit_pnl=round(cum_cob, 2),
                cumulative_natural_pnl=round(cum_nat, 2),
                is_win=t.natural_pnl > 0.0,
            )
        )
        by_year[t.date[:4]].append(t)
        by_month[t.date[:7]].append(t)

    def _periods(gmap: dict[str, list[MidMorningTradeRecord]]) -> list[Last30mPeriodPnl]:
        return [
            Last30mPeriodPnl(
                period=k,
                trades=len(v),
                wins=sum(1 for x in v if x.natural_pnl > 0.0),
                limit_pnl=round(sum(x.cob_pnl for x in v), 2),
                natural_pnl=round(sum(x.natural_pnl for x in v), 2),
            )
            for k, v in sorted(gmap.items())
        ]

    summary = MidMorningBacktestSummary(
        total_sessions=len(dates),
        total_trades=n,
        m1_trades=sum(1 for t in trades if t.tranche == "M1_1000_BCS"),
        m2_trades=sum(1 for t in trades if t.tranche == "M2_1030_BPS"),
        wins_nat=wins,
        losses_nat=n - wins,
        win_rate_nat=round(wins / n * 100.0, 1) if n else 0.0,
        total_cob_pnl=round(sum(cob_p), 2),
        total_harsh_pnl=round(sum(har_p), 2),
        total_natural_pnl=round(sum(nat_p), 2),
        avg_cob_pnl=round(sum(cob_p) / n, 2) if n else 0.0,
        avg_natural_pnl=round(sum(nat_p) / n, 2) if n else 0.0,
        avg_delay1m_natural_pnl=round(sum(d1_p) / len(d1_p), 2) if d1_p else 0.0,
        profit_factor_cob=_pf(cob_p),
        profit_factor_nat=_pf(nat_p),
        max_drawdown_nat=round(max_dd, 2),
        worst_day_nat=round(min(nat_p), 2) if nat_p else 0.0,
        avg_max_risk_nat_usd=round(sum(t.max_risk_nat_usd for t in trades) / n, 2) if n else 0.0,
        kill_switch_halts=ks_halts,
    )
    return MidMorningBacktestResponse(
        ticker=req.ticker.upper(),
        start_date=req.start_date,
        end_date=req.end_date,
        tranche_mode=req.tranche_mode,
        summary=summary,
        equity_curve=eq_curve,
        yearly=_periods(by_year),
        monthly=_periods(by_month),
        trades=trades,
    )


def simulate_mid_morning_gex_day(
    req: MidMorningSimRequest,
    cache_dir: Path,
) -> MidMorningSimResponse:
    tkr = req.ticker.upper()
    avail = list_mid_morning_dates(tkr, cache_dir)
    day_dir = cache_dir / f"{tkr}_{req.date}_1m"
    if not day_dir.exists():
        return MidMorningSimResponse(ticker=tkr, date=req.date, source="THETADATA_CACHE", available_dates=avail, tranche_mode=req.tranche_mode)

    bars = pl.read_parquet(day_dir / "bars.parquet").sort("bar_epoch")
    if bars.is_empty():
        return MidMorningSimResponse(ticker=tkr, date=req.date, source="THETADATA_CACHE", available_dates=avail, tranche_mode=req.tranche_mode)

    bt = run_mid_morning_gex_backtest(
        MidMorningBacktestRequest(
            ticker=tkr,
            start_date=req.date,
            end_date=req.date,
            tranche_mode=req.tranche_mode,
            m1_dip_threshold_pct=req.m1_dip_threshold_pct,
            m1_target_delta=req.m1_target_delta,
            m2_dvix3d_threshold=req.m2_dvix3d_threshold,
            m2_target_delta=req.m2_target_delta,
            width_pts=req.width_pts,
            fee_per_leg=req.fee_per_leg,
        ),
        cache_dir=cache_dir,
    )
    dv3 = get_live_dvix_3d(cache_dir, req.date, tkr)
    open_spot = float(bars["open"][0])
    eod_spot = float(bars["close"][-1])

    idx = _load_or_build_index(cache_dir, tkr)
    rec = idx.get(req.date)
    gex_1000 = float(rec["m1"]["net_gex"]) if (rec and rec.get("m1")) else 0.0
    gex_1030 = float(rec["m2"]["net_gex"]) if (rec and rec.get("m2")) else gex_1000

    t_by_min = {10 * 60: [t for t in bt.trades if t.tranche == "M1_1000_BCS"], 10 * 60 + 30: [t for t in bt.trades if t.tranche == "M2_1030_BPS"]}
    frames: list[MidMorningSimFrame] = []
    open_tranches: list[MidMorningTradeRecord] = []
    total_bars = bars.height

    for i, row in enumerate(bars.iter_rows(named=True)):
        ep = int(row["bar_epoch"])
        dt_cst = datetime.fromtimestamp(ep, tz=CENTRAL_TZ)
        cm = dt_cst.hour * 60 + dt_cst.minute
        spot = float(row["open"]) if i < total_bars - 1 else float(row["close"])
        ret_open = (spot - open_spot) / open_spot * 100.0 if open_spot > 0.0 else 0.0
        cur_gex = gex_1030 if cm >= 10 * 60 + 30 else gex_1000
        note: Optional[str] = None

        if cm in t_by_min and t_by_min[cm]:
            for nt in t_by_min[cm]:
                open_tranches.append(nt)
                r_ch = "C" if nt.option_type == "CALL" else "P"
                note = f"ENTRY {nt.tranche}: Sell {_fk(nt.short_strike)}{r_ch} / Buy {_fk(nt.long_strike)}{r_ch} @ ${nt.credit_cob_usd / 100:.2f} COB"

        unrl = 0.0
        if i == total_bars - 1 and open_tranches:
            unrl = round(sum(t.cob_pnl for t in open_tranches), 2)
            note = f"15:00 CASH SETTLE: COB ${unrl:+,.0f} | Nat ${sum(t.natural_pnl for t in open_tranches):+,.0f}"
        elif open_tranches:
            # Approximate intrinsic mark-to-market for playback clarity
            for ot in open_tranches:
                intr = (max(0.0, spot - ot.short_strike) - max(0.0, spot - ot.long_strike)) if ot.option_type == "CALL" else (max(0.0, ot.short_strike - spot) - max(0.0, ot.long_strike - spot))
                unrl += (ot.credit_cob_usd - intr * 100.0 - 2.0 * req.fee_per_leg)
            unrl = round(unrl, 2)

        frames.append(
            MidMorningSimFrame(
                bar_index=i,
                timestamp=dt_cst.astimezone(timezone.utc).isoformat(),
                time_cst=dt_cst.strftime("%H:%M CST"),
                spot=round(spot, 2),
                open_spot=round(open_spot, 2),
                ret_open_pct=round(ret_open, 3),
                net_gex=round(cur_gex, 2),
                vix=round(float(row["vix"]), 2),
                active_tranches=[t.tranche for t in open_tranches],
                unrealized_cob_pnl=unrl,
                event_note=note,
            )
        )

    return MidMorningSimResponse(
        ticker=tkr,
        date=req.date,
        source="THETADATA_CACHE",
        available_dates=avail,
        tranche_mode=req.tranche_mode,
        open_spot=round(open_spot, 2),
        eod_spot=round(eod_spot, 2),
        dvix_3d=dv3,
        total_bars=len(frames),
        total_settled_cob_pnl=round(sum(t.cob_pnl for t in bt.trades), 2),
        total_settled_nat_pnl=round(sum(t.natural_pnl for t in bt.trades), 2),
        trades=bt.trades,
        frames=frames,
    )
