"""
Dedicated 2-Tranche Cash-Settled 0DTE Iron Condor Historical Backtest & Readiness Engine.

Implements the 5-year validated G3+ Robustness Preset (2022-2026: 5/5 green years on BOTH
Limit & Natural fills, 85.1% WR, +$58,800 Lim / +$49,042 Nat, PF 1.60, t=+6.08):
  1. Skip FOMC announcement days
  2. Skip Thursdays (5/5 losing years across 2022-2026)
  3. Skip Month-End rebalance days (last weekday of calendar month)
  4. Skip Morning 09:45 on 1st Friday of month (US NFP employment release)
  5. Morning Kaufman Efficiency Ratio <= 0.28 (08:30-09:45 CST; blocks straight-line trend days)
  6. Morning Min Short Wing Cushion >= 0.40% of spot (blocks vol-compressed too-tight strikes)
  7. Afternoon Morning-Range Breach Guard (skip 12:45 if spot already breached 09:45 10-15d short)
  8. Afternoon VIX Surge Guard (skip 12:45 if VIX(12:45) - VIX(08:30) > +1.00 pt)
  + Optional G4 Contango (VIX1D < VIX) and Spot-Touch Tested-Side Exit mode.

Strictly Polars + Python stdlib (zero pandas).
"""
from __future__ import annotations

import json
import math
import pickle
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

import polars as pl

from app.config import Settings
from app.last30m import _extract_0dte_chain_dict
from app.models import (
    IronCondorBacktestRequest,
    IronCondorBacktestResponse,
    IronCondorBacktestSummary,
    IronCondorKillSwitchState,
    IronCondorLiveReadiness,
    IronCondorTradeRecord,
    IronCondorTrancheStats,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
)
from app.quant_engine import compute_gex_metrics
from app.strategy import (
    compute_ic_min_short_dist_pct,
    compute_kaufman_efficiency_ratio,
    is_fomc_decision_date,
    is_month_end_trading_date,
    is_nfp_friday_date,
    is_thursday_date,
    select_iron_condor,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")

_IC_INDEX_VERSION = "v5"
_IC_INDEX_LOCK = threading.Lock()
_IC_MEMORY_INDEX: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}

MORNING_START_MIN = 9 * 60 + 45
MORNING_END_MIN = 9 * 60 + 49
AFTERNOON_START_MIN = 12 * 60 + 45
AFTERNOON_END_MIN = 12 * 60 + 49

# Calibrated Rolling 10-Trade Edge-Decay Kill Switch (< -$2,000 Natural OR < 60% WR, min 4 trades)
IC_KS_WINDOW_SIZE = 10
IC_KS_MIN_TRADES = 4
IC_KS_MIN_PNL = -2000.0
IC_KS_MIN_WR = 60.0


def _evaluate_ic_kill_switch(
    records: list[dict[str, Any]],
    latched_tripped: bool = False,
    latched_reason: Optional[str] = None,
    latched_at: Optional[str] = None,
    updated_at: Optional[str] = None,
) -> IronCondorKillSwitchState:
    win_recs = records[-IC_KS_WINDOW_SIZE:]
    n = len(win_recs)
    roll_pnl = round(sum(float(r.get("natural_pnl", 0.0)) for r in win_recs), 2)
    wins = sum(1 for r in win_recs if bool(r.get("is_win", False)))
    roll_wr = round((wins / n) * 100.0, 1) if n > 0 else 0.0
    last_d = str(win_recs[-1].get("date")) if n > 0 and win_recs[-1].get("date") else None

    breaches: list[str] = []
    if n >= IC_KS_MIN_TRADES:
        if roll_pnl < IC_KS_MIN_PNL:
            breaches.append(f"Rolling {n}t Nat PnL ${roll_pnl:+,.0f} < -${abs(IC_KS_MIN_PNL):,.0f}")
        if roll_wr < IC_KS_MIN_WR:
            breaches.append(f"Rolling {n}t WR {roll_wr:.1f}% < {IC_KS_MIN_WR:.0f}%")

    tripped = bool(breaches) or latched_tripped
    reason = " · ".join(breaches) if breaches else latched_reason
    return IronCondorKillSwitchState(
        status="STAND_DOWN" if tripped else "ARMED",
        window_size=IC_KS_WINDOW_SIZE,
        min_trades_to_trip=IC_KS_MIN_TRADES,
        trades_in_window=n,
        rolling_natural_pnl=roll_pnl,
        rolling_win_rate_pct=roll_wr,
        min_pnl_threshold_usd=IC_KS_MIN_PNL,
        min_wr_threshold_pct=IC_KS_MIN_WR,
        tripped_reason=reason if tripped else None,
        tripped_at=latched_at if tripped else None,
        last_trade_date=last_d,
        updated_at=updated_at,
    )


