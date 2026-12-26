"""1DTE Convex Call Desk — Live, Simulated & Historical Engine.

Two strictly causal, permutation-proven right-tail 1DTE Long Call tranches
($25K+ SPX / $3K+ XSP Convex Sleeve — strictly outside audited 3K Challenge core):

  1. C1_VIX1D_INV (14:45–14:46 CST):
     - Causal Gate: Live VIX1D > VIX > 0 at 14:45 CST (short-term vol panic inversion)
     - Structure (CORE_25D_0930): Buy 1DTE ~25Δ Call -> Mechanical exit at T+1 09:30 CST
       (Optional FREEROLL_35D: Buy 1DTE ~35Δ Call -> Sell half at +100%, hold rest to T+1 15:00)
     - 4Y Real Quotes (2023-2026): n=128, +$63,258 Strict Natural, PF 2.00, t=+2.23, 4/4 yrs green, p=0.0003

  2. C2_DOWN3D_1030 (10:30–10:31 CST, European Close):
     - Causal Gate: Strictly 3 prior consecutive completed red SPX closes (T-3, T-2, T-1 all red)
     - Structure: Buy 1DTE ~50Δ Call -> Uncapped Trailing Runner (arms at +100% bid, trails -40% from
       peak bid, else holds to T+1 15:00 CST cash settlement)
     - 5Y Real Quotes (2022-2026): n=114, +$102,061 Strict Natural, PF 1.81, t=+2.23, 5/5 yrs green, p=0.0059

Zero lookahead: chains[t] is snapped at t:00 aligned with bars.open[t].
Plain Buy/Sell wording everywhere (never BTO/STO), with XSP (1/10th) sizing readout.
"""

from __future__ import annotations

