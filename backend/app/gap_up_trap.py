"""Gap-Up Trap Desk — 09:30 CST Overnight Gap-Up Bull-Trap Bear Call Ceiling (0DTE Cash-Settled).

Strictly causal standalone desk (integrated into Consolidated Alerts, strictly excluded from 3K & 5K):
  - Entry Window: 09:30–09:31 CST (exact end of the 60-minute Initial Balance).
  - Causal Gates:
      1. Overnight Gap-Up: (Open_0830 - Prior_Close) / Prior_Close >= +0.20%
      2. Failed Open: Spot_0930 < Open_0830
      3. Below IB VWAP: Spot_0930 < 08:30–09:29 Initial-Balance VWAP
      4. Call Wall Intact Overhead: 0DTE Call Wall >= Spot_0930 + 10 pts
      5. Natural Credit Floor: >= $0.75 (10w 20Δ default) or >= $0.40 (5w 22Δ)
  - Structure: Sell 0DTE ~20Δ 10-Wide (or ~22Δ 5-Wide) Bear Call Spread -> 15:00 CST European Cash Settle ($0 exit slippage).
  - Rolling 8-Trade Edge-Decay Kill Switch (< -$1,200 Natural OR < 65% WR, min 4 trades).
"""

from __future__ import annotations

import json
import math
import pickle
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from app.last30m import DEFAULT_FEE_PER_LEG
from app.models import (
    AlertEvent,
    DeskSimpleState,
    GapUpTrapBacktestRequest,
    GapUpTrapBacktestResponse,
    GapUpTrapBacktestSummary,
    GapUpTrapCandidate,
    GapUpTrapLiveResponse,
    GapUpTrapSimFrame,
    GapUpTrapSimRequest,
    GapUpTrapSimResponse,
    GapUpTrapTradeRecord,
    GapUpTrapTriggeredAlert,
    Last30mEquityPoint,
    Last30mPeriodPnl,
    RawMarketSnapshot,
    SimpleGateItem,
    SimpleKillSwitchStatus,
)
from app.quant_engine import compute_gex_metrics

CENTRAL_TZ = ZoneInfo("America/Chicago")
WINDOW_START_MINS = 9 * 60 + 30  # 09:30 CST
WINDOW_END_MINS = 9 * 60 + 31    # 09:30–09:31:59 CST

KS_WINDOW_SIZE = 8
KS_MIN_TRADES = 4
KS_PNL_FLOOR_USD = -1200.0
KS_WR_FLOOR_PCT = 65.0

_INDEX_LOCK = threading.Lock()
_INDEX_MEM: dict[str, dict[str, Any]] = {}
_INDEX_CHECKED_AT: dict[str, float] = {}
_INDEX_SKIPPED_DATES: dict[str, set[str]] = {}
_BT_RESP_CACHE: dict[tuple[Any, ...], GapUpTrapBacktestResponse] = {}
_INDEX_TTL_SECS = 60.0


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def list_gap_up_trap_dates(ticker: str, cache_dir: Path) -> list[str]:
    prefix = f"{ticker.upper()}_"
    if not cache_dir.exists():
        return []
    out: list[str] = []
    for d in cache_dir.iterdir():
        if d.is_dir() and d.name.startswith(prefix) and d.name.endswith("_1m"):
            parts = d.name.split("_")
            if len(parts) >= 3 and (d / "bars.parquet").exists() and (d / "chains.parquet").exists():
                out.append(parts[1])
    return sorted(out)


def get_prior_session_close(cache_dir: Path, session_date: str, ticker: str = "SPX") -> Optional[float]:
    dates = [d for d in list_gap_up_trap_dates(ticker, cache_dir) if d < session_date]
    if not dates:
        return None
    bp = cache_dir / f"{ticker.upper()}_{dates[-1]}_1m" / "bars.parquet"
    try:
        b = pl.read_parquet(bp, columns=["bar_epoch", "close"]).sort("bar_epoch")
        if b.height > 0:
            return float(b["close"][-1])
    except Exception:
        pass
    return None