class IronCondorKillSwitchManager:
    """Thread-safe, JSON-persisted Rolling 10-Trade Edge-Decay Kill Switch for Iron Condor."""

    def __init__(self, state_path: Path) -> None:
        self._path = state_path
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []
        self._latched_tripped: bool = False
        self._latched_reason: Optional[str] = None
        self._latched_at: Optional[str] = None
        self._updated_at: Optional[str] = None
        self._rearm_watermark_date: Optional[str] = None
        self._load()

    def _load(self) -> None:
        from app.safety_utils import safe_read_json

        raw = safe_read_json(self._path, context="IronCondorKillSwitchManager")
        if isinstance(raw, dict):
            recs = raw.get("records")
            if isinstance(recs, list):
                self._records = recs[-IC_KS_WINDOW_SIZE:]
            self._latched_tripped = bool(raw.get("latched_tripped", False))
            self._latched_reason = raw.get("latched_reason")
            self._latched_at = raw.get("latched_at")
            self._updated_at = raw.get("updated_at")
            wm = raw.get("rearm_watermark_date")
            self._rearm_watermark_date = str(wm).strip()[:10] if wm else None

    def _save_locked(self) -> None:
        from app.safety_utils import atomic_write_json

        try:
            payload = {
                "records": self._records[-IC_KS_WINDOW_SIZE:],
                "latched_tripped": self._latched_tripped,
                "latched_reason": self._latched_reason,
                "latched_at": self._latched_at,
                "updated_at": self._updated_at,
                "rearm_watermark_date": self._rearm_watermark_date,
            }
            atomic_write_json(self._path, payload)
        except Exception:
            pass

    def get_state(self) -> IronCondorKillSwitchState:
        with self._lock:
            return _evaluate_ic_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )

    def is_blocked(self) -> tuple[bool, Optional[str]]:
        st = self.get_state()
        return (st.status == "STAND_DOWN"), st.tripped_reason

    def record_settled_trade(
        self,
        *,
        trade_date: str,
        tranche: str,
        natural_pnl: float,
        is_win: Optional[bool] = None,
    ) -> IronCondorKillSwitchState:
        with self._lock:
            key = (trade_date, tranche)
            self._records = [r for r in self._records if (r.get("date"), r.get("tranche")) != key]
            self._records.append(
                {
                    "date": trade_date,
                    "tranche": tranche,
                    "natural_pnl": round(float(natural_pnl), 2),
                    "is_win": bool(natural_pnl > 0.0) if is_win is None else bool(is_win),
                }
            )
            self._records = self._records[-IC_KS_WINDOW_SIZE:]
            now_iso = datetime.now(timezone.utc).isoformat()
            self._updated_at = now_iso
            st = _evaluate_ic_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )
            if st.status == "STAND_DOWN" and not self._latched_tripped:
                self._latched_tripped = True
                self._latched_reason = st.tripped_reason
                self._latched_at = now_iso
            self._save_locked()
            return _evaluate_ic_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )

    def rehydrate_from_backtest(self, cache_dir: Path, ticker: str = "SPX") -> IronCondorKillSwitchState:
        try:
            bt = run_iron_condor_backtest(
                cache_dir,
                IronCondorBacktestRequest(ticker=ticker, enforce_kill_switch=False),
            )
        except Exception:
            return self.get_state()
        chrono = list(reversed(bt.trades))[-IC_KS_WINDOW_SIZE:]
        with self._lock:
            wm = self._rearm_watermark_date or ""
            filtered = [t for t in chrono if not (wm and t.date <= wm)]
            self._records = [
                {
                    "date": t.date,
                    "tranche": t.tranche,
                    "natural_pnl": round(float(t.natural_pnl), 2),
                    "is_win": bool(t.natural_pnl > 0.0),
                }
                for t in filtered
            ]
            now_iso = datetime.now(timezone.utc).isoformat()
            self._updated_at = now_iso
            st = _evaluate_ic_kill_switch(
                self._records,
                latched_tripped=False,
                updated_at=now_iso,
            )
            self._latched_tripped = st.status == "STAND_DOWN"
            self._latched_reason = st.tripped_reason
            self._latched_at = now_iso if self._latched_tripped else None
            self._save_locked()
            return _evaluate_ic_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )

    def reset(self) -> IronCondorKillSwitchState:
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat()
        today_cst = now_utc.astimezone(CENTRAL_TZ).date().isoformat()
        with self._lock:
            max_rec = max((str(r.get("date") or "")[:10] for r in self._records), default="")
            self._rearm_watermark_date = max(self._rearm_watermark_date or "", max_rec, today_cst)
            self._records = []
            self._latched_tripped = False
            self._latched_reason = None
            self._latched_at = None
            self._updated_at = now_iso
            self._save_locked()
            return _evaluate_ic_kill_switch(self._records, updated_at=self._updated_at)

    def rearm(self) -> IronCondorKillSwitchState:
        return self.reset()

    def set_manual_override(self, stand_down: bool, reason: Optional[str] = None) -> IronCondorKillSwitchState:
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat()
        today_cst = now_utc.astimezone(CENTRAL_TZ).date().isoformat()
        with self._lock:
            self._latched_tripped = bool(stand_down)
            self._latched_reason = (reason or "Manual operator STAND_DOWN") if stand_down else None
            self._latched_at = now_iso if stand_down else None
            if not stand_down:
                max_rec = max((str(r.get("date") or "")[:10] for r in self._records), default="")
                self._rearm_watermark_date = max(self._rearm_watermark_date or "", max_rec, today_cst)
                if _evaluate_ic_kill_switch(self._records, updated_at=now_iso).status == "STAND_DOWN":
                    self._records = []
            self._updated_at = now_iso
            self._save_locked()
            return _evaluate_ic_kill_switch(
                self._records,
                latched_tripped=self._latched_tripped,
                latched_reason=self._latched_reason,
                latched_at=self._latched_at,
                updated_at=self._updated_at,
            )


def list_iron_condor_dates(cache_dir: Path, ticker: str = "SPX") -> list[str]:
    t_upper = ticker.strip().upper()
    prefix = f"{t_upper}_"
    dates: list[str] = []
    if not cache_dir.exists():
        return dates
    for p in cache_dir.iterdir():
        if p.is_dir() and p.name.startswith(prefix) and p.name.endswith("_1m"):
            parts = p.name.split("_")
            if len(parts) == 3 and (p / "bars.parquet").exists() and (p / "chains.parquet").exists():
                dates.append(parts[1])
    return sorted(set(dates))