import json
import pickle
import threading
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from app.last30m import _fmt_gex
from app.quant_engine import compute_gex_metrics
from app.models import (
    AlertEvent,
    ConvexCallBacktestRequest,
    ConvexCallBacktestResponse,
    ConvexCallBacktestSummary,
    ConvexCallC1Variant,
    ConvexCallCandidate,
    ConvexCallGateItem,
    ConvexCallKillSwitchStatus,
    ConvexCallLiveResponse,
    ConvexCallReadinessState,
    ConvexCallSimFrame,
    ConvexCallSimRequest,
    ConvexCallSimResponse,
    ConvexCallTradeRecord,
    ConvexCallTrancheId,
    ConvexCallTrancheKillSwitch,
    ConvexCallTrancheLiveView,
    ConvexCallTriggeredAlert,
    Last30mEquityPoint,
    Last30mPeriodPnl,
    RawMarketSnapshot,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")

# Entry windows (CST minutes from midnight)
C2_WINDOW_START_MINS = 10 * 60 + 30  # 10:30 CST
C2_WINDOW_END_MINS = 10 * 60 + 31    # 10:30–10:31:59 CST
C1_WINDOW_START_MINS = 14 * 60 + 45  # 14:45 CST
C1_WINDOW_END_MINS = 14 * 60 + 46    # 14:45–14:46:59 CST

# Convex Rolling 10-Trade Kill Switch Parameters (calibrated for right-tail low-WR variance)
KS_WINDOW_SIZE = 10
KS_MIN_TRADES = 6
KS_CONFIG: dict[ConvexCallTrancheId, tuple[float, float]] = {
    "C1_VIX1D_INV": (-8000.0, 15.0),     # (pnl_floor_usd, wr_floor_pct)
    "C2_DOWN3D_1030": (-12000.0, 20.0),
}

DEFAULT_FEE_PER_LEG = 1.30
C2_DEFAULT_MAX_ASK_USD = 3500.0
_INDEX_LOCK = threading.Lock()
_INDEX_MEM_CACHE: dict[str, tuple[int, dict[str, dict[str, Any]]]] = {}
_DOWN3D_MEM_CACHE: dict[tuple[str, str], tuple[bool, list[float], list[str]]] = {}


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def _fmt_mins_cst(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d} CST"


def list_convex_call_dates(ticker: str, cache_dir: Path) -> list[str]:
    t = (ticker or "SPX").strip().upper()
    out: list[str] = []
    if not cache_dir.exists():
        return out
    for d in sorted(cache_dir.glob(f"{t}_*_1m")):
        if d.is_dir() and (d / "bars.parquet").exists() and (d / "chains.parquet").exists():
            parts = d.name.split("_")
            if len(parts) >= 3:
                out.append(parts[1])
    return out


def get_live_down_3d_context(
    cache_dir: Path, session_date: str, ticker: str = "SPX"
) -> tuple[bool, list[float], list[str]]:
    """Return strictly causal (is_down_3d, prior_3d_rets_pct, prior_3d_dates) using sessions < session_date."""
    key = (str(cache_dir), f"{ticker.upper()}:{session_date}")
    cached = _DOWN3D_MEM_CACHE.get(key)
    if cached is not None:
        return cached

    dates = [d for d in list_convex_call_dates(ticker, cache_dir) if d < session_date]
    if len(dates) < 4:
        res = (False, [], [])
        _DOWN3D_MEM_CACHE[key] = res
        return res

    last4 = dates[-4:]
    closes: list[float] = []
    for d in last4:
        bp = cache_dir / f"{ticker.upper()}_{d}_1m" / "bars.parquet"
        try:
            df = pl.read_parquet(bp, columns=["bar_epoch", "close"]).sort("bar_epoch")
            if df.is_empty():
                return (False, [], [])
            closes.append(float(df["close"][-1]))
        except Exception:
            return (False, [], [])

    rets_pct = [
        round(((closes[i] - closes[i - 1]) / closes[i - 1]) * 100.0, 2)
        for i in range(1, 4)
        if closes[i - 1] > 0
    ]
    is_down_3d = len(rets_pct) == 3 and all(r < 0.0 for r in rets_pct)
    res = (is_down_3d, rets_pct, last4[1:])
    _DOWN3D_MEM_CACHE[key] = res
    return res


class ConvexCallKillSwitchManager:
    """Independent rolling 10-trade kill switch for C1 (14:45 VIX1D>VIX) and C2 (10:30 Down-3d)."""

    def __init__(self, state_path: Path) -> None:
        self._path = state_path
        self._lock = threading.Lock()
        self._records: dict[ConvexCallTrancheId, list[dict[str, Any]]] = {
            "C1_VIX1D_INV": [],
            "C2_DOWN3D_1030": [],
        }
        self._updated_at: dict[ConvexCallTrancheId, Optional[str]] = {
            "C1_VIX1D_INV": None,
            "C2_DOWN3D_1030": None,
        }
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for tr in ("C1_VIX1D_INV", "C2_DOWN3D_1030"):
                    t_raw = raw.get(tr, {})
                    if isinstance(t_raw, dict):
                        self._records[tr] = list(t_raw.get("records", []))[-KS_WINDOW_SIZE:]
                        self._updated_at[tr] = t_raw.get("updated_at")
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                tr: {
                    "records": self._records[tr][-KS_WINDOW_SIZE:],
                    "updated_at": self._updated_at[tr],
                }
                for tr in ("C1_VIX1D_INV", "C2_DOWN3D_1030")
            }
            self._path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    def record_trade(
        self, tranche: ConvexCallTrancheId, session_date: str, natural_pnl: float
    ) -> ConvexCallKillSwitchStatus:
        with self._lock:
            recs = [r for r in self._records[tranche] if r.get("date") != session_date]
            recs.append({"date": session_date, "pnl": round(float(natural_pnl), 2)})
            self._records[tranche] = recs[-KS_WINDOW_SIZE:]
            self._updated_at[tranche] = datetime.now(timezone.utc).isoformat()
            self._save()
            return self._build_status_unlocked()

    def reset(self, target: str = "ALL") -> ConvexCallKillSwitchStatus:
        with self._lock:
            t = (target or "ALL").strip().upper()
            targets: list[ConvexCallTrancheId] = (
                ["C1_VIX1D_INV", "C2_DOWN3D_1030"]
                if t == "ALL"
                else (["C1_VIX1D_INV"] if t in ("C1", "C1_VIX1D_INV") else ["C2_DOWN3D_1030"])
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            for tr in targets:
                self._records[tr] = []
                self._updated_at[tr] = now_iso
            self._save()
            return self._build_status_unlocked()

    def get_status(self) -> ConvexCallKillSwitchStatus:
        with self._lock:
            return self._build_status_unlocked()

    def _eval_tranche_unlocked(self, tr: ConvexCallTrancheId) -> ConvexCallTrancheKillSwitch:
        pnl_floor, wr_floor = KS_CONFIG[tr]
        recs = self._records[tr][-KS_WINDOW_SIZE:]
        pnls = [float(r.get("pnl", 0.0)) for r in recs]
        n = len(pnls)
        wins = sum(1 for p in pnls if p > 0.0)
        tot = round(sum(pnls), 2)
        wr = round((wins / n) * 100.0, 1) if n > 0 else 0.0
        active = False
        reason: Optional[str] = None
        if n >= KS_MIN_TRADES:
            if tot < pnl_floor:
                active = True
                reason = f"Rolling {n}t Natural P&L ${tot:+,.0f} < ${pnl_floor:+,.0f} floor"
            elif wr < wr_floor:
                active = True
                reason = f"Rolling {n}t WR {wr:.1f}% < {wr_floor:.0f}% floor"
        return ConvexCallTrancheKillSwitch(
            tranche=tr,
            active=active,
            reason=reason,
            window_size=KS_WINDOW_SIZE,
            min_trades=KS_MIN_TRADES,
            pnl_floor_usd=pnl_floor,
            wr_floor_pct=wr_floor,
            rolling_trades=n,
            rolling_wins=wins,
            rolling_wr_pct=wr,
            rolling_natural_pnl=tot,
            recent_pnls=pnls,
            updated_at=self._updated_at[tr],
        )

    def _build_status_unlocked(self) -> ConvexCallKillSwitchStatus:
        c1 = self._eval_tranche_unlocked("C1_VIX1D_INV")
        c2 = self._eval_tranche_unlocked("C2_DOWN3D_1030")
        return ConvexCallKillSwitchStatus(
            any_tripped=c1.active or c2.active,
            all_tripped=c1.active and c2.active,
            c1=c1,
            c2=c2,
        )


def _find_next_expiration(chain: pl.DataFrame, session_date: str) -> Optional[str]:
    if chain.is_empty():
        return None
    exps = sorted(
        e for e in chain["expiration"].cast(pl.Utf8).unique().to_list()
        if e and e > session_date
    )
    return exps[0] if exps else None


def _build_call_candidate(
    chain_1dte: pl.DataFrame,
    expiration: str,
    tranche: ConvexCallTrancheId,
    c1_variant: ConvexCallC1Variant = "CORE_25D_0930",
) -> Optional[ConvexCallCandidate]:
    if chain_1dte.is_empty():
        return None
    calls = chain_1dte.filter(
        pl.col("right").is_in(["C", "CALL"]) & (pl.col("ask") > 0.05) & (pl.col("bid") >= 0.0)
    )
    if calls.is_empty():
        return None

    if tranche == "C1_VIX1D_INV":
        if c1_variant == "FREEROLL_35D":
            target_delta = 0.35
            tr_label = "C1 14:45 VIX1D>VIX (35Δ Free-Roll)"
            exit_lbl = "Sell half at +100% bid (Free-Roll), hold rest to T+1 15:00 CST settle"
        else:
            target_delta = 0.25
            tr_label = "C1 14:45 VIX1D>VIX (25Δ Morning Impulse)"
            exit_lbl = "Mechanical Sell at T+1 09:30 CST (captures overnight/morning squeeze)"
    else:
        target_delta = 0.50
        tr_label = "C2 10:30 3-Red-Days (50Δ Trailing Runner)"
        exit_lbl = "Uncapped Runner: arm trail at +100% bid, Sell on -40% pullback from peak (else T+1 15:00)"

    deltas = calls["delta"].to_numpy().astype(np.float64)
    idx = int(np.argmin(np.abs(deltas - target_delta)))
    row = calls.row(idx, named=True)
    d_val = float(row["delta"] or 0.0)
    if abs(d_val - target_delta) > 0.14:
        return None

    bid = float(row["bid"] or 0.0)
    ask = float(row["ask"] or 0.0)
    mid = 0.5 * (bid + ask)
    if ask <= 0.05 or (ask - bid) > max(3.5, 0.50 * mid):
        return None

    strike = float(row["strike"])
    iv_pct = round(float(row.get("iv") or 0.0) * 100.0, 1)
    spread_pct = round(((ask - bid) / max(mid, 0.05)) * 100.0, 2)
    xsp_k = round(strike / 10.0)
    xsp_cost = round(ask * 10.0, 0)

    order_txt = f"Buy 1x SPX {expiration} {_fk(strike)}C @ ${ask:.2f} Ask (${mid:.2f} Mid · ~{int(round(d_val * 100))}Δ)"
    xsp_txt = f"XSP 1/10th Ref: Buy 1x XSP {expiration} {int(xsp_k)}C @ ~${ask / 10.0:.2f} (~${xsp_cost:,.0f})"

    return ConvexCallCandidate(
        tranche=tranche,
        tranche_label=tr_label,
        expiration=expiration,
        strike=strike,
        delta=round(d_val, 3),
        bid=round(bid, 2),
        ask=round(ask, 2),
        mid=round(mid, 2),
        ask_usd=round(ask * 100.0, 2),
        mid_usd=round(mid * 100.0, 2),
        spread_pct=spread_pct,
        iv_pct=iv_pct,
        xsp_strike_ref=float(xsp_k),
        xsp_est_cost_usd=xsp_cost,
        exit_rule_label=exit_lbl,
        order_ticket_text=order_txt,
        xsp_ticket_text=xsp_txt,
    )


def evaluate_convex_call_1dte_live(
    snapshot: RawMarketSnapshot,
    is_down_3d: bool,
    prior_3d_rets_pct: list[float],
    prior_3d_dates: list[str],
    kill_switch_status: ConvexCallKillSwitchStatus,
    triggered_by_tranche: Optional[dict[str, ConvexCallTriggeredAlert]] = None,
    c1_variant: ConvexCallC1Variant = "CORE_25D_0930",
    c2_require_neg_gex: bool = True,
    c2_max_ask_usd: float = C2_DEFAULT_MAX_ASK_USD,
) -> ConvexCallLiveResponse:
    dt_utc = snapshot.timestamp
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    dt_cst = dt_utc.astimezone(CENTRAL_TZ)
    session_date = dt_cst.date().isoformat()
    time_cst = dt_cst.strftime("%H:%M:%S CST")
    cur_mins = dt_cst.hour * 60 + dt_cst.minute

    spot = float(snapshot.spot or 0.0)
    vix = float(snapshot.vix or 0.0)
    vix1d = float(snapshot.vix1d or 0.0)
    vix_diff = round(vix1d - vix, 2)
    next_exp = _find_next_expiration(snapshot.chain, session_date)
    chain_0dte = (
        snapshot.chain.filter(pl.col("expiration").cast(pl.Utf8) == session_date)
        if not snapshot.chain.is_empty()
        else pl.DataFrame()
    )
    gex_0dte_m = compute_gex_metrics(chain_0dte, spot) if (not chain_0dte.is_empty() and spot > 0.0) else None
    net_gex_0dte = float(gex_0dte_m.net_gex) if gex_0dte_m is not None else 0.0
    chain_1dte = (
        snapshot.chain.filter(pl.col("expiration").cast(pl.Utf8) == next_exp)
        if (next_exp is not None and not snapshot.chain.is_empty())
        else pl.DataFrame()
    )
    trig_map = triggered_by_tranche or {}

    def _eval_tranche(
        tr_id: ConvexCallTrancheId,
        label: str,
        win_start: int,
        win_end: int,
        win_label: str,
        ks: ConvexCallTrancheKillSwitch,
        primary_gates: list[ConvexCallGateItem],
    ) -> ConvexCallTrancheLiveView:
        in_win = win_start <= cur_mins <= win_end
        cand = (
            _build_call_candidate(chain_1dte, next_exp, tr_id, c1_variant=c1_variant)
            if next_exp is not None
            else None
        )
        fired = trig_map.get(tr_id)
        extra_gates: list[ConvexCallGateItem] = list(primary_gates)
        if tr_id == "C2_DOWN3D_1030":
            ask_ok = (cand is not None) and (cand.ask_usd <= c2_max_ask_usd)
            extra_gates.append(
                ConvexCallGateItem(
                    key="max_ask_cap",
                    label="Hard Panic-IV Ask Cap",
                    passed=ask_ok,
                    value=(f"${cand.ask_usd:,.0f} (XSP ${cand.xsp_est_cost_usd:,.0f})" if cand else "n/a"),
                    requirement=f"<= ${c2_max_ask_usd:,.0f} (XSP <= ${c2_max_ask_usd / 10:,.0f})",
                )
            )
        all_primary_passed = all(g.passed for g in extra_gates)
        gates = [
            ConvexCallGateItem(key="window", label="Entry Window", passed=in_win, value=time_cst, requirement=win_label),
            ConvexCallGateItem(
                key="chain_1dte",
                label="1DTE Call Chain",
                passed=cand is not None,
                value=(f"{next_exp} · ${cand.ask:.2f} Ask" if (cand and next_exp) else "Awaiting 1DTE quotes"),
                requirement="Liquid 1DTE Call",
            ),
            *extra_gates,
            ConvexCallGateItem(
                key="kill_switch",
                label="Rolling 10-Trade KS",
                passed=not ks.active,
                value=("HALTED" if ks.active else f"OK ({ks.rolling_trades}/{ks.window_size})"),
                requirement=f">= ${ks.pnl_floor_usd:+,.0f} & >= {ks.wr_floor_pct:.0f}% WR",
            ),
        ]

        if fired is not None:
            st: ConvexCallReadinessState = "TRIGGERED"
            st_lbl = f"Triggered @ {fired.triggered_time_cst}"
            rat = fired.candidate.order_ticket_text
        elif ks.active:
            st = "LOCKED_KILL_SWITCH"
            st_lbl = "Kill Switch Halted"
            rat = ks.reason or "Rolling 10-trade edge-decay kill switch active."
        elif cur_mins < win_start:
            st = "WAITING_WINDOW"
            st_lbl = f"Waiting for {win_label}"
            rat = f"Monitoring causal gates ahead of {win_label}."
        elif cur_mins > win_end:
            st = "CLOSED" if cur_mins >= 15 * 60 else "SKIPPED"
            st_lbl = "Session Closed" if st == "CLOSED" else "Window Passed — Skipped"
            rat = f"{win_label} entry window passed without triggering."
        elif all_primary_passed and cand is not None:
            st = "ARMED"
            st_lbl = "SIGNAL READY — Triggering"
            rat = f"All causal gates passed at {time_cst}. {cand.order_ticket_text}."
        else:
            st = "SCANNING"
            st_lbl = "Scanning (Gate Not Met)"
            rat = f"Inside {win_label}, waiting for all Sniper gates."

        return ConvexCallTrancheLiveView(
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

    c2_rets_str = ", ".join(f"{r:+.2f}%" for r in prior_3d_rets_pct) if prior_3d_rets_pct else "n/a"
    c2_gates = [
        ConvexCallGateItem(
            key="down_3d",
            label="3 Prior Consecutive Red Days",
            passed=is_down_3d,
            value=f"{'YES' if is_down_3d else 'NO'} ({c2_rets_str})",
            requirement="T-3, T-2, T-1 all < 0%",
        ),
        ConvexCallGateItem(
            key="neg_gex_0dte",
            label="Short-Gamma Fuel (0DTE Net GEX)",
            passed=(not c2_require_neg_gex) or (net_gex_0dte <= 0.0),
            value=_fmt_gex(net_gex_0dte),
            requirement="0DTE Net GEX <= 0 (No Dealer Pin)",
        ),
    ]
    c2_view = _eval_tranche(
        "C2_DOWN3D_1030",
        "C2 · 10:30 3-Red-Days Runner (50Δ · GEX<=0 · <=$3.5K)",
        C2_WINDOW_START_MINS,
        C2_WINDOW_END_MINS,
        "10:30–10:31 CST",
        kill_switch_status.c2,
        c2_gates,
    )

    c1_pass = vix1d > vix > 0.0
    c1_gate = ConvexCallGateItem(
        key="vix1d_inv",
        label="Vol Term-Structure Inversion",
        passed=c1_pass,
        value=f"VIX1D {vix1d:.2f} vs VIX {vix:.2f} ({vix_diff:+.2f})",
        requirement="VIX1D > VIX > 0",
    )
    c1_view = _eval_tranche(
        "C1_VIX1D_INV",
        "C1 · 14:45 VIX1D>VIX Inversion (25Δ Call)"
        if c1_variant == "CORE_25D_0930"
        else "C1 · 14:45 VIX1D>VIX Free-Roll (35Δ Call)",
        C1_WINDOW_START_MINS,
        C1_WINDOW_END_MINS,
        "14:45–14:46 CST",
        kill_switch_status.c1,
        [c1_gate],
    )

    # Order chronologically: C2 (10:30) first, C1 (14:45) second
    views = [c2_view, c1_view]
    states = {v.state for v in views}
    if "TRIGGERED" in states:
        overall: ConvexCallReadinessState = "TRIGGERED"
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

    return ConvexCallLiveResponse(
        ticker=snapshot.ticker.upper(),
        timestamp=dt_utc.isoformat(),
        time_cst=time_cst,
        session_date=session_date,
        next_expiration=next_exp,
        overall_state=overall,
        spot=round(spot, 2),
        vix=round(vix, 2),
        vix1d=round(vix1d, 2),
        vix1d_minus_vix=vix_diff,
        net_gex_0dte=round(net_gex_0dte, 2),
        c2_max_ask_usd=c2_max_ask_usd,
        is_down_3d=is_down_3d,
        prior_3d_rets_pct=prior_3d_rets_pct,
        prior_3d_dates=prior_3d_dates,
        c1_variant=c1_variant,
        tranches=views,
        kill_switch=kill_switch_status,
    )


def format_convex_call_alert_event(triggered: ConvexCallTriggeredAlert, alert_id: int = 0) -> AlertEvent:
    c = triggered.candidate
    return AlertEvent(
        id=alert_id,
        timestamp=triggered.triggered_at,
        ticker=triggered.ticker,
        event_type="NEW_TICKET",
        strategy="LONG_CALL",
        title=f"1DTE Convex Call · {c.tranche_label}",
        message=f"{c.order_ticket_text} | {c.xsp_ticket_text} | {c.exit_rule_label}",
        details={
            "source_tag": "CONVEX_CALL_1DTE",
            "tranche": triggered.tranche,
            "tranche_label": c.tranche_label,
            "session_date": triggered.session_date,
            "expiration": triggered.expiration,
            "triggered_cst": triggered.triggered_time_cst,
            "ticker": triggered.ticker,
            "spot_price": triggered.spot_at_trigger,
            "vix": triggered.vix,
            "vix1d": triggered.vix1d,
            "strike": c.strike,
            "delta": c.delta,
            "ask_usd": c.ask_usd,
            "mid_usd": c.mid_usd,
            "xsp_est_cost_usd": c.xsp_est_cost_usd,
            "order_ticket": c.order_ticket_text,
            "xsp_ticket": c.xsp_ticket_text,
            "exit_rule": c.exit_rule_label,
        },
    )


# ---------------------------------------------------------------------------
# Fast Cached 5-Year Real 1DTE -> T+1 Index & Backtest Engine
# ---------------------------------------------------------------------------


def _index_path(cache_dir: Path, ticker: str) -> Path:
    return cache_dir / f".convex_call_1dte_index_v2_{ticker.upper()}.pkl"


def _pick_call_row(df_1dte: pl.DataFrame, target_delta: float) -> Optional[dict[str, float]]:
    calls = df_1dte.filter(
        pl.col("right").is_in(["C", "CALL"]) & (pl.col("ask") > 0.05) & (pl.col("bid") >= 0.0)
    )
    if calls.is_empty():
        return None
    deltas = calls["delta"].to_numpy().astype(np.float64)
    idx = int(np.argmin(np.abs(deltas - target_delta)))
    row = calls.row(idx, named=True)
    d_val = float(row["delta"] or 0.0)
    if abs(d_val - target_delta) > 0.14:
        return None
    bid = float(row["bid"] or 0.0)
    ask = float(row["ask"] or 0.0)
    mid = 0.5 * (bid + ask)
    if ask <= 0.05 or (ask - bid) > max(3.5, 0.50 * mid):
        return None
    return {
        "strike": float(row["strike"]),
        "delta": round(d_val, 3),
        "bid": bid,
        "ask": ask,
        "mid": mid,
    }


def _track_t1_call_path(
    t1_0dte_ch: pl.DataFrame,
    t1_eps: list[int],
    t1_mins: list[int],
    t1_spots: list[float],
    t1_close: float,
    strike: float,
    entry_ask: float,
) -> dict[str, Any]:
    settle_val = max(0.0, t1_close - strike)
    sub = t1_0dte_ch.filter(
        (pl.col("strike") == strike) & pl.col("right").is_in(["C", "CALL"])
    )
    bid_by_ep: dict[int, float] = {}
    if not sub.is_empty():
        for ep, b in zip(sub["bar_epoch"].to_list(), sub["bid"].to_list()):
            bid_by_ep[int(ep)] = float(b)

    val_0930 = None
    spot_0930 = t1_close
    max_bid = 0.0
    trail_exit_val = None
    trail_exit_min = 900
    trail_exit_spot = t1_close
    trail_armed = False
    peak_bid = 0.0
    freeroll_hit = False
    freeroll_hit_bid = 0.0
    freeroll_hit_min = 900

    for ep, m, sp in zip(t1_eps, t1_mins, t1_spots):
        b = bid_by_ep.get(ep)
        if b is None:
            continue
        if m == 570 and val_0930 is None:
            val_0930 = b
            spot_0930 = sp
        if b > max_bid:
            max_bid = b
        if (not freeroll_hit) and b >= 2.0 * entry_ask:
            freeroll_hit = True
            freeroll_hit_bid = b
            freeroll_hit_min = m
        if trail_exit_val is None:
            if b > peak_bid:
                peak_bid = b
            if peak_bid >= 2.0 * entry_ask:
                trail_armed = True
            if trail_armed and b <= 0.60 * peak_bid:
                trail_exit_val = b
                trail_exit_min = m
                trail_exit_spot = sp

    return {
        "settle": round(settle_val, 3),
        "val_0930": round(val_0930, 3) if val_0930 is not None else round(settle_val, 3),
        "spot_0930": round(spot_0930, 2),
        "max_bid": round(max_bid, 3),
        "trail_exit": round(trail_exit_val, 3) if trail_exit_val is not None else round(settle_val, 3),
        "trail_exit_min": trail_exit_min,
        "trail_exit_spot": round(trail_exit_spot, 2),
        "trail_is_settle": trail_exit_val is None,
        "freeroll_val": round(0.5 * freeroll_hit_bid + 0.5 * settle_val, 3) if freeroll_hit else round(settle_val, 3),
        "freeroll_hit": freeroll_hit,
        "freeroll_min": freeroll_hit_min,
    }


def _load_day_pair(day_dir: Path) -> tuple[pl.DataFrame, pl.DataFrame, list[int], list[int], list[float]]:
    bars = pl.read_parquet(day_dir / "bars.parquet").sort("bar_epoch")
    chains = pl.read_parquet(day_dir / "chains.parquet")
    eps = [int(e) for e in bars["bar_epoch"].to_list()]
    mins = [
        datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ).hour * 60
        + datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ).minute
        for ep in eps
    ]
    spots = [float(x) for x in bars["open"].to_list()]
    return bars, chains, eps, mins, spots