class GapUpTrapKillSwitchManager:
    def __init__(self, state_path: Path) -> None:
        self._path = state_path
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []
        self._updated_at: Optional[str] = None
        self._load()

    def _load(self) -> None:
        from app.safety_utils import safe_read_json

        raw = safe_read_json(self._path, context="GapUpTrapKillSwitchManager")
        if isinstance(raw, dict):
            self._records = list(raw.get("records", []))[-KS_WINDOW_SIZE:]
            self._updated_at = raw.get("updated_at")

    def _save(self) -> None:
        from app.safety_utils import atomic_write_json

        try:
            atomic_write_json(
                self._path,
                {"records": self._records[-KS_WINDOW_SIZE:], "updated_at": self._updated_at},
            )
        except Exception:
            pass

    def record_trade(self, session_date: str, natural_pnl: float) -> SimpleKillSwitchStatus:
        with self._lock:
            self._records = [r for r in self._records if r.get("date") != session_date]
            self._records.append({"date": session_date, "pnl": round(float(natural_pnl), 2)})
            self._records = self._records[-KS_WINDOW_SIZE:]
            self._updated_at = datetime.now(timezone.utc).isoformat()
            self._save()
            return self._build_unlocked()

    def reset(self) -> SimpleKillSwitchStatus:
        with self._lock:
            self._records = []
            self._updated_at = datetime.now(timezone.utc).isoformat()
            self._save()
            return self._build_unlocked()

    def get_status(self) -> SimpleKillSwitchStatus:
        with self._lock:
            return self._build_unlocked()

    def _build_unlocked(self) -> SimpleKillSwitchStatus:
        pnls = [float(r["pnl"]) for r in self._records[-KS_WINDOW_SIZE:]]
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
        return SimpleKillSwitchStatus(
            active=active,
            reason=reason,
            window_size=KS_WINDOW_SIZE,
            min_trades=KS_MIN_TRADES,
            rolling_trades=n,
            rolling_wins=wins,
            rolling_wr_pct=round(wr, 1),
            rolling_natural_pnl=tot,
            recent_pnls=pnls,
            updated_at=self._updated_at,
        )


def _build_bear_call_candidate(
    chain_0dte: pl.DataFrame,
    session_date: str,
    width_pts: float = 10.0,
) -> Optional[GapUpTrapCandidate]:
    if chain_0dte.is_empty():
        return None
    target_delta = 0.22 if width_pts <= 5.0 else 0.20
    min_cr = 0.40 if width_pts <= 5.0 else 0.75

    sub = chain_0dte.filter(
        (pl.col("right").str.to_uppercase().str.slice(0, 1) == "C")
        & pl.col("bid").cast(pl.Float64).is_finite()
        & pl.col("ask").cast(pl.Float64).is_finite()
        & pl.col("delta").cast(pl.Float64).is_finite()
        & (pl.col("ask") > 0.05)
        & (pl.col("bid") > 0.02)
        & (pl.col("ask") >= pl.col("bid"))
    )
    if sub.is_empty():
        return None

    by_k: dict[float, dict[str, float]] = {}
    for row in sub.iter_rows(named=True):
        k = float(row["strike"])
        b, a = float(row["bid"]), float(row["ask"])
        m = float(row["mid"]) if float(row.get("mid") or 0.0) > 0.0 else 0.5 * (b + a)
        by_k[k] = {"bid": b, "ask": a, "mid": m, "delta": float(row["delta"] or 0.0)}

    best_k: Optional[float] = None
    best_err = 999.0
    for k, q in by_k.items():
        ad = abs(q["delta"])
        if abs(ad - target_delta) <= 0.08 and (k + width_pts) in by_k:
            err = abs(ad - target_delta)
            if err < best_err:
                best_err = err
                best_k = k
    if best_k is None:
        return None

    kl = best_k + width_pts
    qs, ql = by_k[best_k], by_k[kl]
    cr_nat = qs["bid"] - ql["ask"]
    cr_mid = qs["mid"] - ql["mid"]
    sp = max(0.0, qs["ask"] - qs["bid"]) + max(0.0, ql["ask"] - ql["bid"])
    cr_cob = max(cr_nat, cr_mid - min(0.10 * sp, 0.15))
    if cr_nat < min_cr:
        return None

    ticket = (
        f"Sell 1 {_fk(best_k)}C / Buy 1 {_fk(kl)}C ({int(width_pts)}w) @ "
        f"${cr_cob:.2f} CR COB (${cr_nat:.2f} Nat) — Hold to 15:00 CST Cash Settle"
    )
    return GapUpTrapCandidate(
        expiration=session_date,
        short_strike=best_k,
        long_strike=kl,
        width_pts=width_pts,
        short_delta=round(qs["delta"], 4),
        short_bid=round(qs["bid"], 2),
        short_ask=round(qs["ask"], 2),
        long_bid=round(ql["bid"], 2),
        long_ask=round(ql["ask"], 2),
        credit_mid=round(cr_mid, 2),
        credit_cob=round(cr_cob, 2),
        credit_nat=round(cr_nat, 2),
        credit_cob_usd=round(cr_cob * 100.0, 2),
        credit_nat_usd=round(cr_nat * 100.0, 2),
        max_risk_cob_usd=round(max(50.0, (width_pts - cr_cob) * 100.0), 2),
        max_risk_nat_usd=round(max(50.0, (width_pts - cr_nat) * 100.0), 2),
        order_ticket_text=ticket,
    )


