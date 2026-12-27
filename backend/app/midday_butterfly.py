from __future__ import annotations

import json
import math
import pickle
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

import polars as pl

from app.last30m import (
    DEFAULT_FEE_PER_LEG,
    _compute_gex_fast,
    _extract_0dte_chain_dict,
    _fmt_gex,
    _parse_cst_mins,
)
from app.models import (
    AlertEvent,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    MiddayButterflyBacktestRequest,
    MiddayButterflyBacktestResponse,
    MiddayButterflyBacktestSummary,
    MiddayButterflyCandidate,
    MiddayButterflyKillSwitchState,
    MiddayButterflyLiveResponse,
    MiddayButterflySimFrame,
    MiddayButterflySimPositionState,
    MiddayButterflySimRequest,
    MiddayButterflySimResponse,
    MiddayButterflyTradeRecord,
    RawMarketSnapshot,
)
from app.quant_engine import compute_gex_metrics
from app.strategy import is_month_end_trading_date

CENTRAL_TZ = ZoneInfo("America/Chicago")

# Strictly enforced Midday Butterfly production playbook (CST / America/Chicago)
BUTTERFLY_STRICT_WING_WIDTH = 20.0
BUTTERFLY_STRICT_ENTRY_TIME_CST = "12:00"
BUTTERFLY_MIN_POS_GEX = 1_000_000_000.0           # +$1.0B minimum dealer gamma pin buffer (avoids $0–$1B knife-edge flips)
BUTTERFLY_EXTENDED_HOD_MIN_POS = 0.85             # Top 15% of 08:30–entry morning high-low range
BUTTERFLY_EXTENDED_HOD_MIN_RANGE_PCT = 0.70       # Morning high-low expansion > 0.70% of session open
BUTTERFLY_MAX_WING_SMILE_IV_PTS = 2.0             # Pack M3: max (Wing IV - ATM Body IV) in vol pts (blocks fat-tail kurtosis pricing)
BUTTERFLY_LOW_VIX_HOD_MAX_VIX = 14.0              # Pack M3: low-vol ceiling where thin credits lose HOD cushion
BUTTERFLY_LOW_VIX_HOD_MIN_POS = 0.75              # Pack M3: top 25% of morning range under low VIX (<14)
BUTTERFLY_OVERBOUGHT_EXT50_PCT = 3.0              # Pack M3+: causal prior-close extension > +3.0% above 50-DMA
BUTTERFLY_OVERBOUGHT_MAX_VIX = 15.0               # Pack M3+: complacent low-VIX ceiling (<15.0) paired with >+3% 50-DMA
BUTTERFLY_SMA50_WINDOW = 50
BUTTERFLY_SMA50_MIN_WARMUP = 10
BUTTERFLY_WINDOW_START_SECS = 12 * 3600           # 12:00:00 CST inclusive
BUTTERFLY_HARD_CUTOFF_SECS = 12 * 3600 + 15 * 60  # 12:15:00 CST exclusive -> 12:00:00–12:14:59 CST
BUTTERFLY_SETTLE_SECS = 15 * 3600                 # 15:00:00 CST European cash settlement
# Absolute allowed Research Mode entry bounds (never enter before 11:45 AM or after 12:45 PM CST)
BUTTERFLY_ALLOWED_MIN_MINS = 11 * 60 + 45         # 11:45 CST (705)
BUTTERFLY_ALLOWED_MAX_MINS = 12 * 60 + 45         # 12:45 CST (765)

# Exact Calibrated Rolling 10-Trade Edge-Decay Kill Switch (< -$1,800 OR < 40% WR, min 4 trades)
MB_KS_WINDOW_SIZE = 10
MB_KS_MIN_TRADES = 4
MB_KS_MIN_PNL = -1800.0
MB_KS_MIN_WR = 40.0

ButterflyWindowPhase = Literal["PRE_WINDOW", "ENTRY_WINDOW", "PAST_CUTOFF"]


def _evaluate_mb_kill_switch(
    records: list[dict[str, Any]],
    latched_tripped: bool = False,
    latched_reason: Optional[str] = None,
    latched_at: Optional[str] = None,
    updated_at: Optional[str] = None,
) -> MiddayButterflyKillSwitchState:
    win_recs = records[-MB_KS_WINDOW_SIZE:]
    n = len(win_recs)
    roll_pnl = round(sum(float(r.get("limit_pnl", 0.0)) for r in win_recs), 2)
    wins = sum(1 for r in win_recs if bool(r.get("is_win", False)))
    roll_wr = round((wins / n) * 100.0, 1) if n > 0 else 0.0
    last_d = str(win_recs[-1].get("date")) if n > 0 and win_recs[-1].get("date") else None

    breaches: list[str] = []
    if n >= MB_KS_MIN_TRADES:
        if roll_pnl < MB_KS_MIN_PNL:
            breaches.append(f"Rolling {n}t PnL ${roll_pnl:+,.0f} < -${abs(MB_KS_MIN_PNL):,.0f}")
        if roll_wr < MB_KS_MIN_WR:
            breaches.append(f"Rolling {n}t WR {roll_wr:.1f}% < {MB_KS_MIN_WR:.0f}%")

    tripped = bool(breaches) or latched_tripped
    reason = " · ".join(breaches) if breaches else latched_reason
    return MiddayButterflyKillSwitchState(
        status="STAND_DOWN" if tripped else "ARMED",
        window_size=MB_KS_WINDOW_SIZE,
        min_trades_to_trip=MB_KS_MIN_TRADES,
        trades_in_window=n,
        rolling_limit_pnl=roll_pnl,
        rolling_win_rate_pct=roll_wr,
        min_pnl_threshold_usd=MB_KS_MIN_PNL,
        min_wr_threshold_pct=MB_KS_MIN_WR,
        tripped_reason=reason if tripped else None,
        tripped_at=latched_at if tripped else None,
        last_trade_date=last_d,
        updated_at=updated_at,
    )


class MiddayButterflyKillSwitchManager:
    """Thread-safe persisted Rolling 10-Trade Edge-Decay Kill Switch for Midday Butterfly."""

    def __init__(self, state_path: Path) -> None:
        self._path = state_path
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []
        self._latched: bool = False
        self._reason: Optional[str] = None
        self._tripped_at: Optional[str] = None
        self._updated_at: Optional[str] = None
        self._load()

    def _load(self) -> None:
        if self._path.exists():
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    recs = raw.get("records")
                    if isinstance(recs, list):
                        self._records = recs
                    self._latched = bool(raw.get("latched", False))
                    self._reason = raw.get("reason")
                    self._tripped_at = raw.get("tripped_at")
                    self._updated_at = raw.get("updated_at")
            except Exception:
                pass

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "records": self._records,
                "latched": self._latched,
                "reason": self._reason,
                "tripped_at": self._tripped_at,
                "updated_at": self._updated_at,
            }
            self._path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    def seed_from_backtest(self, cache_dir: Path, ticker: str = "SPX") -> None:
        try:
            res = run_midday_butterfly_backtest(
                MiddayButterflyBacktestRequest(ticker=ticker, enforce_kill_switch=False),
                cache_dir,
            )
        except Exception:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            existing_dates = {str(r.get("date")) for r in self._records}
            added = False
            for t in res.trades:
                if t.date not in existing_dates:
                    self._records.append({"date": t.date, "limit_pnl": round(t.limit_pnl, 2), "is_win": bool(t.is_win)})
                    existing_dates.add(t.date)
                    added = True
            if added:
                self._records.sort(key=lambda r: str(r.get("date", "")))
                self._records = self._records[-25:]
                st = _evaluate_mb_kill_switch(self._records)
                if st.status == "STAND_DOWN" and not self._latched:
                    self._latched = True
                    self._reason = st.tripped_reason
                    self._tripped_at = now_iso
                self._updated_at = now_iso
                self._save()

    def get_state(self) -> MiddayButterflyKillSwitchState:
        with self._lock:
            return _evaluate_mb_kill_switch(
                self._records,
                latched_tripped=self._latched,
                latched_reason=self._reason,
                latched_at=self._tripped_at,
                updated_at=self._updated_at,
            )

    def is_blocked(self) -> tuple[bool, Optional[str]]:
        st = self.get_state()
        return (st.status == "STAND_DOWN", st.tripped_reason)

    def record_settled_trade(
        self,
        session_date: str,
        limit_pnl: float,
        is_win: Optional[bool] = None,
    ) -> MiddayButterflyKillSwitchState:
        w = (limit_pnl > 0.0) if is_win is None else bool(is_win)
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            recs = [r for r in self._records if str(r.get("date")) != session_date]
            recs.append({"date": session_date, "limit_pnl": round(float(limit_pnl), 2), "is_win": w})
            recs.sort(key=lambda r: str(r.get("date", "")))
            self._records = recs[-25:]
            st = _evaluate_mb_kill_switch(self._records)
            if st.status == "STAND_DOWN":
                self._latched = True
                self._reason = st.tripped_reason
                self._tripped_at = self._tripped_at or now_iso
            self._updated_at = now_iso
            self._save()
        return self.get_state()

    def rearm(self) -> MiddayButterflyKillSwitchState:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._latched = False
            self._reason = None
            self._tripped_at = None
            st = _evaluate_mb_kill_switch(self._records)
            if st.status == "STAND_DOWN":
                self._records = []
            self._updated_at = now_iso
            self._save()
        return self.get_state()


def is_wednesday_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso (YYYY-MM-DD) falls on a Wednesday."""
    try:
        return date.fromisoformat(trade_date_iso.strip()[:10]).weekday() == 2
    except ValueError:
        return False


def is_thursday_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso (YYYY-MM-DD) falls on a Thursday."""
    try:
        return date.fromisoformat(trade_date_iso.strip()[:10]).weekday() == 3
    except ValueError:
        return False


def _norm_iv_pct(v: Any) -> float:
    """Normalize an option IV reading to positive volatility percentage points (e.g. 0.165 -> 16.5)."""
    if v is None:
        return 0.0
    try:
        vf = float(v)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(vf) or vf <= 0.0:
        return 0.0
    return vf if vf > 3.0 else vf * 100.0


def _extract_0dte_metrics_from_df(
    chain_df: pl.DataFrame,
    spot: float,
) -> tuple[float, Optional[float], Optional[float], dict[str, dict[float, float]]]:
    """Extract same-day 0DTE (net_gex_0dte, call_wall_0dte, put_wall_0dte, z_iv) identically to Parquet cache."""
    empty_iv: dict[str, dict[float, float]] = {"C": {}, "P": {}}
    if chain_df.is_empty() or spot <= 0.0:
        return 0.0, None, None, empty_iv
    min_exp = str(chain_df.select(pl.col("expiration").min()).item())
    zero_df = chain_df.filter(pl.col("expiration") == min_exp)
    if zero_df.is_empty():
        return 0.0, None, None, empty_iv

    has_iv = "iv" in zero_df.columns
    cols = ["strike", "right", "bid", "ask", "mid", "delta", "gamma", "open_interest"] + (["iv"] if has_iv else [])
    z0_tuples: list[tuple[float, str, float, float, float, float, float, float]] = []
    z_iv: dict[str, dict[float, float]] = {"C": {}, "P": {}}

    for row in zero_df.select(cols).iter_rows():
        if has_iv:
            k, r_raw, b, a, m, dl, gm, oi, iv_v = row
        else:
            k, r_raw, b, a, m, dl, gm, oi = row
            iv_v = None
        r = str(r_raw).upper()[:1]
        if r not in ("C", "P"):
            continue
        kf = round(float(k), 2)
        bf = float(b) if (b is not None and math.isfinite(b)) else 0.0
        af = float(a) if (a is not None and math.isfinite(a)) else 0.0
        mf = float(m) if (m is not None and math.isfinite(m) and m > 0.0) else 0.5 * (bf + af)
        dlf = float(dl) if (dl is not None and math.isfinite(dl)) else 0.0
        gmf = float(gm) if (gm is not None and math.isfinite(gm)) else 0.0
        oif = float(oi) if (oi is not None and math.isfinite(oi)) else 0.0
        z0_tuples.append((kf, r, bf, af, mf, dlf, gmf, oif))
        if has_iv:
            iv_pct = _norm_iv_pct(iv_v)
            if iv_pct > 0.0:
                z_iv[r][kf] = iv_pct

    if not z0_tuples:
        return 0.0, None, None, z_iv
    gex_0, cw_0, pw_0, _, _ = _compute_gex_fast(z0_tuples, spot)
    return round(gex_0, 2), round(cw_0, 2), round(pw_0, 2), z_iv


def compute_butterfly_wing_smile_iv(
    cand: Optional[MiddayButterflyCandidate],
    z_iv: Optional[dict[str, dict[float, float]]],
) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """Compute (atm_body_iv_pct, wing_iv_pct, wing_smile_iv_pts = wing_iv - body_iv) for a 4-leg butterfly."""
    if cand is None or not z_iv:
        return None, None, None
    cs = z_iv.get("C") or {}
    ps = z_iv.get("P") or {}
    sc_iv = _norm_iv_pct(cs.get(cand.center_strike))
    sp_iv = _norm_iv_pct(ps.get(cand.center_strike))
    lc_iv = _norm_iv_pct(cs.get(cand.long_call_strike))
    lp_iv = _norm_iv_pct(ps.get(cand.long_put_strike))
    atm_iv = round(0.5 * (sc_iv + sp_iv), 2) if (sc_iv > 0.0 and sp_iv > 0.0) else None
    wing_iv = round(0.5 * (lc_iv + lp_iv), 2) if (lc_iv > 0.0 and lp_iv > 0.0) else None
    wing_smile = round(wing_iv - atm_iv, 2) if (atm_iv is not None and wing_iv is not None) else None
    return atm_iv, wing_iv, wing_smile


def compute_morning_range_metrics(
    *,
    morning_open: float,
    morning_high: float,
    morning_low: float,
    spot: float,
) -> tuple[Optional[float], Optional[float]]:
    """Compute causal (morning_range_pct, pos_in_morning_range) from session open/high/low and current spot."""
    if morning_open <= 0.0 or morning_high <= 0.0 or morning_low <= 0.0 or spot <= 0.0:
        return None, None
    hi = max(morning_high, spot)
    lo = min(morning_low, spot)
    rng = max(0.0, hi - lo)
    rng_pct = round(100.0 * rng / morning_open, 3)
    pos = round(max(0.0, min(1.0, (spot - lo) / rng)), 3) if rng > 1e-6 else 0.5
    return rng_pct, pos


def _read_live_ticks_morning_range(
    ticker: str,
    session_date: str,
    live_ticks_dir: Path,
    *,
    max_epoch: Optional[int] = None,
    current_spot: float = 0.0,
) -> tuple[Optional[float], Optional[float]]:
    """Compute causal morning range metrics from recorded live ticks JSONL up to max_epoch."""
    t_file = live_ticks_dir / f"{ticker.upper()}_{session_date}_ticks.jsonl"
    if not t_file.exists():
        return None, None
    first_spot = 0.0
    morn_hi = 0.0
    morn_lo = 1e18
    try:
        with t_file.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                obj = json.loads(line)
                ep = int(obj["epoch"])
                if max_epoch is not None and ep > max_epoch:
                    continue
                sp = float(obj["spot"])
                if sp <= 0.0:
                    continue
                if first_spot <= 0.0:
                    first_spot = sp
                if sp > morn_hi:
                    morn_hi = sp
                if sp < morn_lo:
                    morn_lo = sp
    except (OSError, KeyError, ValueError, TypeError, json.JSONDecodeError):
        return None, None
    if first_spot <= 0.0 or morn_hi <= 0.0 or morn_lo >= 1e17:
        return None, None
    ref_spot = current_spot if current_spot > 0.0 else first_spot
    return compute_morning_range_metrics(
        morning_open=first_spot,
        morning_high=morn_hi,
        morning_low=morn_lo,
        spot=ref_spot,
    )