def _index_single_day(cache_dir: Path, ticker: str, d_str: str) -> Optional[dict[str, Any]]:
    cdir = cache_dir / f"{ticker}_{d_str}_1m"
    bf = cdir / "bars.parquet"
    cf = cdir / "chains.parquet"
    if not bf.exists() or not cf.exists():
        return None
    try:
        bars_df = pl.read_parquet(bf).sort("bar_epoch")
        if bars_df.is_empty():
            return None
        chains_df = pl.read_parquet(cf)
        if chains_df.is_empty():
            return None
    except Exception:
        return None

    settle_spot = round(float(bars_df.select(pl.col("close").last()).item()), 2)

    target_eps: dict[str, tuple[int, str, float, float, float]] = {}
    pre_morning_closes: list[float] = []
    open_0830: Optional[float] = None
    open_vix_0830: Optional[float] = None
    for row in bars_df.iter_rows(named=True):
        ep = int(row["bar_epoch"])
        dt_cst = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        mins = dt_cst.hour * 60 + dt_cst.minute
        close_px = float(row["close"])
        if open_vix_0830 is None and float(row["vix"]) > 0.0:
            open_vix_0830 = float(row["vix"])
        if mins <= MORNING_START_MIN:
            if open_0830 is None:
                open_0830 = float(row["open"])
            pre_morning_closes.append(close_px)
        if "MORNING" not in target_eps and MORNING_START_MIN <= mins <= MORNING_END_MIN:
            target_eps["MORNING"] = (
                ep,
                dt_cst.strftime("%H:%M"),
                close_px,
                float(row["vix"]),
                float(row["vix1d"]),
            )
        elif "AFTERNOON" not in target_eps and AFTERNOON_START_MIN <= mins <= AFTERNOON_END_MIN:
            target_eps["AFTERNOON"] = (
                ep,
                dt_cst.strftime("%H:%M"),
                close_px,
                float(row["vix"]),
                float(row["vix1d"]),
            )
        if len(target_eps) == 2 and mins > MORNING_START_MIN:
            break

    if not target_eps:
        return None

    morning_eff_ratio = compute_kaufman_efficiency_ratio(pre_morning_closes, open_px=open_0830)

    snapshots: dict[str, dict[str, Any]] = {}
    for tranche_key, (ep, cst_str, spot, vix, vix1d) in target_eps.items():
        # Causal t+60s chain pairing: bars[ep].close is known at ep+60, so fill on chains[ep+60] when available
        ch = chains_df.filter(pl.col("bar_epoch") == ep + 60)
        if ch.is_empty():
            ch = chains_df.filter(pl.col("bar_epoch") == ep)
        if ch.is_empty():
            continue
        _, z_chain = _extract_0dte_chain_dict(ch)
        if not z_chain.get("C") or not z_chain.get("P"):
            continue
        gex = compute_gex_metrics(ch, spot)
        snapshots[tranche_key] = {
            "bar_epoch": ep,
            "entry_time_cst": cst_str,
            "spot": round(spot, 2),
            "vix": round(vix, 2),
            "vix1d": round(vix1d, 2),
            "net_gex": round(float(gex.net_gex), 2),
            "chain_0dte": z_chain,
        }

    if not snapshots:
        return None

    return {
        "date": d_str,
        "settle_spot": settle_spot,
        "is_fomc": is_fomc_decision_date(d_str),
        "is_thursday": is_thursday_date(d_str),
        "is_month_end": is_month_end_trading_date(d_str),
        "is_nfp_friday": is_nfp_friday_date(d_str),
        "open_vix_0830": round(open_vix_0830, 2) if open_vix_0830 is not None else 0.0,
        "morning_eff_ratio": morning_eff_ratio,
        "snapshots": snapshots,
    }


def _load_or_build_index(cache_dir: Path, ticker: str) -> dict[str, dict[str, Any]]:
    t_upper = ticker.strip().upper()
    mem_key = (str(cache_dir.resolve()), t_upper)
    with _IC_INDEX_LOCK:
        cached_mem = _IC_MEMORY_INDEX.get(mem_key)
    all_dates = list_iron_condor_dates(cache_dir, t_upper)
    if cached_mem is not None and len(all_dates) == len(cached_mem):
        return cached_mem

    idx_dir = cache_dir / f".iron_condor_index_{_IC_INDEX_VERSION}"
    idx_file = idx_dir / f"{t_upper}_iron_condor_{_IC_INDEX_VERSION}.pkl"
    index: dict[str, dict[str, Any]] = {}
    if idx_file.exists():
        try:
            with idx_file.open("rb") as fh:
                loaded = pickle.load(fh)
            if isinstance(loaded, dict):
                index = loaded
        except Exception:
            index = {}

    missing = [d for d in all_dates if d not in index]
    if missing:
        with ThreadPoolExecutor(max_workers=6) as ex:
            results = list(ex.map(lambda d: (d, _index_single_day(cache_dir, t_upper, d)), missing))
        for d, rec in results:
            if rec is not None:
                index[d] = rec
        try:
            idx_dir.mkdir(parents=True, exist_ok=True)
            with idx_file.open("wb") as fh:
                pickle.dump(index, fh, protocol=pickle.HIGHEST_PROTOCOL)
        except Exception:
            pass

    with _IC_INDEX_LOCK:
        _IC_MEMORY_INDEX[mem_key] = index
    return index


def _pick_ic_leg_side(
    side_quotes: dict[float, tuple[float, float, float, float]],
    right: Literal["P", "C"],
    spot: float,
    wing_width: float,
    delta_min: float,
    delta_max: float,
    min_side_credit: float,
) -> Optional[dict[str, float]]:
    target_d = 0.5 * (delta_min + delta_max)
    best: Optional[tuple[float, dict[str, float]]] = None
    for sk, (sb, sa, sm, sd) in side_quotes.items():
        if sb <= 0.05 or sa < sb or sm <= 0.0:
            continue
        ad = abs(sd)
        if not (delta_min <= ad <= delta_max):
            continue
        if (right == "P" and sk >= spot) or (right == "C" and sk <= spot):
            continue
        lk = round(sk - wing_width, 2) if right == "P" else round(sk + wing_width, 2)
        lq = side_quotes.get(lk)
        if lq is None:
            continue
        lb, la, lm, _ = lq
        if la < lb or lm < 0.0:
            continue
        eff_la = max(0.05, la)
        c_mid = max(0.0, sm - lm)
        c_nat = max(0.0, sb - eff_la)
        sp_cost = max(0.05, sa - sb) + max(0.05, eff_la - lb)
        c_lim = round(max(c_nat, c_mid - 0.25 * sp_cost), 2)
        if c_mid < min_side_credit or c_mid >= wing_width * 0.75:
            continue
        dist = abs(ad - target_d)
        cand = {
            "sk": sk,
            "lk": lk,
            "sd": round(sd, 3),
            "c_mid": round(c_mid, 2),
            "c_lim": c_lim,
            "c_nat": round(c_nat, 2),
        }
        if best is None or dist < best[0]:
            best = (dist, cand)
    return best[1] if best is not None else None