def evaluate_gap_up_trap_live(
    snapshot: RawMarketSnapshot,
    prior_close: Optional[float],
    open_0830: Optional[float],
    ib_vwap: Optional[float],
    kill_switch_status: SimpleKillSwitchStatus,
    triggered_today: Optional[GapUpTrapTriggeredAlert] = None,
    width_pts: float = 10.0,
    min_gap_pct: float = 0.20,
    enforce_kill_switch: bool = False,
) -> GapUpTrapLiveResponse:
    dt_utc = snapshot.timestamp
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    dt_cst = dt_utc.astimezone(CENTRAL_TZ)
    session_date = dt_cst.date().isoformat()
    time_cst = dt_cst.strftime("%H:%M:%S CST")
    cur_mins = dt_cst.hour * 60 + dt_cst.minute

    spot = float(snapshot.spot or 0.0)
    vix = float(snapshot.vix or 0.0)
    chain_0dte = (
        snapshot.chain.filter(pl.col("expiration").cast(pl.Utf8) == session_date)
        if not snapshot.chain.is_empty()
        else pl.DataFrame()
    )
    gex_m = compute_gex_metrics(chain_0dte, spot) if (not chain_0dte.is_empty() and spot > 0.0) else None
    net_gex = float(gex_m.net_gex) if gex_m else 0.0
    call_wall = float(gex_m.call_wall) if gex_m else None

    gap_pct = (
        round(((open_0830 - prior_close) / prior_close) * 100.0, 2)
        if (prior_close and prior_close > 0.0 and open_0830 and open_0830 > 0.0)
        else None
    )
    in_window = WINDOW_START_MINS <= cur_mins <= WINDOW_END_MINS
    cand = _build_bear_call_candidate(chain_0dte, session_date, width_pts=width_pts)

    g_gap = gap_pct is not None and gap_pct >= min_gap_pct
    g_below_open = open_0830 is not None and spot > 0.0 and spot < open_0830
    g_below_vwap = ib_vwap is not None and spot > 0.0 and spot < ib_vwap
    g_wall = call_wall is not None and spot > 0.0 and call_wall >= spot + 10.0
    g_cand = cand is not None

    gates = [
        SimpleGateItem(
            key="window",
            label="Entry Window",
            passed=in_window,
            value=time_cst,
            requirement="09:30–09:31 CST",
        ),
        SimpleGateItem(
            key="gap_up",
            label="Overnight Gap-Up",
            passed=g_gap,
            value=f"{gap_pct:+.2f}%" if gap_pct is not None else "n/a",
            requirement=f">= +{min_gap_pct:.2f}% (Open vs Prior Close)",
        ),
        SimpleGateItem(
            key="below_open",
            label="Failed 08:30 Open",
            passed=g_below_open,
            value=f"{spot:,.1f} vs Open {open_0830:,.1f}" if open_0830 else "n/a",
            requirement="Spot < 08:30 Open",
        ),
        SimpleGateItem(
            key="below_vwap",
            label="Below IB VWAP",
            passed=g_below_vwap,
            value=f"{spot:,.1f} vs VWAP {ib_vwap:,.1f}" if ib_vwap else "n/a",
            requirement="Spot < 08:30–09:29 IB VWAP",
        ),
        SimpleGateItem(
            key="call_wall",
            label="Call Wall Overhead",
            passed=g_wall,
            value=f"CW {call_wall:,.0f} ({call_wall - spot:+.1f} pts)" if call_wall else "n/a",
            requirement="0DTE Call Wall >= Spot + 10 pts",
        ),
        SimpleGateItem(
            key="credit",
            label=f"Bear Call Credit ({int(width_pts)}w)",
            passed=g_cand,
            value=f"${cand.credit_nat:.2f} Nat / ${cand.credit_cob:.2f} COB" if cand else "No qualifying spread",
            requirement=f">= ${0.40 if width_pts <= 5 else 0.75:.2f} Natural",
        ),
    ]

    all_signal = g_gap and g_below_open and g_below_vwap and g_wall and g_cand
    ks_block = enforce_kill_switch and kill_switch_status.active

    state: DeskSimpleState
    if triggered_today is not None:
        state = "TRIGGERED"
        state_label = "TRIGGERED — Active to 15:00 Settle"
        rationale = triggered_today.candidate.order_ticket_text
    elif ks_block:
        state = "LOCKED_KILL_SWITCH"
        state_label = "Halted by Kill Switch"
        rationale = kill_switch_status.reason or "Rolling kill switch tripped."
    elif cur_mins >= 15 * 60:
        state = "CLOSED"
        state_label = "Session Closed"
        rationale = "Session closed at 15:00 CST."
    elif cur_mins < WINDOW_START_MINS:
        state = "WAITING_WINDOW"
        state_label = "Waiting for 09:30 CST"
        rationale = "Monitoring 08:30–09:29 Initial Balance VWAP & gap behavior ahead of 09:30 CST."
    elif cur_mins > WINDOW_END_MINS:
        state = "SKIPPED"
        state_label = "09:30 Window Passed — Stand Down"
        rationale = "No Gap-Up Bull-Trap qualified at 09:30 CST today."
    elif all_signal:
        state = "ARMED"
        state_label = "ARMED — Firing Alert"
        rationale = f"All 5 causal Gap-Up Trap gates passed at {time_cst}."
    else:
        state = "SCANNING"
        state_label = "Scanning (Gate Not Met)"
        rationale = "Inside 09:30 CST window; fail-closed until all gates pass."

    return GapUpTrapLiveResponse(
        ticker=snapshot.ticker,
        session_date=session_date,
        timestamp=dt_utc.isoformat(),
        time_cst=time_cst,
        state=state,
        state_label=state_label,
        in_window=in_window,
        spot=round(spot, 2),
        prior_close=round(prior_close, 2) if prior_close else None,
        open_0830=round(open_0830, 2) if open_0830 else None,
        gap_pct=gap_pct,
        ib_vwap=round(ib_vwap, 2) if ib_vwap else None,
        call_wall=round(call_wall, 1) if call_wall else None,
        net_gex=round(net_gex, 2),
        vix=round(vix, 2),
        width_pts=width_pts,
        gates=gates,
        candidate=cand,
        triggered_today=triggered_today,
        kill_switch=kill_switch_status,
        rationale=rationale,
    )