def get_butterfly_window_phase(dt_cst: datetime) -> ButterflyWindowPhase:
    """Classify a CST timestamp into PRE_WINDOW (<12:00), ENTRY_WINDOW (12:00:00–12:14:59), or PAST_CUTOFF (12:15:00+)."""
    cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second
    if cur_secs < BUTTERFLY_WINDOW_START_SECS:
        return "PRE_WINDOW"
    if cur_secs < BUTTERFLY_HARD_CUTOFF_SECS:
        return "ENTRY_WINDOW"
    return "PAST_CUTOFF"


_MB_EXT50_LOCK = threading.Lock()
_MB_EXT50_SERIES_CACHE: dict[tuple[str, str, int, str], tuple[list[str], list[float]]] = {}
_MB_EXT50_MAP_CACHE: dict[tuple[str, str, int, str], dict[str, tuple[float, float, float]]] = {}


def _load_mb_daily_closes(cache_dir: Path, ticker: str = "SPX") -> tuple[list[str], list[float]]:
    if not cache_dir or not cache_dir.exists():
        return [], []
    t_up = ticker.strip().upper() or "SPX"
    folders = sorted(cache_dir.glob(f"{t_up}_*_1m"))
    if not folders:
        return [], []
    sig = (t_up, str(cache_dir.resolve()), len(folders), folders[-1].name)
    with _MB_EXT50_LOCK:
        cached = _MB_EXT50_SERIES_CACHE.get(sig)
        if cached is not None:
            return cached

    daily_close: dict[str, float] = {}
    for folder in folders:
        parts = folder.name.split("_")
        if len(parts) != 3 or len(parts[1]) != 10:
            continue
        bp = folder / "bars.parquet"
        if not bp.exists():
            continue
        try:
            bdf = pl.read_parquet(bp, columns=["bar_epoch", "close"]).sort("bar_epoch")
            if len(bdf) > 0:
                daily_close[parts[1]] = float(bdf["close"][-1])
        except Exception:
            continue

    s_dates = sorted(daily_close.keys())
    closes = [daily_close[d] for d in s_dates]
    with _MB_EXT50_LOCK:
        _MB_EXT50_SERIES_CACHE[sig] = (s_dates, closes)
    return s_dates, closes


def _compute_mb_ext50_map(cache_dir: Path, ticker: str = "SPX") -> dict[str, tuple[float, float, float]]:
    """Strictly causal map: date -> (prev_day_close, sma50, ext_above_50dma_pct)."""
    if not cache_dir or not cache_dir.exists():
        return {}
    t_up = ticker.strip().upper() or "SPX"
    folders = sorted(cache_dir.glob(f"{t_up}_*_1m"))
    if not folders:
        return {}
    sig = (t_up, str(cache_dir.resolve()), len(folders), folders[-1].name)
    with _MB_EXT50_LOCK:
        cached = _MB_EXT50_MAP_CACHE.get(sig)
        if cached is not None:
            return cached

    s_dates, closes = _load_mb_daily_closes(cache_dir, t_up)
    out: dict[str, tuple[float, float, float]] = {}
    for i, ds in enumerate(s_dates):
        if i >= BUTTERFLY_SMA50_WINDOW:
            prev_c = closes[i - 1]
            sma50 = sum(closes[i - BUTTERFLY_SMA50_WINDOW : i]) / BUTTERFLY_SMA50_WINDOW
            ext = ((prev_c - sma50) / sma50 * 100.0) if sma50 > 0.0 else 0.0
            out[ds] = (round(prev_c, 2), round(sma50, 2), round(ext, 3))
        elif i >= BUTTERFLY_SMA50_MIN_WARMUP:
            prev_c = closes[i - 1]
            sma50 = sum(closes[:i]) / i
            ext = ((prev_c - sma50) / sma50 * 100.0) if sma50 > 0.0 else 0.0
            out[ds] = (round(prev_c, 2), round(sma50, 2), round(ext, 3))

    with _MB_EXT50_LOCK:
        _MB_EXT50_MAP_CACHE[sig] = out
    return out


def get_live_mb_ext50_pct(
    ticker: str,
    session_date: str,
    cache_dir: Optional[Path],
) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """Strictly causal (prev_day_close, sma50, ext_above_50dma_pct) for live/sim session_date."""
    if cache_dir is None or not cache_dir.exists():
        return (None, None, None)
    t_up = ticker.strip().upper() or "SPX"
    emap = _compute_mb_ext50_map(cache_dir, t_up)
    if session_date in emap:
        return emap[session_date]
    s_dates, closes = _load_mb_daily_closes(cache_dir, t_up)
    prior_closes = [c for d, c in zip(s_dates, closes) if d < session_date]
    n_prior = len(prior_closes)
    if n_prior >= BUTTERFLY_SMA50_WINDOW:
        prev_c = prior_closes[-1]
        sma50 = sum(prior_closes[-BUTTERFLY_SMA50_WINDOW:]) / BUTTERFLY_SMA50_WINDOW
        ext = ((prev_c - sma50) / sma50 * 100.0) if sma50 > 0.0 else 0.0
        return (round(prev_c, 2), round(sma50, 2), round(ext, 3))
    if n_prior >= BUTTERFLY_SMA50_MIN_WARMUP:
        prev_c = prior_closes[-1]
        sma50 = sum(prior_closes) / n_prior
        ext = ((prev_c - sma50) / sma50 * 100.0) if sma50 > 0.0 else 0.0
        return (round(prev_c, 2), round(sma50, 2), round(ext, 3))
    return (None, None, None)


def evaluate_midday_butterfly_gates(
    *,
    net_gex: float,
    vix: float,
    vix1d: float,
    session_date: Optional[str] = None,
    spot: Optional[float] = None,
    call_wall_0dte: Optional[float] = None,
    put_wall_0dte: Optional[float] = None,
    wing_smile_iv_pts: Optional[float] = None,
    morning_range_pct: Optional[float] = None,
    pos_in_morning_range: Optional[float] = None,
    ext_above_50dma_pct: Optional[float] = None,
    require_pos_gex: bool = True,
    require_contango: bool = True,
    skip_wednesday: bool = True,
    skip_thursday: bool = True,
    skip_month_end: bool = True,
    skip_extended_hod_rally: bool = True,
    require_inside_0dte_walls: bool = True,
    skip_steep_wing_smile: bool = True,
    skip_low_vix_hod_creep: bool = True,
    skip_overbought_low_vix: bool = True,
) -> dict[str, bool]:
    """Single-source-of-truth Midday Butterfly Pack M3 structural gate evaluator shared by Live, Historical, and Simulated."""
    is_pos_gex = net_gex >= BUTTERFLY_MIN_POS_GEX
    is_contango = vix1d < vix
    is_wed = is_wednesday_date(session_date) if session_date else False
    is_thu = is_thursday_date(session_date) if session_date else False
    is_me = is_month_end_trading_date(session_date) if session_date else False

    has_0dte_walls = (
        spot is not None
        and spot > 0.0
        and call_wall_0dte is not None
        and put_wall_0dte is not None
        and call_wall_0dte > 0.0
        and put_wall_0dte > 0.0
    )
    spot_r = round(float(spot), 2) if (spot is not None and spot > 0.0) else 0.0
    is_inside_0dte_walls = (
        (put_wall_0dte <= spot_r <= call_wall_0dte)  # type: ignore[operator]
        if has_0dte_walls
        else True
    )
    is_steep_wing_smile = (
        wing_smile_iv_pts is not None
        and wing_smile_iv_pts > BUTTERFLY_MAX_WING_SMILE_IV_PTS
    )
    is_ext_hod = (
        morning_range_pct is not None
        and pos_in_morning_range is not None
        and pos_in_morning_range > BUTTERFLY_EXTENDED_HOD_MIN_POS
        and morning_range_pct > BUTTERFLY_EXTENDED_HOD_MIN_RANGE_PCT
    )
    is_low_vix_hod = (
        vix > 0.0
        and vix < BUTTERFLY_LOW_VIX_HOD_MAX_VIX
        and pos_in_morning_range is not None
        and pos_in_morning_range > BUTTERFLY_LOW_VIX_HOD_MIN_POS
    )
    is_overbought_low_vix = (
        ext_above_50dma_pct is not None
        and ext_above_50dma_pct > BUTTERFLY_OVERBOUGHT_EXT50_PCT
        and vix > 0.0
        and vix < BUTTERFLY_OVERBOUGHT_MAX_VIX
    )

    gex_ok = is_pos_gex or (not require_pos_gex)
    contango_ok = is_contango or (not require_contango)
    wed_ok = (not is_wed) or (not skip_wednesday)
    thu_ok = (not is_thu) or (not skip_thursday)
    me_ok = (not is_me) or (not skip_month_end)
    walls_0dte_ok = is_inside_0dte_walls or (not require_inside_0dte_walls)
    wing_smile_ok = (not is_steep_wing_smile) or (not skip_steep_wing_smile)
    ext_hod_ok = (not is_ext_hod) or (not skip_extended_hod_rally)
    low_vix_hod_ok = (not is_low_vix_hod) or (not skip_low_vix_hod_creep)
    overbought_low_vix_ok = (not is_overbought_low_vix) or (not skip_overbought_low_vix)
    calendar_ok = wed_ok and thu_ok and me_ok
    hod_ok = ext_hod_ok and low_vix_hod_ok
    return {
        "is_pos_gex": is_pos_gex,
        "is_contango": is_contango,
        "is_wednesday": is_wed,
        "is_thursday": is_thu,
        "is_month_end": is_me,
        "is_inside_0dte_walls": is_inside_0dte_walls,
        "is_steep_wing_smile": is_steep_wing_smile,
        "is_extended_hod_rally": is_ext_hod,
        "is_low_vix_hod_creep": is_low_vix_hod,
        "is_overbought_low_vix": is_overbought_low_vix,
        "gex_ok": gex_ok,
        "contango_ok": contango_ok,
        "wed_ok": wed_ok,
        "thu_ok": thu_ok,
        "me_ok": me_ok,
        "calendar_ok": calendar_ok,
        "walls_0dte_ok": walls_0dte_ok,
        "wing_smile_ok": wing_smile_ok,
        "ext_hod_ok": ext_hod_ok,
        "low_vix_hod_ok": low_vix_hod_ok,
        "overbought_low_vix_ok": overbought_low_vix_ok,
        "hod_ok": hod_ok,
        "structural_ok": (
            gex_ok
            and contango_ok
            and calendar_ok
            and walls_0dte_ok
            and wing_smile_ok
            and hod_ok
            and overbought_low_vix_ok
        ),
    }


def _build_pack_m3_gate_items(
    *,
    gates_eval: dict[str, bool],
    spot: float,
    vix: float,
    call_wall_0dte: Optional[float],
    put_wall_0dte: Optional[float],
    wing_smile_iv_pts: Optional[float],
    morning_range_pct: Optional[float],
    pos_in_morning_range: Optional[float],
    skip_wednesday: bool,
    skip_thursday: bool,
    skip_month_end: bool,
    skip_extended_hod_rally: bool,
    require_inside_0dte_walls: bool,
    skip_steep_wing_smile: bool,
    skip_low_vix_hod_creep: bool,
    ext_above_50dma_pct: Optional[float] = None,
    skip_overbought_low_vix: bool = True,
) -> tuple[Last30mGateItem, Last30mGateItem, Last30mGateItem, Last30mGateItem, Last30mGateItem]:
    """Build Pack M3 gate items: 0DTE Pin Corridor, Wing Smile Guard, Calendar Guard, and Morning HOD/Low-VIX Guard."""
    # 1. 0DTE Pin Corridor (PW0 <= Spot <= CW0)
    walls_ok = gates_eval["walls_0dte_ok"]
    in_walls = gates_eval["is_inside_0dte_walls"]
    if call_wall_0dte is not None and put_wall_0dte is not None and call_wall_0dte > 0 and put_wall_0dte > 0:
        if call_wall_0dte < put_wall_0dte:
            w_val = f"INVERTED (CW0 {call_wall_0dte:.0f} < PW0 {put_wall_0dte:.0f})"
        elif in_walls:
            w_val = f"PW0 {put_wall_0dte:.0f} ≤ {spot:.1f} ≤ CW0 {call_wall_0dte:.0f}"
        elif spot > call_wall_0dte:
            w_val = f"ABOVE CW0 ({spot:.1f} > {call_wall_0dte:.0f})"
        else:
            w_val = f"BELOW PW0 ({spot:.1f} < {put_wall_0dte:.0f})"
    else:
        w_val = "0DTE walls unavailable"

    if not require_inside_0dte_walls:
        w_detail = "0DTE Pin Corridor guard disabled in research mode."
    elif in_walls:
        w_detail = "SPX is pinned inside today's same-day 0DTE [Put Wall, Call Wall] corridor — genuine 0DTE dealer pin active."
    else:
        w_detail = (
            "0DTE PHANTOM PIN: SPX has already broken outside today's 0DTE [Put Wall, Call Wall] corridor "
            "(or 0DTE walls are inverted) — stands down to avoid unpinned afternoon breakouts."
        )

    g_walls0 = Last30mGateItem(
        key="walls_0dte",
        label="0DTE Pin Corridor (PW0 ≤ Spot ≤ CW0)",
        status="PASS" if walls_ok else "FAIL",
        value=w_val,
        detail=w_detail,
    )

    # 2. Butterfly Wing Smile Guard (Wing IV - Body IV <= +2.0 vol pts)
    smile_ok = gates_eval["wing_smile_ok"]
    steep_smile = gates_eval["is_steep_wing_smile"]
    if wing_smile_iv_pts is not None:
        s_val = (
            f"{wing_smile_iv_pts:+.2f}v (> +{BUTTERFLY_MAX_WING_SMILE_IV_PTS:.1f}v)"
            if steep_smile
            else f"{wing_smile_iv_pts:+.2f}v (≤ +{BUTTERFLY_MAX_WING_SMILE_IV_PTS:.1f}v)"
        )
    else:
        s_val = "N/A (no IV quote)"

    if not skip_steep_wing_smile:
        s_detail = "Wing Smile kurtosis guard disabled in research mode."
    elif steep_smile:
        s_detail = (
            f"STEEP WING SMILE ({wing_smile_iv_pts:+.2f}v > +{BUTTERFLY_MAX_WING_SMILE_IV_PTS:.1f}v): "
            "Institutions are bidding up 20-pt wings for fat-tail breakout risk — stands down."
        )
    else:
        s_detail = "Balanced 20-pt wing-to-body IV smile — no fat-tail breakout kurtosis surcharge detected."

    g_smile = Last30mGateItem(
        key="wing_smile",
        label=f"Wing Smile Guard (≤ +{BUTTERFLY_MAX_WING_SMILE_IV_PTS:.1f}v)",
        status="PASS" if smile_ok else "FAIL",
        value=s_val,
        detail=s_detail,
    )

    # 3. Calendar Guard (Skip Wed, Thu & Month-End)
    is_wed = gates_eval["is_wednesday"]
    is_thu = gates_eval["is_thursday"]
    is_me = gates_eval["is_month_end"]
    cal_ok = gates_eval["calendar_ok"]
    blocked_tags: list[str] = []
    if is_wed and skip_wednesday:
        blocked_tags.append("Wednesday")
    if is_thu and skip_thursday:
        blocked_tags.append("Thursday")
    if is_me and skip_month_end:
        blocked_tags.append("Month-End")

    g_cal = Last30mGateItem(
        key="calendar",
        label="Calendar Guard (Skip Wed, Thu & Month-End)",
        status="PASS" if cal_ok else "FAIL",
        value="CLEAR" if cal_ok else f"BLOCKED ({' + '.join(blocked_tags)})",
        detail=(
            "Mon/Tue/Fri non-Month-End session — avoids Wed/Thu 12:00 CST Treasury auctions, FOMC/Post-FOMC repricing, and month-end drift."
            if cal_ok
            else f"Standing down on {' + '.join(blocked_tags)}: 12:00 CST macro auctions, Post-FOMC repricing, or month-end rebalancing historically degrades ATM pins."
        ),
    )

    # 4. Morning HOD & Low-VIX Creep Guard
    hod_ok = gates_eval["hod_ok"]
    is_ext_hod = gates_eval["is_extended_hod_rally"]
    is_low_vix_hod = gates_eval["is_low_vix_hod_creep"]
    if morning_range_pct is not None and pos_in_morning_range is not None:
        hod_val = f"Pos {pos_in_morning_range * 100:.0f}% · Rng {morning_range_pct:.2f}% · VIX {vix:.1f}"
    else:
        hod_val = "Pending morning OHLC"

    if not skip_extended_hod_rally and not skip_low_vix_hod_creep:
        hod_detail = "Morning HOD & Low-VIX Creep guards disabled in research mode."
    elif is_ext_hod and skip_extended_hod_rally:
        hod_detail = (
            f"EXTENDED HOD RALLY: Spot at {pos_in_morning_range * 100:.0f}% of morning range (>85%) "
            f"after a {morning_range_pct:.2f}% morning expansion (>0.70%) — stands down to avoid midday bull-trap reversals / squeezes."
            if (morning_range_pct is not None and pos_in_morning_range is not None)
            else "Blocked by Extended HOD Rally guard."
        )
    elif is_low_vix_hod and skip_low_vix_hod_creep:
        hod_detail = (
            f"LOW-VIX HOD CREEP: VIX {vix:.1f} (<14.0) with Spot at {pos_in_morning_range * 100:.0f}% of morning range (>75%) — "
            "thin 20-wide credit cannot absorb slow low-vol upside drift; stands down."
            if pos_in_morning_range is not None
            else "Blocked by Low-VIX HOD Creep guard."
        )
    else:
        hod_detail = (
            "Morning structure is contained (not Extended HOD >85%/>0.70% and not Low-VIX <14 HOD >75%) — safe for midday ATM pin."
        )

    g_hod = Last30mGateItem(
        key="extended_hod",
        label="Morning HOD & Low-VIX Creep Guard",
        status="PASS" if hod_ok else "FAIL",
        value=hod_val,
        detail=hod_detail,
    )

    # 5. Overbought Low-Vol Melt-Up Guard (Prior Close > +3.0% above 50-DMA AND VIX < 15.0)
    ob_lv_ok = gates_eval["overbought_low_vix_ok"]
    is_ob_lv = gates_eval["is_overbought_low_vix"]
    if ext_above_50dma_pct is not None:
        ob_val = f"Ext50 {ext_above_50dma_pct:+.1f}% · VIX {vix:.1f}"
    else:
        ob_val = f"Warmup (<10d cache) · VIX {vix:.1f}"

    if not skip_overbought_low_vix:
        ob_detail = "Overbought Low-Vol melt-up guard disabled in research mode."
    elif is_ob_lv:
        ob_detail = (
            f"OVERBOUGHT LOW-VOL MELT-UP (Ext50 {ext_above_50dma_pct:+.1f}% > +{BUTTERFLY_OVERBOUGHT_EXT50_PCT:.0f}% & "
            f"VIX {vix:.1f} < {BUTTERFLY_OVERBOUGHT_MAX_VIX:.0f}): thin butterfly credits + fragile overextended afternoon air-pockets "
            "(5Y dropped PF 1.03, +$8/t) — stands down."
            if ext_above_50dma_pct is not None
            else "Blocked by Overbought Low-Vol Melt-Up guard."
        )
    else:
        ob_detail = (
            f"Not in complacent overbought melt-up (requires Ext50 ≤ +{BUTTERFLY_OVERBOUGHT_EXT50_PCT:.0f}% or VIX ≥ {BUTTERFLY_OVERBOUGHT_MAX_VIX:.0f}) — safe for ATM pin."
        )

    g_ob_lv = Last30mGateItem(
        key="overbought_low_vix",
        label=f"Overbought Low-Vol Guard (Ext50 ≤ +{BUTTERFLY_OVERBOUGHT_EXT50_PCT:.0f}% or VIX ≥ {BUTTERFLY_OVERBOUGHT_MAX_VIX:.0f})",
        status="PASS" if ob_lv_ok else "FAIL",
        value=ob_val,
        detail=ob_detail,
    )
    return g_walls0, g_smile, g_cal, g_hod, g_ob_lv