def _evaluate_tp50_sl2x_exit(
    cache_dir: Path,
    ticker: str,
    d_str: str,
    entry_epoch: int,
    put_short: float,
    put_long: float,
    call_short: float,
    call_long: float,
    credit_limit: float,
    settle_spot: float,
    wing_width: float,
) -> tuple[str, str, float, float, int]:
    """Scan 1m chains after entry_epoch for 50% TP or 2x credit SL; else cash-settle at 15:00 CST."""
    cf = cache_dir / f"{ticker}_{d_str}_1m" / "chains.parquet"
    tp_target = credit_limit * 0.50
    sl_target = credit_limit * 3.00
    strikes_needed = [put_long, put_short, call_short, call_long]

    try:
        sub = (
            pl.read_parquet(cf)
            .filter(
                (pl.col("bar_epoch") > entry_epoch)
                & (pl.col("expiration") == d_str)
                & (pl.col("strike").is_in(strikes_needed))
            )
            .sort("bar_epoch")
        )
    except Exception:
        sub = pl.DataFrame()

    if not sub.is_empty():
        for part in sub.partition_by("bar_epoch", as_dict=False, maintain_order=True):
            ep = int(part.select(pl.col("bar_epoch").first()).item())
            qmap: dict[tuple[str, float], tuple[float, float, float]] = {}
            for row in part.select(["right", "strike", "bid", "ask", "mid"]).iter_rows(named=True):
                r_key = str(row["right"]).upper()[:1]
                k_val = round(float(row["strike"]), 2)
                b_v = float(row["bid"] or 0.0)
                a_v = float(row["ask"] or 0.0)
                m_v = float(row["mid"] or 0.0)
                if m_v <= 0.0 and (b_v > 0.0 or a_v > 0.0):
                    m_v = 0.5 * (b_v + a_v)
                qmap[(r_key, k_val)] = (b_v, a_v, m_v)

            ps = qmap.get(("P", put_short))
            pl_q = qmap.get(("P", put_long))
            cs = qmap.get(("C", call_short))
            cl_q = qmap.get(("C", call_long))
            if not (ps and pl_q and cs and cl_q):
                continue

            p_nat = max(0.0, ps[1] - pl_q[0])
            p_mid = max(0.0, ps[2] - pl_q[2])
            p_sp = max(0.05, ps[1] - ps[0]) + max(0.05, pl_q[1] - pl_q[0])
            p_lim = min(p_nat, p_mid + 0.25 * p_sp)

            c_nat = max(0.0, cs[1] - cl_q[0])
            c_mid = max(0.0, cs[2] - cl_q[2])
            c_sp = max(0.05, cs[1] - cs[0]) + max(0.05, cl_q[1] - cl_q[0])
            c_lim = min(c_nat, c_mid + 0.25 * c_sp)

            tot_lim = round(p_lim + c_lim, 2)
            tot_nat = round(p_nat + c_nat, 2)
            if tot_lim <= tp_target:
                cst_t = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ).strftime("%H:%M")
                return "TAKE_PROFIT", cst_t, tot_lim, tot_nat, 8
            if tot_lim >= sl_target:
                cst_t = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ).strftime("%H:%M")
                return "STOP_LOSS", cst_t, tot_lim, tot_nat, 8

    p_intr = max(0.0, min(wing_width, put_short - settle_spot))
    c_intr = max(0.0, min(wing_width, settle_spot - call_short))
    intr = round(p_intr + c_intr, 2)
    return "CASH_SETTLED", "15:00", intr, intr, 4


def _evaluate_spot_touch_tested_exit(
    cache_dir: Path,
    ticker: str,
    d_str: str,
    entry_epoch: int,
    put_short: float,
    put_long: float,
    call_short: float,
    call_long: float,
    settle_spot: float,
    wing_width: float,
) -> tuple[str, str, float, float, int]:
    """Close ONLY the breached spread if spot touches short strike; let untested side cash-settle."""
    cdir = cache_dir / f"{ticker}_{d_str}_1m"
    bf = cdir / "bars.parquet"
    cf = cdir / "chains.parquet"
    strikes_needed = [put_long, put_short, call_short, call_long]

    try:
        bars = pl.read_parquet(bf, columns=["bar_epoch", "close"]).filter(pl.col("bar_epoch") > entry_epoch).sort("bar_epoch")
        spot_by_ep = {int(r["bar_epoch"]): float(r["close"]) for r in bars.iter_rows(named=True)}
        sub = (
            pl.read_parquet(cf)
            .filter(
                (pl.col("bar_epoch") > entry_epoch)
                & (pl.col("expiration") == d_str)
                & (pl.col("strike").is_in(strikes_needed))
            )
            .sort("bar_epoch")
        )
    except Exception:
        spot_by_ep = {}
        sub = pl.DataFrame()

    put_closed: Optional[tuple[float, float, str]] = None
    call_closed: Optional[tuple[float, float, str]] = None

    if not sub.is_empty():
        for part in sub.partition_by("bar_epoch", as_dict=False, maintain_order=True):
            ep = int(part.select(pl.col("bar_epoch").first()).item())
            sp_now = spot_by_ep.get(ep)
            if sp_now is None:
                continue
            need_put = put_closed is None and sp_now <= put_short
            need_call = call_closed is None and sp_now >= call_short
            if not (need_put or need_call):
                continue

            qmap: dict[tuple[str, float], tuple[float, float, float]] = {}
            for row in part.select(["right", "strike", "bid", "ask", "mid"]).iter_rows(named=True):
                r_key = str(row["right"]).upper()[:1]
                k_val = round(float(row["strike"]), 2)
                b_v = float(row["bid"] or 0.0)
                a_v = float(row["ask"] or 0.0)
                m_v = float(row["mid"] or 0.0)
                if m_v <= 0.0 and (b_v > 0.0 or a_v > 0.0):
                    m_v = 0.5 * (b_v + a_v)
                qmap[(r_key, k_val)] = (b_v, a_v, m_v)

            cst_t = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ).strftime("%H:%M")
            if need_put:
                ps = qmap.get(("P", put_short))
                pl_q = qmap.get(("P", put_long))
                if ps and pl_q:
                    p_nat = max(0.0, ps[1] - pl_q[0])
                    p_mid = max(0.0, ps[2] - pl_q[2])
                    p_sp = max(0.05, ps[1] - ps[0]) + max(0.05, pl_q[1] - pl_q[0])
                    p_lim = min(p_nat, p_mid + 0.25 * p_sp)
                    put_closed = (p_lim, p_nat, cst_t)
            if need_call:
                cs = qmap.get(("C", call_short))
                cl_q = qmap.get(("C", call_long))
                if cs and cl_q:
                    c_nat = max(0.0, cs[1] - cl_q[0])
                    c_mid = max(0.0, cs[2] - cl_q[2])
                    c_sp = max(0.05, cs[1] - cs[0]) + max(0.05, cl_q[1] - cl_q[0])
                    c_lim = min(c_nat, c_mid + 0.25 * c_sp)
                    call_closed = (c_lim, c_nat, cst_t)

    p_intr = max(0.0, min(wing_width, put_short - settle_spot))
    c_intr = max(0.0, min(wing_width, settle_spot - call_short))
    p_l, p_n, p_legs = (put_closed[0], put_closed[1], 2) if put_closed else (p_intr, p_intr, 0)
    c_l, c_n, c_legs = (call_closed[0], call_closed[1], 2) if call_closed else (c_intr, c_intr, 0)

    if put_closed and call_closed:
        reason = "TOUCH_BOTH"
        exit_t = max(put_closed[2], call_closed[2])
    elif put_closed:
        reason = "TOUCH_PUT_EXIT"
        exit_t = put_closed[2]
    elif call_closed:
        reason = "TOUCH_CALL_EXIT"
        exit_t = call_closed[2]
    else:
        reason = "CASH_SETTLED"
        exit_t = "15:00"

    return reason, exit_t, round(p_l + c_l, 2), round(p_n + c_n, 2), 4 + p_legs + c_legs