def format_gap_up_trap_alert_event(triggered: GapUpTrapTriggeredAlert, alert_id: int = 0) -> AlertEvent:
    c = triggered.candidate
    return AlertEvent(
        id=alert_id or None,
        timestamp=triggered.triggered_at,
        ticker=triggered.ticker,
        event_type="NEW_TICKET",
        strategy="BEAR_CALL_SPREAD",
        title=f"Gap-Up Trap (09:30): Sell {_fk(c.short_strike)}C / Buy {_fk(c.long_strike)}C ({int(c.width_pts)}w)",
        message=(
            f"{c.order_ticket_text} | Gap {triggered.gap_pct:+.2f}% | "
            f"Spot {triggered.spot_at_trigger:,.1f} < IB VWAP {triggered.ib_vwap:,.1f} | "
            f"CW {triggered.call_wall:,.0f} | Max Risk ${c.max_risk_nat_usd:,.0f}"
        ),
        details={
            "strategy_id": "GAP_UP_TRAP",
            "source_tag": "GAP_UP_TRAP",
            "session_date": triggered.session_date,
            "triggered_cst": triggered.triggered_time_cst,
            "spot": triggered.spot_at_trigger,
            "short_strike": c.short_strike,
            "long_strike": c.long_strike,
            "width_pts": c.width_pts,
            "credit_cob": c.credit_cob,
            "credit_nat": c.credit_nat,
            "max_risk_nat_usd": c.max_risk_nat_usd,
        },
    )


# ---------------------------------------------------------------------------
# Fast Incremental Cached 5-Year OPRA Index & Backtester
# ---------------------------------------------------------------------------


def _index_path(cache_dir: Path, ticker: str) -> Path:
    return cache_dir / f".gap_up_trap_index_v1_{ticker.upper()}.pkl"