def _load_or_build_index(cache_dir: Path, ticker: str = "SPX") -> dict[str, dict[str, Any]]:
    t = ticker.upper()
    dates = list_convex_call_dates(t, cache_dir)
    if not dates:
        return {}
    n_days = len(dates)
    mem = _INDEX_MEM_CACHE.get(t)
    if mem is not None and mem[0] == n_days:
        return mem[1]

    idx_p = _index_path(cache_dir, t)
    with _INDEX_LOCK:
        mem = _INDEX_MEM_CACHE.get(t)
        if mem is not None and mem[0] == n_days:
            return mem[1]

        existing: dict[str, dict[str, Any]] = {}
        if idx_p.exists():
            try:
                raw = pickle.loads(idx_p.read_bytes())
                if isinstance(raw, dict):
                    existing = raw
            except Exception:
                existing = {}

        # Rebuild only missing dates (plus re-index second-to-last if next_date was newly added)
        missing_idxs: list[int] = []
        for i in range(len(dates) - 1):
            d_str = dates[i]
            nxt = dates[i + 1]
            rec = existing.get(d_str)
            if rec is None or rec.get("next_date") != nxt:
                missing_idxs.append(i)

        if missing_idxs:
            loaded_cache: dict[int, tuple[pl.DataFrame, pl.DataFrame, list[int], list[int], list[float]]] = {}

            def _get_loaded(idx_i: int):
                if idx_i not in loaded_cache:
                    loaded_cache[idx_i] = _load_day_pair(cache_dir / f"{t}_{dates[idx_i]}_1m")
                    # Keep cache tiny (max 3 days in RAM)
                    if len(loaded_cache) > 3:
                        oldest = min(loaded_cache.keys())
                        if oldest != idx_i:
                            loaded_cache.pop(oldest, None)
                return loaded_cache[idx_i]

            for i in missing_idxs:
                d_str = dates[i]
                nxt_str = dates[i + 1]
                bars, chains, eps, mins, spots = _get_loaded(i)
                b1, c1, t1_eps, t1_mins, t1_spots = _get_loaded(i + 1)

                ep_by_min = {m: ep for ep, m in zip(eps, mins)}
                idx_by_min = {m: idx for idx, m in enumerate(mins)}
                t1_close = float(b1["close"][-1])
                t1_0dte = c1.filter(pl.col("expiration").cast(pl.Utf8) == nxt_str)

                rec: dict[str, Any] = {
                    "date": d_str,
                    "next_date": nxt_str,
                    "close": float(bars["close"][-1]),
                    "next_close": t1_close,
                    "c1_slot": None,
                    "c2_slot": None,
                }

                # Extract C2 (10:30 CST, 50Δ Call + 0DTE Net GEX)
                ep_1030 = ep_by_min.get(630)
                ix_1030 = idx_by_min.get(630)
                if ep_1030 is not None and ix_1030 is not None:
                    spot_1030 = float(bars["open"][ix_1030])
                    ch_1030_all = chains.filter(pl.col("bar_epoch") == ep_1030)
                    ch_1030_0dte = ch_1030_all.filter(pl.col("expiration").cast(pl.Utf8) == d_str)
                    g0_1030 = (
                        float(compute_gex_metrics(ch_1030_0dte, spot_1030).net_gex)
                        if (not ch_1030_0dte.is_empty() and spot_1030 > 0.0)
                        else 0.0
                    )
                    ch_1030 = ch_1030_all.filter(pl.col("expiration").cast(pl.Utf8) == nxt_str)
                    pick50 = _pick_call_row(ch_1030, 0.50)
                    if pick50 is not None:
                        ep_d1 = ep_by_min.get(631)
                        ask_d1 = pick50["ask"]
                        if ep_d1 is not None:
                            sub_d1 = chains.filter(
                                (pl.col("bar_epoch") == ep_d1)
                                & (pl.col("expiration").cast(pl.Utf8) == nxt_str)
                                & (pl.col("strike") == pick50["strike"])
                                & pl.col("right").is_in(["C", "CALL"])
                            )
                            if not sub_d1.is_empty():
                                ask_d1 = float(sub_d1["ask"][0])
                        pick50["ask_d1"] = ask_d1
                        pick50["path"] = _track_t1_call_path(
                            t1_0dte, t1_eps, t1_mins, t1_spots, t1_close, pick50["strike"], pick50["ask"]
                        )
                        rec["c2_slot"] = {
                            "spot": spot_1030,
                            "vix": float(bars["vix"][ix_1030]) if "vix" in bars.columns else 0.0,
                            "vix1d": float(bars["vix1d"][ix_1030]) if "vix1d" in bars.columns else 0.0,
                            "net_gex_0dte": round(g0_1030, 2),
                            "c50": pick50,
                        }

                # Extract C1 (14:45 CST, 25Δ & 35Δ Calls)
                ep_1445 = ep_by_min.get(885)
                ix_1445 = idx_by_min.get(885)
                if ep_1445 is not None and ix_1445 is not None:
                    ch_1445 = chains.filter(
                        (pl.col("bar_epoch") == ep_1445) & (pl.col("expiration").cast(pl.Utf8) == nxt_str)
                    )
                    ep_d1 = ep_by_min.get(886)
                    c1_dict: dict[str, Any] = {
                        "spot": float(bars["open"][ix_1445]),
                        "vix": float(bars["vix"][ix_1445]) if "vix" in bars.columns else 0.0,
                        "vix1d": float(bars["vix1d"][ix_1445]) if "vix1d" in bars.columns else 0.0,
                    }
                    for key_d, td in (("c25", 0.25), ("c35", 0.35)):
                        pk = _pick_call_row(ch_1445, td)
                        if pk is not None:
                            ask_d1 = pk["ask"]
                            if ep_d1 is not None:
                                sub_d1 = chains.filter(
                                    (pl.col("bar_epoch") == ep_d1)
                                    & (pl.col("expiration").cast(pl.Utf8) == nxt_str)
                                    & (pl.col("strike") == pk["strike"])
                                    & pl.col("right").is_in(["C", "CALL"])
                                )
                                if not sub_d1.is_empty():
                                    ask_d1 = float(sub_d1["ask"][0])
                            pk["ask_d1"] = ask_d1
                            pk["path"] = _track_t1_call_path(
                                t1_0dte, t1_eps, t1_mins, t1_spots, t1_close, pk["strike"], pk["ask"]
                            )
                            c1_dict[key_d] = pk
                    rec["c1_slot"] = c1_dict

                existing[d_str] = rec

            # Ensure final date close is stored for down-3d continuity
            last_d = dates[-1]
            if last_d not in existing:
                try:
                    b_last = pl.read_parquet(cache_dir / f"{t}_{last_d}_1m" / "bars.parquet", columns=["bar_epoch", "close"]).sort("bar_epoch")
                    existing[last_d] = {
                        "date": last_d,
                        "next_date": None,
                        "close": float(b_last["close"][-1]),
                        "next_close": 0.0,
                        "c1_slot": None,
                        "c2_slot": None,
                    }
                except Exception:
                    pass

            try:
                idx_p.write_bytes(pickle.dumps(existing, protocol=pickle.HIGHEST_PROTOCOL))
            except Exception:
                pass

        _INDEX_MEM_CACHE[t] = (n_days, existing)
        return existing