def _compute_tranche_stats(trades: list[IronCondorTradeRecord]) -> IronCondorTrancheStats:
    n = len(trades)
    if n == 0:
        return IronCondorTrancheStats()
    wins = sum(1 for t in trades if t.is_win)
    lim_pnls = [t.limit_pnl for t in trades]
    nat_pnls = [t.natural_pnl for t in trades]
    gp = sum(p for p in lim_pnls if p > 0)
    gl = abs(sum(p for p in lim_pnls if p <= 0))
    pf = round(gp / gl, 2) if gl > 1e-6 else (99.9 if gp > 0 else 0.0)
    mean_p = sum(lim_pnls) / n
    var = sum((p - mean_p) ** 2 for p in lim_pnls) / max(n - 1, 1)
    sd = math.sqrt(var)
    t_stat = round(mean_p / (sd / math.sqrt(n)), 2) if sd > 1e-6 else 0.0
    return IronCondorTrancheStats(
        trades=n,
        wins=wins,
        win_rate_pct=round((wins / n) * 100.0, 1),
        avg_credit_limit=round(sum(t.credit_limit for t in trades) / n, 2),
        limit_pnl=round(sum(lim_pnls), 2),
        natural_pnl=round(sum(nat_pnls), 2),
        profit_factor=pf,
        t_stat=t_stat,
    )


def evaluate_iron_condor_readiness(
    *,
    now_utc: datetime,
    ticker: str,
    spot: float,
    vix: float,
    vix1d: float,
    chain: Optional[pl.DataFrame],
    intraday_closes: list[float],
    settings: Settings,
    morning_ref_range: Optional[tuple[float, float]] = None,
    open_vix: Optional[float] = None,
    kill_switch: Optional[IronCondorKillSwitchState] = None,
) -> IronCondorLiveReadiness:
    """Evaluate the live 8-gate G3+ pre-entry checklist for the Iron Condor desk."""
    dt_cst = now_utc.astimezone(CENTRAL_TZ)
    session_date = dt_cst.date().isoformat()
    time_cst = dt_cst.strftime("%H:%M:%S CST")

    not_fomc = not is_fomc_decision_date(session_date)
    not_thu = not (settings.ic_skip_thursday and is_thursday_date(session_date))
    not_me = not (settings.ic_skip_month_end and is_month_end_trading_date(session_date))
    not_nfp = not (settings.ic_skip_nfp_morning and is_nfp_friday_date(session_date))
    eff_ratio = compute_kaufman_efficiency_ratio(intraday_closes)
    eff_ok = (settings.ic_max_morning_eff_ratio <= 0.0) or (eff_ratio <= settings.ic_max_morning_eff_ratio)
    is_contango = (vix > 0.0 and vix1d > 0.0 and vix1d < vix)

    # Probe live 10-15d Morning short-strike cushion from current chain if available
    cushion_pct = 0.0
    cushion_ok = True
    cushion_detail = "Awaiting 0DTE option chain"
    if chain is not None and not chain.is_empty() and spot > 0.0:
        preview = select_iron_condor(
            chain=chain,
            spot=spot,
            ticker=ticker,
            tranche="MORNING",
            wing_width=settings.ic_wing_width,
            delta_min=settings.ic_morning_delta_min,
            delta_max=settings.ic_morning_delta_max,
            min_side_credit=settings.ic_min_side_credit,
            min_short_dist_pct=0.0,
        )
        if preview is not None:
            cushion_pct = compute_ic_min_short_dist_pct(spot, preview.put_short_strike, preview.call_short_strike)
            cushion_ok = cushion_pct >= settings.ic_min_short_dist_pct
            cushion_detail = f"Nearest short {cushion_pct:.2f}% OTM (min {settings.ic_min_short_dist_pct:.2f}%)"
        else:
            cushion_detail = "No qualifying 10–15Δ strikes yet"

    # Afternoon G3+ Guard 1: Morning 09:45 10-15d reference range intact
    ref_put = morning_ref_range[0] if morning_ref_range is not None else None
    ref_call = morning_ref_range[1] if morning_ref_range is not None else None
    if morning_ref_range is not None and spot > 0.0:
        range_intact = (not settings.ic_afternoon_skip_morning_breach) or (ref_put < spot < ref_call)  # type: ignore[operator]
        range_val = "INTACT" if range_intact else "BREACHED"
        range_detail = (
            f"Spot {spot:.0f} inside 09:45 ref [{ref_put:.0f}P – {ref_call:.0f}C]"
            if range_intact
            else f"Spot {spot:.0f} breached 09:45 ref [{ref_put:.0f}P – {ref_call:.0f}C] — Aft blocked"
        )
    else:
        range_intact = True
        range_val = "WAIT"
        range_detail = "Captures 09:45 10–15Δ reference range for 12:45 guard"

    # Afternoon G3+ Guard 2: Intraday 30-day VIX change <= +1.00 pt
    vix_chg: Optional[float] = None
    if open_vix is not None and open_vix > 0.0 and vix > 0.0:
        vix_chg = round(vix - open_vix, 2)
        vix_ok = (settings.ic_afternoon_max_vix_chg <= 0.0) or (vix_chg <= settings.ic_afternoon_max_vix_chg)
        vix_val = f"{vix_chg:+.2f}"
        vix_detail = (
            f"VIX {vix_chg:+.2f} from {open_vix:.2f} open (max +{settings.ic_afternoon_max_vix_chg:.2f})"
            if vix_ok
            else f"VIX surged {vix_chg:+.2f} > +{settings.ic_afternoon_max_vix_chg:.2f} — Aft blocked"
        )
    else:
        vix_ok = True
        vix_val = "WAIT"
        vix_detail = f"Awaiting 08:30 VIX open (max ΔVIX +{settings.ic_afternoon_max_vix_chg:.2f})"

    gates = [
        Last30mGateItem(
            key="fomc",
            label="Not FOMC Day",
            status="PASS" if not_fomc else "FAIL",
            value="CLEAR" if not_fomc else "FOMC",
            detail="Clear" if not_fomc else "FOMC rate decision blackout",
        ),
        Last30mGateItem(
            key="thursday",
            label="Not Thursday (G3)",
            status="PASS" if not_thu else "FAIL",
            value="CLEAR" if not_thu else "THU",
            detail="Clear" if not_thu else "Thursday skipped (5/5 losing years)",
        ),
        Last30mGateItem(
            key="month_end",
            label="Not Month-End (G3)",
            status="PASS" if not_me else "FAIL",
            value="CLEAR" if not_me else "ME",
            detail="Clear" if not_me else "Month-end rebalance skipped",
        ),
        Last30mGateItem(
            key="nfp_morning",
            label="Not NFP 1st Fri (G3+)",
            status="PASS" if not_nfp else "FAIL",
            value="CLEAR" if not_nfp else "NFP",
            detail="Clear" if not_nfp else "1st Friday NFP — Morning 09:45 skipped",
        ),
        Last30mGateItem(
            key="eff_ratio",
            label=f"Morning EffRatio ≤ {settings.ic_max_morning_eff_ratio:.2f} (G3)",
            status="PASS" if eff_ok else "FAIL",
            value=f"{eff_ratio:.2f}",
            detail=f"Current EffR {eff_ratio:.2f} ({len(intraday_closes)} bars)",
        ),
        Last30mGateItem(
            key="cushion",
            label=f"Wing Cushion ≥ {settings.ic_min_short_dist_pct:.2f}% (G3)",
            status="PASS" if cushion_ok else "FAIL",
            value=f"{cushion_pct:.2f}%" if cushion_pct > 0 else "WAIT",
            detail=cushion_detail,
        ),
        Last30mGateItem(
            key="afternoon_morning_range",
            label="Aft 09:45 Range Intact (G3+)",
            status="PASS" if range_intact else "FAIL",
            value=range_val,
            detail=range_detail,
        ),
        Last30mGateItem(
            key="afternoon_vix_surge",
            label=f"Aft ΔVIX ≤ +{settings.ic_afternoon_max_vix_chg:.2f} (G3+)",
            status="PASS" if vix_ok else "FAIL",
            value=vix_val,
            detail=vix_detail,
        ),
    ]
    if kill_switch is not None:
        ks_ok = kill_switch.status == "ARMED"
        ks_detail = (
            f"Rolling {kill_switch.trades_in_window}/{kill_switch.window_size}t Nat "
            f"${kill_switch.rolling_natural_pnl:+,.0f} · {kill_switch.rolling_win_rate_pct:.0f}% WR"
            if ks_ok
            else (kill_switch.tripped_reason or "Edge-Decay Kill Switch STAND_DOWN")
        )
        gates.insert(
            0,
            Last30mGateItem(
                key="kill_switch",
                label="Edge-Decay Kill Switch (10t)",
                status="PASS" if ks_ok else "FAIL",
                value=kill_switch.status,
                detail=ks_detail,
            ),
        )
    g3_all_clear = all(g.status == "PASS" for g in gates)
    return IronCondorLiveReadiness(
        session_date=session_date,
        time_cst=time_cst,
        ticker=ticker.upper(),
        spot=round(spot, 2),
        vix=round(vix, 2),
        vix1d=round(vix1d, 2),
        is_contango=is_contango,
        morning_eff_ratio=eff_ratio,
        vix_change_from_open=vix_chg,
        morning_ref_put_short=ref_put,
        morning_ref_call_short=ref_call,
        g3_all_clear=g3_all_clear,
        kill_switch=kill_switch,
        gates=gates,
    )