def _build_session_record(day_dir: Path, d_str: str) -> Optional[dict[str, Any]]:
    bp, cp = day_dir / "bars.parquet", day_dir / "chains.parquet"
    if not bp.exists() or not cp.exists():
        return None
    try:
        bars = pl.read_parquet(bp).sort("bar_epoch")
    except Exception:
        return None
    if bars.height < 65:
        return None

    eps = bars["bar_epoch"].to_list()
    opens = bars["open"].to_numpy().astype(np.float64)
    highs = bars["high"].to_numpy().astype(np.float64)
    lows = bars["low"].to_numpy().astype(np.float64)
    closes = bars["close"].to_numpy().astype(np.float64)

    ep_by_min: dict[int, int] = {}
    idx_by_min: dict[int, int] = {}
    ib_vals: list[float] = []
    for idx, ep in enumerate(eps):
        dt = datetime.fromtimestamp(int(ep), tz=CENTRAL_TZ)
        m = dt.hour * 60 + dt.minute
        ep_by_min[m] = int(ep)
        idx_by_min[m] = idx
        if 510 <= m <= 569:
            ib_vals.append((highs[idx] + lows[idx] + closes[idx]) / 3.0)

    if 510 not in idx_by_min or 570 not in ep_by_min or not ib_vals:
        return None

    wanted = [ep_by_min[570]]
    if 571 in ep_by_min:
        wanted.append(ep_by_min[571])
    try:
        chains = (
            pl.scan_parquet(cp)
            .filter((pl.col("bar_epoch").is_in(wanted)) & (pl.col("expiration").cast(pl.Utf8) == d_str))
            .collect()
        )
    except Exception:
        return None
    if chains.is_empty():
        return None

    sp570 = float(opens[idx_by_min[570]])
    ch570 = chains.filter(pl.col("bar_epoch") == ep_by_min[570])
    if ch570.is_empty():
        return None
    gex_m = compute_gex_metrics(ch570, sp570)

    def _pack_calls(df: pl.DataFrame) -> dict[float, tuple[float, float, float, float]]:
        sub = df.filter(
            (pl.col("right").str.to_uppercase().str.slice(0, 1) == "C")
            & (pl.col("ask") > 0.05)
            & ((pl.col("strike") - sp570).abs() <= 140.0)
        )
        out: dict[float, tuple[float, float, float, float]] = {}
        for k, b, a, md, dl in zip(
            sub["strike"].to_numpy(),
            sub["bid"].to_numpy(),
            sub["ask"].to_numpy(),
            sub["mid"].to_numpy(),
            sub["delta"].to_numpy(),
        ):
            bf, af = float(b or 0.0), float(a or 0.0)
            mf = float(md) if (md is not None and not math.isnan(float(md)) and float(md) > 0.0) else 0.5 * (bf + af)
            out[float(k)] = (round(bf, 2), round(af, 2), round(mf, 3), round(float(dl or 0.0), 4))
        return out

    q570 = _pack_calls(ch570)
    q571 = _pack_calls(chains.filter(pl.col("bar_epoch") == ep_by_min[571])) if 571 in ep_by_min else {}

    return {
        "date": d_str,
        "open_0830": float(opens[idx_by_min[510]]),
        "close_1500": float(closes[-1]),
        "spot_0930": sp570,
        "ib_vwap": round(float(np.mean(ib_vals)), 2),
        "call_wall": float(gex_m.call_wall),
        "net_gex": float(gex_m.net_gex),
        "q570": q570,
        "q571": q571,
    }


def _load_or_build_index(cache_dir: Path, ticker: str = "SPX") -> dict[str, dict[str, Any]]:
    tkr = ticker.upper()
    with _INDEX_LOCK:
        now = time.monotonic()
        mem = _INDEX_MEM.get(tkr)
        if mem is not None and (now - _INDEX_CHECKED_AT.get(tkr, 0.0)) < _INDEX_TTL_SECS:
            return mem
        dates = list_gap_up_trap_dates(tkr, cache_dir)
        skipped = _INDEX_SKIPPED_DATES.setdefault(tkr, set())
        if mem is not None:
            missing_mem = [d for d in dates if d not in mem and d not in skipped]
            if not missing_mem:
                _INDEX_CHECKED_AT[tkr] = now
                return mem
        idx_file = _index_path(cache_dir, tkr)
        cached: dict[str, dict[str, Any]] = mem if mem is not None else {}
        if not cached and idx_file.exists():
            try:
                obj = pickle.loads(idx_file.read_bytes())
                if isinstance(obj, dict):
                    cached = obj
            except Exception:
                cached = {}
        missing = [d for d in dates if d not in cached and d not in skipped]
        if missing:
            added = 0
            for d_str in missing:
                rec = _build_session_record(cache_dir / f"{tkr}_{d_str}_1m", d_str)
                if rec is not None:
                    cached[d_str] = rec
                    added += 1
                else:
                    skipped.add(d_str)
            if added > 0:
                _BT_RESP_CACHE.clear()
                try:
                    idx_file.write_bytes(pickle.dumps(cached, protocol=pickle.HIGHEST_PROTOCOL))
                except Exception:
                    pass
        _INDEX_MEM[tkr] = cached
        _INDEX_CHECKED_AT[tkr] = now
        return cached