# Compact in-memory cache of per-day 11:45..12:45 CST snapshots: (ticker, date_str, mtime) -> dict or None (half-day sentinel)
_FLY_DAY_CACHE: dict[tuple[str, str, float], Optional[dict[str, Any]]] = {}
_FLY_CACHE_LOCK = threading.Lock()
_FLY_CACHE_SENTINEL = object()


def pick_midday_iron_butterfly(
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    *,
    spot: float,
    expiration: str,
    ticker: str,
    wing_width: float = 20.0,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> Optional[MiddayButterflyCandidate]:
    """Select an ATM 0DTE 4-leg Iron Butterfly centered on the strike nearest spot."""
    cs = z_chain.get("C")
    ps = z_chain.get("P")
    if not cs or not ps or spot <= 0.0:
        return None
    common = [k for k in cs.keys() if k in ps]
    if not common:
        return None

    # Nearest ATM 5-pt strike; on an exact 2.5-pt midpoint tie, round UP to capture POS_GEX + Contango upward drift
    ck = min(common, key=lambda k: (abs(k - spot), -k))
    ck_up = round(ck + wing_width, 2)
    ck_dn = round(ck - wing_width, 2)
    if ck_up not in cs or ck_dn not in ps:
        return None

    sc_b, sc_a, sc_m, _ = cs[ck]
    sp_b, sp_a, sp_m, _ = ps[ck]
    lc_b, lc_a, lc_m, _ = cs[ck_up]
    lp_b, lp_a, lp_m, _ = ps[ck_dn]

    if (
        sc_b < 0.05
        or sp_b < 0.05
        or sc_a < sc_b
        or sp_a < sp_b
        or lc_a < lc_b
        or lp_a < lp_b
    ):
        return None

    cr_mid = round((sc_m + sp_m) - (lc_m + lp_m), 2)
    if cr_mid <= 1.0 or cr_mid >= wing_width * 0.98:
        return None

    sp_cost = (
        max(0.05, sc_a - sc_b)
        + max(0.05, sp_a - sp_b)
        + max(0.05, lc_a - lc_b)
        + max(0.05, lp_a - lp_b)
    )
    cr_lim = round(max(0.10, cr_mid - 0.25 * sp_cost), 2)
    cr_nat = round(max(0.0, (sc_b + sp_b) - (lc_a + lp_a)), 2)

    fees = round(4.0 * fee_per_leg, 2)  # 4 entry legs, $0 exit fee on 15:00 CST European cash settle
    net_cr_ct = round(cr_lim * 100.0 - fees, 2)
    max_risk_ct = round(max(1.0, (wing_width - cr_lim) * 100.0 + fees), 2)
    rtr = round(net_cr_ct / max_risk_ct, 2)
    lo_be = round(ck - cr_lim, 2)
    hi_be = round(ck + cr_lim, 2)
    zone_pts = round(hi_be - lo_be, 2)

    def _fk(v: float) -> str:
        return f"{int(v)}" if float(v).is_integer() else f"{v:.1f}"

    order_text = (
        f"IRON BUTTERFLY 1x {ticker.upper()} {expiration} • "
        f"Buy {_fk(ck_dn)}P / Sell {_fk(ck)}P+C / Buy {_fk(ck_up)}C ({int(wing_width)}w) "
        f"@ ${cr_lim:.2f} Limit Credit (Nat ${cr_nat:.2f}, Risk ${max_risk_ct:.0f}) • "
        f"Hold to 15:00 CST Cash Settle"
    )

    return MiddayButterflyCandidate(
        expiration=expiration,
        center_strike=round(ck, 2),
        long_call_strike=ck_up,
        long_put_strike=ck_dn,
        wing_width=round(wing_width, 2),
        short_call_bid=round(sc_b, 2),
        short_call_ask=round(sc_a, 2),
        short_call_mid=round(sc_m, 2),
        short_put_bid=round(sp_b, 2),
        short_put_ask=round(sp_a, 2),
        short_put_mid=round(sp_m, 2),
        long_call_bid=round(lc_b, 2),
        long_call_ask=round(lc_a, 2),
        long_call_mid=round(lc_m, 2),
        long_put_bid=round(lp_b, 2),
        long_put_ask=round(lp_a, 2),
        long_put_mid=round(lp_m, 2),
        credit_mid=cr_mid,
        credit_limit=cr_lim,
        credit_natural=cr_nat,
        net_credit_contract=net_cr_ct,
        max_risk_contract=max_risk_ct,
        reward_to_risk=rtr,
        lower_breakeven=lo_be,
        upper_breakeven=hi_be,
        profit_zone_pts=zone_pts,
        order_ticket_text=order_text,
    )


def compute_butterfly_settled_pnl(
    cand: MiddayButterflyCandidate,
    settle_spot: float,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> float:
    """Compute exact 15:00 CST European cash-settled P&L (Limit Credit basis, 1 contract)."""
    c_pay = max(0.0, settle_spot - cand.center_strike) - max(0.0, settle_spot - cand.long_call_strike)
    p_pay = max(0.0, cand.center_strike - settle_spot) - max(0.0, cand.long_put_strike - settle_spot)
    payout = round(max(0.0, c_pay + p_pay), 2)
    return round((cand.credit_limit - payout) * 100.0 - 4.0 * fee_per_leg, 2)


def format_midday_butterfly_alert_event(live_res: MiddayButterflyLiveResponse) -> AlertEvent:
    """Build a strict 20-Wide Midday Butterfly AlertEvent (Gmail/Discord/Telegram/SQLite) enforcing the 12:15:00 CST cutoff."""
    rec = live_res.recommendation
    if rec is None:
        raise ValueError("format_midday_butterfly_alert_event requires an actionable candidate")
    if abs(rec.wing_width - BUTTERFLY_STRICT_WING_WIDTH) > 1e-6:
        raise ValueError(f"Midday Butterfly alerts require strictly 20-Wide spreads (got {rec.wing_width}).")
    if live_res.net_gex < BUTTERFLY_MIN_POS_GEX or not live_res.is_contango:
        raise ValueError("Midday Butterfly alerts strictly require POS_GEX (>= +$1.0B) and Contango (VIX1D < VIX).")
    if live_res.is_wednesday or live_res.is_thursday or live_res.is_month_end:
        raise ValueError("Midday Butterfly alerts strictly skip Wednesdays, Thursdays, and Month-End trading days.")
    if not live_res.is_inside_0dte_walls:
        raise ValueError("Midday Butterfly alerts strictly require SPX inside today's 0DTE [Put Wall, Call Wall] corridor.")
    if live_res.is_steep_wing_smile:
        raise ValueError("Midday Butterfly alerts stand down when Wing Smile exceeds +2.0 vol pts (fat-tail pricing).")
    if live_res.is_extended_hod_rally:
        raise ValueError("Midday Butterfly alerts stand down during Extended Morning HOD Rallies (PosR > 85% & MornRng > 0.70%).")
    if live_res.is_low_vix_hod_creep:
        raise ValueError("Midday Butterfly alerts stand down during Low-VIX HOD Creep (VIX < 14.0 & PosR > 75%).")

    ts_utc = datetime.fromisoformat(live_res.timestamp.replace("Z", "+00:00"))
    if ts_utc.tzinfo is None:
        ts_utc = ts_utc.replace(tzinfo=timezone.utc)
    dt_cst = ts_utc.astimezone(CENTRAL_TZ)
    phase = get_butterfly_window_phase(dt_cst)
    if phase != "ENTRY_WINDOW":
        raise ValueError(
            f"Blocked Midday Butterfly alert at {dt_cst.strftime('%H:%M:%S CST')} (phase={phase}; window 12:00–12:15 CST)."
        )

    def _fk(v: float) -> str:
        return f"{int(v)}" if float(v).is_integer() else f"{v:.1f}"

    center_lbl = _fk(rec.center_strike)
    fly_spec = (
        f"Buy {_fk(rec.long_put_strike)}P / Sell {center_lbl}P+C / "
        f"Buy {_fk(rec.long_call_strike)}C ({int(rec.wing_width)}w)"
    )
    title = f"MIDDAY BUTTERFLY (12:00–12:15 CST) • {fly_spec}"

    details: dict[str, str | float | int] = {
        "source_tag": "MIDDAY_BUTTERFLY",
        "session_date": live_res.session_date,
        "triggered_cst": live_res.time_cst,
        "entry_window": "12:00–12:15 CST (Hard Cutoff 12:15:00)",
        "primary_20w": fly_spec,
        "credit_20w": f"${rec.credit_limit:.2f} Lim / ${rec.credit_natural:.2f} Nat",
        "max_risk_20w": f"${rec.max_risk_contract:.0f} (Max Profit +${rec.net_credit_contract:.0f})",
        "breakevens": f"{rec.lower_breakeven:.1f} – {rec.upper_breakeven:.1f} (±{rec.credit_limit:.2f} pts)",
        "exit_rule": "Hold to 15:00 CST Cash Settlement",
        "spot_price": round(live_res.spot, 2),
        "net_gex": _fmt_gex(live_res.net_gex),
        "vol_structure": f"VIX1D {live_res.vix1d:.2f} < VIX {live_res.vix:.2f}",
        "playbook": "Pack M3 (No Wed/Thu/ME • 0DTE Walls • Wing Smile <= +2.0v • No Low-VIX HOD)",
    }
    if live_res.put_wall_0dte is not None and live_res.call_wall_0dte is not None:
        details["zero_dte_walls"] = (
            f"PW0 {live_res.put_wall_0dte:.0f} <= SPX {live_res.spot:.1f} <= CW0 {live_res.call_wall_0dte:.0f}"
        )
    if live_res.wing_smile_iv_pts is not None:
        details["wing_smile"] = f"{live_res.wing_smile_iv_pts:+.2f}v"

    message = (
        f"20-Wide ATM Playbook: {rec.order_ticket_text}. "
        f"SPX {live_res.spot:.2f}, Net GEX {_fmt_gex(live_res.net_gex)}, "
        f"VIX1D {live_res.vix1d:.2f} < VIX {live_res.vix:.2f}."
    )

    return AlertEvent(
        timestamp=live_res.timestamp,
        ticker=live_res.ticker,
        event_type="NEW_TICKET",
        strategy="IRON_BUTTERFLY",
        title=title,
        message=message,
        details=details,
    )


def _load_fallback_midday_snapshot(
    ticker: str,
    live_ticks_dir: Path,
    cache_dir: Path,
    entry_mins: int = 720,
) -> Optional[dict[str, Any]]:
    """Load the latest available session's ~12:00 CST snapshot when live feed is idle."""
    t_upper = ticker.upper()

    # 1. Recorded live ticks first
    if live_ticks_dir.exists():
        rec_dates = sorted(
            (
                p.name[len(t_upper) + 1 : -len("_chains.jsonl")]
                for p in live_ticks_dir.glob(f"{t_upper}_*_chains.jsonl")
                if len(p.name) > len(t_upper) + len("__chains.jsonl")
            ),
            reverse=True,
        )
        for d_str in rec_dates[:3]:
            t_file = live_ticks_dir / f"{t_upper}_{d_str}_ticks.jsonl"
            c_file = live_ticks_dir / f"{t_upper}_{d_str}_chains.jsonl"
            if not (t_file.exists() and c_file.exists()):
                continue
            tick_by_min: dict[int, tuple[float, float, float]] = {}
            with t_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        m_ep = (int(obj["epoch"]) // 60) * 60
                        tick_by_min[m_ep] = (float(obj["spot"]), float(obj["vix"]), float(obj["vix1d"]))
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue
            if not tick_by_min:
                continue

            best_row: Optional[tuple[int, int, list[dict]]] = None
            with c_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        m_ep = int(obj["min_epoch"])
                        rows = obj.get("rows")
                        if m_ep not in tick_by_min or not isinstance(rows, list) or not rows:
                            continue
                        dt_cst = datetime.fromtimestamp(m_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                        mins = dt_cst.hour * 60 + dt_cst.minute
                        dist = abs(mins - entry_mins)
                        if best_row is None or dist < best_row[0] or (dist == best_row[0] and m_ep > best_row[1]):
                            best_row = (dist, m_ep, rows)
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue

            if best_row is not None:
                _, m_ep, rows = best_row
                spot, vix, vix1d = tick_by_min[m_ep]
                morn_rng_pct, pos_in_rng = _read_live_ticks_morning_range(
                    t_upper, d_str, live_ticks_dir, max_epoch=m_ep + 59, current_spot=spot
                )
                chain_df = pl.DataFrame(rows)
                gex = compute_gex_metrics(chain_df, spot, profile_window=1)
                exp, z_chain = _extract_0dte_chain_dict(chain_df)
                gex_0, cw_0, pw_0, z_iv = _extract_0dte_metrics_from_df(chain_df, spot)
                return {
                    "source": "RECORDED_LIVE",
                    "session_date": d_str,
                    "ts_utc": datetime.fromtimestamp(m_ep, tz=timezone.utc),
                    "spot": spot,
                    "vix": vix,
                    "vix1d": vix1d,
                    "net_gex": gex.net_gex,
                    "call_wall": gex.call_wall,
                    "put_wall": gex.put_wall,
                    "gamma_flip": gex.gamma_flip,
                    "expected_move": gex.expected_move,
                    "net_gex_0dte": gex_0,
                    "call_wall_0dte": cw_0,
                    "put_wall_0dte": pw_0,
                    "expiration": exp,
                    "z_chain": z_chain,
                    "z_iv": z_iv,
                    "morn_rng_pct": morn_rng_pct,
                    "pos_in_rng": pos_in_rng,
                }

    # 2. Fallback to latest ThetaData 1m cache day
    if cache_dir.exists():
        cache_dates = sorted(
            (
                p.name.split("_")[1]
                for p in cache_dir.glob(f"{t_upper}_*_1m")
                if (p / "bars.parquet").exists() and (p / "chains.parquet").exists()
            ),
            reverse=True,
        )
        for d_str in cache_dates[:3]:
            day_data = _load_cached_day_midday(t_upper, d_str, cache_dir)
            if day_data is None or not day_data["snaps"]:
                continue
            snap = min(day_data["snaps"], key=lambda s: abs(s["mins"] - entry_mins))
            return {
                "source": "THETADATA_CACHE",
                "session_date": d_str,
                "ts_utc": datetime.fromtimestamp(snap["ep"], tz=timezone.utc),
                "spot": snap["spot"],
                "vix": snap["vix"],
                "vix1d": snap["vix1d"],
                "net_gex": snap["net_gex"],
                "call_wall": snap["cw"],
                "put_wall": snap["pw"],
                "gamma_flip": snap["gf"],
                "expected_move": snap["em"],
                "net_gex_0dte": snap.get("gex_0"),
                "call_wall_0dte": snap.get("cw_0"),
                "put_wall_0dte": snap.get("pw_0"),
                "expiration": day_data["min_exp"],
                "z_chain": snap["z_chain"],
                "z_iv": snap.get("z_iv") or {"C": {}, "P": {}},
                "morn_rng_pct": snap.get("morn_rng_pct"),
                "pos_in_rng": snap.get("pos_in_rng"),
            }

    return None


def evaluate_midday_butterfly_live(
    *,
    ticker: str,
    latest_snapshot: Optional[RawMarketSnapshot],
    live_ticks_dir: Path,
    cache_dir: Path,
    wing_width: float = BUTTERFLY_STRICT_WING_WIDTH,
    entry_time_cst: str = BUTTERFLY_STRICT_ENTRY_TIME_CST,
    require_pos_gex: bool = True,
    require_contango: bool = True,
    skip_wednesday: bool = True,
    skip_thursday: bool = True,
    skip_month_end: bool = True,
    skip_extended_hod_rally: bool = True,
    require_inside_0dte_walls: bool = True,
    skip_steep_wing_smile: bool = True,
    skip_low_vix_hod_creep: bool = True,
    skip_overbought_low_vix: bool = True,
    morning_range_pct: Optional[float] = None,
    pos_in_morning_range: Optional[float] = None,
    include_alt_width: bool = False,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
    kill_switch_state: Optional[MiddayButterflyKillSwitchState] = None,
) -> MiddayButterflyLiveResponse:
    """Evaluate live 12:00 CST POS_GEX Iron Butterfly readiness (Pack M3) and build 4-leg recommendation."""
    t_upper = ticker.strip().upper() or "SPX"
    entry_mins = _parse_cst_mins(entry_time_cst)

    source: Last30mDataSource = "EMPTY"
    session_date = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
    ts_utc = datetime.now(timezone.utc)
    spot = vix = vix1d = 0.0
    net_gex = call_wall = put_wall = gamma_flip = expected_move = 0.0
    net_gex_0dte: Optional[float] = None
    call_wall_0dte: Optional[float] = None
    put_wall_0dte: Optional[float] = None
    expiration = ""
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]] = {"C": {}, "P": {}}
    z_iv: dict[str, dict[float, float]] = {"C": {}, "P": {}}
    eff_morn_rng_pct: Optional[float] = morning_range_pct
    eff_pos_in_rng: Optional[float] = pos_in_morning_range

    if latest_snapshot is not None and not latest_snapshot.chain.is_empty() and latest_snapshot.spot > 0:
        source = "LIVE_FEED"
        ts_utc = (
            latest_snapshot.timestamp.replace(tzinfo=timezone.utc)
            if latest_snapshot.timestamp.tzinfo is None
            else latest_snapshot.timestamp.astimezone(timezone.utc)
        )
        session_date = ts_utc.astimezone(CENTRAL_TZ).date().isoformat()
        spot = float(latest_snapshot.spot)
        vix = float(latest_snapshot.vix)
        vix1d = float(latest_snapshot.vix1d)
        gex = compute_gex_metrics(latest_snapshot.chain, spot, profile_window=1)
        net_gex = gex.net_gex
        call_wall = gex.call_wall
        put_wall = gex.put_wall
        gamma_flip = gex.gamma_flip
        expected_move = gex.expected_move
        expiration, z_chain = _extract_0dte_chain_dict(latest_snapshot.chain)
        net_gex_0dte, call_wall_0dte, put_wall_0dte, z_iv = _extract_0dte_metrics_from_df(
            latest_snapshot.chain, spot
        )
        if eff_morn_rng_pct is None or eff_pos_in_rng is None:
            r_pct, r_pos = _read_live_ticks_morning_range(
                t_upper,
                session_date,
                live_ticks_dir,
                max_epoch=int(ts_utc.timestamp()),
                current_spot=spot,
            )
            if eff_morn_rng_pct is None:
                eff_morn_rng_pct = r_pct
            if eff_pos_in_rng is None:
                eff_pos_in_rng = r_pos
    else:
        fb = _load_fallback_midday_snapshot(t_upper, live_ticks_dir, cache_dir, entry_mins=entry_mins)
        if fb is not None:
            source = fb["source"]
            session_date = fb["session_date"]
            ts_utc = fb["ts_utc"]
            spot = fb["spot"]
            vix = fb["vix"]
            vix1d = fb["vix1d"]
            net_gex = fb["net_gex"]
            call_wall = fb["call_wall"]
            put_wall = fb["put_wall"]
            gamma_flip = fb["gamma_flip"]
            expected_move = fb["expected_move"]
            net_gex_0dte = fb.get("net_gex_0dte")
            call_wall_0dte = fb.get("call_wall_0dte")
            put_wall_0dte = fb.get("put_wall_0dte")
            expiration = fb["expiration"]
            z_chain = fb["z_chain"]
            z_iv = fb.get("z_iv") or {"C": {}, "P": {}}
            if eff_morn_rng_pct is None:
                eff_morn_rng_pct = fb.get("morn_rng_pct")
            if eff_pos_in_rng is None:
                eff_pos_in_rng = fb.get("pos_in_rng")

    if source == "EMPTY":
        return MiddayButterflyLiveResponse(
            ticker=t_upper,
            timestamp=ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            time_cst=ts_utc.astimezone(CENTRAL_TZ).strftime("%H:%M:%S CST"),
            session_date=session_date,
            source="EMPTY",
            readiness="NO_DATA",
            headline="Awaiting Market Chain Data",
            subheadline="Connect live feed or cache SPX 1m ThetaData sessions to evaluate Midday Butterfly setups.",
            entry_time_cst=entry_time_cst,
            spot=0.0,
            net_gex=0.0,
            call_wall=0.0,
            put_wall=0.0,
            gamma_flip=0.0,
            expected_move=0.0,
            vix=0.0,
            vix1d=0.0,
            is_pos_gex=False,
            is_contango=False,
        )

    dt_cst = ts_utc.astimezone(CENTRAL_TZ)
    cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second
    entry_start_secs = entry_mins * 60
    # Strict second-level playbook window: 12:00:00–12:14:59 CST (hard cutoff 12:15:00 CST)
    window_end_secs = BUTTERFLY_HARD_CUTOFF_SECS
    if cur_secs < entry_start_secs:
        minutes_to_entry = max(1, math.ceil((entry_start_secs - cur_secs) / 60))
    else:
        minutes_to_entry = -((cur_secs - entry_start_secs) // 60)

    primary_cand = pick_midday_iron_butterfly(
        z_chain,
        spot=spot,
        expiration=expiration,
        ticker=t_upper,
        wing_width=wing_width,
        fee_per_leg=fee_per_leg,
    )
    alt_cand: Optional[MiddayButterflyCandidate] = None
    if include_alt_width:
        alt_width = 15.0 if wing_width >= 20.0 else 20.0
        alt_cand = pick_midday_iron_butterfly(
            z_chain,
            spot=spot,
            expiration=expiration,
            ticker=t_upper,
            wing_width=alt_width,
            fee_per_leg=fee_per_leg,
        )

    _, _, wing_smile_iv_pts = compute_butterfly_wing_smile_iv(primary_cand, z_iv)
    _, _, ext50_pct_live = get_live_mb_ext50_pct(t_upper, session_date, cache_dir)

    gates_eval = evaluate_midday_butterfly_gates(
        net_gex=net_gex,
        vix=vix,
        vix1d=vix1d,
        session_date=session_date,
        spot=spot,
        call_wall_0dte=call_wall_0dte,
        put_wall_0dte=put_wall_0dte,
        wing_smile_iv_pts=wing_smile_iv_pts,
        morning_range_pct=eff_morn_rng_pct,
        pos_in_morning_range=eff_pos_in_rng,
        ext_above_50dma_pct=ext50_pct_live,
        require_pos_gex=require_pos_gex,
        require_contango=require_contango,
        skip_wednesday=skip_wednesday,
        skip_thursday=skip_thursday,
        skip_month_end=skip_month_end,
        skip_extended_hod_rally=skip_extended_hod_rally,
        require_inside_0dte_walls=require_inside_0dte_walls,
        skip_steep_wing_smile=skip_steep_wing_smile,
        skip_low_vix_hod_creep=skip_low_vix_hod_creep,
        skip_overbought_low_vix=skip_overbought_low_vix,
    )
    is_pos_gex = gates_eval["is_pos_gex"]
    is_contango = gates_eval["is_contango"]

    in_entry_window = entry_start_secs <= cur_secs < window_end_secs

    if in_entry_window:
        g_clock = Last30mGateItem(
            key="clock",
            label="Midday Entry Window",
            status="PASS",
            value=f"{dt_cst.strftime('%H:%M:%S CST')} • ACTIVE",
            detail="Inside strict 12:00–12:15 CST execution window (hard cutoff 12:15:00 CST • hold to 15:00 CST).",
        )
    elif cur_secs < entry_start_secs:
        g_clock = Last30mGateItem(
            key="clock",
            label="Midday Entry Window",
            status="WAIT",
            value=f"T-{minutes_to_entry}m ({dt_cst.strftime('%H:%M CST')})",
            detail="Playbook entry window 12:00–12:15 CST • Hard cutoff 12:15:00 CST • Hold to 15:00 CST cash settlement.",
        )
    else:
        g_clock = Last30mGateItem(
            key="clock",
            label="Midday Entry Window",
            status="FAIL",
            value=f"{dt_cst.strftime('%H:%M:%S CST')} • LOCKED",
            detail="Hard cutoff 12:15:00 CST reached — zero Midday Butterfly alerts allowed after 12:15 CST.",
        )

    gex_ok = gates_eval["gex_ok"]
    g_gex = Last30mGateItem(
        key="gex",
        label="Positive Dealer Gamma (≥ +$1.0B)",
        status="PASS" if gex_ok else "FAIL",
        value=(
            f"POS GEX ({_fmt_gex(net_gex)})"
            if is_pos_gex
            else (
                f"THIN GEX ({_fmt_gex(net_gex)} < +$1.0B)"
                if net_gex > 0.0
                else ("FLAT ($0)" if net_gex == 0.0 else f"NEG GEX ({_fmt_gex(net_gex)})")
            )
        ),
        detail=(
            "Strong long-gamma dealer pin (≥ +$1.0B) dampens afternoon moves and pins SPX near midday price."
            if is_pos_gex
            else (
                "THIN GAMMA BUFFER: Net GEX is below +$1.0B knife-edge floor — stands down to avoid gamma-flip breakdowns."
                if net_gex > 0.0
                else "NON-POSITIVE GAMMA: Butterfly strictly requires Net GEX ≥ +$1.0B — stands down."
            )
        ),
    )

    contango_ok = gates_eval["contango_ok"]
    g_vol = Last30mGateItem(
        key="volatility",
        label="Contango (VIX1D < VIX)",
        status="PASS" if contango_ok else "FAIL",
        value=f"VIX1D {vix1d:.2f} vs VIX {vix:.2f}",
        detail=(
            "Calm contango volatility term structure supports afternoon pinning."
            if is_contango
            else "Backwardation (VIX1D ≥ VIX) — elevated intraday tail risk; butterfly stands down."
        ),
    )

    fly_ok = primary_cand is not None
    g_fly = Last30mGateItem(
        key="butterfly",
        label=f"{int(wing_width)}-Wide ATM Butterfly",
        status="PASS" if fly_ok else "FAIL",
        value=(
            f"${primary_cand.credit_limit:.2f} Lim / Risk ${primary_cand.max_risk_contract:.0f}"
            if primary_cand is not None
            else "No liquid 4-leg fly"
        ),
        detail=(
            f"ATM {primary_cand.center_strike:.0f} • BE {primary_cand.lower_breakeven:.1f}–{primary_cand.upper_breakeven:.1f} "
            f"(R:R {primary_cand.reward_to_risk:.2f}x)"
            if primary_cand is not None
            else f"Could not price symmetrical {int(wing_width)}-wide 0DTE ATM Iron Butterfly."
        ),
    )

    g_walls0, g_smile, g_cal, g_hod, g_ob_lv = _build_pack_m3_gate_items(
        gates_eval=gates_eval,
        spot=spot,
        vix=vix,
        call_wall_0dte=call_wall_0dte,
        put_wall_0dte=put_wall_0dte,
        wing_smile_iv_pts=wing_smile_iv_pts,
        morning_range_pct=eff_morn_rng_pct,
        pos_in_morning_range=eff_pos_in_rng,
        skip_wednesday=skip_wednesday,
        skip_thursday=skip_thursday,
        skip_month_end=skip_month_end,
        skip_extended_hod_rally=skip_extended_hod_rally,
        require_inside_0dte_walls=require_inside_0dte_walls,
        skip_steep_wing_smile=skip_steep_wing_smile,
        skip_low_vix_hod_creep=skip_low_vix_hod_creep,
        ext_above_50dma_pct=ext50_pct_live,
        skip_overbought_low_vix=skip_overbought_low_vix,
    )

    ks_tripped = bool(kill_switch_state and kill_switch_state.status == "STAND_DOWN")
    g_ks = Last30mGateItem(
        key="kill_switch",
        label="Rolling 10t Kill Switch",
        status="FAIL" if ks_tripped else "PASS",
        value=(
            f"STAND-DOWN ({kill_switch_state.tripped_reason})"
            if (ks_tripped and kill_switch_state)
            else (
                f"ARMED ({kill_switch_state.trades_in_window}/10t · ${kill_switch_state.rolling_limit_pnl:+,.0f} · {kill_switch_state.rolling_win_rate_pct:.0f}% WR)"
                if kill_switch_state
                else "ARMED"
            )
        ),
        detail="Halts Midday Butterfly if rolling 10t PnL < -$1,800 OR WR < 40% (min 4 trades).",
    )

    gates = [g_ks, g_clock, g_gex, g_walls0, g_vol, g_smile, g_cal, g_hod, g_ob_lv, g_fly]
    setup_valid = (not ks_tripped) and gates_eval["structural_ok"] and fly_ok

    readiness: Last30mReadinessState
    if ks_tripped:
        readiness = "STAND_DOWN"
        headline = "KILL SWITCH STAND-DOWN — Midday Butterfly Halted"
        subheadline = f"Blocked by Rolling 10t Kill Switch: {kill_switch_state.tripped_reason if kill_switch_state else 'Edge-decay breach'}. Click Re-Arm after review."
        primary_cand = None
        alt_cand = None
    elif not setup_valid:
        readiness = "STAND_DOWN"
        reasons = [g.label for g in (g_gex, g_walls0, g_vol, g_smile, g_cal, g_hod, g_ob_lv, g_fly) if g.status == "FAIL"]
        headline = "STAND DOWN — No Qualified Butterfly"
        subheadline = f"Blocked by: {', '.join(reasons)}."
    elif in_entry_window:
        readiness = "ACTIONABLE"
        headline = f"ACTIONABLE — Sell {int(wing_width)}-Wide ATM Iron Butterfly"
        subheadline = "POS_GEX + 0DTE Pin Corridor + Contango + Pack M3 guards aligned inside 12:00–12:15 CST window (hard cutoff 12:15:00 CST). Hold to 15:00 CST cash settlement."
    elif cur_secs < entry_start_secs:
        readiness = "READY_BEFORE_WINDOW"
        headline = f"ARMED FOR 12:00–12:15 CST — {int(wing_width)}-Wide ATM Butterfly"
        subheadline = f"All Pack M3 structural gates currently PASS (T-{minutes_to_entry}m). Monitor Net GEX, 0DTE Walls, Wing Smile & VIX1D into 12:00–12:15 CST (cutoff 12:15:00 CST)."
    else:
        readiness = "POST_WINDOW"
        headline = "POST-CUTOFF (12:15 CST) — Alerts Locked"
        subheadline = f"Snapshot at {dt_cst.strftime('%H:%M:%S CST')} is at or past the 12:15:00 CST hard cutoff — no alerts will trigger."

    return MiddayButterflyLiveResponse(
        ticker=t_upper,
        timestamp=ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        time_cst=dt_cst.strftime("%H:%M:%S CST"),
        session_date=session_date,
        source=source,
        readiness=readiness,
        headline=headline,
        subheadline=subheadline,
        entry_time_cst=entry_time_cst,
        minutes_to_entry=minutes_to_entry,
        spot=round(spot, 2),
        net_gex=round(net_gex, 2),
        call_wall=round(call_wall, 2),
        put_wall=round(put_wall, 2),
        gamma_flip=round(gamma_flip, 2),
        expected_move=round(expected_move, 2),
        vix=round(vix, 2),
        vix1d=round(vix1d, 2),
        is_pos_gex=is_pos_gex,
        is_contango=is_contango,
        is_wednesday=gates_eval["is_wednesday"],
        is_thursday=gates_eval["is_thursday"],
        is_month_end=gates_eval["is_month_end"],
        call_wall_0dte=call_wall_0dte,
        put_wall_0dte=put_wall_0dte,
        net_gex_0dte=net_gex_0dte,
        is_inside_0dte_walls=gates_eval["is_inside_0dte_walls"],
        wing_smile_iv_pts=wing_smile_iv_pts,
        is_steep_wing_smile=gates_eval["is_steep_wing_smile"],
        morning_range_pct=eff_morn_rng_pct,
        pos_in_morning_range=eff_pos_in_rng,
        is_extended_hod_rally=gates_eval["is_extended_hod_rally"],
        is_low_vix_hod_creep=gates_eval["is_low_vix_hod_creep"],
        ext_above_50dma_pct=ext50_pct_live,
        is_overbought_low_vix=gates_eval["is_overbought_low_vix"],
        gates=gates,
        recommendation=primary_cand,
        alt_width_recommendation=alt_cand,
        kill_switch=kill_switch_state,
    )


def _load_cached_day_midday(
    ticker: str,
    date_str: str,
    cache_dir: Path,
) -> Optional[dict[str, Any]]:
    """Load & compactly cache a session's 11:40..13:05 CST bars, GEX, and 0DTE chains."""
    day_dir = cache_dir / f"{ticker}_{date_str}_1m"
    bars_path = day_dir / "bars.parquet"
    chains_path = day_dir / "chains.parquet"
    if not (bars_path.exists() and chains_path.exists()):
        return None

    mtime = chains_path.stat().st_mtime
    cache_key = (ticker, date_str, mtime)
    with _FLY_CACHE_LOCK:
        cached = _FLY_DAY_CACHE.get(cache_key, _FLY_CACHE_SENTINEL)
        if cached is not _FLY_CACHE_SENTINEL:
            return cached  # type: ignore[return-value]

    bars_df = pl.read_parquet(bars_path).sort("bar_epoch")
    if bars_df.is_empty() or bars_df.height < 180:
        with _FLY_CACHE_LOCK:
            _FLY_DAY_CACHE[cache_key] = None
        return None

    raw_bars = list(bars_df.iter_rows(named=True))
    last_dt = datetime.fromtimestamp(int(raw_bars[-1]["bar_epoch"]), tz=timezone.utc).astimezone(CENTRAL_TZ)
    if (last_dt.hour * 60 + last_dt.minute) < 895:
        with _FLY_CACHE_LOCK:
            _FLY_DAY_CACHE[cache_key] = None
        return None

    # Locate exact epoch bounds for 11:40..13:05 CST (mins 700..785) so scan_parquet reads only ~85 minutes!
    midday_eps: list[int] = []
    for r in raw_bars:
        ep = int(r["bar_epoch"])
        dt_cst = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        m = dt_cst.hour * 60 + dt_cst.minute
        if 698 <= m <= 790:
            midday_eps.append(ep)
    if not midday_eps:
        with _FLY_CACHE_LOCK:
            _FLY_DAY_CACHE[cache_key] = None
        return None
    ep_lo = min(midday_eps) - 60
    ep_hi = max(midday_eps) + 120

    chains_lf = pl.scan_parquet(chains_path)
    has_iv = "iv" in chains_lf.collect_schema().names()
    sel_cols = ["bar_epoch", "expiration", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "open_interest"] + (
        ["iv"] if has_iv else []
    )
    mid_chains = (
        chains_lf
        .filter((pl.col("bar_epoch") >= ep_lo) & (pl.col("bar_epoch") <= ep_hi))
        .select(sel_cols)
        .collect()
    )
    if mid_chains.is_empty():
        with _FLY_CACHE_LOCK:
            _FLY_DAY_CACHE[cache_key] = None
        return None

    min_exp = str(mid_chains.select(pl.col("expiration").min()).item())
    all_chain_by_ep: dict[int, list[tuple[float, str, float, float, float, float, float, float]]] = defaultdict(list)
    z0_chain_tuples_by_ep: dict[int, list[tuple[float, str, float, float, float, float, float, float]]] = defaultdict(list)
    zero_dte_by_ep: dict[int, dict[str, dict[float, tuple[float, float, float, float]]]] = {}
    z0_iv_by_ep: dict[int, dict[str, dict[float, float]]] = {}

    for row in mid_chains.iter_rows():
        if has_iv:
            cts_raw, exp, k, r_raw, bid, ask, mid, delta, gamma, oi, iv_raw = row
        else:
            cts_raw, exp, k, r_raw, bid, ask, mid, delta, gamma, oi = row
            iv_raw = None
        ep = int(cts_raw)
        r = str(r_raw).upper()[:1]
        if r not in ("C", "P"):
            continue
        kf = round(float(k), 2)
        bf = float(bid) if (bid is not None and math.isfinite(bid)) else 0.0
        af = float(ask) if (ask is not None and math.isfinite(ask)) else 0.0
        mf = float(mid) if (mid is not None and math.isfinite(mid) and mid > 0.0) else 0.5 * (bf + af)
        df_ = float(delta) if (delta is not None and math.isfinite(delta)) else 0.0
        gf = float(gamma) if (gamma is not None and math.isfinite(gamma)) else 0.0
        oif = float(oi) if (oi is not None and math.isfinite(oi)) else 0.0
        tup = (kf, r, bf, af, mf, df_, gf, oif)
        all_chain_by_ep[ep].append(tup)
        if str(exp) == min_exp:
            z0_chain_tuples_by_ep[ep].append(tup)
            bucket = zero_dte_by_ep.get(ep)
            if bucket is None:
                bucket = {"P": {}, "C": {}}
                zero_dte_by_ep[ep] = bucket
            bucket[r][kf] = (bf, af, mf, df_)
            if has_iv:
                iv_pct = _norm_iv_pct(iv_raw)
                if iv_pct > 0.0:
                    iv_bkt = z0_iv_by_ep.get(ep)
                    if iv_bkt is None:
                        iv_bkt = {"P": {}, "C": {}}
                        z0_iv_by_ep[ep] = iv_bkt
                    iv_bkt[r][kf] = iv_pct

    if not all_chain_by_ep:
        with _FLY_CACHE_LOCK:
            _FLY_DAY_CACHE[cache_key] = None
        return None

    vix_by_ep = {int(r["bar_epoch"]): (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)) for r in raw_bars}
    has_close_aligned = any((ep + 60) in all_chain_by_ep for ep in midday_eps[:20])

    # Keep full 1-minute resolution across allowed 11:45..12:45 CST window so 12:00–12:15 Live Parity & Research Mode match 1:1
    morn_open = float(raw_bars[0]["open"]) if raw_bars else 0.0
    running_hi = 0.0
    running_lo = 1e18
    snaps: list[dict[str, Any]] = []
    for r in raw_bars:
        ep = int(r["bar_epoch"])
        bar_hi = float(r["high"])
        bar_lo = float(r["low"])
        if bar_hi > running_hi:
            running_hi = bar_hi
        if 0.0 < bar_lo < running_lo:
            running_lo = bar_lo
        if ep < ep_lo or ep > ep_hi:
            continue
        if has_close_aligned:
            slice_ep = ep + 60
            c_ep = slice_ep
            vix_v, vix1d_v = vix_by_ep.get(slice_ep, (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)))
        else:
            slice_ep = ep
            c_ep = ep
            vix_v, vix1d_v = round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)

        dt_cst = datetime.fromtimestamp(slice_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        mins = dt_cst.hour * 60 + dt_cst.minute
        if not (BUTTERFLY_ALLOWED_MIN_MINS <= mins <= BUTTERFLY_ALLOWED_MAX_MINS) or c_ep not in all_chain_by_ep or c_ep not in zero_dte_by_ep:
            continue
        spot = float(r["close"])
        morn_rng_pct, pos_in_rng = compute_morning_range_metrics(
            morning_open=morn_open,
            morning_high=running_hi,
            morning_low=running_lo,
            spot=spot,
        )
        net_gex, cw, pw, gf, em = _compute_gex_fast(all_chain_by_ep[c_ep], spot)
        z0_tups = z0_chain_tuples_by_ep.get(c_ep) or []
        if z0_tups:
            gex_0, cw_0, pw_0, _, _ = _compute_gex_fast(z0_tups, spot)
            gex_0_v: Optional[float] = round(gex_0, 2)
            cw_0_v: Optional[float] = round(cw_0, 2)
            pw_0_v: Optional[float] = round(pw_0, 2)
        else:
            gex_0_v = cw_0_v = pw_0_v = None
        # Trim stored 0DTE quotes & IVs to +/- 65 pts around spot (max wing_width=50) -> 15x smaller bundle, 0 math change
        raw_z_chain = zero_dte_by_ep[c_ep]
        raw_z_iv = z0_iv_by_ep.get(c_ep, {"C": {}, "P": {}})
        trim_z_chain = {
            "C": {k: v for k, v in raw_z_chain["C"].items() if abs(k - spot) <= 65.0},
            "P": {k: v for k, v in raw_z_chain["P"].items() if abs(k - spot) <= 65.0},
        }
        trim_z_iv = {
            "C": {k: v for k, v in raw_z_iv["C"].items() if abs(k - spot) <= 65.0},
            "P": {k: v for k, v in raw_z_iv["P"].items() if abs(k - spot) <= 65.0},
        }
        snaps.append(
            {
                "ep": slice_ep,
                "mins": mins,
                "time_cst": dt_cst.strftime("%H:%M CST"),
                "spot": spot,
                "vix": vix_v,
                "vix1d": vix1d_v,
                "net_gex": net_gex,
                "cw": cw,
                "pw": pw,
                "gf": gf,
                "em": em,
                "gex_0": gex_0_v,
                "cw_0": cw_0_v,
                "pw_0": pw_0_v,
                "morn_rng_pct": morn_rng_pct,
                "pos_in_rng": pos_in_rng,
                "z_chain": trim_z_chain,
                "z_iv": trim_z_iv,
            }
        )

    if not snaps:
        with _FLY_CACHE_LOCK:
            _FLY_DAY_CACHE[cache_key] = None
        return None

    result = {
        "date": date_str,
        "min_exp": min_exp,
        "settle_spot": round(float(raw_bars[-1]["close"]), 2),
        "snaps": snaps,
    }
    with _FLY_CACHE_LOCK:
        _FLY_DAY_CACHE[cache_key] = result
    return result


def run_midday_butterfly_backtest(
    req: MiddayButterflyBacktestRequest,
    cache_dir: Path,
) -> MiddayButterflyBacktestResponse:
    """Run cached multi-year 12:00 CST Midday Iron Butterfly backtest across 1m Parquet sessions."""
    t_upper = req.ticker.strip().upper() or "SPX"
    all_dates = sorted(
        p.name.split("_")[1]
        for p in cache_dir.glob(f"{t_upper}_*_1m")
        if len(p.name.split("_")) == 3
        and (p / "bars.parquet").exists()
        and (p / "chains.parquet").exists()
    )
    if not all_dates:
        empty_summary = MiddayButterflyBacktestSummary(
            total_days_scanned=0,
            total_trades=0,
            skipped_days=0,
            wins=0,
            losses=0,
            win_rate_pct=0.0,
            avg_credit_limit=0.0,
            avg_credit_natural=0.0,
            avg_max_risk_contract=0.0,
            total_limit_pnl=0.0,
            total_natural_pnl=0.0,
            avg_trade_limit_pnl=0.0,
            profit_factor=0.0,
            max_drawdown=0.0,
            t_stat=0.0,
            sharpe_ratio=0.0,
            green_months=0,
            total_months=0,
            max_consecutive_losses=0,
        )
        today_s = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        return MiddayButterflyBacktestResponse(
            ticker=t_upper,
            start_date=req.start_date or today_s,
            end_date=req.end_date or today_s,
            wing_width=req.wing_width,
            entry_time_cst=req.entry_time_cst,
            require_pos_gex=req.require_pos_gex,
            require_contango=req.require_contango,
            skip_wednesday=req.skip_wednesday,
            skip_thursday=req.skip_thursday,
            skip_month_end=req.skip_month_end,
            skip_extended_hod_rally=req.skip_extended_hod_rally,
            require_inside_0dte_walls=req.require_inside_0dte_walls,
            skip_steep_wing_smile=req.skip_steep_wing_smile,
            skip_low_vix_hod_creep=req.skip_low_vix_hod_creep,
            skip_overbought_low_vix=req.skip_overbought_low_vix,
            summary=empty_summary,
        )

    avail_start, avail_end = all_dates[0], all_dates[-1]
    start_d = (req.start_date or "").strip() or avail_start
    end_d = (req.end_date or "").strip() or avail_end
    date.fromisoformat(start_d)
    date.fromisoformat(end_d)
    if start_d > end_d:
        raise ValueError("start_date must be on or before end_date.")

    target_dates = [d for d in all_dates if start_d <= d <= end_d]
    index_dir = cache_dir / ".midday_butterfly_index_v1"
    bundle_path = index_dir / f"_bundle_{t_upper}_v3.pkl"

    # Fast 1-file binary bundle hydration on cold RAM (loads ~1,200 days in <1s after restart)
    bundle_dirty = False
    missing_dates: list[str] = []
    mtimes_by_date: dict[str, tuple[float, int, int]] = {}
    for d_str in target_dates:
        day_dir = cache_dir / f"{t_upper}_{d_str}_1m"
        bp = day_dir / "bars.parquet"
        cp = day_dir / "chains.parquet"
        if bp.exists() and cp.exists():
            cp_st = cp.stat()
            bp_mt_ns = bp.stat().st_mtime_ns
            mtimes_by_date[d_str] = (cp_st.st_mtime, bp_mt_ns, cp_st.st_mtime_ns)
            with _FLY_CACHE_LOCK:
                if (t_upper, d_str, cp_st.st_mtime) not in _FLY_DAY_CACHE:
                    missing_dates.append(d_str)

    if missing_dates and bundle_path.exists():
        try:
            b_data = pickle.loads(bundle_path.read_bytes())
            if isinstance(b_data, dict) and b_data.get("v") == 4:
                b_days: dict[str, tuple[int, int, Optional[dict[str, Any]]]] = b_data.get("days") or {}
                hydrated: dict[tuple[str, str, float], Optional[dict[str, Any]]] = {}
                for ds in missing_dates:
                    entry = b_days.get(ds)
                    if entry is None:
                        continue
                    b_bp_ns, b_cp_ns, payload = entry
                    cp_mt, bp_ns, cp_ns = mtimes_by_date[ds]
                    if b_bp_ns == bp_ns and b_cp_ns == cp_ns:
                        hydrated[(t_upper, ds, cp_mt)] = payload
                if hydrated:
                    with _FLY_CACHE_LOCK:
                        _FLY_DAY_CACHE.update(hydrated)
                if len(hydrated) < len(missing_dates):
                    bundle_dirty = True
            else:
                bundle_dirty = True
        except Exception:
            bundle_dirty = True
    elif missing_dates and not bundle_path.exists():
        bundle_dirty = True

    def _load_one(d_str: str) -> tuple[str, Optional[dict[str, Any]]]:
        return d_str, _load_cached_day_midday(t_upper, d_str, cache_dir)

    with ThreadPoolExecutor(max_workers=6) as pool:
        loaded_pairs = list(pool.map(_load_one, target_dates))
    loaded_days = [d for _, d in loaded_pairs if d is not None]
    ext50_map = _compute_mb_ext50_map(cache_dir, t_upper) if req.skip_overbought_low_vix else {}

    # Atomically persist/refresh 1-file binary bundle when new or modified days were built (including None sentinels for half-days)
    if bundle_dirty and loaded_pairs:
        try:
            existing_days: dict[str, tuple[int, int, Optional[dict[str, Any]]]] = {}
            if bundle_path.exists():
                try:
                    prev = pickle.loads(bundle_path.read_bytes())
                    if isinstance(prev, dict) and prev.get("v") == 4 and isinstance(prev.get("days"), dict):
                        existing_days.update(prev["days"])
                except Exception:
                    pass
            for ds, d_obj in loaded_pairs:
                if ds in mtimes_by_date:
                    _, bp_ns, cp_ns = mtimes_by_date[ds]
                    existing_days[ds] = (bp_ns, cp_ns, d_obj)
            index_dir.mkdir(parents=True, exist_ok=True)
            tmp_b = index_dir / f"._bundle_{t_upper}_{threading.get_ident()}.tmp"
            tmp_b.write_bytes(pickle.dumps({"v": 4, "days": existing_days}, protocol=pickle.HIGHEST_PROTOCOL))
            tmp_b.replace(bundle_path)
        except Exception:
            pass

    entry_mins = _parse_cst_mins(req.entry_time_cst)
    if entry_mins < BUTTERFLY_ALLOWED_MIN_MINS or entry_mins > BUTTERFLY_ALLOWED_MAX_MINS:
        raise ValueError(
            "Midday Butterfly entry_time_cst must be between 11:45 and 12:45 CST (avoid entering before 11:45 AM or after 12:45 PM CST)."
        )
    # 1:1 parity with Live playbook (12:00–12:15 CST, hard cutoff 12:15:00 CST => mins 720..734); Research custom times get 2m grace capped at 12:45
    if entry_mins == BUTTERFLY_WINDOW_START_SECS // 60:
        end_entry_mins = (BUTTERFLY_HARD_CUTOFF_SECS // 60) - 1  # 12:00..12:14 (< 12:15:00 CST)
    else:
        end_entry_mins = min(entry_mins + 2, BUTTERFLY_ALLOWED_MAX_MINS)
    fees = round(4.0 * req.fee_per_leg, 2)

    trades: list[MiddayButterflyTradeRecord] = []
    equity_curve: list[Last30mEquityPoint] = []
    daily_lim: list[float] = []
    monthly_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})
    quarterly_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})

    cum_lim = cum_nat = peak_eq = max_dd = 0.0
    cur_cl = max_cl = 0
    shadow_hist: list[dict[str, Any]] = []
    ks_blocked_trades = 0
    ks_trips = 0
    ks_was_tripped = False

    for d in loaded_days:
        dt_str = d["date"]
        settle = d["settle_spot"]
        mo_key = dt_str[:7]
        q_key = f"{dt_str[:4]}Q{(int(dt_str[5:7]) - 1) // 3 + 1}"
        _ = monthly_map[mo_key]

        matched: Optional[tuple[dict[str, Any], MiddayButterflyCandidate, Optional[float]]] = None
        for s in d["snaps"]:
            if not (entry_mins <= s["mins"] <= end_entry_mins):
                continue
            cand = pick_midday_iron_butterfly(
                s["z_chain"],
                spot=s["spot"],
                expiration=d["min_exp"],
                ticker=t_upper,
                wing_width=req.wing_width,
                fee_per_leg=req.fee_per_leg,
            )
            if cand is None:
                continue
            _, _, wing_smile = compute_butterfly_wing_smile_iv(cand, s.get("z_iv"))
            ext50_info = ext50_map.get(dt_str)
            ext50_val = ext50_info[2] if ext50_info is not None else None
            ge = evaluate_midday_butterfly_gates(
                net_gex=s["net_gex"],
                vix=s["vix"],
                vix1d=s["vix1d"],
                session_date=dt_str,
                spot=s["spot"],
                call_wall_0dte=s.get("cw_0"),
                put_wall_0dte=s.get("pw_0"),
                wing_smile_iv_pts=wing_smile,
                morning_range_pct=s.get("morn_rng_pct"),
                pos_in_morning_range=s.get("pos_in_rng"),
                ext_above_50dma_pct=ext50_val,
                require_pos_gex=req.require_pos_gex,
                require_contango=req.require_contango,
                skip_wednesday=req.skip_wednesday,
                skip_thursday=req.skip_thursday,
                skip_month_end=req.skip_month_end,
                skip_extended_hod_rally=req.skip_extended_hod_rally,
                require_inside_0dte_walls=req.require_inside_0dte_walls,
                skip_steep_wing_smile=req.skip_steep_wing_smile,
                skip_low_vix_hod_creep=req.skip_low_vix_hod_creep,
                skip_overbought_low_vix=req.skip_overbought_low_vix,
            )
            if not ge["structural_ok"]:
                continue
            matched = (s, cand, wing_smile)
            break

        if matched is None:
            daily_lim.append(0.0)
            equity_curve.append(
                Last30mEquityPoint(
                    date=dt_str,
                    daily_limit_pnl=0.0,
                    cumulative_limit_pnl=round(cum_lim, 2),
                    cumulative_natural_pnl=round(cum_nat, 2),
                )
            )
            continue

        s, cand, wing_smile = matched
        c_pay = max(0.0, settle - cand.center_strike) - max(0.0, settle - cand.long_call_strike)
        p_pay = max(0.0, cand.center_strike - settle) - max(0.0, cand.long_put_strike - settle)
        payout = round(max(0.0, c_pay + p_pay), 2)

        lim_pnl = round((cand.credit_limit - payout) * 100.0 - fees, 2)
        nat_pnl = round((cand.credit_natural - payout) * 100.0 - fees, 2)
        is_win = lim_pnl > 0.0
        is_max_loss = payout >= (cand.wing_width - 0.01)

        ks_st = _evaluate_mb_kill_switch(shadow_hist)
        tripped_now = ks_st.status == "STAND_DOWN"
        if tripped_now and not ks_was_tripped:
            ks_trips += 1
        ks_was_tripped = tripped_now

        # Always shadow-track outcome so rolling 10t window auto-rearms on recovery
        shadow_hist.append({"date": dt_str, "limit_pnl": lim_pnl, "is_win": is_win})

        if req.enforce_kill_switch and tripped_now:
            ks_blocked_trades += 1
            daily_lim.append(0.0)
            equity_curve.append(
                Last30mEquityPoint(
                    date=dt_str,
                    daily_limit_pnl=0.0,
                    cumulative_limit_pnl=round(cum_lim, 2),
                    cumulative_natural_pnl=round(cum_nat, 2),
                )
            )
            continue

        cum_lim = round(cum_lim + lim_pnl, 2)
        cum_nat = round(cum_nat + nat_pnl, 2)
        peak_eq = max(peak_eq, cum_lim)
        max_dd = min(max_dd, cum_lim - peak_eq)

        if is_win:
            cur_cl = 0
        else:
            cur_cl += 1
            max_cl = max(max_cl, cur_cl)

        daily_lim.append(lim_pnl)
        monthly_map[mo_key]["trades"] += 1
        monthly_map[mo_key]["wins"] += 1 if is_win else 0
        monthly_map[mo_key]["lim"] += lim_pnl
        monthly_map[mo_key]["nat"] += nat_pnl

        quarterly_map[q_key]["trades"] += 1
        quarterly_map[q_key]["wins"] += 1 if is_win else 0
        quarterly_map[q_key]["lim"] += lim_pnl
        quarterly_map[q_key]["nat"] += nat_pnl

        trades.append(
            MiddayButterflyTradeRecord(
                date=dt_str,
                entry_time_cst=s["time_cst"],
                spot_entry=round(s["spot"], 2),
                settle_spot=settle,
                move_pts=round(settle - s["spot"], 2),
                net_gex=s["net_gex"],
                vix=s["vix"],
                vix1d=s["vix1d"],
                center_strike=cand.center_strike,
                long_put_strike=cand.long_put_strike,
                long_call_strike=cand.long_call_strike,
                wing_width=cand.wing_width,
                credit_mid=cand.credit_mid,
                credit_limit=cand.credit_limit,
                credit_natural=cand.credit_natural,
                max_risk_contract=cand.max_risk_contract,
                payout=payout,
                limit_pnl=lim_pnl,
                natural_pnl=nat_pnl,
                cumulative_limit_pnl=cum_lim,
                is_win=is_win,
                max_loss=is_max_loss,
                call_wall_0dte=s.get("cw_0"),
                put_wall_0dte=s.get("pw_0"),
                wing_smile_iv_pts=wing_smile,
            )
        )
        equity_curve.append(
            Last30mEquityPoint(
                date=dt_str,
                daily_limit_pnl=lim_pnl,
                cumulative_limit_pnl=cum_lim,
                cumulative_natural_pnl=cum_nat,
                is_win=is_win,
            )
        )

    n = len(trades)
    wins = sum(1 for t in trades if t.is_win)
    losses = n - wins
    lim_vals = [t.limit_pnl for t in trades]
    gp = sum(x for x in lim_vals if x > 0)
    gl = abs(sum(x for x in lim_vals if x < 0))
    pf = round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0)
    mean_tr = (cum_lim / n) if n > 0 else 0.0
    sd_tr = math.sqrt(sum((x - mean_tr) ** 2 for x in lim_vals) / max(1, n - 1)) if n > 1 else 0.0
    t_stat = round(mean_tr / (sd_tr / math.sqrt(n)), 2) if sd_tr > 0 else 0.0

    nd = len(daily_lim)
    md = (sum(daily_lim) / nd) if nd > 0 else 0.0
    sdd = math.sqrt(sum((x - md) ** 2 for x in daily_lim) / max(1, nd - 1)) if nd > 1 else 0.0
    sharpe = round((md / sdd) * math.sqrt(252.0), 2) if sdd > 0 else 0.0
    green_months = sum(1 for v in monthly_map.values() if v["lim"] > 0.0)

    summary = MiddayButterflyBacktestSummary(
        total_days_scanned=len(loaded_days),
        total_trades=n,
        skipped_days=len(loaded_days) - n,
        wins=wins,
        losses=losses,
        win_rate_pct=round(100.0 * wins / n, 1) if n > 0 else 0.0,
        avg_credit_limit=round(sum(t.credit_limit for t in trades) / n, 2) if n > 0 else 0.0,
        avg_credit_natural=round(sum(t.credit_natural for t in trades) / n, 2) if n > 0 else 0.0,
        avg_max_risk_contract=round(sum(t.max_risk_contract for t in trades) / n, 2) if n > 0 else 0.0,
        total_limit_pnl=round(cum_lim, 2),
        total_natural_pnl=round(cum_nat, 2),
        avg_trade_limit_pnl=round(mean_tr, 2),
        profit_factor=pf,
        max_drawdown=round(max_dd, 2),
        t_stat=t_stat,
        sharpe_ratio=sharpe,
        green_months=green_months,
        total_months=len(monthly_map),
        max_consecutive_losses=max_cl,
        kill_switch_blocked_trades=ks_blocked_trades,
        kill_switch_trips=ks_trips,
    )

    final_ks = _evaluate_mb_kill_switch(shadow_hist)

    quarterly = [
        Last30mPeriodPnl(
            period=k,
            trades=v["trades"],
            wins=v["wins"],
            limit_pnl=round(v["lim"], 2),
            natural_pnl=round(v["nat"], 2),
        )
        for k, v in sorted(quarterly_map.items())
    ]
    monthly = [
        Last30mPeriodPnl(
            period=k,
            trades=v["trades"],
            wins=v["wins"],
            limit_pnl=round(v["lim"], 2),
            natural_pnl=round(v["nat"], 2),
        )
        for k, v in sorted(monthly_map.items())
    ]

    return MiddayButterflyBacktestResponse(
        ticker=t_upper,
        start_date=loaded_days[0]["date"] if loaded_days else start_d,
        end_date=loaded_days[-1]["date"] if loaded_days else end_d,
        available_start_date=avail_start,
        available_end_date=avail_end,
        wing_width=req.wing_width,
        entry_time_cst=req.entry_time_cst,
        require_pos_gex=req.require_pos_gex,
        require_contango=req.require_contango,
        skip_wednesday=req.skip_wednesday,
        skip_thursday=req.skip_thursday,
        skip_month_end=req.skip_month_end,
        skip_extended_hod_rally=req.skip_extended_hod_rally,
        require_inside_0dte_walls=req.require_inside_0dte_walls,
        skip_steep_wing_smile=req.skip_steep_wing_smile,
        skip_low_vix_hod_creep=req.skip_low_vix_hod_creep,
        skip_overbought_low_vix=req.skip_overbought_low_vix,
        enforce_kill_switch=req.enforce_kill_switch,
        kill_switch=final_ks,
        summary=summary,
        quarterly=quarterly,
        monthly=monthly,
        equity_curve=equity_curve,
        trades=list(reversed(trades)),
    )