def run_convex_call_1dte_backtest(
    req: ConvexCallBacktestRequest, cache_dir: Path
) -> ConvexCallBacktestResponse:
    t = req.ticker.strip().upper() or "SPX"
    index = _load_or_build_index(cache_dir, t)
    all_dates = sorted(index.keys())
    if not all_dates:
        return ConvexCallBacktestResponse(
            ticker=t,
            start_date=req.start_date,
            end_date=req.end_date,
            tranche_mode=req.tranche_mode,
            c1_variant=req.c1_variant,
            summary=ConvexCallBacktestSummary(),
        )

    # Pre-compute strictly causal 3 prior red days across full date history
    closes = [float(index[d]["close"]) for d in all_dates]
    down_3d_by_date: dict[str, bool] = {}
    for i, d in enumerate(all_dates):
        if i >= 4:
            down_3d_by_date[d] = (
                closes[i - 1] < closes[i - 2]
                and closes[i - 2] < closes[i - 3]
                and closes[i - 3] < closes[i - 4]
            )
        else:
            down_3d_by_date[d] = False

    fee = float(req.fee_per_leg)
    trades: list[ConvexCallTradeRecord] = []
    ks_hist: dict[ConvexCallTrancheId, list[float]] = {"C1_VIX1D_INV": [], "C2_DOWN3D_1030": []}
    ks_halts = 0
    sessions_scanned = 0

    def _is_ks_halted(tr: ConvexCallTrancheId) -> bool:
        if not req.enable_kill_switch:
            return False
        pnl_floor, wr_floor = KS_CONFIG[tr]
        win_pnls = ks_hist[tr][-KS_WINDOW_SIZE:]
        if len(win_pnls) < KS_MIN_TRADES:
            return False
        tot_p = sum(win_pnls)
        wr_p = (sum(1 for x in win_pnls if x > 0.0) / len(win_pnls)) * 100.0
        return (tot_p < pnl_floor) or (wr_p < wr_floor)

    for d_str in all_dates:
        if d_str < req.start_date or d_str > req.end_date:
            continue
        rec = index[d_str]
        nxt = rec.get("next_date")
        if not nxt:
            continue
        sessions_scanned += 1

        # 1. Tranche C2 (10:30 CST — 3 Prior Red Days + 0DTE Net GEX <= 0 + Hard Ask <= $3,500)
        if req.tranche_mode in ("BOTH", "C2_ONLY") and down_3d_by_date.get(d_str, False):
            sl2 = rec.get("c2_slot")
            if sl2 and sl2.get("c50"):
                c50 = sl2["c50"]
                gex0 = float(sl2.get("net_gex_0dte", 0.0))
                ask_usd_c2 = float(c50["ask"]) * 100.0
                passes_gex = (not req.c2_require_neg_gex) or (gex0 <= 0.0)
                passes_ask = ask_usd_c2 <= float(req.c2_max_ask_usd)
                if passes_gex and passes_ask:
                    if _is_ks_halted("C2_DOWN3D_1030"):
                        ks_halts += 1
                    else:
                        p = c50["path"]
                        exit_val = float(p["trail_exit"])
                        is_settle = bool(p["trail_is_settle"])
                        tot_fee = fee if is_settle else 2.0 * fee
                        nat_pnl = round((exit_val - c50["ask"]) * 100.0 - tot_fee, 2)
                        mid_pnl = round((exit_val - c50["mid"]) * 100.0 - tot_fee, 2)
                        d1_pnl = round((exit_val - c50["ask_d1"]) * 100.0 - tot_fee, 2)
                        trades.append(
                            ConvexCallTradeRecord(
                                date=d_str,
                                expiration=nxt,
                                tranche="C2_DOWN3D_1030",
                                tranche_label="C2 10:30 3-Red-Days (50Δ · GEX<=0)",
                                entry_time_cst="10:30 CST",
                                exit_time_cst="T+1 15:00 CST" if is_settle else f"T+1 {_fmt_mins_cst(int(p['trail_exit_min']))}",
                                exit_reason="CASH_SETTLE" if is_settle else "TRAIL_STOP_40PCT",
                                entry_spot=round(float(sl2["spot"]), 2),
                                exit_spot=round(float(rec["next_close"] if is_settle else p["trail_exit_spot"]), 2),
                                vix=round(float(sl2["vix"]), 2),
                                vix1d=round(float(sl2["vix1d"]), 2),
                                net_gex_0dte=round(gex0, 2),
                                strike=float(c50["strike"]),
                                delta=float(c50["delta"]),
                                entry_ask_usd=round(ask_usd_c2, 2),
                                entry_mid_usd=round(c50["mid"] * 100.0, 2),
                                xsp_est_cost_usd=round(c50["ask"] * 10.0, 2),
                                exit_val_usd=round(exit_val * 100.0, 2),
                                peak_mult=round(float(p["max_bid"]) / max(c50["ask"], 0.05), 2),
                                natural_pnl=nat_pnl,
                                mid_pnl=mid_pnl,
                                delay1m_natural_pnl=d1_pnl,
                            )
                        )
                        ks_hist["C2_DOWN3D_1030"].append(nat_pnl)

        # 2. Tranche C1 (14:45 CST — VIX1D > VIX Inversion)
        if req.tranche_mode in ("BOTH", "C1_ONLY"):
            sl1 = rec.get("c1_slot")
            if sl1 and float(sl1.get("vix1d", 0.0)) > float(sl1.get("vix", 0.0)) > 0.0:
                if req.c1_variant == "FREEROLL_35D":
                    ck = sl1.get("c35")
                    tr_lbl = "C1 14:45 VIX1D>VIX (35Δ Free-Roll)"
                else:
                    ck = sl1.get("c25")
                    tr_lbl = "C1 14:45 VIX1D>VIX (25Δ 09:30 Exit)"

                if ck is not None:
                    if _is_ks_halted("C1_VIX1D_INV"):
                        ks_halts += 1
                    else:
                        p = ck["path"]
                        if req.c1_variant == "FREEROLL_35D":
                            exit_val = float(p["freeroll_val"])
                            hit = bool(p["freeroll_hit"])
                            tot_fee = 1.5 * fee if hit else fee
                            ex_time = "T+1 15:00 CST"
                            ex_reason = "FREEROLL_100_SETTLE" if hit else "CASH_SETTLE"
                            ex_spot = float(rec["next_close"])
                        else:
                            exit_val = float(p["val_0930"])
                            tot_fee = 2.0 * fee
                            ex_time = "T+1 09:30 CST"
                            ex_reason = "MORN_0930_EXIT"
                            ex_spot = float(p["spot_0930"])

                        nat_pnl = round((exit_val - ck["ask"]) * 100.0 - tot_fee, 2)
                        mid_pnl = round((exit_val - ck["mid"]) * 100.0 - tot_fee, 2)
                        d1_pnl = round((exit_val - ck["ask_d1"]) * 100.0 - tot_fee, 2)
                        trades.append(
                            ConvexCallTradeRecord(
                                date=d_str,
                                expiration=nxt,
                                tranche="C1_VIX1D_INV",
                                tranche_label=tr_lbl,
                                entry_time_cst="14:45 CST",
                                exit_time_cst=ex_time,
                                exit_reason=ex_reason,
                                entry_spot=round(float(sl1["spot"]), 2),
                                exit_spot=round(ex_spot, 2),
                                vix=round(float(sl1["vix"]), 2),
                                vix1d=round(float(sl1["vix1d"]), 2),
                                strike=float(ck["strike"]),
                                delta=float(ck["delta"]),
                                entry_ask_usd=round(ck["ask"] * 100.0, 2),
                                entry_mid_usd=round(ck["mid"] * 100.0, 2),
                                xsp_est_cost_usd=round(ck["ask"] * 10.0, 2),
                                exit_val_usd=round(exit_val * 100.0, 2),
                                peak_mult=round(float(p["max_bid"]) / max(ck["ask"], 0.05), 2),
                                natural_pnl=nat_pnl,
                                mid_pnl=mid_pnl,
                                delay1m_natural_pnl=d1_pnl,
                            )
                        )
                        ks_hist["C1_VIX1D_INV"].append(nat_pnl)

    # Aggregate summary, equity curve, yearly & monthly
    n = len(trades)
    if n == 0:
        return ConvexCallBacktestResponse(
            ticker=t,
            start_date=req.start_date,
            end_date=req.end_date,
            tranche_mode=req.tranche_mode,
            c1_variant=req.c1_variant,
            summary=ConvexCallBacktestSummary(total_sessions=sessions_scanned, kill_switch_halts=ks_halts),
        )

    nat_arr = np.array([tr.natural_pnl for tr in trades], dtype=np.float64)
    mid_arr = np.array([tr.mid_pnl for tr in trades], dtype=np.float64)
    d1_arr = np.array(
        [tr.delay1m_natural_pnl for tr in trades if tr.delay1m_natural_pnl is not None],
        dtype=np.float64,
    )
    wins = int(np.sum(nat_arr > 0.0))
    losses = n - wins
    gp = float(np.sum(nat_arr[nat_arr > 0.0]))
    gl = abs(float(np.sum(nat_arr[nat_arr <= 0.0])))
    pf = round(gp / gl, 2) if gl > 1e-6 else (99.0 if gp > 0 else 0.0)

    # Group by date for daily equity curve
    by_day_nat: dict[str, float] = defaultdict(float)
    by_day_mid: dict[str, float] = defaultdict(float)
    by_year: dict[str, list[ConvexCallTradeRecord]] = defaultdict(list)
    by_month: dict[str, list[ConvexCallTradeRecord]] = defaultdict(list)
    for tr in trades:
        by_day_nat[tr.date] += tr.natural_pnl
        by_day_mid[tr.date] += tr.mid_pnl
        by_year[tr.date[:4]].append(tr)
        by_month[tr.date[:7]].append(tr)

    eq_curve: list[Last30mEquityPoint] = []
    cum_nat = 0.0
    cum_mid = 0.0
    peak_nat = 0.0
    max_dd_nat = 0.0
    for d in sorted(by_day_nat.keys()):
        dn = round(by_day_nat[d], 2)
        dm = round(by_day_mid[d], 2)
        cum_nat = round(cum_nat + dn, 2)
        cum_mid = round(cum_mid + dm, 2)
        if cum_nat > peak_nat:
            peak_nat = cum_nat
        dd_now = cum_nat - peak_nat
        if dd_now < max_dd_nat:
            max_dd_nat = dd_now
        eq_curve.append(
            Last30mEquityPoint(
                date=d,
                daily_limit_pnl=dm,
                cumulative_limit_pnl=cum_mid,
                cumulative_natural_pnl=cum_nat,
                is_win=dn > 0.0,
            )
        )

    yearly = [
        Last30mPeriodPnl(
            period=yr,
            trades=len(trs),
            wins=sum(1 for x in trs if x.natural_pnl > 0.0),
            limit_pnl=round(sum(x.mid_pnl for x in trs), 2),
            natural_pnl=round(sum(x.natural_pnl for x in trs), 2),
        )
        for yr, trs in sorted(by_year.items())
    ]
    monthly = [
        Last30mPeriodPnl(
            period=mo,
            trades=len(trs),
            wins=sum(1 for x in trs if x.natural_pnl > 0.0),
            limit_pnl=round(sum(x.mid_pnl for x in trs), 2),
            natural_pnl=round(sum(x.natural_pnl for x in trs), 2),
        )
        for mo, trs in sorted(by_month.items())
    ]

    summary = ConvexCallBacktestSummary(
        total_sessions=sessions_scanned,
        total_trades=n,
        c1_trades=sum(1 for tr in trades if tr.tranche == "C1_VIX1D_INV"),
        c2_trades=sum(1 for tr in trades if tr.tranche == "C2_DOWN3D_1030"),
        wins_nat=wins,
        losses_nat=losses,
        win_rate_nat=round((wins / n) * 100.0, 1),
        total_natural_pnl=round(float(np.sum(nat_arr)), 2),
        total_mid_pnl=round(float(np.sum(mid_arr)), 2),
        avg_natural_pnl=round(float(np.mean(nat_arr)), 2),
        avg_delay1m_natural_pnl=round(float(np.mean(d1_arr)), 2) if len(d1_arr) > 0 else 0.0,
        profit_factor_nat=pf,
        max_drawdown_nat=round(max_dd_nat, 2),
        worst_trade_nat=round(float(np.min(nat_arr)), 2),
        best_trade_nat=round(float(np.max(nat_arr)), 2),
        avg_entry_ask_usd=round(float(np.mean([tr.entry_ask_usd for tr in trades])), 2),
        avg_xsp_cost_usd=round(float(np.mean([tr.xsp_est_cost_usd for tr in trades])), 2),
        kill_switch_halts=ks_halts,
    )

    return ConvexCallBacktestResponse(
        ticker=t,
        start_date=req.start_date,
        end_date=req.end_date,
        tranche_mode=req.tranche_mode,
        c1_variant=req.c1_variant,
        summary=summary,
        equity_curve=eq_curve,
        yearly=yearly,
        monthly=monthly,
        trades=trades,
    )