def run_gap_up_trap_backtest(req: GapUpTrapBacktestRequest, cache_dir: Path) -> GapUpTrapBacktestResponse:
    tkr = req.ticker.strip().upper() or "SPX"
    index = _load_or_build_index(cache_dir, tkr)
    all_dates = sorted(index.keys())
    cache_key = (
        tkr,
        req.start_date or "",
        req.end_date or "",
        float(req.width_pts),
        float(req.min_gap_pct),
        float(req.fee_per_leg),
        all_dates[-1] if all_dates else "",
        len(all_dates),
    )
    cached_resp = _BT_RESP_CACHE.get(cache_key)
    if cached_resp is not None:
        return cached_resp
    if not all_dates:
        return GapUpTrapBacktestResponse(
            ticker=tkr,
            start_date=req.start_date or "",
            end_date=req.end_date or "",
            width_pts=req.width_pts,
            summary=GapUpTrapBacktestSummary(),
        )

    width = float(req.width_pts)
    target_delta = 0.22 if width <= 5.0 else 0.20
    min_cr = 0.40 if width <= 5.0 else 0.75
    fees = 2.0 * float(req.fee_per_leg)

    trades: list[GapUpTrapTradeRecord] = []
    for i in range(1, len(all_dates)):
        d = all_dates[i]
        if req.start_date and d < req.start_date:
            continue
        if req.end_date and d > req.end_date:
            continue
        prev = index[all_dates[i - 1]]
        rec = index[d]
        prior_close = float(prev["close_1500"])
        if prior_close <= 0.0:
            continue
        open_0830 = float(rec["open_0830"])
        gap_pct = (open_0830 - prior_close) / prior_close * 100.0
        sp570 = float(rec["spot_0930"])
        ib_vwap = float(rec["ib_vwap"])
        call_wall = float(rec["call_wall"])

        if not (
            gap_pct >= req.min_gap_pct
            and sp570 < open_0830
            and sp570 < ib_vwap
            and call_wall >= sp570 + 10.0
        ):
            continue

        q0 = rec["q570"]
        q1 = rec["q571"]
        best_k: Optional[float] = None
        best_err = 999.0
        for k, (b, a, m, dl) in q0.items():
            if b > 0.02 and a > 0.05 and abs(abs(dl) - target_delta) <= 0.08 and (k + width) in q0:
                err = abs(abs(dl) - target_delta)
                if err < best_err:
                    best_err = err
                    best_k = k
        if best_k is None:
            continue

        kl = best_k + width
        bs, as_, ms, dls = q0[best_k]
        bl, al, ml, _ = q0[kl]
        cr_nat = bs - al
        cr_mid = ms - ml
        sp = max(0.0, as_ - bs) + max(0.0, al - bl)
        cr_cob = max(cr_nat, cr_mid - min(0.10 * sp, 0.15))
        if cr_nat < min_cr:
            continue

        cr_d1 = cr_nat
        if best_k in q1 and kl in q1:
            d1_c = q1[best_k][0] - q1[kl][1]
            if d1_c > 0.05:
                cr_d1 = d1_c

        settle = float(rec["close_1500"])
        intr = max(0.0, min(width, settle - best_k))
        pnl_nat = round((cr_nat - intr) * 100.0 - fees, 2)
        pnl_cob = round((cr_cob - intr) * 100.0 - fees, 2)
        pnl_d1 = round((cr_d1 - intr) * 100.0 - fees, 2)

        trades.append(
            GapUpTrapTradeRecord(
                date=d,
                spot_entry=round(sp570, 2),
                spot_settle=round(settle, 2),
                gap_pct=round(gap_pct, 2),
                ib_vwap=round(ib_vwap, 2),
                call_wall=round(call_wall, 1),
                short_strike=best_k,
                long_strike=kl,
                width_pts=width,
                short_delta=round(dls, 4),
                credit_nat=round(cr_nat, 2),
                credit_cob=round(cr_cob, 2),
                credit_delay1m=round(cr_d1, 2),
                max_risk_nat_usd=round(max(50.0, (width - cr_nat) * 100.0), 2),
                natural_pnl=pnl_nat,
                limit_pnl=pnl_cob,
                delay1m_pnl=pnl_d1,
                won=pnl_nat > 0.0,
                contract=f"Sell {_fk(best_k)}C / Buy {_fk(kl)}C ({int(width)}w)",
            )
        )

    eq_curve: list[Last30mEquityPoint] = []
    by_y: dict[str, list[GapUpTrapTradeRecord]] = defaultdict(list)
    by_m: dict[str, list[GapUpTrapTradeRecord]] = defaultdict(list)
    cum = peak = max_dd = 0.0
    cum_cob = 0.0
    gp_n = gl_n = gp_c = gl_c = 0.0

    for t in trades:
        cum += t.natural_pnl
        cum_cob += t.limit_pnl
        if cum > peak:
            peak = cum
        dd = cum - peak
        if dd < max_dd:
            max_dd = dd
        if t.natural_pnl > 0:
            gp_n += t.natural_pnl
        else:
            gl_n += abs(t.natural_pnl)
        if t.limit_pnl > 0:
            gp_c += t.limit_pnl
        else:
            gl_c += abs(t.limit_pnl)
        eq_curve.append(
            Last30mEquityPoint(
                date=t.date,
                daily_limit_pnl=round(t.limit_pnl, 2),
                cumulative_limit_pnl=round(cum_cob, 2),
                cumulative_natural_pnl=round(cum, 2),
                is_win=t.won,
            )
        )
        by_y[t.date[:4]].append(t)
        by_m[t.date[:7]].append(t)

    def _agg(bucket: dict[str, list[GapUpTrapTradeRecord]]) -> list[Last30mPeriodPnl]:
        out: list[Last30mPeriodPnl] = []
        for k in sorted(bucket.keys()):
            arr = bucket[k]
            w = sum(1 for x in arr if x.won)
            out.append(
                Last30mPeriodPnl(
                    period=k,
                    trades=len(arr),
                    wins=w,
                    limit_pnl=round(sum(x.limit_pnl for x in arr), 2),
                    natural_pnl=round(sum(x.natural_pnl for x in arr), 2),
                )
            )
        return out

    yearly = _agg(by_y)
    monthly = _agg(by_m)
    n = len(trades)
    wins = sum(1 for t in trades if t.won)
    nat_arr = np.array([t.natural_pnl for t in trades], dtype=np.float64) if n > 0 else np.array([])
    sd = float(nat_arr.std(ddof=1)) if n > 1 else 0.0
    t_stat = float(nat_arr.mean() / (sd / math.sqrt(n))) if (n > 1 and sd > 1e-6) else 0.0

    summary = GapUpTrapBacktestSummary(
        total_trades=n,
        wins=wins,
        losses=n - wins,
        win_rate_pct=round(wins / n * 100.0, 1) if n else 0.0,
        net_nat_pnl=round(cum, 2),
        net_cob_pnl=round(cum_cob, 2),
        net_delay1m_pnl=round(sum(t.delay1m_pnl for t in trades), 2),
        profit_factor_nat=round(gp_n / gl_n, 2) if gl_n > 1e-6 else (99.0 if gp_n > 0 else 0.0),
        profit_factor_cob=round(gp_c / gl_c, 2) if gl_c > 1e-6 else (99.0 if gp_c > 0 else 0.0),
        max_dd_nat=round(max_dd, 2),
        avg_risk_nat=round(sum(t.max_risk_nat_usd for t in trades) / n, 2) if n else 0.0,
        green_years=sum(1 for y in yearly if y.natural_pnl > 0),
        total_years=len(yearly),
        t_stat=round(t_stat, 2),
    )

    resp = GapUpTrapBacktestResponse(
        ticker=tkr,
        start_date=req.start_date or all_dates[0],
        end_date=req.end_date or all_dates[-1],
        width_pts=width,
        summary=summary,
        equity_curve=eq_curve,
        yearly=yearly,
        monthly=monthly,
        trades=trades,
    )
    if len(_BT_RESP_CACHE) > 64:
        _BT_RESP_CACHE.clear()
    _BT_RESP_CACHE[cache_key] = resp
    return resp