def list_butterfly_simulation_dates(
    ticker: str,
    live_ticks_dir: Path,
    cache_dir: Path,
) -> list[str]:
    """Return sorted descending list of dates available for 1-minute Midday Butterfly simulation."""
    t_upper = ticker.strip().upper() or "SPX"
    dates: set[str] = set()
    if live_ticks_dir.exists():
        prefix = f"{t_upper}_"
        suffix = "_chains.jsonl"
        for p in live_ticks_dir.glob(f"{t_upper}_*_chains.jsonl"):
            if p.name.startswith(prefix) and p.name.endswith(suffix):
                d_str = p.name[len(prefix) : -len(suffix)]
                if len(d_str) == 10 and (live_ticks_dir / f"{t_upper}_{d_str}_ticks.jsonl").exists():
                    dates.add(d_str)
    if cache_dir.exists():
        for p in cache_dir.glob(f"{t_upper}_*_1m"):
            parts = p.name.split("_")
            if len(parts) == 3 and len(parts[1]) == 10 and (p / "bars.parquet").exists() and (p / "chains.parquet").exists():
                dates.add(parts[1])
    return sorted(dates, reverse=True)


def _mark_butterfly_debit(
    cand: MiddayButterflyCandidate,
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    spot: float,
) -> float:
    """Estimate current 4-leg debit-to-close (limit mark) from live 0DTE quotes, falling back to intrinsic."""
    cs = z_chain.get("C")
    ps = z_chain.get("P")
    if cs and ps:
        sc = cs.get(cand.center_strike)
        sp = ps.get(cand.center_strike)
        lc = cs.get(cand.long_call_strike)
        lp = ps.get(cand.long_put_strike)
        if sc and sp and lc and lp:
            sc_b, sc_a, sc_m, _ = sc
            sp_b, sp_a, sp_m, _ = sp
            lc_b, lc_a, lc_m, _ = lc
            lp_b, lp_a, lp_m, _ = lp
            if sc_a >= sc_b and sp_a >= sp_b and lc_a >= lc_b and lp_a >= lp_b:
                deb_mid = max(0.0, (sc_m + sp_m) - (lc_m + lp_m))
                sp_cost = (
                    max(0.05, sc_a - sc_b)
                    + max(0.05, sp_a - sp_b)
                    + max(0.05, lc_a - lc_b)
                    + max(0.05, lp_a - lp_b)
                )
                return round(min(cand.wing_width, max(0.0, deb_mid + 0.25 * sp_cost)), 2)

    # Fallback to intrinsic payout
    c_pay = max(0.0, spot - cand.center_strike) - max(0.0, spot - cand.long_call_strike)
    p_pay = max(0.0, cand.center_strike - spot) - max(0.0, cand.long_put_strike - spot)
    return round(min(cand.wing_width, max(0.0, c_pay + p_pay)), 2)