def simulate_convex_call_1dte_day(
    req: ConvexCallSimRequest, cache_dir: Path
) -> ConvexCallSimResponse:
    """Two-session replay (Day T entry -> Day T+1 exit/settlement) on exact 1-minute ThetaData quotes."""
    t = req.ticker.strip().upper() or "SPX"
    avail = list_convex_call_dates(t, cache_dir)
    if req.date not in avail:
        raise FileNotFoundError(f"Cached session {req.date} not found for {t}.")

    pos = avail.index(req.date)
    next_date = avail[pos + 1] if pos + 1 < len(avail) else None
    is_down_3d, prior_rets, _ = get_live_down_3d_context(cache_dir, req.date, t)

    bt = run_convex_call_1dte_backtest(
        ConvexCallBacktestRequest(
            ticker=t,
            start_date=req.date,
            end_date=req.date,
            tranche_mode=req.tranche_mode,
            c1_variant=req.c1_variant,
            c2_require_neg_gex=req.c2_require_neg_gex,
            c2_max_ask_usd=req.c2_max_ask_usd,
            enable_kill_switch=False,
            fee_per_leg=req.fee_per_leg,
        ),
        cache_dir=cache_dir,
    )

    # Build 2-session timeline frames (Day T + Day T+1 if available)
    frames: list[ConvexCallSimFrame] = []
    trades_by_entry = {tr.entry_time_cst: tr for tr in bt.trades}
    bar_idx = 0

    # Day T bars
    b0 = pl.read_parquet(cache_dir / f"{t}_{req.date}_1m" / "bars.parquet").sort("bar_epoch")
    active_tr: list[str] = []
    for row in b0.iter_rows(named=True):
        ep = int(row["bar_epoch"])
        dt_utc = datetime.fromtimestamp(ep, tz=timezone.utc)
        dt_cst = dt_utc.astimezone(CENTRAL_TZ)
        t_cst = dt_cst.strftime("%H:%M CST")
        note: Optional[str] = None
        if t_cst in trades_by_entry:
            tr = trades_by_entry[t_cst]
            active_tr.append(tr.tranche)
            note = (
                f"ENTRY {tr.tranche_label}: Buy {tr.expiration} {_fk(tr.strike)}C "
                f"@ ${tr.entry_ask_usd / 100.0:.2f} Ask (XSP ~${tr.xsp_est_cost_usd:,.0f})"
            )
        frames.append(
            ConvexCallSimFrame(
                bar_index=bar_idx,
                day_label=f"Day T ({req.date})",
                timestamp=dt_utc.isoformat(),
                time_cst=t_cst,
                spot=round(float(row["open"]), 2),
                vix=round(float(row.get("vix") or 0.0), 2),
                vix1d=round(float(row.get("vix1d") or 0.0), 2),
                active_tranches=list(active_tr),
                unrealized_nat_pnl=0.0,
                event_note=note,
            )
        )
        bar_idx += 1

    # Day T+1 bars (with exact real-bid MTM & exits)
    if next_date is not None:
        b1 = pl.read_parquet(cache_dir / f"{t}_{next_date}_1m" / "bars.parquet").sort("bar_epoch")
        c1 = pl.read_parquet(cache_dir / f"{t}_{next_date}_1m" / "chains.parquet")
        c1_0dte = c1.filter((pl.col("expiration").cast(pl.Utf8) == next_date) & pl.col("right").is_in(["C", "CALL"]))

        bid_lookup: dict[tuple[int, float], float] = {}
        if bt.trades and not c1_0dte.is_empty():
            strikes_needed = {tr.strike for tr in bt.trades}
            sub = c1_0dte.filter(pl.col("strike").is_in(list(strikes_needed)))
            for ep_v, k_v, b_v in zip(sub["bar_epoch"].to_list(), sub["strike"].to_list(), sub["bid"].to_list()):
                bid_lookup[(int(ep_v), float(k_v))] = float(b_v)

        exits_by_time: dict[str, list[ConvexCallTradeRecord]] = defaultdict(list)
        for tr in bt.trades:
            ex_t = tr.exit_time_cst.replace("T+1 ", "")
            exits_by_time[ex_t].append(tr)

        open_set = {tr.tranche: tr for tr in bt.trades}
        realized_so_far = 0.0

        for row in b1.iter_rows(named=True):
            ep = int(row["bar_epoch"])
            dt_utc = datetime.fromtimestamp(ep, tz=timezone.utc)
            dt_cst = dt_utc.astimezone(CENTRAL_TZ)
            t_cst = dt_cst.strftime("%H:%M CST")
            notes: list[str] = []

            if t_cst in exits_by_time:
                for tr in exits_by_time[t_cst]:
                    open_set.pop(tr.tranche, None)
                    realized_so_far += tr.natural_pnl
                    notes.append(
                        f"EXIT {tr.tranche} ({tr.exit_reason}): Val ${tr.exit_val_usd / 100.0:.2f} -> "
                        f"Nat P&L ${tr.natural_pnl:+,.0f} (Peak {tr.peak_mult:.1f}x)"
                    )

            unrl = realized_so_far
            for tr in open_set.values():
                cur_b = bid_lookup.get((ep, tr.strike))
                if cur_b is not None:
                    unrl += cur_b * 100.0 - tr.entry_ask_usd

            frames.append(
                ConvexCallSimFrame(
                    bar_index=bar_idx,
                    day_label=f"Day T+1 ({next_date})",
                    timestamp=dt_utc.isoformat(),
                    time_cst=t_cst,
                    spot=round(float(row["open"]), 2),
                    vix=round(float(row.get("vix") or 0.0), 2),
                    vix1d=round(float(row.get("vix1d") or 0.0), 2),
                    active_tranches=list(open_set.keys()),
                    unrealized_nat_pnl=round(unrl, 2),
                    event_note=" | ".join(notes) if notes else None,
                )
            )
            bar_idx += 1

    return ConvexCallSimResponse(
        ticker=t,
        date=req.date,
        next_date=next_date,
        source="THETADATA_CACHE",
        available_dates=list(reversed(avail)),
        tranche_mode=req.tranche_mode,
        c1_variant=req.c1_variant,
        is_down_3d=is_down_3d,
        prior_3d_rets_pct=prior_rets,
        total_bars=len(frames),
        total_settled_nat_pnl=round(sum(tr.natural_pnl for tr in bt.trades), 2),
        total_settled_mid_pnl=round(sum(tr.mid_pnl for tr in bt.trades), 2),
        trades=bt.trades,
        frames=frames,
    )