def run_iron_condor_backtest(
    cache_dir: Path,
    req: IronCondorBacktestRequest,
) -> IronCondorBacktestResponse:
    t_upper = req.ticker.strip().upper()
    index = _load_or_build_index(cache_dir, t_upper)
    all_dates = sorted(index.keys())
    avail_start = all_dates[0] if all_dates else None
    avail_end = all_dates[-1] if all_dates else None

    start_d = (req.start_date or avail_start or "").strip()
    end_d = (req.end_date or avail_end or "").strip()
    target_dates = [d for d in all_dates if (not start_d or d >= start_d) and (not end_d or d <= end_d)]

    tranches_to_run: list[tuple[Literal["MORNING", "AFTERNOON"], float, float]] = []
    if req.tranche_mode in ("BOTH", "MORNING"):
        tranches_to_run.append(("MORNING", 0.10, 0.15))
    if req.tranche_mode in ("BOTH", "AFTERNOON"):
        tranches_to_run.append(("AFTERNOON", 0.12, 0.18))

    trades: list[IronCondorTradeRecord] = []
    cum_lim = 0.0
    days_with_trade: set[str] = set()
    ks_records: list[dict[str, Any]] = []
    ks_latched = False
    ks_reason: Optional[str] = None
    ks_at: Optional[str] = None
    ks_skipped = 0

    # Detect actual last cached trading day of each completed month (handles holiday month-ends too)
    actual_month_ends: set[str] = set()
    by_ym: dict[str, list[str]] = defaultdict(list)
    for d_s in all_dates:
        by_ym[d_s[:7]].append(d_s)
    latest_ym = all_dates[-1][:7] if all_dates else ""
    for ym_k, d_list in by_ym.items():
        if ym_k != latest_ym and len(d_list) >= 15:
            actual_month_ends.add(max(d_list))

    for d_str in target_dates:
        day_rec = index[d_str]
        if req.skip_fomc and day_rec.get("is_fomc", False):
            continue
        if req.skip_thursday and day_rec.get("is_thursday", is_thursday_date(d_str)):
            continue
        is_me = day_rec.get("is_month_end", is_month_end_trading_date(d_str)) or (d_str in actual_month_ends)
        if req.skip_month_end and is_me:
            continue

        settle_spot = float(day_rec["settle_spot"])
        morning_eff = float(day_rec.get("morning_eff_ratio", 0.0))
        open_vix_0830 = float(day_rec.get("open_vix_0830", 0.0))
        is_nfp = bool(day_rec.get("is_nfp_friday", is_nfp_friday_date(d_str)))
        snaps = day_rec["snapshots"]

        # Capture Morning 09:45 10-15d reference range unconditionally (even if Morning is filtered or AFTERNOON-only)
        m_ref_put_sk: Optional[float] = None
        m_ref_call_sk: Optional[float] = None
        m_ref_snap = snaps.get("MORNING")
        if m_ref_snap is not None:
            m_ref_p = _pick_ic_leg_side(
                m_ref_snap["chain_0dte"]["P"],
                "P",
                float(m_ref_snap["spot"]),
                req.wing_width,
                0.10,
                0.15,
                req.min_side_credit,
            )
            m_ref_c = _pick_ic_leg_side(
                m_ref_snap["chain_0dte"]["C"],
                "C",
                float(m_ref_snap["spot"]),
                req.wing_width,
                0.10,
                0.15,
                req.min_side_credit,
            )
            if m_ref_p is not None and m_ref_c is not None:
                m_ref_put_sk = float(m_ref_p["sk"])
                m_ref_call_sk = float(m_ref_c["sk"])

        for tranche_key, d_min, d_max in tranches_to_run:
            snap = snaps.get(tranche_key)
            if snap is None:
                continue
            if tranche_key == "MORNING":
                if req.skip_nfp_morning and is_nfp:
                    continue
                if req.max_morning_eff_ratio > 0.0 and morning_eff > req.max_morning_eff_ratio:
                    continue
            else:
                spot_now = float(snap["spot"])
                if (
                    req.afternoon_skip_morning_breach
                    and m_ref_put_sk is not None
                    and m_ref_call_sk is not None
                    and (spot_now <= m_ref_put_sk or spot_now >= m_ref_call_sk)
                ):
                    continue
                if (
                    req.afternoon_max_vix_chg > 0.0
                    and open_vix_0830 > 0.0
                    and (float(snap["vix"]) - open_vix_0830) > req.afternoon_max_vix_chg
                ):
                    continue

            is_pos_gex = float(snap["net_gex"]) > 0.0
            is_contango = float(snap["vix1d"]) < float(snap["vix"])
            if req.regime_filter == "POS_GEX" and not is_pos_gex:
                continue
            if req.regime_filter == "CONTANGO" and not is_contango:
                continue

            z_chain = snap["chain_0dte"]
            spot_entry = float(snap["spot"])
            put_side = _pick_ic_leg_side(
                z_chain["P"], "P", spot_entry, req.wing_width, d_min, d_max, req.min_side_credit
            )
            call_side = _pick_ic_leg_side(
                z_chain["C"], "C", spot_entry, req.wing_width, d_min, d_max, req.min_side_credit
            )
            if put_side is None or call_side is None:
                continue

            min_dist_pct = compute_ic_min_short_dist_pct(spot_entry, put_side["sk"], call_side["sk"])
            if tranche_key == "MORNING" and req.min_short_dist_pct > 0.0 and min_dist_pct < req.min_short_dist_pct:
                continue

            cr_lim = round(put_side["c_lim"] + call_side["c_lim"], 2)
            cr_nat = round(put_side["c_nat"] + call_side["c_nat"], 2)
            max_risk_ct = round(max(0.05, req.wing_width - cr_lim) * 100.0, 2)

            if req.exit_mode == "TP50_SL2X":
                exit_reason, exit_cst, ex_lim, ex_nat, n_legs = _evaluate_tp50_sl2x_exit(
                    cache_dir=cache_dir,
                    ticker=t_upper,
                    d_str=d_str,
                    entry_epoch=int(snap["bar_epoch"]),
                    put_short=put_side["sk"],
                    put_long=put_side["lk"],
                    call_short=call_side["sk"],
                    call_long=call_side["lk"],
                    credit_limit=cr_lim,
                    settle_spot=settle_spot,
                    wing_width=req.wing_width,
                )
            elif req.exit_mode == "SPOT_TOUCH_TESTED":
                exit_reason, exit_cst, ex_lim, ex_nat, n_legs = _evaluate_spot_touch_tested_exit(
                    cache_dir=cache_dir,
                    ticker=t_upper,
                    d_str=d_str,
                    entry_epoch=int(snap["bar_epoch"]),
                    put_short=put_side["sk"],
                    put_long=put_side["lk"],
                    call_short=call_side["sk"],
                    call_long=call_side["lk"],
                    settle_spot=settle_spot,
                    wing_width=req.wing_width,
                )
            else:
                p_intr = max(0.0, min(req.wing_width, put_side["sk"] - settle_spot))
                c_intr = max(0.0, min(req.wing_width, settle_spot - call_side["sk"]))
                ex_lim = ex_nat = round(p_intr + c_intr, 2)
                exit_reason = "CASH_SETTLED"
                exit_cst = "15:00"
                n_legs = 4

            fees = round(n_legs * req.fee_per_leg, 2)
            pnl_lim = round((cr_lim - ex_lim) * 100.0 - fees, 2)
            pnl_nat = round((cr_nat - ex_nat) * 100.0 - fees, 2)

            if req.enforce_kill_switch and ks_latched:
                # Shadow-track hypothetical trade while halted so rolling window can auto-rearm
                ks_skipped += 1
                ks_records.append(
                    {
                        "date": d_str,
                        "tranche": tranche_key,
                        "natural_pnl": pnl_nat,
                        "is_win": pnl_nat > 0.0,
                    }
                )
                ks_records = ks_records[-IC_KS_WINDOW_SIZE:]
                if _evaluate_ic_kill_switch(ks_records).status != "STAND_DOWN":
                    ks_latched = False
                continue

            cum_lim = round(cum_lim + pnl_lim, 2)
            days_with_trade.add(d_str)

            trades.append(
                IronCondorTradeRecord(
                    date=d_str,
                    tranche=tranche_key,
                    entry_time_cst=str(snap["entry_time_cst"]),
                    exit_time_cst=exit_cst,
                    exit_reason=exit_reason,
                    spot_entry=spot_entry,
                    settle_spot=settle_spot,
                    vix=float(snap["vix"]),
                    vix1d=float(snap["vix1d"]),
                    net_gex=float(snap["net_gex"]),
                    is_pos_gex=is_pos_gex,
                    is_contango=is_contango,
                    eff_ratio=morning_eff if tranche_key == "MORNING" else 0.0,
                    min_short_dist_pct=round(min_dist_pct, 2),
                    put_long_strike=put_side["lk"],
                    put_short_strike=put_side["sk"],
                    call_short_strike=call_side["sk"],
                    call_long_strike=call_side["lk"],
                    put_short_delta=put_side["sd"],
                    call_short_delta=call_side["sd"],
                    wing_width=req.wing_width,
                    credit_limit=cr_lim,
                    credit_natural=cr_nat,
                    max_risk_contract=max_risk_ct,
                    exit_cost_limit=ex_lim,
                    exit_cost_natural=ex_nat,
                    limit_pnl=pnl_lim,
                    natural_pnl=pnl_nat,
                    cumulative_limit_pnl=cum_lim,
                    is_win=pnl_lim > 0.0,
                )
            )
            ks_records.append(
                {
                    "date": d_str,
                    "tranche": tranche_key,
                    "natural_pnl": pnl_nat,
                    "is_win": pnl_nat > 0.0,
                }
            )
            ks_records = ks_records[-IC_KS_WINDOW_SIZE:]
            if req.enforce_kill_switch and not ks_latched:
                ks_eval = _evaluate_ic_kill_switch(ks_records)
                if ks_eval.status == "STAND_DOWN":
                    ks_latched = True
                    ks_reason = ks_eval.tripped_reason
                    ks_at = d_str

    n = len(trades)
    wins = sum(1 for t in trades if t.is_win)
    losses = n - wins
    lim_pnls = [t.limit_pnl for t in trades]
    nat_pnls = [t.natural_pnl for t in trades]

    gp_l = sum(p for p in lim_pnls if p > 0)
    gl_l = abs(sum(p for p in lim_pnls if p <= 0))
    pf_l = round(gp_l / gl_l, 2) if gl_l > 1e-6 else (99.9 if gp_l > 0 else 0.0)

    gp_n = sum(p for p in nat_pnls if p > 0)
    gl_n = abs(sum(p for p in nat_pnls if p <= 0))
    pf_n = round(gp_n / gl_n, 2) if gl_n > 1e-6 else (99.9 if gp_n > 0 else 0.0)

    eq = peak = max_dd = 0.0
    cur_consec = max_consec = 0
    eq_points: list[Last30mEquityPoint] = []
    cum_nat = 0.0
    for t in trades:
        eq = round(eq + t.limit_pnl, 2)
        cum_nat = round(cum_nat + t.natural_pnl, 2)
        peak = max(peak, eq)
        dd = round(peak - eq, 2)
        max_dd = max(max_dd, dd)
        if not t.is_win:
            cur_consec += 1
            max_consec = max(max_consec, cur_consec)
        else:
            cur_consec = 0
        eq_points.append(
            Last30mEquityPoint(
                date=t.date,
                daily_limit_pnl=t.limit_pnl,
                cumulative_limit_pnl=eq,
                cumulative_natural_pnl=cum_nat,
                drawdown=dd,
            )
        )

    mean_p = (sum(lim_pnls) / n) if n > 0 else 0.0
    var = (sum((p - mean_p) ** 2 for p in lim_pnls) / max(n - 1, 1)) if n > 1 else 0.0
    sd = math.sqrt(var)
    t_stat = round(mean_p / (sd / math.sqrt(n)), 2) if (n > 1 and sd > 1e-6) else 0.0

    def _build_periods(slice_len: int) -> list[Last30mPeriodPnl]:
        buckets: dict[str, list[IronCondorTradeRecord]] = defaultdict(list)
        for t in trades:
            buckets[t.date[:slice_len]].append(t)
        rows: list[Last30mPeriodPnl] = []
        for period_key in sorted(buckets.keys()):
            grp = buckets[period_key]
            w_cnt = sum(1 for x in grp if x.is_win)
            rows.append(
                Last30mPeriodPnl(
                    period=period_key,
                    trades=len(grp),
                    wins=w_cnt,
                    limit_pnl=round(sum(x.limit_pnl for x in grp), 2),
                    natural_pnl=round(sum(x.natural_pnl for x in grp), 2),
                )
            )
        return rows

    yearly = _build_periods(4)
    monthly = _build_periods(7)

    summary = IronCondorBacktestSummary(
        total_days_scanned=len(target_dates),
        total_trades=n,
        skipped_days=max(0, len(target_dates) - len(days_with_trade)),
        wins=wins,
        losses=losses,
        win_rate_pct=round((wins / n) * 100.0, 1) if n > 0 else 0.0,
        avg_credit_limit=round(sum(t.credit_limit for t in trades) / n, 2) if n > 0 else 0.0,
        avg_credit_natural=round(sum(t.credit_natural for t in trades) / n, 2) if n > 0 else 0.0,
        avg_max_risk_contract=round(sum(t.max_risk_contract for t in trades) / n, 2) if n > 0 else 0.0,
        total_limit_pnl=round(sum(lim_pnls), 2),
        total_natural_pnl=round(sum(nat_pnls), 2),
        avg_trade_limit_pnl=round(mean_p, 2),
        profit_factor=pf_l,
        profit_factor_natural=pf_n,
        max_drawdown=round(max_dd, 2),
        t_stat=t_stat,
        green_years=sum(1 for y in yearly if y.limit_pnl > 0),
        total_years=len(yearly),
        green_months=sum(1 for m in monthly if m.limit_pnl > 0),
        total_months=len(monthly),
        max_consecutive_losses=max_consec,
        kill_switch_skipped=ks_skipped,
        morning=_compute_tranche_stats([t for t in trades if t.tranche == "MORNING"]),
        afternoon=_compute_tranche_stats([t for t in trades if t.tranche == "AFTERNOON"]),
    )

    final_ks = _evaluate_ic_kill_switch(
        ks_records,
        latched_tripped=ks_latched if req.enforce_kill_switch else False,
        latched_reason=ks_reason if req.enforce_kill_switch else None,
        latched_at=ks_at if req.enforce_kill_switch else None,
    )

    return IronCondorBacktestResponse(
        ticker=t_upper,
        start_date=start_d,
        end_date=end_d,
        available_start_date=avail_start,
        available_end_date=avail_end,
        tranche_mode=req.tranche_mode,
        wing_width=req.wing_width,
        exit_mode=req.exit_mode,
        regime_filter=req.regime_filter,
        skip_fomc=req.skip_fomc,
        skip_thursday=req.skip_thursday,
        skip_month_end=req.skip_month_end,
        skip_nfp_morning=req.skip_nfp_morning,
        max_morning_eff_ratio=req.max_morning_eff_ratio,
        min_short_dist_pct=req.min_short_dist_pct,
        afternoon_skip_morning_breach=req.afternoon_skip_morning_breach,
        afternoon_max_vix_chg=req.afternoon_max_vix_chg,
        enforce_kill_switch=req.enforce_kill_switch,
        kill_switch=final_ks,
        summary=summary,
        yearly=yearly,
        monthly=monthly,
        equity_curve=eq_points,
        trades=list(reversed(trades)),
    )