def simulate_gap_up_trap_day(req: GapUpTrapSimRequest, cache_dir: Path) -> GapUpTrapSimResponse:
    tkr = req.ticker.strip().upper() or "SPX"
    dates = list_gap_up_trap_dates(tkr, cache_dir)
    d = req.date
    day_dir = cache_dir / f"{tkr}_{d}_1m"
    bp, cp = day_dir / "bars.parquet", day_dir / "chains.parquet"
    if not bp.exists() or not cp.exists():
        return GapUpTrapSimResponse(
            ticker=tkr,
            date=d,
            source="NONE",
            available_dates=dates,
            width_pts=req.width_pts,
        )

    bt = run_gap_up_trap_backtest(
        GapUpTrapBacktestRequest(
            ticker=tkr,
            start_date=d,
            end_date=d,
            width_pts=req.width_pts,
            min_gap_pct=req.min_gap_pct,
            fee_per_leg=req.fee_per_leg,
        ),
        cache_dir=cache_dir,
    )
    trade = bt.trades[0] if bt.trades else None
    bars = pl.read_parquet(bp).sort("bar_epoch")
    chains = pl.read_parquet(cp).filter(pl.col("expiration").cast(pl.Utf8) == d)

    prior_close = get_prior_session_close(cache_dir, d, tkr)
    open_0830 = float(bars["open"][0]) if bars.height > 0 else 0.0
    gap_pct = (
        round((open_0830 - prior_close) / prior_close * 100.0, 2)
        if (prior_close and prior_close > 0.0 and open_0830 > 0.0)
        else None
    )

    # Pre-index short & long call quotes per bar_epoch if trade triggered
    mtm_by_ep: dict[int, float] = {}
    if trade is not None and not chains.is_empty():
        sub = chains.filter(
            (pl.col("right").str.to_uppercase().str.slice(0, 1) == "C")
            & (pl.col("strike").is_in([trade.short_strike, trade.long_strike]))
        )
        by_ep: dict[int, dict[float, tuple[float, float]]] = defaultdict(dict)
        for ep, k, b, a in zip(
            sub["bar_epoch"].to_list(),
            sub["strike"].to_numpy(),
            sub["bid"].to_numpy(),
            sub["ask"].to_numpy(),
        ):
            by_ep[int(ep)][float(k)] = (float(b or 0.0), float(a or 0.0))
        fees = 2.0 * req.fee_per_leg
        for ep, mp in by_ep.items():
            if trade.short_strike in mp and trade.long_strike in mp:
                close_cost = max(0.0, mp[trade.short_strike][1] - mp[trade.long_strike][0])
                mtm_by_ep[ep] = round((trade.credit_nat - close_cost) * 100.0 - fees, 2)

    frames: list[GapUpTrapSimFrame] = []
    last_mtm = 0.0
    for idx, row in enumerate(bars.iter_rows(named=True)):
        ep = int(row["bar_epoch"])
        dt_cst = datetime.fromtimestamp(ep, tz=CENTRAL_TZ)
        m = dt_cst.hour * 60 + dt_cst.minute
        note: Optional[str] = None
        if trade is not None and m >= 570:
            if m == 570:
                note = f"ENTRY: {trade.contract} @ ${trade.credit_nat:.2f} Nat"
            if ep in mtm_by_ep:
                last_mtm = mtm_by_ep[ep]
            if idx == bars.height - 1:
                last_mtm = trade.natural_pnl
                note = f"15:00 SETTLE: ${trade.natural_pnl:+,.2f} Nat"
        frames.append(
            GapUpTrapSimFrame(
                bar_index=idx,
                timestamp=dt_cst.astimezone(timezone.utc).isoformat(),
                time_cst=dt_cst.strftime("%H:%M CST"),
                spot=round(float(row["open"]), 2),
                vix=round(float(row.get("vix") or 0.0), 2),
                unrealized_nat_pnl=last_mtm if (trade is not None and m >= 570) else 0.0,
                event_note=note,
            )
        )

    return GapUpTrapSimResponse(
        ticker=tkr,
        date=d,
        source="THETADATA_CACHE",
        available_dates=dates,
        width_pts=req.width_pts,
        gap_pct=gap_pct,
        open_0830=round(open_0830, 2),
        ib_vwap=trade.ib_vwap if trade else 0.0,
        call_wall=trade.call_wall if trade else 0.0,
        trade=trade,
        frames=frames,
    )