def simulate_midday_butterfly_day(
    req: MiddayButterflySimRequest,
    *,
    live_ticks_dir: Path,
    cache_dir: Path,
) -> MiddayButterflySimResponse:
    """Build full minute-by-minute Midday Butterfly replay frames for a single historical/recorded trading day."""
    t_upper = req.ticker.strip().upper() or "SPX"
    target_date = req.date.strip()
    date.fromisoformat(target_date)  # raises ValueError on bad date format

    available = list_butterfly_simulation_dates(t_upper, live_ticks_dir, cache_dir)
    start_mins = _parse_cst_mins(req.start_time_cst)
    entry_mins = _parse_cst_mins(req.entry_time_cst)
    if entry_mins < BUTTERFLY_ALLOWED_MIN_MINS or entry_mins > BUTTERFLY_ALLOWED_MAX_MINS:
        raise ValueError(
            "Midday Butterfly entry_time_cst must be between 11:45 and 12:45 CST (avoid entering before 11:45 AM or after 12:45 PM CST)."
        )
    if entry_mins == BUTTERFLY_WINDOW_START_SECS // 60:
        end_entry_mins = (BUTTERFLY_HARD_CUTOFF_SECS // 60) - 1  # 12:00..12:14 (< 12:15:00 CST)
        window_end_str = "12:15"
    else:
        end_entry_mins = min(entry_mins + 2, BUTTERFLY_ALLOWED_MAX_MINS)
        window_end_str = f"{end_entry_mins // 60:02d}:{end_entry_mins % 60:02d}"
    fees = round(4.0 * req.fee_per_leg, 2)

    source: Last30mDataSource = "EMPTY"
    min_exp = target_date
    settle_spot = 0.0
    minute_records: list[dict[str, Any]] = []

    # 1. Prefer ThetaData 1m Parquet cache (complete RTH 08:30..15:00 CST bars + full chains)
    day_dir = cache_dir / f"{t_upper}_{target_date}_1m"
    bars_path = day_dir / "bars.parquet"
    chains_path = day_dir / "chains.parquet"
    if bars_path.exists() and chains_path.exists():
        bars_df = pl.read_parquet(bars_path).sort("bar_epoch")
        if not bars_df.is_empty():
            raw_bars = list(bars_df.iter_rows(named=True))
            settle_spot = round(float(raw_bars[-1]["close"]), 2)

            # Determine epoch window starting at start_mins
            target_bar_eps: list[int] = []
            for r in raw_bars:
                ep = int(r["bar_epoch"])
                dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                if (dt_c.hour * 60 + dt_c.minute) >= max(505, start_mins - 2):
                    target_bar_eps.append(ep)
            ep_lo = (min(target_bar_eps) - 60) if target_bar_eps else int(raw_bars[0]["bar_epoch"])

            sim_chains_lf = pl.scan_parquet(chains_path)
            sim_has_iv = "iv" in sim_chains_lf.collect_schema().names()
            sim_sel_cols = [
                "bar_epoch", "expiration", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "open_interest"
            ] + (["iv"] if sim_has_iv else [])
            sub_chains = (
                sim_chains_lf
                .filter(pl.col("bar_epoch") >= ep_lo)
                .select(sim_sel_cols)
                .collect()
            )
            if not sub_chains.is_empty():
                min_exp = str(sub_chains.select(pl.col("expiration").min()).item())
                all_by_ep: dict[int, list[tuple[float, str, float, float, float, float, float, float]]] = defaultdict(list)
                z0_tups_by_ep: dict[int, list[tuple[float, str, float, float, float, float, float, float]]] = defaultdict(list)
                z0_by_ep: dict[int, dict[str, dict[float, tuple[float, float, float, float]]]] = {}
                z0_iv_by_ep: dict[int, dict[str, dict[float, float]]] = {}
                for row in sub_chains.iter_rows():
                    if sim_has_iv:
                        cts_raw, exp, k, r_raw, bid, ask, mid, delta, gamma, oi, iv_raw = row
                    else:
                        cts_raw, exp, k, r_raw, bid, ask, mid, delta, gamma, oi = row
                        iv_raw = None
                    ep = int(cts_raw)
                    r = str(r_raw).upper()[:1]
                    if r not in ("C", "P"):
                        continue
                    kf = round(float(k), 2)
                    bf = float(bid) if (bid is not None and math.isfinite(bid)) else 0.0
                    af = float(ask) if (ask is not None and math.isfinite(ask)) else 0.0
                    mf = float(mid) if (mid is not None and math.isfinite(mid) and mid > 0.0) else 0.5 * (bf + af)
                    df_ = float(delta) if (delta is not None and math.isfinite(delta)) else 0.0
                    gf = float(gamma) if (gamma is not None and math.isfinite(gamma)) else 0.0
                    oif = float(oi) if (oi is not None and math.isfinite(oi)) else 0.0
                    tup = (kf, r, bf, af, mf, df_, gf, oif)
                    all_by_ep[ep].append(tup)
                    if str(exp) == min_exp:
                        z0_tups_by_ep[ep].append(tup)
                        bkt = z0_by_ep.setdefault(ep, {"C": {}, "P": {}})
                        bkt[r][kf] = (bf, af, mf, df_)
                        if sim_has_iv:
                            iv_pct = _norm_iv_pct(iv_raw)
                            if iv_pct > 0.0:
                                iv_bkt = z0_iv_by_ep.setdefault(ep, {"C": {}, "P": {}})
                                iv_bkt[r][kf] = iv_pct

                if all_by_ep:
                    source = "THETADATA_CACHE"
                    vix_by_ep = {
                        int(r["bar_epoch"]): (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2))
                        for r in raw_bars
                    }
                    max_c_ep = max(all_by_ep.keys())
                    probe_bars = raw_bars[-40:]
                    has_close_aligned = (
                        len(probe_bars) >= 5
                        and sum(1 for r in probe_bars if (int(r["bar_epoch"]) + 60) in all_by_ep)
                        >= max(3, len(probe_bars) // 2)
                    )
                    last_c_ep = -1
                    morn_open = float(raw_bars[0]["open"]) if raw_bars else 0.0
                    running_hi = 0.0
                    running_lo = 1e18

                    for r in raw_bars:
                        ep = int(r["bar_epoch"])
                        bar_hi = float(r["high"])
                        bar_lo = float(r["low"])
                        if bar_hi > running_hi:
                            running_hi = bar_hi
                        if 0.0 < bar_lo < running_lo:
                            running_lo = bar_lo
                        if has_close_aligned:
                            slice_ep = ep + 60
                            if slice_ep > max_c_ep:
                                continue
                            c_ep = slice_ep if slice_ep in all_by_ep else last_c_ep
                            if slice_ep in all_by_ep:
                                last_c_ep = slice_ep
                            vix_v, vix1d_v = vix_by_ep.get(slice_ep, (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)))
                        else:
                            slice_ep = ep
                            c_ep = ep if ep in all_by_ep else last_c_ep
                            if ep in all_by_ep:
                                last_c_ep = ep
                            vix_v, vix1d_v = round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)

                        dt_cst = datetime.fromtimestamp(slice_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                        mins = dt_cst.hour * 60 + dt_cst.minute
                        if mins < start_mins or c_ep not in all_by_ep or c_ep not in z0_by_ep:
                            continue
                        spot = float(r["close"])
                        morn_rng_pct, pos_in_rng = compute_morning_range_metrics(
                            morning_open=morn_open,
                            morning_high=running_hi,
                            morning_low=running_lo,
                            spot=spot,
                        )
                        net_gex, cw, pw, gf, em = _compute_gex_fast(all_by_ep[c_ep], spot)
                        z0_tups = z0_tups_by_ep.get(c_ep) or []
                        if z0_tups:
                            gex_0, cw_0, pw_0, _, _ = _compute_gex_fast(z0_tups, spot)
                            gex_0_v: Optional[float] = round(gex_0, 2)
                            cw_0_v: Optional[float] = round(cw_0, 2)
                            pw_0_v: Optional[float] = round(pw_0, 2)
                        else:
                            gex_0_v = cw_0_v = pw_0_v = None
                        minute_records.append(
                            {
                                "ep": slice_ep,
                                "mins": mins,
                                "time_cst": dt_cst.strftime("%H:%M CST"),
                                "spot": round(spot, 2),
                                "vix": vix_v,
                                "vix1d": vix1d_v,
                                "net_gex": net_gex,
                                "cw": cw,
                                "pw": pw,
                                "gf": gf,
                                "em": em,
                                "gex_0": gex_0_v,
                                "cw_0": cw_0_v,
                                "pw_0": pw_0_v,
                                "morn_rng_pct": morn_rng_pct,
                                "pos_in_rng": pos_in_rng,
                                "z_chain": z0_by_ep[c_ep],
                                "z_iv": z0_iv_by_ep.get(c_ep, {"C": {}, "P": {}}),
                            }
                        )

    # 2. Fallback to Recorded Live Ticks (e.g. today's live recorded session not yet in Parquet cache)
    if not minute_records:
        t_file = live_ticks_dir / f"{t_upper}_{target_date}_ticks.jsonl"
        c_file = live_ticks_dir / f"{t_upper}_{target_date}_chains.jsonl"
        if t_file.exists() and c_file.exists():
            tick_by_min: dict[int, tuple[float, float, float]] = {}
            last_spot = 0.0
            with t_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        sp = float(obj["spot"])
                        last_spot = sp
                        m_ep = (int(obj["epoch"]) // 60) * 60
                        tick_by_min[m_ep] = (sp, float(obj["vix"]), float(obj["vix1d"]))
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue
            settle_spot = round(last_spot, 2)
            seen_ep: set[int] = set()
            raw_mins: list[tuple[int, list[dict]]] = []
            with c_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        m_ep = int(obj["min_epoch"])
                        rows = obj.get("rows")
                        if m_ep in tick_by_min and isinstance(rows, list) and rows:
                            raw_mins.append((m_ep, rows))
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue
            raw_mins.sort(key=lambda x: x[0])
            rec_morn_open = 0.0
            rec_hi = 0.0
            rec_lo = 1e18
            for ep_k in sorted(tick_by_min.keys()):
                sp_k = tick_by_min[ep_k][0]
                if sp_k > 0.0:
                    rec_morn_open = sp_k
                    break
            for m_ep, rows in raw_mins:
                if m_ep in seen_ep:
                    continue
                seen_ep.add(m_ep)
                spot, vix_v, vix1d_v = tick_by_min[m_ep]
                if spot > rec_hi:
                    rec_hi = spot
                if 0.0 < spot < rec_lo:
                    rec_lo = spot
                dt_cst = datetime.fromtimestamp(m_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                mins = dt_cst.hour * 60 + dt_cst.minute
                if mins < start_mins:
                    continue
                morn_rng_pct, pos_in_rng = compute_morning_range_metrics(
                    morning_open=rec_morn_open,
                    morning_high=rec_hi,
                    morning_low=rec_lo,
                    spot=spot,
                )
                cdf = pl.DataFrame(rows)
                gex = compute_gex_metrics(cdf, spot, profile_window=1)
                exp_s, z_ch = _extract_0dte_chain_dict(cdf)
                gex_0_rec, cw_0_rec, pw_0_rec, z_iv_rec = _extract_0dte_metrics_from_df(cdf, spot)
                if exp_s:
                    min_exp = exp_s
                minute_records.append(
                    {
                        "ep": m_ep,
                        "mins": mins,
                        "time_cst": dt_cst.strftime("%H:%M CST"),
                        "spot": round(spot, 2),
                        "vix": round(vix_v, 2),
                        "vix1d": round(vix1d_v, 2),
                        "net_gex": gex.net_gex,
                        "cw": gex.call_wall,
                        "pw": gex.put_wall,
                        "gf": gex.gamma_flip,
                        "em": gex.expected_move,
                        "gex_0": gex_0_rec,
                        "cw_0": cw_0_rec,
                        "pw_0": pw_0_rec,
                        "morn_rng_pct": morn_rng_pct,
                        "pos_in_rng": pos_in_rng,
                        "z_chain": z_ch,
                        "z_iv": z_iv_rec,
                    }
                )
            if minute_records:
                source = "RECORDED_LIVE"

    if not minute_records:
        raise LookupError(
            f"No cached 1m or recorded live data found for {t_upper} on {target_date}. "
            f"Choose one of the {len(available)} available trading dates."
        )

    if settle_spot <= 0.0:
        settle_spot = minute_records[-1]["spot"]

    # Strictly causal pre-session rolling 10-trade kill switch state (dates strictly < target_date)
    _, _, ext50_pct_sim = get_live_mb_ext50_pct(t_upper, target_date, cache_dir)
    prior_dates = sorted(d for d in available if d < target_date)
    if prior_dates:
        try:
            prior_bt = run_midday_butterfly_backtest(
                MiddayButterflyBacktestRequest(
                    ticker=t_upper,
                    start_date=prior_dates[0],
                    end_date=prior_dates[-1],
                    wing_width=req.wing_width,
                    entry_time_cst=req.entry_time_cst,
                    require_pos_gex=req.require_pos_gex,
                    require_contango=req.require_contango,
                    skip_wednesday=req.skip_wednesday,
                    skip_thursday=req.skip_thursday,
                    skip_month_end=req.skip_month_end,
                    skip_extended_hod_rally=req.skip_extended_hod_rally,
                    require_inside_0dte_walls=req.require_inside_0dte_walls,
                    skip_steep_wing_smile=req.skip_steep_wing_smile,
                    skip_low_vix_hod_creep=req.skip_low_vix_hod_creep,
                    skip_overbought_low_vix=req.skip_overbought_low_vix,
                    fee_per_leg=req.fee_per_leg,
                    enforce_kill_switch=False,
                ),
                cache_dir,
            )
            sim_ks = prior_bt.kill_switch or _evaluate_mb_kill_switch([])
        except Exception:
            sim_ks = _evaluate_mb_kill_switch([])
    else:
        sim_ks = _evaluate_mb_kill_switch([])
    sim_ks_blocked = bool(req.enforce_kill_switch and sim_ks.status == "STAND_DOWN")

    # Walk chronologically minute-by-minute, locking in simulated entry & computing MTM P&L
    frames: list[MiddayButterflySimFrame] = []
    entry_frame_idx: Optional[int] = None
    active_ticket: Optional[MiddayButterflyCandidate] = None
    active_alt: Optional[MiddayButterflyCandidate] = None
    entry_time_actual = ""
    entry_spot_actual = 0.0
    peak_pnl = -1e18
    trough_pnl = 1e18
    final_lim_pnl: Optional[float] = None
    final_nat_pnl: Optional[float] = None

    total_bars = len(minute_records)
    for idx, rec in enumerate(minute_records):
        cur_mins = rec["mins"]
        minutes_to_entry = entry_mins - cur_mins
        spot = rec["spot"]
        net_gex = rec["net_gex"]
        vix_v = rec["vix"]
        vix1d_v = rec["vix1d"]
        # Compute live ATM candidate at this minute (strictly locked width, no alternate width)
        live_cand = pick_midday_iron_butterfly(
            rec["z_chain"],
            spot=spot,
            expiration=min_exp,
            ticker=t_upper,
            wing_width=req.wing_width,
            fee_per_leg=req.fee_per_leg,
        )
        _, _, wing_smile_iv_pts = compute_butterfly_wing_smile_iv(live_cand, rec.get("z_iv"))

        gates_eval = evaluate_midday_butterfly_gates(
            net_gex=net_gex,
            vix=vix_v,
            vix1d=vix1d_v,
            session_date=target_date,
            spot=spot,
            call_wall_0dte=rec.get("cw_0"),
            put_wall_0dte=rec.get("pw_0"),
            wing_smile_iv_pts=wing_smile_iv_pts,
            morning_range_pct=rec.get("morn_rng_pct"),
            pos_in_morning_range=rec.get("pos_in_rng"),
            ext_above_50dma_pct=ext50_pct_sim,
            require_pos_gex=req.require_pos_gex,
            require_contango=req.require_contango,
            skip_wednesday=req.skip_wednesday,
            skip_thursday=req.skip_thursday,
            skip_month_end=req.skip_month_end,
            skip_extended_hod_rally=req.skip_extended_hod_rally,
            require_inside_0dte_walls=req.require_inside_0dte_walls,
            skip_steep_wing_smile=req.skip_steep_wing_smile,
            skip_low_vix_hod_creep=req.skip_low_vix_hod_creep,
            skip_overbought_low_vix=req.skip_overbought_low_vix,
        )
        is_pos = gates_eval["is_pos_gex"]
        is_cont = gates_eval["is_contango"]
        in_window = entry_mins <= cur_mins <= end_entry_mins

        if in_window:
            g_clock = Last30mGateItem(
                key="clock",
                label="Midday Entry Window",
                status="PASS",
                value=f"{rec['time_cst']} • ACTIVE",
                detail=f"Inside strict {req.entry_time_cst}–{window_end_str} CST execution window (hard cutoff {window_end_str}:00 CST • hold to 15:00 CST).",
            )
        elif cur_mins < entry_mins:
            g_clock = Last30mGateItem(
                key="clock",
                label="Midday Entry Window",
                status="WAIT",
                value=f"T-{minutes_to_entry}m ({rec['time_cst']})",
                detail=f"Playbook entry window {req.entry_time_cst}–{window_end_str} CST (hold to 15:00 CST cash settlement).",
            )
        else:
            g_clock = Last30mGateItem(
                key="clock",
                label="Midday Entry Window",
                status="INFO" if active_ticket is not None else "FAIL",
                value=rec["time_cst"] if active_ticket is not None else f"{rec['time_cst']} • LOCKED",
                detail=(
                    f"Entered at {entry_time_actual} — holding 20-Wide ATM Butterfly to 15:00 CST cash settlement."
                    if active_ticket is not None
                    else f"Hard cutoff {window_end_str}:00 CST reached — no entry taken today."
                ),
            )

        gex_ok = gates_eval["gex_ok"]
        g_gex = Last30mGateItem(
            key="gex",
            label="Positive Dealer Gamma (≥ +$1.0B)",
            status="PASS" if gex_ok else "FAIL",
            value=(
                f"POS GEX ({_fmt_gex(net_gex)})"
                if is_pos
                else (
                    f"THIN GEX ({_fmt_gex(net_gex)} < +$1.0B)"
                    if net_gex > 0.0
                    else ("FLAT ($0)" if net_gex == 0.0 else f"NEG GEX ({_fmt_gex(net_gex)})")
                )
            ),
            detail=(
                "Strong long-gamma dealer pin (≥ +$1.0B) dampens afternoon moves and pins SPX near midday price."
                if is_pos
                else (
                    "THIN GAMMA BUFFER: Net GEX is below +$1.0B knife-edge floor — stands down to avoid gamma-flip breakdowns."
                    if net_gex > 0.0
                    else "NON-POSITIVE GAMMA: Butterfly strictly requires Net GEX ≥ +$1.0B — stands down."
                )
            ),
        )

        cont_ok = gates_eval["contango_ok"]
        g_vol = Last30mGateItem(
            key="volatility",
            label="Contango (VIX1D < VIX)",
            status="PASS" if cont_ok else "FAIL",
            value=f"VIX1D {vix1d_v:.2f} vs VIX {vix_v:.2f}",
            detail=(
                "Calm contango volatility term structure supports afternoon pinning."
                if is_cont
                else "Backwardation (VIX1D ≥ VIX) — elevated intraday tail risk; butterfly stands down."
            ),
        )

        shown_cand = active_ticket if active_ticket is not None else live_cand
        shown_alt = None
        fly_ok = shown_cand is not None

        g_fly = Last30mGateItem(
            key="butterfly",
            label=f"{int(req.wing_width)}-Wide ATM Butterfly",
            status="PASS" if fly_ok else "FAIL",
            value=(
                f"${shown_cand.credit_limit:.2f} Lim / Risk ${shown_cand.max_risk_contract:.0f}"
                if shown_cand is not None
                else "No liquid 4-leg fly"
            ),
            detail=(
                f"ATM {shown_cand.center_strike:.0f} • BE {shown_cand.lower_breakeven:.1f}–{shown_cand.upper_breakeven:.1f} "
                f"(R:R {shown_cand.reward_to_risk:.2f}x)"
                if shown_cand is not None
                else f"Could not price symmetrical {int(req.wing_width)}-wide 0DTE ATM Iron Butterfly."
            ),
        )
        g_walls0, g_smile, g_cal, g_hod, g_ob_lv = _build_pack_m3_gate_items(
            gates_eval=gates_eval,
            spot=spot,
            vix=vix_v,
            call_wall_0dte=rec.get("cw_0"),
            put_wall_0dte=rec.get("pw_0"),
            wing_smile_iv_pts=wing_smile_iv_pts,
            morning_range_pct=rec.get("morn_rng_pct"),
            pos_in_morning_range=rec.get("pos_in_rng"),
            skip_wednesday=req.skip_wednesday,
            skip_thursday=req.skip_thursday,
            skip_month_end=req.skip_month_end,
            skip_extended_hod_rally=req.skip_extended_hod_rally,
            require_inside_0dte_walls=req.require_inside_0dte_walls,
            skip_steep_wing_smile=req.skip_steep_wing_smile,
            skip_low_vix_hod_creep=req.skip_low_vix_hod_creep,
            ext_above_50dma_pct=ext50_pct_sim,
            skip_overbought_low_vix=req.skip_overbought_low_vix,
        )
        g_ks = Last30mGateItem(
            key="kill_switch",
            label="Rolling 10t Kill Switch",
            status="FAIL" if sim_ks_blocked else "PASS",
            value=(
                f"STAND-DOWN ({sim_ks.tripped_reason})"
                if sim_ks_blocked
                else f"ARMED ({sim_ks.trades_in_window}/10t · ${sim_ks.rolling_limit_pnl:+,.0f} · {sim_ks.rolling_win_rate_pct:.0f}% WR)"
            ),
            detail="Halts Midday Butterfly if rolling 10t PnL < -$1,800 OR WR < 40% (min 4 trades).",
        )
        gates = [g_ks, g_clock, g_gex, g_walls0, g_vol, g_smile, g_cal, g_hod, g_ob_lv, g_fly]
        setup_valid = (not sim_ks_blocked) and gates_eval["structural_ok"] and (live_cand is not None)

        # Trigger simulated fill on the FIRST qualifying bar inside the entry window
        if active_ticket is None and in_window and setup_valid and live_cand is not None:
            active_ticket = live_cand
            active_alt = None
            entry_frame_idx = idx
            entry_time_actual = rec["time_cst"]
            entry_spot_actual = spot
            shown_cand = active_ticket
            shown_alt = None

        # Readiness state & copy
        readiness: Last30mReadinessState
        if active_ticket is not None:
            is_last_bar = idx == (total_bars - 1) or cur_mins >= 900
            if idx == entry_frame_idx or in_window:
                readiness = "ACTIONABLE"
                headline = f"ACTIONABLE — Filled {int(req.wing_width)}-Wide ATM Iron Butterfly"
                subheadline = f"Filled at {entry_time_actual} (SPX {entry_spot_actual:.2f}) @ ${active_ticket.credit_limit:.2f} Limit. Holding to 15:00 CST cash settlement."
            elif is_last_bar:
                readiness = "POST_WINDOW"
                headline = f"15:00 CST CASH SETTLED — SPX {settle_spot:.2f}"
                subheadline = f"Entered {entry_time_actual} @ ${active_ticket.credit_limit:.2f} Lim • Settled at SPX {settle_spot:.2f}."
            else:
                readiness = "ACTIONABLE"
                headline = f"POSITION OPEN — Holding {int(req.wing_width)}-Wide ATM Butterfly to 15:00 CST"
                subheadline = f"Entered {entry_time_actual} @ ${active_ticket.credit_limit:.2f} Lim • Profit zone {active_ticket.lower_breakeven:.1f}–{active_ticket.upper_breakeven:.1f}."
        elif not setup_valid:
            readiness = "STAND_DOWN"
            reasons = [g.label for g in (g_ks, g_gex, g_walls0, g_vol, g_smile, g_cal, g_hod, g_ob_lv, g_fly) if g.status == "FAIL"]
            headline = "KILL SWITCH STAND-DOWN — Midday Butterfly Halted" if sim_ks_blocked else "STAND DOWN — No Qualified Butterfly"
            subheadline = f"Blocked by: {', '.join(reasons)}."
        elif cur_mins < entry_mins:
            readiness = "READY_BEFORE_WINDOW"
            headline = f"ARMED FOR {req.entry_time_cst} CST — {int(req.wing_width)}-Wide ATM Butterfly"
            subheadline = f"All structural gates currently PASS (T-{minutes_to_entry}m). Watching GEX & VIX1D into {req.entry_time_cst} CST."
        else:
            readiness = "POST_WINDOW"
            headline = f"POST-WINDOW — No Entry Triggered ({req.entry_time_cst} CST)"
            subheadline = "Entry window closed without all structural gates aligning."

        # Build live MTM / settlement position snapshot once filled
        pos_state: Optional[MiddayButterflySimPositionState] = None
        if active_ticket is not None:
            is_settled = idx == (total_bars - 1) or cur_mins >= 900
            if is_settled:
                c_pay = max(0.0, settle_spot - active_ticket.center_strike) - max(0.0, settle_spot - active_ticket.long_call_strike)
                p_pay = max(0.0, active_ticket.center_strike - settle_spot) - max(0.0, active_ticket.long_put_strike - settle_spot)
                payout = round(max(0.0, c_pay + p_pay), 2)
                s_lim = round((active_ticket.credit_limit - payout) * 100.0 - fees, 2)
                s_nat = round((active_ticket.credit_natural - payout) * 100.0 - fees, 2)
                final_lim_pnl = s_lim
                final_nat_pnl = s_nat
                cur_deb = payout
                unrl = s_lim
            else:
                cur_deb = _mark_butterfly_debit(active_ticket, rec["z_chain"], spot)
                unrl = round((active_ticket.credit_limit - cur_deb) * 100.0 - fees, 2)
                payout = None
                s_lim = None
                s_nat = None

            peak_pnl = max(peak_pnl, unrl)
            trough_pnl = min(trough_pnl, unrl)
            in_zone = active_ticket.lower_breakeven <= spot <= active_ticket.upper_breakeven
            dist_be = round(
                min(spot - active_ticket.lower_breakeven, active_ticket.upper_breakeven - spot),
                2,
            )
            max_prof = max(1.0, active_ticket.net_credit_contract)
            pos_state = MiddayButterflySimPositionState(
                status="SETTLED" if is_settled else "OPEN",
                entry_time_cst=entry_time_actual,
                entry_spot=round(entry_spot_actual, 2),
                ticket=active_ticket,
                current_mark_debit=cur_deb,
                unrealized_pnl=unrl,
                unrealized_pnl_pct_of_max=round((unrl / max_prof) * 100.0, 1),
                peak_unrealized_pnl=round(peak_pnl, 2),
                trough_unrealized_pnl=round(trough_pnl, 2),
                in_profit_zone=in_zone,
                dist_to_nearest_be_pts=dist_be,
                settled_spot=settle_spot if is_settled else None,
                settled_payout=payout,
                settled_limit_pnl=s_lim,
                settled_natural_pnl=s_nat,
            )

        frames.append(
            MiddayButterflySimFrame(
                bar_index=idx,
                time_epoch=rec["ep"],
                time_cst=rec["time_cst"],
                readiness=readiness,
                headline=headline,
                subheadline=subheadline,
                minutes_to_entry=minutes_to_entry,
                spot=spot,
                net_gex=net_gex,
                call_wall=rec["cw"],
                put_wall=rec["pw"],
                gamma_flip=rec["gf"],
                expected_move=rec["em"],
                vix=vix_v,
                vix1d=vix1d_v,
                is_pos_gex=is_pos,
                is_contango=is_cont,
                is_wednesday=gates_eval["is_wednesday"],
                is_thursday=gates_eval["is_thursday"],
                is_month_end=gates_eval["is_month_end"],
                call_wall_0dte=rec.get("cw_0"),
                put_wall_0dte=rec.get("pw_0"),
                net_gex_0dte=rec.get("gex_0"),
                is_inside_0dte_walls=gates_eval["is_inside_0dte_walls"],
                wing_smile_iv_pts=wing_smile_iv_pts,
                is_steep_wing_smile=gates_eval["is_steep_wing_smile"],
                morning_range_pct=rec.get("morn_rng_pct"),
                pos_in_morning_range=rec.get("pos_in_rng"),
                is_extended_hod_rally=gates_eval["is_extended_hod_rally"],
                is_low_vix_hod_creep=gates_eval["is_low_vix_hod_creep"],
                ext_above_50dma_pct=ext50_pct_sim,
                is_overbought_low_vix=gates_eval["is_overbought_low_vix"],
                gates=gates,
                recommendation=shown_cand,
                alt_width_recommendation=shown_alt,
                position=pos_state,
            )
        )

    return MiddayButterflySimResponse(
        ticker=t_upper,
        date=target_date,
        source=source,
        available_dates=available,
        wing_width=req.wing_width,
        entry_time_cst=req.entry_time_cst,
        start_time_cst=req.start_time_cst,
        require_pos_gex=req.require_pos_gex,
        require_contango=req.require_contango,
        skip_wednesday=req.skip_wednesday,
        skip_thursday=req.skip_thursday,
        skip_month_end=req.skip_month_end,
        skip_extended_hod_rally=req.skip_extended_hod_rally,
        require_inside_0dte_walls=req.require_inside_0dte_walls,
        skip_steep_wing_smile=req.skip_steep_wing_smile,
        skip_low_vix_hod_creep=req.skip_low_vix_hod_creep,
        skip_overbought_low_vix=req.skip_overbought_low_vix,
        total_frames=len(frames),
        entry_frame_index=entry_frame_idx,
        triggered=active_ticket is not None,
        settle_spot=settle_spot,
        final_limit_pnl=final_lim_pnl,
        final_natural_pnl=final_nat_pnl,
        enforce_kill_switch=req.enforce_kill_switch,
        kill_switch=sim_ks,
        frames=frames,
    )
