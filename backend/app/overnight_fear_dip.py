"""Overnight Fear-Dip 1DTE Desk — 14:50 CST Bull-Regime Fear-Dip 1DTE Bull Put Spread.

Strictly causal standalone desk (integrated into Consolidated Alerts, strictly excluded from 3K & 5K):
  - Entry Window: 14:50–14:51 CST on Day T (next-session 1DTE expiration).
  - Causal Gates:
      1. Primary Bull Regime: Spot_1450 >= Causal Prior-200-Session Close SMA (fail-closed if < 200 sessions)
      2. Fear Dip (No Crash Cascade): -2.20% <= (Spot_1450 - Prior_Close) / Prior_Close <= -0.50%
      3. Volatility Floor: Live VIX >= 14.0
      4. No Overlapping Overnight Exposure: session_date >= last_taken_expiration
      5. 1DTE 18Δ 10-Wide Bull Put Natural Credit >= $1.00
  - Structure: Sell 1DTE ~18Δ 10-Wide Bull Put Spread -> Day T+1 15:00 CST European Cash Settle ($0 exit slippage).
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

from app.models import (
    AlertEvent,
    DeskSimpleState,
    Last30mEquityPoint,
    Last30mPeriodPnl,
    OvernightFearDipBacktestRequest,
    OvernightFearDipBacktestResponse,
    OvernightFearDipBacktestSummary,
    OvernightFearDipCandidate,
    OvernightFearDipLiveResponse,
    OvernightFearDipSimFrame,
    OvernightFearDipSimRequest,
    OvernightFearDipSimResponse,
    OvernightFearDipTradeRecord,
    OvernightFearDipTriggeredAlert,
    RawMarketSnapshot,
    SimpleGateItem,
    SimpleKillSwitchStatus,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")
WINDOW_START_MINS = 14 * 60 + 50  # 14:50 CST
WINDOW_END_MINS = 14 * 60 + 51    # 14:50–14:51:59 CST

KS_WINDOW_SIZE = 8
KS_MIN_TRADES = 4
KS_PNL_FLOOR_USD = -1200.0
KS_WR_FLOOR_PCT = 65.0

_INDEX_LOCK = threading.Lock()
_INDEX_MEM: dict[str, dict[str, Any]] = {}
_INDEX_CHECKED_AT: dict[str, float] = {}
_INDEX_SKIPPED_DATES: dict[str, set[str]] = {}
_BT_RESP_CACHE: dict[tuple[Any, ...], OvernightFearDipBacktestResponse] = {}
_INDEX_TTL_SECS = 60.0


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def list_overnight_fear_dip_dates(ticker: str, cache_dir: Path) -> list[str]:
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


def get_prior_close_and_sma200(
    cache_dir: Path, session_date: str, ticker: str = "SPX"
) -> tuple[Optional[float], Optional[float]]:
    """Strictly causal prior session close and prior 200-session close SMA using dates < session_date."""
    idx = _load_or_build_index(cache_dir, ticker)
    prior_dates = sorted(d for d in idx.keys() if d < session_date)
    if not prior_dates:
        return None, None
    prior_close = float(idx[prior_dates[-1]]["close_1500"])
    if len(prior_dates) < 200:
        return prior_close, None
    closes200 = [float(idx[d]["close_1500"]) for d in prior_dates[-200:]]
    return prior_close, round(float(np.mean(closes200)), 2)


class OvernightFearDipKillSwitchManager:
    def __init__(self, state_path: Path) -> None:
        self._path = state_path
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []
        self._updated_at: Optional[str] = None
        self._load()

    def _load(self) -> None:
        from app.safety_utils import safe_read_json

        raw = safe_read_json(self._path, context="OvernightFearDipKillSwitchManager")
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


def _find_next_exp(chain: pl.DataFrame, session_date: str) -> Optional[str]:
    if chain.is_empty():
        return None
    exps = sorted(e for e in chain["expiration"].cast(pl.Utf8).unique().to_list() if e and e > session_date)
    return exps[0] if exps else None


def _build_1dte_put_candidate(
    chain_1dte: pl.DataFrame,
    expiration: str,
    width_pts: float = 10.0,
    target_delta: float = 0.18,
) -> Optional[OvernightFearDipCandidate]:
    if chain_1dte.is_empty():
        return None
    min_cr = 0.50 if width_pts <= 5.0 else 1.00
    sub = chain_1dte.filter(
        (pl.col("right").str.to_uppercase().str.slice(0, 1) == "P")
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
        if abs(ad - target_delta) <= 0.08 and (k - width_pts) in by_k:
            err = abs(ad - target_delta)
            if err < best_err:
                best_err = err
                best_k = k
    if best_k is None:
        return None

    kl = best_k - width_pts
    qs, ql = by_k[best_k], by_k[kl]
    cr_nat = qs["bid"] - ql["ask"]
    cr_mid = qs["mid"] - ql["mid"]
    sp = max(0.0, qs["ask"] - qs["bid"]) + max(0.0, ql["ask"] - ql["bid"])
    cr_cob = max(cr_nat, cr_mid - min(0.10 * sp, 0.15))
    if cr_nat < min_cr:
        return None

    ticket = (
        f"Sell 1 {expiration} {_fk(best_k)}P / Buy 1 {_fk(kl)}P ({int(width_pts)}w · 1DTE) @ "
        f"${cr_cob:.2f} CR COB (${cr_nat:.2f} Nat) — Hold to T+1 15:00 CST Cash Settle"
    )
    return OvernightFearDipCandidate(
        expiration=expiration,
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


def evaluate_overnight_fear_dip_live(
    snapshot: RawMarketSnapshot,
    prior_close: Optional[float],
    sma200: Optional[float],
    kill_switch_status: SimpleKillSwitchStatus,
    triggered_today: Optional[OvernightFearDipTriggeredAlert] = None,
    last_expiration: Optional[str] = None,
    width_pts: float = 10.0,
    target_delta: float = 0.18,
    min_vix: float = 14.0,
    enforce_kill_switch: bool = False,
) -> OvernightFearDipLiveResponse:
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
    next_exp = _find_next_exp(snapshot.chain, session_date)
    chain_1dte = (
        snapshot.chain.filter(pl.col("expiration").cast(pl.Utf8) == next_exp)
        if (next_exp and not snapshot.chain.is_empty())
        else pl.DataFrame()
    )
    day_ret = (
        round((spot - prior_close) / prior_close * 100.0, 2)
        if (prior_close and prior_close > 0.0 and spot > 0.0)
        else None
    )
    in_window = WINDOW_START_MINS <= cur_mins <= WINDOW_END_MINS
    cand = (
        _build_1dte_put_candidate(chain_1dte, next_exp, width_pts=width_pts, target_delta=target_delta)
        if next_exp
        else None
    )

    g_sma = sma200 is not None and sma200 > 0.0 and spot >= sma200
    g_dip = day_ret is not None and (-2.20 <= day_ret <= -0.50)
    g_vix = vix >= min_vix
    g_no_ov = not (last_expiration and session_date < last_expiration)
    g_cand = cand is not None
    from app.market_calendar import get_macro_blackout_reason

    macro_reason = get_macro_blackout_reason(
        session_date,
        et_mins=cur_mins + 60,
        block_fomc_full_day=True,
        block_cpi_nfp_morning=False,
        block_auction_midday=False,
        block_half_day_afternoon=True,
        block_overnight_pre_macro=True,
    )
    g_macro = macro_reason is None

    gates = [
        SimpleGateItem(
            key="window",
            label="Entry Window",
            passed=in_window,
            value=time_cst,
            requirement="14:50–14:51 CST",
        ),
        SimpleGateItem(
            key="sma200",
            label="Primary Bull Trend (200-DMA)",
            passed=g_sma,
            value=f"Spot {spot:,.1f} vs SMA200 {sma200:,.1f}" if sma200 else "Missing 200-DMA",
            requirement="Spot >= Prior 200-Session SMA",
        ),
        SimpleGateItem(
            key="fear_dip",
            label="Fear-Dip Band",
            passed=g_dip,
            value=f"{day_ret:+.2f}%" if day_ret is not None else "n/a",
            requirement="-2.20% <= Day Return <= -0.50%",
        ),
        SimpleGateItem(
            key="vix_floor",
            label="Volatility Floor",
            passed=g_vix,
            value=f"VIX {vix:.2f}",
            requirement=f"VIX >= {min_vix:.1f}",
        ),
        SimpleGateItem(
            key="no_overlap",
            label="No Overlapping Overnight",
            passed=g_no_ov,
            value="Clear" if g_no_ov else f"Active thru {last_expiration}",
            requirement="Max 1 overnight 1DTE spread",
        ),
        SimpleGateItem(
            key="credit",
            label=f"1DTE Bull Put Credit ({int(width_pts)}w)",
            passed=g_cand,
            value=f"${cand.credit_nat:.2f} Nat / ${cand.credit_cob:.2f} COB" if cand else "No qualifying spread",
            requirement=f">= ${0.50 if width_pts <= 5 else 1.00:.2f} Natural",
        ),
        SimpleGateItem(
            key="macro_clear",
            label="Macro & Overnight Event Guard",
            passed=g_macro,
            value="Clear" if g_macro else (macro_reason or "Macro Blackout"),
            requirement="No FOMC / Half-Day / T-1 Pre-CPI or Pre-NFP",
        ),
    ]

    all_signal = g_sma and g_dip and g_vix and g_no_ov and g_cand and g_macro
    ks_block = enforce_kill_switch and kill_switch_status.active

    state: DeskSimpleState
    if triggered_today is not None:
        state = "TRIGGERED"
        state_label = f"TRIGGERED — Hold to {triggered_today.expiration} 15:00"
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
        state_label = "Waiting for 14:50 CST"
        rationale = "Monitoring bull trend, intraday dip band (-0.50% to -2.20%), and VIX ahead of 14:50 CST."
    elif cur_mins > WINDOW_END_MINS:
        state = "SKIPPED"
        state_label = "14:50 Window Passed — Stand Down"
        rationale = "No Overnight Fear-Dip 1DTE setup qualified at 14:50 CST."
    elif all_signal:
        state = "ARMED"
        state_label = "ARMED — Firing Alert"
        rationale = f"All causal Overnight Fear-Dip 1DTE gates passed at {time_cst}."
    else:
        state = "SCANNING"
        state_label = "Scanning (Gate Not Met)"
        rationale = "Inside 14:50 CST window; fail-closed until all gates pass."

    return OvernightFearDipLiveResponse(
        ticker=snapshot.ticker,
        session_date=session_date,
        next_expiration=next_exp,
        timestamp=dt_utc.isoformat(),
        time_cst=time_cst,
        state=state,
        state_label=state_label,
        in_window=in_window,
        spot=round(spot, 2),
        prior_close=round(prior_close, 2) if prior_close else None,
        day_ret_pct=day_ret,
        sma200=round(sma200, 2) if sma200 else None,
        vix=round(vix, 2),
        vix1d=round(vix1d, 2),
        gates=gates,
        candidate=cand,
        triggered_today=triggered_today,
        kill_switch=kill_switch_status,
        rationale=rationale,
    )


def format_overnight_fear_dip_alert_event(
    triggered: OvernightFearDipTriggeredAlert, alert_id: int = 0
) -> AlertEvent:
    c = triggered.candidate
    return AlertEvent(
        id=alert_id or None,
        timestamp=triggered.triggered_at,
        ticker=triggered.ticker,
        event_type="NEW_TICKET",
        strategy="BULL_PUT_SPREAD",
        title=(
            f"Overnight Fear-Dip 1DTE (14:50): Sell {triggered.expiration} "
            f"{_fk(c.short_strike)}P / Buy {_fk(c.long_strike)}P ({int(c.width_pts)}w)"
        ),
        message=(
            f"{c.order_ticket_text} | Ret {triggered.day_ret_pct:+.2f}% | "
            f"Spot {triggered.spot_at_trigger:,.1f} >= SMA200 {triggered.sma200:,.1f} | "
            f"VIX {triggered.vix:.2f} | Max Risk ${c.max_risk_nat_usd:,.0f}"
        ),
        details={
            "strategy_id": "OVERNIGHT_FEAR_DIP",
            "source_tag": "OVERNIGHT_FEAR_DIP",
            "session_date": triggered.session_date,
            "expiration": triggered.expiration,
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
    return cache_dir / f".overnight_fear_dip_index_v1_{ticker.upper()}.pkl"


def _build_session_record(day_dir: Path, d_str: str) -> Optional[dict[str, Any]]:
    bp, cp = day_dir / "bars.parquet", day_dir / "chains.parquet"
    if not bp.exists() or not cp.exists():
        return None
    try:
        bars = pl.read_parquet(bp).sort("bar_epoch")
    except Exception:
        return None
    if bars.height < 60:
        return None

    eps = bars["bar_epoch"].to_list()
    opens = bars["open"].to_numpy().astype(np.float64)
    closes = bars["close"].to_numpy().astype(np.float64)
    vixs = np.nan_to_num(bars["vix"].to_numpy().astype(np.float64), nan=0.0)

    ep_by_min: dict[int, int] = {}
    idx_by_min: dict[int, int] = {}
    for idx, ep in enumerate(eps):
        dt = datetime.fromtimestamp(int(ep), tz=CENTRAL_TZ)
        m = dt.hour * 60 + dt.minute
        ep_by_min[m] = int(ep)
        idx_by_min[m] = idx

    rec: dict[str, Any] = {
        "date": d_str,
        "close_1500": float(closes[-1]),
        "next_exp": None,
        "spot_1450": 0.0,
        "vix_1450": 0.0,
        "q890": {},
        "q891": {},
    }

    if 890 not in ep_by_min:
        return rec

    wanted = [ep_by_min[890]]
    if 891 in ep_by_min:
        wanted.append(ep_by_min[891])
    try:
        chains = pl.scan_parquet(cp).filter(pl.col("bar_epoch").is_in(wanted)).collect()
    except Exception:
        return rec
    if chains.is_empty():
        return rec

    exps = sorted(e for e in chains["expiration"].cast(pl.Utf8).unique().to_list() if e and e > d_str)
    if not exps:
        return rec
    nxt = exps[0]
    sp890 = float(opens[idx_by_min[890]])
    vx890 = float(vixs[idx_by_min[890]])

    def _pack_puts(df: pl.DataFrame) -> dict[float, tuple[float, float, float, float]]:
        sub = df.filter(
            (pl.col("expiration").cast(pl.Utf8) == nxt)
            & (pl.col("right").str.to_uppercase().str.slice(0, 1) == "P")
            & (pl.col("ask") > 0.05)
            & ((pl.col("strike") - sp890).abs() <= 180.0)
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

    rec["next_exp"] = nxt
    rec["spot_1450"] = sp890
    rec["vix_1450"] = vx890
    rec["q890"] = _pack_puts(chains.filter(pl.col("bar_epoch") == ep_by_min[890]))
    if 891 in ep_by_min:
        rec["q891"] = _pack_puts(chains.filter(pl.col("bar_epoch") == ep_by_min[891]))
    return rec


def _load_or_build_index(cache_dir: Path, ticker: str = "SPX") -> dict[str, dict[str, Any]]:
    tkr = ticker.upper()
    with _INDEX_LOCK:
        now = time.monotonic()
        mem = _INDEX_MEM.get(tkr)
        if mem is not None and (now - _INDEX_CHECKED_AT.get(tkr, 0.0)) < _INDEX_TTL_SECS:
            return mem
        dates = list_overnight_fear_dip_dates(tkr, cache_dir)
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


def run_overnight_fear_dip_backtest(
    req: OvernightFearDipBacktestRequest, cache_dir: Path
) -> OvernightFearDipBacktestResponse:
    tkr = req.ticker.strip().upper() or "SPX"
    index = _load_or_build_index(cache_dir, tkr)
    all_dates = sorted(index.keys())
    cache_key = (
        tkr,
        req.start_date or "",
        req.end_date or "",
        float(req.width_pts),
        float(req.target_delta),
        float(req.min_vix),
        float(req.fee_per_leg),
        all_dates[-1] if all_dates else "",
        len(all_dates),
    )
    cached_resp = _BT_RESP_CACHE.get(cache_key)
    if cached_resp is not None:
        return cached_resp
    if len(all_dates) < 201:
        return OvernightFearDipBacktestResponse(
            ticker=tkr,
            start_date=req.start_date or (all_dates[0] if all_dates else ""),
            end_date=req.end_date or (all_dates[-1] if all_dates else ""),
            summary=OvernightFearDipBacktestSummary(),
        )

    closes = [float(index[d]["close_1500"]) for d in all_dates]
    width = float(req.width_pts)
    min_cr = 0.50 if width <= 5.0 else 1.00
    fees = 2.0 * float(req.fee_per_leg)

    trades: list[OvernightFearDipTradeRecord] = []
    last_exp = ""

    for i in range(200, len(all_dates) - 1):
        d = all_dates[i]
        if req.start_date and d < req.start_date:
            continue
        if req.end_date and d > req.end_date:
            continue
        rec = index[d]
        nxt = rec.get("next_exp")
        if not nxt or nxt not in index:
            continue
        if last_exp and d < last_exp:
            continue
        from app.market_calendar import get_macro_blackout_reason

        if (
            get_macro_blackout_reason(
                d,
                et_mins=15 * 60 + 50,
                block_fomc_full_day=True,
                block_cpi_nfp_morning=False,
                block_auction_midday=False,
                block_half_day_afternoon=True,
                block_overnight_pre_macro=True,
            )
            is not None
        ):
            continue

        sp890 = float(rec.get("spot_1450") or 0.0)
        vx890 = float(rec.get("vix_1450") or 0.0)
        q0 = rec.get("q890") or {}
        q1 = rec.get("q891") or {}
        if sp890 <= 0.0 or not q0:
            continue

        sma200 = float(np.mean(closes[i - 200 : i]))
        prev_close = closes[i - 1]
        if prev_close <= 0.0:
            continue
        day_ret = (sp890 - prev_close) / prev_close * 100.0

        if not (sp890 >= sma200 and (-2.20 <= day_ret <= -0.50) and vx890 >= req.min_vix):
            continue

        best_k: Optional[float] = None
        best_err = 999.0
        for k, (b, a, m, dl) in q0.items():
            if b > 0.02 and a > 0.05 and abs(abs(dl) - req.target_delta) <= 0.08 and (k - width) in q0:
                err = abs(abs(dl) - req.target_delta)
                if err < best_err:
                    best_err = err
                    best_k = k
        if best_k is None:
            continue

        kl = best_k - width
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

        t1_close = float(index[nxt]["close_1500"])
        intr = max(0.0, min(width, best_k - t1_close))
        pnl_nat = round((cr_nat - intr) * 100.0 - fees, 2)
        pnl_cob = round((cr_cob - intr) * 100.0 - fees, 2)
        pnl_d1 = round((cr_d1 - intr) * 100.0 - fees, 2)
        last_exp = nxt

        trades.append(
            OvernightFearDipTradeRecord(
                date=d,
                expiration=nxt,
                spot_entry=round(sp890, 2),
                spot_settle=round(t1_close, 2),
                day_ret_pct=round(day_ret, 2),
                sma200=round(sma200, 2),
                vix=round(vx890, 2),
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
                contract=f"Sell {nxt} {_fk(best_k)}P / Buy {_fk(kl)}P ({int(width)}w · 1DTE)",
            )
        )

    eq_curve: list[Last30mEquityPoint] = []
    by_y: dict[str, list[OvernightFearDipTradeRecord]] = defaultdict(list)
    by_m: dict[str, list[OvernightFearDipTradeRecord]] = defaultdict(list)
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

    def _agg(bucket: dict[str, list[OvernightFearDipTradeRecord]]) -> list[Last30mPeriodPnl]:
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

    summary = OvernightFearDipBacktestSummary(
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

    resp = OvernightFearDipBacktestResponse(
        ticker=tkr,
        start_date=req.start_date or all_dates[0],
        end_date=req.end_date or all_dates[-1],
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


def simulate_overnight_fear_dip_day(
    req: OvernightFearDipSimRequest, cache_dir: Path
) -> OvernightFearDipSimResponse:
    tkr = req.ticker.strip().upper() or "SPX"
    dates = list_overnight_fear_dip_dates(tkr, cache_dir)
    d = req.date
    day_dir = cache_dir / f"{tkr}_{d}_1m"
    bp = day_dir / "bars.parquet"
    if not bp.exists():
        return OvernightFearDipSimResponse(
            ticker=tkr,
            date=d,
            source="NONE",
            available_dates=dates,
        )

    bt = run_overnight_fear_dip_backtest(
        OvernightFearDipBacktestRequest(
            ticker=tkr,
            start_date=d,
            end_date=d,
            width_pts=req.width_pts,
            target_delta=req.target_delta,
            min_vix=req.min_vix,
            fee_per_leg=req.fee_per_leg,
        ),
        cache_dir=cache_dir,
    )
    trade = bt.trades[0] if bt.trades else None
    nxt = trade.expiration if trade else (dates[dates.index(d) + 1] if (d in dates and dates.index(d) + 1 < len(dates)) else None)

    prior_close, sma200 = get_prior_close_and_sma200(cache_dir, d, tkr)
    bars_t = pl.read_parquet(bp).sort("bar_epoch")
    frames: list[OvernightFearDipSimFrame] = []
    bar_i = 0

    # Day T tail (14:35..15:00 CST)
    for row in bars_t.iter_rows(named=True):
        ep = int(row["bar_epoch"])
        dt_cst = datetime.fromtimestamp(ep, tz=CENTRAL_TZ)
        m = dt_cst.hour * 60 + dt_cst.minute
        if m < 14 * 60 + 35:
            continue
        note = (
            f"ENTRY: {trade.contract} @ ${trade.credit_nat:.2f} Nat"
            if (trade is not None and m == 890)
            else None
        )
        frames.append(
            OvernightFearDipSimFrame(
                bar_index=bar_i,
                day_label=f"Day T ({d})",
                timestamp=dt_cst.astimezone(timezone.utc).isoformat(),
                time_cst=dt_cst.strftime("%H:%M CST"),
                spot=round(float(row["open"]), 2),
                vix=round(float(row.get("vix") or 0.0), 2),
                unrealized_nat_pnl=0.0,
                event_note=note,
            )
        )
        bar_i += 1

    # Day T+1 full session (08:30..15:00 CST) with live MTM
    if nxt:
        nxt_dir = cache_dir / f"{tkr}_{nxt}_1m"
        bp1, cp1 = nxt_dir / "bars.parquet", nxt_dir / "chains.parquet"
        if bp1.exists():
            bars_t1 = pl.read_parquet(bp1).sort("bar_epoch")
            mtm_by_ep: dict[int, float] = {}
            if trade is not None and cp1.exists():
                sub = (
                    pl.scan_parquet(cp1)
                    .filter(
                        (pl.col("expiration").cast(pl.Utf8) == nxt)
                        & (pl.col("right").str.to_uppercase().str.slice(0, 1) == "P")
                        & (pl.col("strike").is_in([trade.short_strike, trade.long_strike]))
                    )
                    .collect()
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

            last_mtm = 0.0
            for idx1, row in enumerate(bars_t1.iter_rows(named=True)):
                ep = int(row["bar_epoch"])
                dt_cst = datetime.fromtimestamp(ep, tz=CENTRAL_TZ)
                if ep in mtm_by_ep:
                    last_mtm = mtm_by_ep[ep]
                note = None
                if trade is not None and idx1 == bars_t1.height - 1:
                    last_mtm = trade.natural_pnl
                    note = f"T+1 15:00 SETTLE: ${trade.natural_pnl:+,.2f} Nat"
                frames.append(
                    OvernightFearDipSimFrame(
                        bar_index=bar_i,
                        day_label=f"Day T+1 ({nxt})",
                        timestamp=dt_cst.astimezone(timezone.utc).isoformat(),
                        time_cst=dt_cst.strftime("%H:%M CST"),
                        spot=round(float(row["open"]), 2),
                        vix=round(float(row.get("vix") or 0.0), 2),
                        unrealized_nat_pnl=last_mtm if trade is not None else 0.0,
                        event_note=note,
                    )
                )
                bar_i += 1

    return OvernightFearDipSimResponse(
        ticker=tkr,
        date=d,
        next_date=nxt,
        source="THETADATA_CACHE",
        available_dates=dates,
        day_ret_pct=trade.day_ret_pct if trade else None,
        sma200=trade.sma200 if trade else sma200,
        vix_at_entry=trade.vix if trade else 0.0,
        trade=trade,
        frames=frames,
    )
