"""Long Strangles (Month-End) — Dedicated 2-Tranche 0DTE SPX Live, Simulated & Historical Engine.

Empirical 5-year (2022-2026, 1,188 full SPX sessions, 55 Month-End trading days) discovery:
- Mechanical pension / 60-40 / mutual-fund / JPM Collar month-end rebalancing creates persistent
  late-morning and closing-bell realized-move expansion (1.34x implied at 10:30, 1.26x at 14:45)
  that 0DTE option market makers systematically underprice.
- Zero overlap with Iron Condor (G3+) and Last 10 Mins (Option A+), both of which skip Month-End.

Plan 2B Live Parity Lock (Natural Ask->Bid Fills + $2.60/$5.20 fees):
  1. Primary Retail Pick (10:30 CST · Month-Ends, Skip FOMC, Skip Dealer POS-GEX Wall Pin):
     25-Delta Long Strangle with resting +200% TP (3.0x debit) + Breakeven Ratchet
     (+75% MFE arms protective floor at +10% above entry debit) or Hold to 15:00 CST Close.
     5Y Natural (N=37): 62.2% WR · +$32,460 (+87.2% ROI) · PF 4.44 · Max DD $2,375 · t = +3.32.
  2. Ultra-Low-Cost Bonus Pick (14:45 CST · Non-QE, No FOMC, Spread <=10%, IV/VIX <=1.80,
     Skip Neg-GEX Up-Month MTD > +1.5%):
     25-Delta Long Strangle, Hold 15m to 15:00 CST Cash Settlement.
     5Y Natural (N=24): 83.3% WR · +$16,670 (+201.0% ROI) · PF 26.87 · Max DD $285 · t = +4.91.
  Combined 2-Tranche Portfolio: 61 trades (43W/18L) · 70.5% WR · +$49,130 (+107.9% ROI) · PF 5.88 ·
  Max DD $2,660 · t = +4.76 · OOS (25-26) PF 10.55 · 5/5 Green Years.

Strictly Polars + Python stdlib (zero pandas).
"""

from __future__ import annotations

import calendar
import json
import math
import pickle
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

import polars as pl

from app.last30m import DEFAULT_FEE_PER_LEG
from app.models import (
    AlertEvent,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    LongStrangleBacktestRequest,
    LongStrangleBacktestResponse,
    LongStrangleBacktestSummary,
    LongStrangleBonusExitMode,
    LongStrangleKillSwitchStatus,
    LongStrangleKillSwitchTrancheStatus,
    LongStrangleLiveResponse,
    LongStranglePrimaryExitMode,
    LongStrangleSignal,
    LongStrangleSimFrame,
    LongStrangleSimPositionState,
    LongStrangleSimRequest,
    LongStrangleSimResponse,
    LongStrangleStructureMode,
    LongStrangleTradeRecord,
    LongStrangleTranche,
    LongStrangleTrancheReadiness,
    LongStrangleTrancheStats,
    LongStrangleTriggeredAlert,
    RawMarketSnapshot,
)
from app.predicted_close import _fk
from app.quant_engine import compute_gex_metrics
from app.strategy import is_fomc_decision_date, is_month_end_trading_date

CENTRAL_TZ = ZoneInfo("America/Chicago")

PRIMARY_ENTRY_MINS = 10 * 60 + 30        # 10:30 CST
PRIMARY_WINDOW_END_MINS = 10 * 60 + 34   # 10:34 CST (5-min live entry window)
PRIMARY_PRE_ARM_MINS = 10 * 60 + 15      # 10:15 CST

BONUS_ENTRY_MINS = 14 * 60 + 45          # 14:45 CST
BONUS_WINDOW_END_MINS = 14 * 60 + 48     # 14:48 CST (4-min live entry window)
BONUS_PRE_ARM_MINS = 14 * 60 + 30        # 14:30 CST

SIM_START_MINS = 10 * 60 + 15            # 10:15 CST (replay starts 15m before Primary 10:30)
MARKET_CLOSE_MINS = 15 * 60 + 0          # 15:00 CST

QUARTER_END_MONTHS = frozenset({3, 6, 9, 12})

# Plan 2C Live Parity Lock Defaults (adds Dec NYE stand-down + Morning Move Exhaustion < 1.90x RemEM)
PRIMARY_DEFAULT_SKIP_FOMC = True
PRIMARY_DEFAULT_SKIP_DEC_YEAR_END = True
PRIMARY_DEFAULT_MAX_AM_EXHAUST_RATIO = 1.90  # |AM Return (08:30->10:30)| / Remaining Implied Move < 1.90x
PRIMARY_DEFAULT_SKIP_POS_GEX_PIN = True
PRIMARY_DEFAULT_POS_GEX_MIN_B = 1.0          # +$1.0B 0DTE Net GEX inside [PW, CW]
PRIMARY_BE_ARM_MULT = 1.75                   # +75% MFE arms Breakeven Ratchet
PRIMARY_BE_FLOOR_MULT = 1.10                 # +10% protective floor above entry debit

BONUS_DEFAULT_MAX_SPREAD_PCT = 10.0
BONUS_DEFAULT_MAX_IV_VIX_RATIO = 1.80        # Cap ATM 0DTE IV / VIX <= 1.80x
BONUS_DEFAULT_SKIP_NEG_GEX_UP_MONTH = True
BONUS_DEFAULT_UP_MONTH_MTD_PCT = 1.5         # Skip 0DTE Net GEX < 0 when prior-day MTD > +1.5%

# Complete 2022–2027+ US FOMC decision dates — sourced from unified market_calendar
from app.market_calendar import FOMC_DECISION_DATES as _FOMC_DATES_5Y

LONG_STRANGLE_INDEX_DIRNAME = ".long_strangle_index_v3"
_LS_CACHE_LOCK = threading.Lock()
_LS_DAY_INDEX_MEM: dict[str, dict[str, tuple[int, dict[str, Any]]]] = {}

STRUCTURE_DELTAS: dict[LongStrangleStructureMode, Optional[float]] = {
    "STRANGLE_25D": 0.25,
    "STRANGLE_15D": 0.15,
    "STRADDLE": None,
}

# Known US market holidays that occasionally land on the final weekday of a month
_MONTH_END_HOLIDAYS = frozenset({
    "2023-05-29", "2024-05-27", "2025-05-26", "2026-05-25",
})


def is_quarter_end_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso falls in a Quarter-End month (Mar, Jun, Sep, Dec)."""
    try:
        m = int(trade_date_iso.strip()[5:7])
        return m in QUARTER_END_MONTHS
    except (ValueError, IndexError):
        return False


def is_december_year_end_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso falls in December (New Year's Eve fiscal dead-flow session)."""
    try:
        return int(trade_date_iso.strip()[5:7]) == 12
    except (ValueError, IndexError):
        return False


def compute_am_exhaust_ratio(
    spot: Optional[float],
    day_open: Optional[float],
    implied_move_pct: Optional[float],
) -> Optional[float]:
    """Return `|AM Return % (08:30 -> 10:30)| / Remaining 0DTE Implied Move %`."""
    if (
        spot is None
        or day_open is None
        or implied_move_pct is None
        or spot <= 0.0
        or day_open <= 0.0
        or implied_move_pct <= 0.0
    ):
        return None
    am_ret_pct = abs((float(spot) - float(day_open)) / float(day_open) * 100.0)
    return round(am_ret_pct / max(0.10, float(implied_move_pct)), 2)


def is_primary_am_exhaustion_blocked(
    spot: Optional[float],
    day_open: Optional[float],
    implied_move_pct: Optional[float],
    *,
    max_ratio: float = PRIMARY_DEFAULT_MAX_AM_EXHAUST_RATIO,
) -> bool:
    """Block Primary 10:30 when pre-10:30 morning dump/rip has already burned >= 1.90x remaining implied move."""
    if max_ratio <= 0.0:
        return False
    ratio = compute_am_exhaust_ratio(spot, day_open, implied_move_pct)
    return bool(ratio is not None and ratio >= max_ratio)


def is_fomc_month_end_date(trade_date_iso: str) -> bool:
    """Return True if trade_date_iso is an FOMC rate decision day (2022-2026 + live calendar)."""
    ds = trade_date_iso.strip()[:10]
    return ds in _FOMC_DATES_5Y or is_fomc_decision_date(ds)


def _last_weekday_of_month(year: int, month: int) -> date:
    from app.market_calendar import is_us_trading_day

    last_dom = calendar.monthrange(year, month)[1]
    d = date(year, month, last_dom)
    while not is_us_trading_day(d):
        d -= timedelta(days=1)
    return d


def next_month_end_info(session_date_iso: str) -> tuple[str, bool, int]:
    """Return (next_month_end_iso, is_quarter_end, calendar_days_until) from session_date_iso."""
    try:
        cur = datetime.strptime(session_date_iso.strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        cur = datetime.now(CENTRAL_TZ).date()
    me = _last_weekday_of_month(cur.year, cur.month)
    if cur > me:
        ny, nm = (cur.year + 1, 1) if cur.month == 12 else (cur.year, cur.month + 1)
        me = _last_weekday_of_month(ny, nm)
    me_iso = me.isoformat()
    return me_iso, (me.month in QUARTER_END_MONTHS), max(0, (me - cur).days)


def list_long_strangle_dates(cache_dir: Path, ticker: str = "SPX") -> tuple[list[str], list[str]]:
    """Return (all_cached_dates, month_end_dates) sorted ascending."""
    t_upper = ticker.strip().upper()
    prefix = f"{t_upper}_"
    all_dates: list[str] = []
    if cache_dir.exists():
        for p in cache_dir.iterdir():
            if p.is_dir() and p.name.startswith(prefix) and p.name.endswith("_1m"):
                parts = p.name.split("_")
                if len(parts) == 3 and (p / "bars.parquet").exists() and (p / "chains.parquet").exists():
                    all_dates.append(parts[1])
    all_dates = sorted(set(all_dates))
    me_dates = [d for d in all_dates if is_month_end_trading_date(d)]
    return all_dates, me_dates


def _pick_legs_from_rows(
    calls: list[dict[str, Any]],
    puts: list[dict[str, Any]],
    spot: float,
    structure_mode: LongStrangleStructureMode,
) -> Optional[tuple[dict[str, Any], dict[str, Any]]]:
    if not calls or not puts or spot <= 0.0:
        return None
    target_delta = STRUCTURE_DELTAS[structure_mode]
    if target_delta is None:
        c_by_k = {float(r["strike"]): r for r in calls if float(r["ask"]) > 0.0 and float(r["bid"]) >= 0.0}
        p_by_k = {float(r["strike"]): r for r in puts if float(r["ask"]) > 0.0 and float(r["bid"]) >= 0.0}
        common = [k for k in c_by_k if k in p_by_k]
        if not common:
            return None
        k_atm = min(common, key=lambda k: abs(k - spot))
        return c_by_k[k_atm], p_by_k[k_atm]

    c_cand = [
        r for r in calls
        if float(r["strike"]) >= spot and float(r["ask"]) > 0.0 and 0.01 <= float(r["delta"]) <= 0.48
    ]
    p_cand = [
        r for r in puts
        if float(r["strike"]) <= spot and float(r["ask"]) > 0.0 and -0.48 <= float(r["delta"]) <= -0.01
    ]
    if not c_cand or not p_cand:
        return None
    c_best = min(c_cand, key=lambda r: abs(float(r["delta"]) - target_delta))
    p_best = min(p_cand, key=lambda r: abs(abs(float(r["delta"])) - target_delta))
    tol = max(0.08, target_delta * 0.6)
    if abs(float(c_best["delta"]) - target_delta) > tol:
        return None
    if abs(abs(float(p_best["delta"])) - target_delta) > tol:
        return None
    if float(c_best["strike"]) <= float(p_best["strike"]):
        return None
    return c_best, p_best


def _compute_0dte_gex_snapshot(
    chain_0dte: pl.DataFrame,
    spot: float,
) -> tuple[Optional[float], Optional[float], Optional[float], Optional[bool]]:
    """Safely compute 0DTE Dealer Net GEX ($B), Call Wall, Put Wall, and Spot-In-Walls flag."""
    if (
        chain_0dte is None
        or chain_0dte.is_empty()
        or spot <= 0.0
        or "gamma" not in chain_0dte.columns
        or "open_interest" not in chain_0dte.columns
    ):
        return None, None, None, None
    gex = compute_gex_metrics(chain_0dte, spot)
    net_gex_b = round(float(gex.net_gex) / 1e9, 3)
    cw = round(float(gex.call_wall), 2)
    pw = round(float(gex.put_wall), 2)
    return net_gex_b, cw, pw, bool(pw <= spot <= cw)


def _compute_atm_iv_and_ratio(
    calls: list[dict[str, Any]],
    puts: list[dict[str, Any]],
    spot: float,
    vix: float,
) -> tuple[Optional[float], Optional[float]]:
    """Compute ATM 0DTE IV (%) and ATM IV / VIX ratio from straddle quotes."""
    atm_pair = _pick_legs_from_rows(calls, puts, spot, "STRADDLE")
    if atm_pair is None:
        return None, None
    c_iv_raw = float(atm_pair[0].get("iv") or 0.0)
    p_iv_raw = float(atm_pair[1].get("iv") or 0.0)
    if c_iv_raw <= 0.0 or p_iv_raw <= 0.0:
        return None, None
    avg_raw = 0.5 * (c_iv_raw + p_iv_raw)
    atm_iv_pct = round(avg_raw if avg_raw > 3.0 else avg_raw * 100.0, 2)
    iv_to_vix = round(atm_iv_pct / vix, 3) if vix > 0.0 else None
    return atm_iv_pct, iv_to_vix


def _read_day_open_close(cache_dir: Path, ticker: str, ds: str) -> Optional[tuple[float, float]]:
    bf = cache_dir / f"{ticker}_{ds}_1m" / "bars.parquet"
    if not bf.exists():
        return None
    try:
        df = pl.read_parquet(bf, columns=["bar_epoch", "open", "close"]).sort("bar_epoch")
        if df.is_empty():
            return None
        return float(df["open"][0]), float(df["close"][-1])
    except Exception:
        return None


def compute_prior_day_mtd_return_pct(
    cache_dir: Path,
    ticker: str,
    trade_date_iso: str,
    all_dates_asc: Optional[list[str]] = None,
) -> Optional[float]:
    """Strictly causal Prior-Day Month-to-Date SPX return (%) computed before market open on trade_date_iso."""
    t_upper = ticker.strip().upper() or "SPX"
    ds = trade_date_iso.strip()[:10]
    if all_dates_asc is None:
        all_dates_asc, _ = list_long_strangle_dates(cache_dir, t_upper)
    if not all_dates_asc:
        return None

    prior_days = [d for d in all_dates_asc if d < ds]
    if not prior_days:
        return None
    prev_day = prior_days[-1]
    prev_oc = _read_day_open_close(cache_dir, t_upper, prev_day)
    if prev_oc is None or prev_oc[1] <= 0.0:
        return None
    prev_close = prev_oc[1]

    ym = ds[:7]
    month_prior = [d for d in prior_days if d.startswith(ym)]
    prev_month_days = [d for d in prior_days if d < f"{ym}-01"]
    base_px: Optional[float] = None
    if prev_month_days:
        pm_oc = _read_day_open_close(cache_dir, t_upper, prev_month_days[-1])
        if pm_oc is not None and pm_oc[1] > 0.0:
            base_px = pm_oc[1]
    if base_px is None and month_prior:
        first_oc = _read_day_open_close(cache_dir, t_upper, month_prior[0])
        if first_oc is not None and first_oc[0] > 0.0:
            base_px = first_oc[0]
    if base_px is None or base_px <= 0.0:
        return None
    return round(100.0 * (prev_close - base_px) / base_px, 2)


def is_primary_pos_gex_pin_blocked(
    net_gex_0dte_b: Optional[float],
    spot_in_walls: Optional[bool],
    *,
    skip_pos_gex_pin: bool = PRIMARY_DEFAULT_SKIP_POS_GEX_PIN,
    min_b: float = PRIMARY_DEFAULT_POS_GEX_MIN_B,
) -> bool:
    """Block Primary 10:30 when dealers are meaningfully Long Gamma (>+$1.0B) AND spot is trapped inside [PW, CW]."""
    return bool(
        skip_pos_gex_pin
        and net_gex_0dte_b is not None
        and spot_in_walls is True
        and net_gex_0dte_b > min_b
    )


def is_bonus_iv_vix_blocked(
    iv_to_vix: Optional[float],
    *,
    max_ratio: float = BONUS_DEFAULT_MAX_IV_VIX_RATIO,
) -> bool:
    """Block Bonus 14:45 when 0DTE ATM IV is severely overpriced vs VIX (> 1.80x)."""
    return bool(max_ratio > 0.0 and iv_to_vix is not None and iv_to_vix > max_ratio)


def is_bonus_neg_gex_up_month_blocked(
    net_gex_0dte_b: Optional[float],
    mtd_ret_pct: Optional[float],
    *,
    skip_neg_gex_up_month: bool = BONUS_DEFAULT_SKIP_NEG_GEX_UP_MONTH,
    min_mtd_pct: float = BONUS_DEFAULT_UP_MONTH_MTD_PCT,
) -> bool:
    """Block Bonus 14:45 on Up-Months (prior-day MTD > +1.5%) with Negative 0DTE Dealer GEX (< 0)."""
    return bool(
        skip_neg_gex_up_month
        and net_gex_0dte_b is not None
        and mtd_ret_pct is not None
        and net_gex_0dte_b < 0.0
        and mtd_ret_pct > min_mtd_pct
    )


def _exit_rule_label(exit_mode: str) -> str:
    if exit_mode == "TP_200_BE":
        return "Resting +200% TP (3.0x) + Breakeven Ratchet (+75% Arm → +10% Floor) or Hold to Close"
    if exit_mode == "TP_200":
        return "Resting +200% TP (3.0x Debit) or Hold to 15:00 CST Close"
    if exit_mode == "TP_100":
        return "Resting +100% TP (2.0x Debit) or Hold to 15:00 CST Close"
    if exit_mode == "TR_50_25":
        return "Trail 25% off Peak (Armed at +50%) or Hold to Close"
    return "Hold to 15:00 CST Cash Settlement"


def _tp_mult_for_mode(exit_mode: str) -> Optional[float]:
    if exit_mode in ("TP_200_BE", "TP_200"):
        return 3.0
    if exit_mode == "TP_100":
        return 2.0
    return None


def _build_order_ticket(
    *,
    ticker: str,
    expiration: str,
    tranche_label: str,
    structure_mode: LongStrangleStructureMode,
    ck: float,
    pk: float,
    debit_nat: float,
    debit_mid: float,
    exit_mode: str,
) -> tuple[str, str]:
    struct_lbl = "LONG STRADDLE" if structure_mode == "STRADDLE" else f"LONG STRANGLE ({structure_mode.split('_')[1]})"
    tp_m = _tp_mult_for_mode(exit_mode)
    if exit_mode == "TP_200_BE":
        tp_str = (
            f" · Resting Limit Sell @ ${debit_nat * 3.0:.2f} (+200%)"
            f" · BE Ratchet: Arm @ ${debit_nat * PRIMARY_BE_ARM_MULT:.2f} (+75%) → Floor ${debit_nat * PRIMARY_BE_FLOOR_MULT:.2f} (+10%)"
        )
    elif tp_m:
        tp_str = f" · Resting Limit Sell @ ${debit_nat * tp_m:.2f} (+{int((tp_m - 1) * 100)}%)"
    else:
        tp_str = " · Hold to 15:00 CST Cash Settle"
    ticket = (
        f"{struct_lbl} [{tranche_label}] 1x {ticker} {expiration} · "
        f"BUY {_fk(ck)}C + BUY {_fk(pk)}P @ ${debit_nat:.2f} Ask (${debit_mid:.2f} Mid) Debit{tp_str}"
    )
    xsp_ref = f"1/10th XSP sizing equiv: ~${debit_nat * 10.0:,.0f} debit / contract"
    return ticket, xsp_ref


def _evaluate_exit_series(
    *,
    debit_nat: float,
    debit_mid: float,
    path_nat: list[tuple[str, float]],
    path_mid: list[tuple[str, float]],
    settle_intr: float,
    exit_mode: str,
    fee_per_leg: float,
) -> dict[str, Any]:
    """Strictly causal 1-minute evaluation of exit_mode on Natural and Mid series."""
    open_fee = fee_per_leg * 2.0
    rt_fee = fee_per_leg * 4.0

    max_nat = debit_nat
    for _, v in path_nat:
        if v > max_nat:
            max_nat = v
    mfe_pct = round(100.0 * (max_nat - debit_nat) / debit_nat, 1) if debit_nat > 0 else 0.0

    def _run_one(entry_c: float, series: list[tuple[str, float]]) -> tuple[float, float, str, str]:
        htc_pnl = round((settle_intr - entry_c) * 100.0 - open_fee, 2)
        if exit_mode == "HTC":
            return settle_intr, htc_pnl, "15:00", "CASH_SETTLED"
        if exit_mode == "TP_200_BE":
            tgt = entry_c * 3.0
            be_arm = entry_c * PRIMARY_BE_ARM_MULT
            be_floor = entry_c * PRIMARY_BE_FLOOR_MULT
            peak = entry_c
            be_armed = False
            for t_str, v in series:
                if v > peak:
                    peak = v
                if v >= tgt:
                    pnl = round((v - entry_c) * 100.0 - rt_fee, 2)
                    return v, pnl, t_str, "TP_+200%"
                if peak >= be_arm:
                    be_armed = True
                if be_armed and v <= be_floor:
                    pnl = round((v - entry_c) * 100.0 - rt_fee, 2)
                    return v, pnl, t_str, "BE_LOCK_+10%"
            return settle_intr, htc_pnl, "15:00", "CASH_SETTLED"
        tp_m = _tp_mult_for_mode(exit_mode)
        if tp_m is not None:
            tgt = entry_c * tp_m
            for t_str, v in series:
                if v >= tgt:
                    pnl = round((v - entry_c) * 100.0 - rt_fee, 2)
                    return v, pnl, t_str, f"TP_+{int((tp_m - 1) * 100)}%"
            return settle_intr, htc_pnl, "15:00", "CASH_SETTLED"
        if exit_mode == "TR_50_25":
            arm_px = entry_c * 1.50
            armed = False
            peak = entry_c
            for t_str, v in series:
                if v >= arm_px:
                    armed = True
                if v > peak:
                    peak = v
                if armed and v <= peak * 0.75:
                    pnl = round((v - entry_c) * 100.0 - rt_fee, 2)
                    return v, pnl, t_str, "TRAIL_STOP"
            return settle_intr, htc_pnl, "15:00", "CASH_SETTLED"
        return settle_intr, htc_pnl, "15:00", "CASH_SETTLED"

    ex_v_nat, pnl_nat, ex_t_nat, ex_r_nat = _run_one(debit_nat, path_nat)
    ex_v_mid, pnl_mid, _, _ = _run_one(debit_mid, path_mid)

    return {
        "exit_val_nat": round(ex_v_nat * 100.0, 2),
        "exit_val_mid": round(ex_v_mid * 100.0, 2),
        "pnl_nat": pnl_nat,
        "pnl_mid": pnl_mid,
        "exit_time_cst": ex_t_nat,
        "exit_reason": ex_r_nat,
        "mfe_pct": mfe_pct,
    }


# ---------------------------------------------------------------------------
# Historical Disk-Backed Index (Month-End Sessions)
# ---------------------------------------------------------------------------


def _index_single_month_end_day(
    cache_dir: Path,
    ticker: str,
    d_str: str,
    all_dates_asc: Optional[list[str]] = None,
) -> Optional[dict[str, Any]]:
    cdir = cache_dir / f"{ticker}_{d_str}_1m"
    bf = cdir / "bars.parquet"
    cf = cdir / "chains.parquet"
    if not bf.exists() or not cf.exists():
        return None
    try:
        bars_df = pl.read_parquet(bf).sort("bar_epoch")
        if bars_df.height < 60:
            return None
        chains_df = pl.read_parquet(cf)
        if chains_df.is_empty():
            return None
    except Exception:
        return None

    chains_0dte = chains_df.filter(pl.col("expiration") == d_str)
    if chains_0dte.is_empty():
        return None

    bar_mins: list[tuple[int, int, str, dict[str, Any]]] = []
    for r in bars_df.to_dicts():
        ep = int(r["bar_epoch"])
        dt = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        mins = dt.hour * 60 + dt.minute
        bar_mins.append((mins, ep, dt.strftime("%H:%M"), r))

    # Skip market half-days
    if bar_mins[-1][0] < 14 * 60 + 55:
        return None

    settle_spot = round(float(bar_mins[-1][3]["close"]), 2)
    day_open = round(float(bar_mins[0][3]["open"]), 2)

    target_entries: dict[LongStrangleTranche, tuple[int, int, str, dict[str, Any]]] = {}
    for tr, tgt_m in (("PRIMARY_1030", PRIMARY_ENTRY_MINS), ("BONUS_1445", BONUS_ENTRY_MINS)):
        for m, ep, t_lbl, r in bar_mins:
            if tgt_m <= m <= tgt_m + 3:
                target_entries[tr] = (m, ep, t_lbl, r)
                break

    if not target_entries:
        return None

    entry_epochs = [v[1] for v in target_entries.values()]
    query_epochs = sorted({ep for ep in entry_epochs} | {ep + 60 for ep in entry_epochs})
    snap_df = chains_0dte.filter(pl.col("bar_epoch").is_in(query_epochs))
    snaps_by_ep: dict[int, list[dict[str, Any]]] = {}
    for row in snap_df.to_dicts():
        snaps_by_ep.setdefault(int(row["bar_epoch"]), []).append(row)

    needed_keys: set[tuple[float, str]] = set()
    tranche_picks: dict[tuple[LongStrangleTranche, LongStrangleStructureMode], dict[str, Any]] = {}

    for tr, (entry_m, entry_ep, entry_lbl, brow) in target_entries.items():
        # Causal fill: bar[ep].close is known at ep + 60 -> pair with chains[ep + 60] (fallback ep only if absent)
        snap = snaps_by_ep.get(entry_ep + 60) or snaps_by_ep.get(entry_ep, [])
        if not snap:
            continue
        spot = round(float(brow["close"]), 2)
        vix = round(float(brow["vix"]), 2)
        calls = [r for r in snap if r["right"] == "C"]
        puts = [r for r in snap if r["right"] == "P"]

        snap_0dte_df = snap_df.filter(pl.col("bar_epoch") == entry_ep)
        net_gex_0_b, cw_0, pw_0, spot_in_walls = _compute_0dte_gex_snapshot(snap_0dte_df, spot)
        atm_iv_pct, iv_to_vix = _compute_atm_iv_and_ratio(calls, puts, spot, vix)

        atm_pair = _pick_legs_from_rows(calls, puts, spot, "STRADDLE")
        implied_move_pct = (
            round(100.0 * (float(atm_pair[0]["mid"]) + float(atm_pair[1]["mid"])) / spot, 3)
            if atm_pair is not None and spot > 0
            else 0.0
        )

        for smode in ("STRANGLE_25D", "STRANGLE_15D", "STRADDLE"):
            pair = atm_pair if smode == "STRADDLE" else _pick_legs_from_rows(calls, puts, spot, smode)
            if pair is None:
                continue
            c_row, p_row = pair
            ck, pk = float(c_row["strike"]), float(p_row["strike"])
            debit_nat = float(c_row["ask"]) + float(p_row["ask"])
            debit_mid = float(c_row["mid"]) + float(p_row["mid"])
            if debit_nat <= 0.05 or debit_mid <= 0.05:
                continue
            needed_keys.add((ck, "C"))
            needed_keys.add((pk, "P"))
            tranche_picks[(tr, smode)] = {
                "entry_ep": entry_ep,
                "entry_time_cst": entry_lbl,
                "spot": spot,
                "vix": vix,
                "implied_move_pct": implied_move_pct,
                "net_gex_0dte_b": net_gex_0_b,
                "call_wall": cw_0,
                "put_wall": pw_0,
                "spot_in_walls": spot_in_walls,
                "atm_iv_pct": atm_iv_pct,
                "iv_to_vix": iv_to_vix,
                "ck": ck,
                "pk": pk,
                "c_bid": float(c_row["bid"]),
                "c_mid": float(c_row["mid"]),
                "c_ask": float(c_row["ask"]),
                "p_bid": float(p_row["bid"]),
                "p_mid": float(p_row["mid"]),
                "p_ask": float(p_row["ask"]),
                "debit_nat": debit_nat,
                "debit_mid": debit_mid,
            }

    if not tranche_picks:
        return None

    needed_strikes = sorted({k for k, _ in needed_keys})
    sub_df = (
        chains_0dte
        .filter(pl.col("strike").is_in(needed_strikes))
        .select(["bar_epoch", "strike", "right", "bid", "mid"])
        .sort("bar_epoch")
    )
    series_map: dict[tuple[float, str], dict[int, tuple[float, float]]] = {}
    for ep, k, rt, bid, mid in sub_df.iter_rows():
        key = (float(k), str(rt))
        if key in needed_keys:
            series_map.setdefault(key, {})[int(ep)] = (float(bid), float(mid))

    entries_out: dict[str, dict[str, Any]] = {}
    for (tr, smode), info in tranche_picks.items():
        ck, pk = info["ck"], info["pk"]
        entry_ep = info["entry_ep"]
        c_ser = series_map.get((ck, "C"), {})
        p_ser = series_map.get((pk, "P"), {})
        last_cb, last_cm = info["c_bid"], info["c_mid"]
        last_pb, last_pm = info["p_bid"], info["p_mid"]
        path_nat: list[tuple[str, float]] = []
        path_mid: list[tuple[str, float]] = []
        for _, ep, t_lbl, _ in bar_mins:
            if ep <= entry_ep:
                continue
            if ep in c_ser:
                last_cb, last_cm = c_ser[ep]
            if ep in p_ser:
                last_pb, last_pm = p_ser[ep]
            path_nat.append((t_lbl, round(last_cb + last_pb, 4)))
            path_mid.append((t_lbl, round(last_cm + last_pm, 4)))

        settle_intr = round(max(0.0, settle_spot - ck) + max(0.0, pk - settle_spot), 4)
        spread_pct = (
            round(100.0 * (info["debit_nat"] - (info["c_bid"] + info["p_bid"])) / info["debit_nat"], 2)
            if info["debit_nat"] > 0.0
            else 0.0
        )
        entries_out[f"{tr}:{smode}"] = {
            "entry_time_cst": info["entry_time_cst"],
            "spot": info["spot"],
            "vix": info["vix"],
            "implied_move_pct": info["implied_move_pct"],
            "net_gex_0dte_b": info["net_gex_0dte_b"],
            "call_wall": info["call_wall"],
            "put_wall": info["put_wall"],
            "spot_in_walls": info["spot_in_walls"],
            "atm_iv_pct": info["atm_iv_pct"],
            "iv_to_vix": info["iv_to_vix"],
            "ck": ck,
            "pk": pk,
            "debit_nat": round(info["debit_nat"], 4),
            "debit_mid": round(info["debit_mid"], 4),
            "spread_pct": spread_pct,
            "settle_intr": settle_intr,
            "path_nat": path_nat,
            "path_mid": path_mid,
        }

    mtd_ret_pct = compute_prior_day_mtd_return_pct(cache_dir, ticker, d_str, all_dates_asc=all_dates_asc)
    return {
        "date": d_str,
        "is_quarter_end": is_quarter_end_date(d_str),
        "is_fomc": is_fomc_month_end_date(d_str),
        "mtd_ret_pct": mtd_ret_pct,
        "day_open": day_open,
        "settle_spot": settle_spot,
        "entries": entries_out,
    }


def _load_long_strangle_index(ticker: str, cache_dir: Path) -> list[dict[str, Any]]:
    t_upper = ticker.strip().upper()
    all_dates, me_dates = list_long_strangle_dates(cache_dir, t_upper)
    if not me_dates:
        return []

    idx_dir = cache_dir / LONG_STRANGLE_INDEX_DIRNAME
    idx_file = idx_dir / f"{t_upper}_long_strangle_v3.pkl"

    with _LS_CACHE_LOCK:
        mem = _LS_DAY_INDEX_MEM.get(t_upper)
        if mem is None:
            if idx_file.exists():
                try:
                    with open(idx_file, "rb") as f:
                        mem = pickle.load(f)
                except Exception:
                    mem = {}
            else:
                mem = {}
            _LS_DAY_INDEX_MEM[t_upper] = mem

        to_build: list[tuple[str, int]] = []
        for ds in me_dates:
            cf = cache_dir / f"{t_upper}_{ds}_1m" / "chains.parquet"
            try:
                mtime = int(cf.stat().st_mtime)
            except OSError:
                continue
            cached = mem.get(ds)
            if cached is None or cached[0] != mtime:
                to_build.append((ds, mtime))

    if to_build:
        built: dict[str, tuple[int, dict[str, Any]]] = {}

        def _worker(item: tuple[str, int]) -> tuple[str, int, Optional[dict[str, Any]]]:
            ds_w, mt_w = item
            return ds_w, mt_w, _index_single_month_end_day(cache_dir, t_upper, ds_w, all_dates_asc=all_dates)

        with ThreadPoolExecutor(max_workers=6) as ex:
            for ds_w, mt_w, rec in ex.map(_worker, to_build):
                if rec is not None:
                    built[ds_w] = (mt_w, rec)

        with _LS_CACHE_LOCK:
            mem = _LS_DAY_INDEX_MEM.setdefault(t_upper, {})
            mem.update(built)
            try:
                idx_dir.mkdir(parents=True, exist_ok=True)
                with open(idx_file, "wb") as f:
                    pickle.dump(mem, f, protocol=pickle.HIGHEST_PROTOCOL)
            except Exception:
                pass

    with _LS_CACHE_LOCK:
        mem = _LS_DAY_INDEX_MEM.get(t_upper, {})
        out = [mem[ds][1] for ds in me_dates if ds in mem]
    return out


# ---------------------------------------------------------------------------
# Historical Backtest Engine
# ---------------------------------------------------------------------------


def _compute_tranche_stats(trades: list[LongStrangleTradeRecord]) -> LongStrangleTrancheStats:
    n = len(trades)
    if n == 0:
        return LongStrangleTrancheStats()
    wins = sum(1 for t in trades if t.is_win)
    nat_vals = [t.natural_pnl for t in trades]
    mid_vals = [t.mid_pnl for t in trades]
    debs = [t.debit_natural for t in trades]
    tot_nat = round(sum(nat_vals), 2)
    tot_mid = round(sum(mid_vals), 2)
    tot_deb = sum(debs)
    gp_n = sum(v for v in nat_vals if v > 0)
    gl_n = abs(sum(v for v in nat_vals if v < 0))
    pf_n = round(gp_n / gl_n, 2) if gl_n > 0 else (99.0 if gp_n > 0 else 0.0)
    gp_m = sum(v for v in mid_vals if v > 0)
    gl_m = abs(sum(v for v in mid_vals if v < 0))
    pf_m = round(gp_m / gl_m, 2) if gl_m > 0 else (99.0 if gp_m > 0 else 0.0)

    eq = pk = dd = 0.0
    for v in nat_vals:
        eq += v
        if eq > pk:
            pk = eq
        if pk - eq > dd:
            dd = pk - eq

    mean = tot_nat / n
    var = sum((v - mean) ** 2 for v in nat_vals) / (n - 1) if n > 1 else 0.0
    sd = math.sqrt(var)
    t_stat = round(mean / (sd / math.sqrt(n)), 2) if sd > 0 and n > 1 else 0.0

    by_yr: dict[str, float] = defaultdict(float)
    for t in trades:
        by_yr[t.date[:4]] += t.natural_pnl
    gy = sum(1 for v in by_yr.values() if v > 0)

    return LongStrangleTrancheStats(
        trades=n,
        wins=wins,
        losses=n - wins,
        win_rate_pct=round(100.0 * wins / n, 1),
        avg_debit_natural=round(tot_deb / n, 2),
        total_natural_pnl=tot_nat,
        total_mid_pnl=tot_mid,
        roi_natural_pct=round(100.0 * tot_nat / tot_deb, 1) if tot_deb > 0 else 0.0,
        profit_factor_natural=pf_n,
        profit_factor_mid=pf_m,
        max_drawdown_natural=round(dd, 2),
        t_stat_natural=t_stat,
        green_years=gy,
        total_years=len(by_yr),
    )


def run_long_strangle_backtest(
    req: LongStrangleBacktestRequest,
    *,
    cache_dir: Path,
) -> LongStrangleBacktestResponse:
    t_upper = req.ticker.strip().upper()
    all_me_days = _load_long_strangle_index(t_upper, cache_dir)
    avail_start = all_me_days[0]["date"] if all_me_days else None
    avail_end = all_me_days[-1]["date"] if all_me_days else None

    start_d = req.start_date or avail_start or "2022-01-01"
    end_d = req.end_date or avail_end or "2026-12-31"
    days = [d for d in all_me_days if start_d <= d["date"] <= end_d]

    qe_days = sum(1 for d in days if d["is_quarter_end"])
    non_qe_days = len(days) - qe_days

    raw_trades: list[LongStrangleTradeRecord] = []
    cum_nat = 0.0
    cum_mid = 0.0
    peak_eq = 0.0
    max_dd = 0.0
    cur_consec = 0
    max_consec = 0

    yr_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "nat": 0.0, "mid": 0.0})
    mo_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "nat": 0.0, "mid": 0.0})
    equity_curve: list[Last30mEquityPoint] = []

    tranches_to_run: list[tuple[LongStrangleTranche, str, str]] = []
    if req.tranche_mode in ("BOTH", "PRIMARY_1030"):
        tranches_to_run.append(("PRIMARY_1030", "Primary 10:30 CST", req.primary_exit_mode))
    if req.tranche_mode in ("BOTH", "BONUS_1445"):
        tranches_to_run.append(("BONUS_1445", "Bonus 14:45 CST", req.bonus_exit_mode))

    for d in days:
        ds = d["date"]
        is_qe = bool(d["is_quarter_end"])
        settle = float(d["settle_spot"])
        day_nat = 0.0
        day_mid = 0.0
        day_had_trade = False

        for tr, tr_lbl, ex_mode in tranches_to_run:
            is_fomc_day = bool(d.get("is_fomc", is_fomc_month_end_date(ds)))
            mtd_ret = d.get("mtd_ret_pct")
            if tr == "PRIMARY_1030":
                if req.primary_skip_fomc and is_fomc_day:
                    continue
                if req.primary_skip_dec_year_end and is_december_year_end_date(ds):
                    continue
            if tr == "BONUS_1445":
                if req.bonus_skip_quarter_end and is_qe:
                    continue
                if req.bonus_skip_fomc and is_fomc_day:
                    continue
            entry = d["entries"].get(f"{tr}:{req.structure_mode}")
            if not entry:
                continue
            net_gex_b = entry.get("net_gex_0dte_b")
            spot_in_w = entry.get("spot_in_walls")
            iv_to_vix = entry.get("iv_to_vix")
            if tr == "PRIMARY_1030":
                if is_primary_pos_gex_pin_blocked(
                    net_gex_b,
                    spot_in_w,
                    skip_pos_gex_pin=req.primary_skip_pos_gex_pin,
                    min_b=req.primary_pos_gex_min_b,
                ):
                    continue
                if is_primary_am_exhaustion_blocked(
                    entry.get("spot"),
                    d.get("day_open"),
                    entry.get("implied_move_pct"),
                    max_ratio=req.primary_max_am_exhaust_ratio,
                ):
                    continue
            if tr == "BONUS_1445":
                if req.bonus_max_spread_pct > 0.0:
                    sp_pct = float(entry.get("spread_pct", 0.0))
                    if sp_pct > req.bonus_max_spread_pct:
                        continue
                if is_bonus_iv_vix_blocked(iv_to_vix, max_ratio=req.bonus_max_iv_vix_ratio):
                    continue
                if is_bonus_neg_gex_up_month_blocked(
                    net_gex_b,
                    mtd_ret,
                    skip_neg_gex_up_month=req.bonus_skip_neg_gex_up_month,
                    min_mtd_pct=req.bonus_up_month_mtd_pct,
                ):
                    continue

            debit_nat_pts = float(entry["debit_nat"])
            debit_mid_pts = float(entry["debit_mid"])
            res = _evaluate_exit_series(
                debit_nat=debit_nat_pts,
                debit_mid=debit_mid_pts,
                path_nat=entry["path_nat"],
                path_mid=entry["path_mid"],
                settle_intr=float(entry["settle_intr"]),
                exit_mode=ex_mode,
                fee_per_leg=req.fee_per_leg,
            )

            pnl_nat = float(res["pnl_nat"])
            pnl_mid = float(res["pnl_mid"])
            is_win = pnl_nat > 0.0
            debit_nat_ct = round(debit_nat_pts * 100.0, 2)
            debit_mid_ct = round(debit_mid_pts * 100.0, 2)
            roi_nat = round(100.0 * pnl_nat / debit_nat_ct, 1) if debit_nat_ct > 0 else 0.0

            cum_nat = round(cum_nat + pnl_nat, 2)
            cum_mid = round(cum_mid + pnl_mid, 2)
            peak_eq = max(peak_eq, cum_nat)
            max_dd = max(max_dd, round(peak_eq - cum_nat, 2))
            if is_win:
                cur_consec = 0
            else:
                cur_consec += 1
                max_consec = max(max_consec, cur_consec)

            day_nat += pnl_nat
            day_mid += pnl_mid
            day_had_trade = True

            for mp, key in ((yr_map, ds[:4]), (mo_map, ds[:7])):
                mp[key]["trades"] += 1
                mp[key]["wins"] += 1 if is_win else 0
                mp[key]["nat"] += pnl_nat
                mp[key]["mid"] += pnl_mid

            spot_e = float(entry["spot"])
            realized_pct = round(100.0 * abs(settle - spot_e) / spot_e, 3) if spot_e > 0 else 0.0

            raw_trades.append(
                LongStrangleTradeRecord(
                    date=ds,
                    tranche=tr,
                    tranche_label=tr_lbl,
                    structure_mode=req.structure_mode,
                    is_quarter_end=is_qe,
                    entry_time_cst=str(entry["entry_time_cst"]),
                    exit_time_cst=str(res["exit_time_cst"]),
                    exit_reason=str(res["exit_reason"]),
                    spot_at_entry=spot_e,
                    settle_spot=settle,
                    realized_move_pct=realized_pct,
                    implied_move_pct=float(entry["implied_move_pct"]),
                    vix=float(entry["vix"]),
                    call_strike=float(entry["ck"]),
                    put_strike=float(entry["pk"]),
                    debit_natural=debit_nat_ct,
                    debit_mid=debit_mid_ct,
                    exit_value_natural=float(res["exit_val_nat"]),
                    exit_value_mid=float(res["exit_val_mid"]),
                    natural_pnl=pnl_nat,
                    mid_pnl=pnl_mid,
                    roi_natural_pct=roi_nat,
                    mfe_pct=float(res["mfe_pct"]),
                    cumulative_natural_pnl=cum_nat,
                    is_win=is_win,
                    net_gex_0dte_b=net_gex_b,
                    spot_in_walls=spot_in_w,
                    iv_to_vix=iv_to_vix,
                    mtd_ret_pct=mtd_ret,
                )
            )

        if day_had_trade:
            equity_curve.append(
                Last30mEquityPoint(
                    date=ds,
                    daily_limit_pnl=round(day_mid, 2),
                    cumulative_limit_pnl=cum_mid,
                    cumulative_natural_pnl=cum_nat,
                )
            )

    comb_stats = _compute_tranche_stats(raw_trades)
    p_stats = _compute_tranche_stats([t for t in raw_trades if t.tranche == "PRIMARY_1030"])
    b_stats = _compute_tranche_stats([t for t in raw_trades if t.tranche == "BONUS_1445"])
    qe_stats = _compute_tranche_stats([t for t in raw_trades if t.is_quarter_end])
    nqe_stats = _compute_tranche_stats([t for t in raw_trades if not t.is_quarter_end])

    # Mid t-stat
    n_t = len(raw_trades)
    mid_vals = [t.mid_pnl for t in raw_trades]
    if n_t > 1:
        m_mu = sum(mid_vals) / n_t
        m_sd = math.sqrt(sum((v - m_mu) ** 2 for v in mid_vals) / (n_t - 1))
        t_mid = round(m_mu / (m_sd / math.sqrt(n_t)), 2) if m_sd > 0 else 0.0
    else:
        t_mid = 0.0

    avg_deb_mid = round(sum(t.debit_mid for t in raw_trades) / n_t, 2) if n_t > 0 else 0.0

    summary = LongStrangleBacktestSummary(
        total_month_end_days=len(days),
        quarter_end_days=qe_days,
        non_quarter_end_days=non_qe_days,
        total_trades=comb_stats.trades,
        wins=comb_stats.wins,
        losses=comb_stats.losses,
        win_rate_pct=comb_stats.win_rate_pct,
        avg_debit_natural=comb_stats.avg_debit_natural,
        avg_debit_mid=avg_deb_mid,
        total_natural_pnl=comb_stats.total_natural_pnl,
        total_mid_pnl=comb_stats.total_mid_pnl,
        roi_natural_pct=comb_stats.roi_natural_pct,
        profit_factor_natural=comb_stats.profit_factor_natural,
        profit_factor_mid=comb_stats.profit_factor_mid,
        max_drawdown_natural=round(max_dd, 2),
        t_stat_natural=comb_stats.t_stat_natural,
        t_stat_mid=t_mid,
        green_years=comb_stats.green_years,
        total_years=comb_stats.total_years,
        max_consecutive_losses=max_consec,
        primary_1030=p_stats,
        bonus_1445=b_stats,
        quarter_end_stats=qe_stats,
        non_quarter_end_stats=nqe_stats,
    )

    yearly = [
        Last30mPeriodPnl(
            period=k,
            trades=v["trades"],
            wins=v["wins"],
            win_rate_pct=round(100.0 * v["wins"] / v["trades"], 1) if v["trades"] else 0.0,
            limit_pnl=round(v["mid"], 2),
            natural_pnl=round(v["nat"], 2),
        )
        for k, v in sorted(yr_map.items())
    ]
    monthly = [
        Last30mPeriodPnl(
            period=k,
            trades=v["trades"],
            wins=v["wins"],
            win_rate_pct=round(100.0 * v["wins"] / v["trades"], 1) if v["trades"] else 0.0,
            limit_pnl=round(v["mid"], 2),
            natural_pnl=round(v["nat"], 2),
        )
        for k, v in sorted(mo_map.items())
    ]

    return LongStrangleBacktestResponse(
        ticker=t_upper,
        start_date=start_d,
        end_date=end_d,
        available_start_date=avail_start,
        available_end_date=avail_end,
        tranche_mode=req.tranche_mode,
        structure_mode=req.structure_mode,
        primary_exit_mode=req.primary_exit_mode,
        primary_skip_fomc=req.primary_skip_fomc,
        primary_skip_dec_year_end=req.primary_skip_dec_year_end,
        primary_max_am_exhaust_ratio=req.primary_max_am_exhaust_ratio,
        primary_skip_pos_gex_pin=req.primary_skip_pos_gex_pin,
        primary_pos_gex_min_b=req.primary_pos_gex_min_b,
        bonus_exit_mode=req.bonus_exit_mode,
        bonus_skip_quarter_end=req.bonus_skip_quarter_end,
        bonus_skip_fomc=req.bonus_skip_fomc,
        bonus_max_spread_pct=req.bonus_max_spread_pct,
        bonus_max_iv_vix_ratio=req.bonus_max_iv_vix_ratio,
        bonus_skip_neg_gex_up_month=req.bonus_skip_neg_gex_up_month,
        bonus_up_month_mtd_pct=req.bonus_up_month_mtd_pct,
        summary=summary,
        yearly=yearly,
        monthly=monthly,
        equity_curve=equity_curve,
        trades=list(reversed(raw_trades)),
    )


# ---------------------------------------------------------------------------
# Simulated 1-Minute Replay Engine (Zero Emails — Pure Replay)
# ---------------------------------------------------------------------------


def simulate_long_strangle_day(
    req: LongStrangleSimRequest,
    *,
    cache_dir: Path,
) -> LongStrangleSimResponse:
    t_upper = req.ticker.strip().upper()
    ds = req.date.strip()
    cdir = cache_dir / f"{t_upper}_{ds}_1m"
    bf = cdir / "bars.parquet"
    cf = cdir / "chains.parquet"
    if not bf.exists() or not cf.exists():
        raise ValueError(f"No cached 1m data for {t_upper} on {ds}")

    bars_df = pl.read_parquet(bf).sort("bar_epoch")
    chains_df = pl.read_parquet(cf).filter(pl.col("expiration") == ds)
    if bars_df.is_empty() or chains_df.is_empty():
        raise ValueError(f"Empty bars or 0DTE chain for {t_upper} on {ds}")

    is_me = is_month_end_trading_date(ds)
    is_qe = is_quarter_end_date(ds)

    bar_rows: list[tuple[int, int, str, dict[str, Any]]] = []
    for r in bars_df.to_dicts():
        ep = int(r["bar_epoch"])
        dt = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        mins = dt.hour * 60 + dt.minute
        bar_rows.append((mins, ep, dt.strftime("%H:%M"), r))

    day_open = round(float(bar_rows[0][3]["open"]), 2)
    day_high = max(float(r["high"]) for _, _, _, r in bar_rows)
    day_low = min(float(r["low"]) for _, _, _, r in bar_rows)
    settle_spot = round(float(bar_rows[-1][3]["close"]), 2)
    day_range_pct = round(100.0 * (day_high - day_low) / day_open, 2) if day_open > 0 else 0.0

    # Locate exact entry epochs for Primary 10:30 and Bonus 14:45
    entry_eps: dict[LongStrangleTranche, tuple[int, int, str, dict[str, Any]]] = {}
    for tr, tgt_m in (("PRIMARY_1030", PRIMARY_ENTRY_MINS), ("BONUS_1445", BONUS_ENTRY_MINS)):
        for m, ep, t_lbl, r in bar_rows:
            if tgt_m <= m <= tgt_m + 3:
                entry_eps[tr] = (m, ep, t_lbl, r)
                break

    can_trade_day = is_me or req.allow_non_month_end
    is_fomc_day = is_fomc_month_end_date(ds)
    is_half_day = bar_rows[-1][0] < 14 * 60 + 55
    mtd_ret_pct = compute_prior_day_mtd_return_pct(cache_dir, t_upper, ds)

    # Pick strikes at entry epochs
    picked: dict[LongStrangleTranche, dict[str, Any]] = {}
    skip_reasons: dict[LongStrangleTranche, str] = {}
    needed_keys: set[tuple[float, str]] = set()

    for tr, tr_lbl, ex_mode in (
        ("PRIMARY_1030", "Primary 10:30 CST", req.primary_exit_mode),
        ("BONUS_1445", "Bonus 14:45 CST", req.bonus_exit_mode),
    ):
        if req.tranche_mode != "BOTH" and req.tranche_mode != tr:
            skip_reasons[tr] = f"Disabled by tranche mode ({req.tranche_mode})"
            continue
        if not can_trade_day:
            skip_reasons[tr] = "Not a Month-End trading day (enable Research Override to test)"
            continue
        if is_half_day:
            skip_reasons[tr] = "Skipped: Market half-day / early close session (closes before 15:00 CST)"
            continue
        if tr == "PRIMARY_1030" and req.primary_skip_fomc and is_fomc_day:
            skip_reasons[tr] = "Skipped: FOMC Decision Day overlap (elevated pre-Fed IV crush risk)"
            continue
        if tr == "PRIMARY_1030" and req.primary_skip_dec_year_end and is_december_year_end_date(ds):
            skip_reasons[tr] = "Skipped: December Year-End / NYE Dead-Flow Guard (books closed T-1; holiday afternoon IV crush)"
            continue
        if tr == "BONUS_1445" and req.bonus_skip_quarter_end and is_qe:
            skip_reasons[tr] = "Skipped: Quarter-End Month-End (JPM Collar resolves earlier; 10:30 Primary only)"
            continue
        if tr == "BONUS_1445" and req.bonus_skip_fomc and is_fomc_day:
            skip_reasons[tr] = "Skipped: FOMC Decision Day overlap (elevated post-Fed IV at 14:45)"
            continue
        if tr not in entry_eps:
            skip_reasons[tr] = f"No {tr_lbl} bar in cached session (half-day or incomplete data)"
            continue

        _, ep, t_lbl, brow = entry_eps[tr]
        spot = round(float(brow["close"]), 2)
        vix = round(float(brow["vix"]), 2)
        snap_df_ep = chains_df.filter(pl.col("bar_epoch") == ep)
        snap = snap_df_ep.to_dicts()
        calls = [r for r in snap if r["right"] == "C"]
        puts = [r for r in snap if r["right"] == "P"]
        net_gex_b, cw_0, pw_0, spot_in_w = _compute_0dte_gex_snapshot(snap_df_ep, spot)
        _, iv_to_vix = _compute_atm_iv_and_ratio(calls, puts, spot, vix)

        if tr == "PRIMARY_1030" and is_primary_pos_gex_pin_blocked(
            net_gex_b,
            spot_in_w,
            skip_pos_gex_pin=req.primary_skip_pos_gex_pin,
            min_b=req.primary_pos_gex_min_b,
        ):
            skip_reasons[tr] = (
                f"Skipped: Dealer Positive-Gamma Wall Pin (0DTE Net GEX +{net_gex_b:.2f}B > +${req.primary_pos_gex_min_b:.1f}B "
                f"& Spot {spot:.0f} trapped in [{pw_0:.0f}–{cw_0:.0f}])"
            )
            continue

        if tr == "PRIMARY_1030":
            atm_p = _pick_legs_from_rows(calls, puts, spot, "STRADDLE")
            imp_pct_sim = (
                round(100.0 * (float(atm_p[0]["mid"]) + float(atm_p[1]["mid"])) / spot, 3)
                if atm_p is not None and spot > 0
                else 0.0
            )
            if is_primary_am_exhaustion_blocked(
                spot,
                day_open,
                imp_pct_sim,
                max_ratio=req.primary_max_am_exhaust_ratio,
            ):
                am_r = compute_am_exhaust_ratio(spot, day_open, imp_pct_sim) or 0.0
                am_chg = (spot - day_open) / day_open * 100.0 if day_open > 0 else 0.0
                skip_reasons[tr] = (
                    f"Skipped: Morning Move Exhaustion Guard (AM {am_chg:+.2f}% = {am_r:.2f}x Rem EM >= {req.primary_max_am_exhaust_ratio:.2f}x)"
                )
                continue

        if tr == "BONUS_1445" and is_bonus_iv_vix_blocked(iv_to_vix, max_ratio=req.bonus_max_iv_vix_ratio):
            skip_reasons[tr] = (
                f"Skipped: Overpriced 0DTE IV Guard (ATM IV / VIX {iv_to_vix:.2f}x > {req.bonus_max_iv_vix_ratio:.2f}x)"
            )
            continue

        if tr == "BONUS_1445" and is_bonus_neg_gex_up_month_blocked(
            net_gex_b,
            mtd_ret_pct,
            skip_neg_gex_up_month=req.bonus_skip_neg_gex_up_month,
            min_mtd_pct=req.bonus_up_month_mtd_pct,
        ):
            skip_reasons[tr] = (
                f"Skipped: Up-Month Neg-GEX d-Quote Guard (0DTE Net GEX {net_gex_b:+.2f}B < 0 & MTD {mtd_ret_pct:+.2f}% > +{req.bonus_up_month_mtd_pct:.1f}%)"
            )
            continue

        pair = _pick_legs_from_rows(calls, puts, spot, req.structure_mode)
        if pair is None:
            skip_reasons[tr] = f"No valid {req.structure_mode} strikes available at {t_lbl}"
            continue
        c_row, p_row = pair
        ck, pk = float(c_row["strike"]), float(p_row["strike"])
        d_nat = round(float(c_row["ask"]) + float(p_row["ask"]), 4)
        d_mid = round(float(c_row["mid"]) + float(p_row["mid"]), 4)
        sp_pct = (
            round(100.0 * (d_nat - (float(c_row["bid"]) + float(p_row["bid"]))) / d_nat, 2)
            if d_nat > 0.0
            else 0.0
        )
        if tr == "BONUS_1445" and req.bonus_max_spread_pct > 0.0 and sp_pct > req.bonus_max_spread_pct:
            skip_reasons[tr] = (
                f"Skipped: Wide 14:45 bid-ask spread ({sp_pct:.1f}% > {req.bonus_max_spread_pct:.0f}% liquidity guard)"
            )
            continue
        tp_m = _tp_mult_for_mode(ex_mode)
        be_floor_pts = round(d_nat * PRIMARY_BE_FLOOR_MULT, 2) if ex_mode == "TP_200_BE" else None
        ticket, _ = _build_order_ticket(
            ticker=t_upper,
            expiration=ds,
            tranche_label=tr_lbl,
            structure_mode=req.structure_mode,
            ck=ck,
            pk=pk,
            debit_nat=d_nat,
            debit_mid=d_mid,
            exit_mode=ex_mode,
        )
        picked[tr] = {
            "entry_ep": ep,
            "entry_time_cst": t_lbl,
            "ck": ck,
            "pk": pk,
            "debit_nat": d_nat,
            "debit_mid": d_mid,
            "tp_target": round(d_nat * tp_m, 2) if tp_m else None,
            "be_floor_pts": be_floor_pts,
            "exit_mode": ex_mode,
            "ticket": ticket,
            "last_cb": float(c_row["bid"]),
            "last_cm": float(c_row["mid"]),
            "last_pb": float(p_row["bid"]),
            "last_pm": float(p_row["mid"]),
            "closed": False,
            "status": "WAITING",
            "peak_nat": d_nat,
            "peak_mid": d_mid,
            "armed": False,
            "be_armed": False,
            "be_armed_mid": False,
            "mfe_pct": 0.0,
            "exit_time_cst": None,
            "exit_reason": None,
            "final_val_nat": None,
            "final_val_mid": None,
            "final_pnl_nat": None,
            "final_pnl_mid": None,
        }
        needed_keys.add((ck, "C"))
        needed_keys.add((pk, "P"))

    series_map: dict[tuple[float, str], dict[int, tuple[float, float]]] = {}
    if needed_keys:
        strikes_needed = sorted({k for k, _ in needed_keys})
        sub = (
            chains_df
            .filter(pl.col("strike").is_in(strikes_needed))
            .select(["bar_epoch", "strike", "right", "bid", "mid"])
            .sort("bar_epoch")
        )
        for ep, k, rt, bid, mid in sub.iter_rows():
            key = (float(k), str(rt))
            if key in needed_keys:
                series_map.setdefault(key, {})[int(ep)] = (float(bid), float(mid))

    open_fee = req.fee_per_leg * 2.0
    rt_fee = req.fee_per_leg * 4.0

    def _step_tranche(
        tr: LongStrangleTranche, tr_lbl: str, ep: int, t_lbl: str, mins: int, is_last: bool
    ) -> LongStrangleSimPositionState:
        if tr not in picked:
            return LongStrangleSimPositionState(
                tranche=tr,
                tranche_label=tr_lbl,
                status="SKIPPED",
                skip_reason=skip_reasons.get(tr, "Skipped"),
            )
        st = picked[tr]
        if ep < st["entry_ep"]:
            return LongStrangleSimPositionState(
                tranche=tr,
                tranche_label=tr_lbl,
                status="WAITING",
            )

        ck, pk = st["ck"], st["pk"]
        c_ser = series_map.get((ck, "C"), {})
        p_ser = series_map.get((pk, "P"), {})
        if ep in c_ser:
            st["last_cb"], st["last_cm"] = c_ser[ep]
        if ep in p_ser:
            st["last_pb"], st["last_pm"] = p_ser[ep]

        if not st["closed"]:
            d_nat = st["debit_nat"]
            d_mid = st["debit_mid"]
            if ep == st["entry_ep"]:
                st["status"] = "OPEN"
                cur_nat = round(st["last_cb"] + st["last_pb"], 2)
                cur_mid = round(st["last_cm"] + st["last_pm"], 2)
                mtm_nat = round((cur_nat - d_nat) * 100.0 - open_fee, 2)
                mtm_mid = round((cur_mid - d_mid) * 100.0 - open_fee, 2)
            else:
                cur_nat = round(st["last_cb"] + st["last_pb"], 4)
                cur_mid = round(st["last_cm"] + st["last_pm"], 4)
                if cur_nat > st["peak_nat"]:
                    st["peak_nat"] = cur_nat
                st["mfe_pct"] = round(max(st["mfe_pct"], 100.0 * (cur_nat - d_nat) / d_nat), 1)
                ex_mode = st["exit_mode"]
                tp_m = _tp_mult_for_mode(ex_mode)
                if tp_m is not None and cur_nat >= d_nat * tp_m:
                    st["closed"] = True
                    st["status"] = "TP_HIT"
                    st["exit_time_cst"] = t_lbl
                    st["exit_reason"] = f"TP_+{int((tp_m - 1) * 100)}%"
                    st["final_val_nat"] = round(cur_nat, 2)
                    st["final_val_mid"] = round(cur_mid, 2)
                    st["final_pnl_nat"] = round((cur_nat - d_nat) * 100.0 - rt_fee, 2)
                    st["final_pnl_mid"] = round((cur_mid - d_mid) * 100.0 - rt_fee, 2)
                elif ex_mode == "TP_200_BE":
                    if st["peak_nat"] >= d_nat * PRIMARY_BE_ARM_MULT:
                        st["be_armed"] = True
                    if st["be_armed"] and cur_nat <= d_nat * PRIMARY_BE_FLOOR_MULT:
                        st["closed"] = True
                        st["status"] = "BE_LOCK"
                        st["exit_time_cst"] = t_lbl
                        st["exit_reason"] = "BE_LOCK_+10%"
                        st["final_val_nat"] = round(cur_nat, 2)
                        st["final_val_mid"] = round(cur_mid, 2)
                        st["final_pnl_nat"] = round((cur_nat - d_nat) * 100.0 - rt_fee, 2)
                        st["final_pnl_mid"] = round((cur_mid - d_mid) * 100.0 - rt_fee, 2)
                elif ex_mode == "TR_50_25":
                    if cur_nat >= d_nat * 1.50:
                        st["armed"] = True
                    if st["armed"] and cur_nat <= st["peak_nat"] * 0.75:
                        st["closed"] = True
                        st["status"] = "TRAIL_STOP"
                        st["exit_time_cst"] = t_lbl
                        st["exit_reason"] = "TRAIL_STOP"
                        st["final_val_nat"] = round(cur_nat, 2)
                        st["final_val_mid"] = round(cur_mid, 2)
                        st["final_pnl_nat"] = round((cur_nat - d_nat) * 100.0 - rt_fee, 2)
                        st["final_pnl_mid"] = round((cur_mid - d_mid) * 100.0 - rt_fee, 2)
                if not st["closed"] and (is_last or mins >= MARKET_CLOSE_MINS):
                    intr = round(max(0.0, settle_spot - ck) + max(0.0, pk - settle_spot), 4)
                    st["closed"] = True
                    st["status"] = "CASH_SETTLED"
                    st["exit_time_cst"] = "15:00"
                    st["exit_reason"] = "CASH_SETTLED"
                    st["final_val_nat"] = round(intr, 2)
                    st["final_val_mid"] = round(intr, 2)
                    st["final_pnl_nat"] = round((intr - d_nat) * 100.0 - open_fee, 2)
                    st["final_pnl_mid"] = round((intr - d_mid) * 100.0 - open_fee, 2)

                if st["closed"]:
                    cur_nat = st["final_val_nat"]
                    cur_mid = st["final_val_mid"]
                    mtm_nat = st["final_pnl_nat"]
                    mtm_mid = st["final_pnl_mid"]
                else:
                    mtm_nat = round((cur_nat - d_nat) * 100.0 - open_fee, 2)
                    mtm_mid = round((cur_mid - d_mid) * 100.0 - open_fee, 2)
                    cur_nat = round(cur_nat, 2)
                    cur_mid = round(cur_mid, 2)
        else:
            cur_nat = st["final_val_nat"]
            cur_mid = st["final_val_mid"]
            mtm_nat = st["final_pnl_nat"]
            mtm_mid = st["final_pnl_mid"]

        d_nat_ct = st["debit_nat"] * 100.0
        roi_pct = round(100.0 * mtm_nat / d_nat_ct, 1) if d_nat_ct > 0 else 0.0

        return LongStrangleSimPositionState(
            tranche=tr,
            tranche_label=tr_lbl,
            status=st["status"],
            entry_time_cst=st["entry_time_cst"],
            call_strike=ck,
            put_strike=pk,
            debit_natural=round(st["debit_nat"], 2),
            debit_mid=round(st["debit_mid"], 2),
            tp_target_pts=st["tp_target"],
            be_armed=bool(st["be_armed"]),
            be_floor_pts=st["be_floor_pts"],
            current_value_nat=cur_nat,
            current_value_mid=cur_mid,
            mtm_pnl_nat=mtm_nat,
            mtm_pnl_mid=mtm_mid,
            mtm_roi_nat_pct=roi_pct,
            mfe_pct=st["mfe_pct"],
            exit_time_cst=st["exit_time_cst"],
            exit_reason=st["exit_reason"],
            order_ticket=st["ticket"],
        )

    sim_bars = [b for b in bar_rows if b[0] >= SIM_START_MINS]
    if not sim_bars:
        sim_bars = bar_rows

    frames: list[LongStrangleSimFrame] = []
    for idx_i, (mins, ep, t_lbl, brow) in enumerate(sim_bars):
        is_last = idx_i == len(sim_bars) - 1
        p_state = _step_tranche("PRIMARY_1030", "Primary 10:30 CST", ep, t_lbl, mins, is_last)
        b_state = _step_tranche("BONUS_1445", "Bonus 14:45 CST", ep, t_lbl, mins, is_last)
        c_nat = round((p_state.mtm_pnl_nat or 0.0) + (b_state.mtm_pnl_nat or 0.0), 2)
        c_mid = round((p_state.mtm_pnl_mid or 0.0) + (b_state.mtm_pnl_mid or 0.0), 2)
        frames.append(
            LongStrangleSimFrame(
                time_cst=t_lbl,
                epoch=ep,
                spot=round(float(brow["close"]), 2),
                vix=round(float(brow["vix"]), 2),
                primary_pos=p_state,
                bonus_pos=b_state,
                combined_pnl_nat=c_nat,
                combined_pnl_mid=c_mid,
            )
        )

    last_f = frames[-1]
    return LongStrangleSimResponse(
        ticker=t_upper,
        date=ds,
        is_month_end=is_me,
        is_quarter_end=is_qe,
        day_open=day_open,
        settle_spot=settle_spot,
        day_range_pct=day_range_pct,
        tranche_mode=req.tranche_mode,
        structure_mode=req.structure_mode,
        primary_exit_mode=req.primary_exit_mode,
        primary_skip_fomc=req.primary_skip_fomc,
        primary_skip_dec_year_end=req.primary_skip_dec_year_end,
        primary_max_am_exhaust_ratio=req.primary_max_am_exhaust_ratio,
        primary_skip_pos_gex_pin=req.primary_skip_pos_gex_pin,
        primary_pos_gex_min_b=req.primary_pos_gex_min_b,
        bonus_exit_mode=req.bonus_exit_mode,
        bonus_skip_quarter_end=req.bonus_skip_quarter_end,
        bonus_skip_fomc=req.bonus_skip_fomc,
        bonus_max_spread_pct=req.bonus_max_spread_pct,
        bonus_max_iv_vix_ratio=req.bonus_max_iv_vix_ratio,
        bonus_skip_neg_gex_up_month=req.bonus_skip_neg_gex_up_month,
        bonus_up_month_mtd_pct=req.bonus_up_month_mtd_pct,
        frames=frames,
        final_primary=last_f.primary_pos,
        final_bonus=last_f.bonus_pos,
        combined_final_pnl_nat=last_f.combined_pnl_nat,
        combined_final_pnl_mid=last_f.combined_pnl_mid,
    )


# ---------------------------------------------------------------------------
# Live Signal Construction, Live MTM Update, Live Readiness & Alert Formatter
# ---------------------------------------------------------------------------


from app.market_calendar import (
    is_us_half_day,
    market_close_cst_minutes,
)
from app.safety_utils import is_valid_live_option_quote, resolve_live_exit_bid

_LS_ZERO_BID_STREAK: dict[tuple[str, str], tuple[int, int]] = {}


def _extract_0dte_chain_df(snapshot: RawMarketSnapshot, session_date: str) -> pl.DataFrame:
    df = snapshot.chain
    if df is None or df.is_empty():
        return pl.DataFrame()
    if "expiration" in df.columns:
        return df.filter(pl.col("expiration").cast(pl.Utf8) == session_date)
    return df


def _extract_0dte_rows_from_snapshot(snapshot: RawMarketSnapshot, session_date: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    df = _extract_0dte_chain_df(snapshot, session_date)
    if df.is_empty():
        return [], []
    calls: list[dict[str, Any]] = []
    puts: list[dict[str, Any]] = []
    for row in df.to_dicts():
        rt = str(row.get("right", "")).upper()[:1]
        try:
            k_val = float(row.get("strike", 0.0) or 0.0)
            bid = float(row.get("bid", 0.0) or 0.0)
            ask = float(row.get("ask", 0.0) or 0.0)
            raw_mid = row.get("mid")
            mid = float(raw_mid) if (raw_mid is not None and math.isfinite(float(raw_mid)) and float(raw_mid) > 0.0) else ((bid + ask) / 2.0)
            dl = float(row.get("delta", 0.0) or 0.0)
            iv = float(row.get("iv", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        if not (k_val > 0.0 and is_valid_live_option_quote(bid, ask) and math.isfinite(dl)):
            continue
        rec = {
            "strike": k_val,
            "right": rt,
            "bid": bid,
            "ask": ask,
            "mid": mid,
            "delta": dl,
            "iv": iv if math.isfinite(iv) else 0.0,
        }
        if rt == "C":
            calls.append(rec)
        elif rt == "P":
            puts.append(rec)
    return calls, puts


def build_long_strangle_signal(
    *,
    snapshot: RawMarketSnapshot,
    session_date: str,
    entry_time_cst: str,
    tranche: LongStrangleTranche,
    structure_mode: LongStrangleStructureMode = "STRANGLE_25D",
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
    mtd_ret_pct: Optional[float] = None,
) -> Optional[LongStrangleSignal]:
    calls, puts = _extract_0dte_rows_from_snapshot(snapshot, session_date)
    spot = round(float(snapshot.spot), 2)
    vix = round(float(snapshot.vix), 2)
    pair = _pick_legs_from_rows(calls, puts, spot, structure_mode)
    if pair is None:
        return None
    c_row, p_row = pair
    ck, pk = float(c_row["strike"]), float(p_row["strike"])
    c_ask, c_mid, c_bid = round(float(c_row["ask"]), 2), round(float(c_row["mid"]), 2), round(float(c_row["bid"]), 2)
    p_ask, p_mid, p_bid = round(float(p_row["ask"]), 2), round(float(p_row["mid"]), 2), round(float(p_row["bid"]), 2)
    debit_nat = round(c_ask + p_ask, 2)
    debit_mid = round(c_mid + p_mid, 2)
    if debit_nat <= 0.05 or debit_mid <= 0.05:
        return None

    spread_pct = round(100.0 * (debit_nat - (c_bid + p_bid)) / debit_nat, 2) if debit_nat > 0 else 0.0
    is_primary = tranche == "PRIMARY_1030"
    tranche_label = "Primary 10:30 CST" if is_primary else "Bonus 14:45 CST"
    exit_mode = "TP_200_BE" if is_primary else "HTC"
    tp_m = _tp_mult_for_mode(exit_mode)
    tp_pts = round(debit_nat * tp_m, 2) if tp_m else None
    tp_ct = round(tp_pts * 100.0, 2) if tp_pts is not None else None
    be_arm_pts = round(debit_nat * PRIMARY_BE_ARM_MULT, 2) if exit_mode == "TP_200_BE" else None
    be_floor_pts = round(debit_nat * PRIMARY_BE_FLOOR_MULT, 2) if exit_mode == "TP_200_BE" else None

    chain_0dte = _extract_0dte_chain_df(snapshot, session_date)
    net_gex_0dte_b, _, _, spot_in_walls = _compute_0dte_gex_snapshot(chain_0dte, spot)
    atm_iv_pct, iv_to_vix = _compute_atm_iv_and_ratio(calls, puts, spot, vix)

    atm_pair = _pick_legs_from_rows(calls, puts, spot, "STRADDLE")
    imp_pct = (
        round(100.0 * (float(atm_pair[0]["mid"]) + float(atm_pair[1]["mid"])) / spot, 2)
        if atm_pair is not None and spot > 0
        else 0.0
    )

    t_upper = snapshot.ticker.strip().upper()
    ticket, xsp_ref = _build_order_ticket(
        ticker=t_upper,
        expiration=session_date,
        tranche_label=tranche_label,
        structure_mode=structure_mode,
        ck=ck,
        pk=pk,
        debit_nat=debit_nat,
        debit_mid=debit_mid,
        exit_mode=exit_mode,
    )

    return LongStrangleSignal(
        tranche=tranche,
        tranche_label=tranche_label,
        structure_mode=structure_mode,
        expiration=session_date,
        entry_time_cst=entry_time_cst,
        spot_at_entry=spot,
        call_strike=ck,
        put_strike=pk,
        call_delta=round(float(c_row["delta"]), 3),
        put_delta=round(float(p_row["delta"]), 3),
        call_ask=c_ask,
        call_mid=c_mid,
        call_bid=c_bid,
        put_ask=p_ask,
        put_mid=p_mid,
        put_bid=p_bid,
        debit_natural=debit_nat,
        debit_mid=debit_mid,
        debit_natural_contract=round(debit_nat * 100.0, 2),
        debit_mid_contract=round(debit_mid * 100.0, 2),
        spread_pct=spread_pct,
        tp_target_pts=tp_pts,
        tp_target_contract=tp_ct,
        be_arm_pts=be_arm_pts,
        be_floor_pts=be_floor_pts,
        exit_rule_label=_exit_rule_label(exit_mode),
        is_quarter_end=is_quarter_end_date(session_date),
        vix=vix,
        implied_move_pct=imp_pct,
        net_gex_0dte_b=net_gex_0dte_b,
        spot_in_walls=spot_in_walls,
        atm_iv_pct=atm_iv_pct,
        iv_to_vix=iv_to_vix,
        mtd_ret_pct=mtd_ret_pct,
        order_ticket=ticket,
        xsp_reference=xsp_ref,
        status="OPEN",
    )


def update_long_strangle_live_mtm(
    signal: LongStrangleSignal,
    snapshot: RawMarketSnapshot,
    now_cst_time_str: str,
    cur_mins: int,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> LongStrangleSignal:
    """Update live MTM value, detect +200% TP hit, +75%->+10% Breakeven Ratchet, or settle at 15:00 CST."""
    if signal.status != "OPEN":
        return signal

    open_fee = fee_per_leg * 2.0
    rt_fee = fee_per_leg * 4.0

    # Settle at session close (12:00 CST on NYSE half-days, 15:00 CST normal days)
    close_mins = market_close_cst_minutes(signal.expiration) if signal.expiration else MARKET_CLOSE_MINS
    close_lbl = "12:00 CST" if close_mins == 12 * 60 else "15:00 CST"
    if cur_mins >= close_mins:
        _LS_ZERO_BID_STREAK.pop((signal.expiration, signal.tranche), None)
        settle = round(float(snapshot.spot), 2)
        intr = round(max(0.0, settle - signal.call_strike) + max(0.0, signal.put_strike - settle), 2)
        pnl_nat = round((intr - signal.debit_natural) * 100.0 - open_fee, 2)
        pnl_mid = round((intr - signal.debit_mid) * 100.0 - open_fee, 2)
        roi = round(100.0 * pnl_nat / signal.debit_natural_contract, 1) if signal.debit_natural_contract > 0 else 0.0
        return signal.model_copy(
            update={
                "status": "CASH_SETTLED",
                "current_value_nat": intr,
                "current_value_mid": intr,
                "live_pnl_nat": pnl_nat,
                "live_pnl_mid": pnl_mid,
                "live_roi_nat_pct": roi,
                "exit_time_cst": close_lbl,
                "exit_reason": "CASH_SETTLED",
                "settle_spot": settle,
                "settled_pnl_nat": pnl_nat,
                "settled_pnl_mid": pnl_mid,
            }
        )

    calls, puts = _extract_0dte_rows_from_snapshot(snapshot, signal.expiration)
    c_match = next((r for r in calls if abs(r["strike"] - signal.call_strike) < 0.01), None)
    p_match = next((r for r in puts if abs(r["strike"] - signal.put_strike) < 0.01), None)
    if c_match is None or p_match is None:
        return signal

    sk_key = (signal.expiration, signal.tranche)
    prev_c_st, prev_p_st = _LS_ZERO_BID_STREAK.get(sk_key, (0, 0))
    eff_c_bid, next_c_st = resolve_live_exit_bid(c_match["bid"], c_match["ask"], prev_c_st)
    eff_p_bid, next_p_st = resolve_live_exit_bid(p_match["bid"], p_match["ask"], prev_p_st)
    _LS_ZERO_BID_STREAK[sk_key] = (next_c_st, next_p_st)
    if eff_c_bid is None or eff_p_bid is None:
        return signal

    val_nat = round(eff_c_bid + eff_p_bid, 2)
    val_mid = round(c_match["mid"] + p_match["mid"], 2)
    pnl_nat = round((val_nat - signal.debit_natural) * 100.0 - open_fee, 2)
    pnl_mid = round((val_mid - signal.debit_mid) * 100.0 - open_fee, 2)
    roi = round(100.0 * pnl_nat / signal.debit_natural_contract, 1) if signal.debit_natural_contract > 0 else 0.0
    cur_mfe = (
        round(max(signal.mfe_pct, 100.0 * (val_nat - signal.debit_natural) / signal.debit_natural), 1)
        if signal.debit_natural > 0
        else signal.mfe_pct
    )

    # 1. Check resting +200% TP target first
    if signal.tp_target_pts is not None and val_nat >= signal.tp_target_pts:
        tp_pnl_nat = round((val_nat - signal.debit_natural) * 100.0 - rt_fee, 2)
        tp_pnl_mid = round((val_mid - signal.debit_mid) * 100.0 - rt_fee, 2)
        tp_roi = round(100.0 * tp_pnl_nat / signal.debit_natural_contract, 1) if signal.debit_natural_contract > 0 else 0.0
        return signal.model_copy(
            update={
                "status": "TP_HIT",
                "mfe_pct": cur_mfe,
                "current_value_nat": val_nat,
                "current_value_mid": val_mid,
                "live_pnl_nat": tp_pnl_nat,
                "live_pnl_mid": tp_pnl_mid,
                "live_roi_nat_pct": tp_roi,
                "exit_time_cst": now_cst_time_str,
                "exit_reason": "TP_+200%",
                "settled_pnl_nat": tp_pnl_nat,
                "settled_pnl_mid": tp_pnl_mid,
            }
        )

    # 2. Check Primary Breakeven Ratchet (+75% MFE arms protective +10% floor)
    be_armed = signal.be_armed
    be_armed_time = signal.be_armed_time_cst
    if signal.be_arm_pts is not None and signal.be_floor_pts is not None:
        if not be_armed and val_nat >= signal.debit_natural * PRIMARY_BE_ARM_MULT:
            be_armed = True
            be_armed_time = now_cst_time_str
        if be_armed and val_nat <= signal.debit_natural * PRIMARY_BE_FLOOR_MULT:
            be_pnl_nat = round((val_nat - signal.debit_natural) * 100.0 - rt_fee, 2)
            be_pnl_mid = round((val_mid - signal.debit_mid) * 100.0 - rt_fee, 2)
            be_roi = (
                round(100.0 * be_pnl_nat / signal.debit_natural_contract, 1)
                if signal.debit_natural_contract > 0
                else 0.0
            )
            return signal.model_copy(
                update={
                    "status": "BE_LOCK",
                    "be_armed": True,
                    "be_armed_time_cst": be_armed_time,
                    "mfe_pct": cur_mfe,
                    "current_value_nat": val_nat,
                    "current_value_mid": val_mid,
                    "live_pnl_nat": be_pnl_nat,
                    "live_pnl_mid": be_pnl_mid,
                    "live_roi_nat_pct": be_roi,
                    "exit_time_cst": now_cst_time_str,
                    "exit_reason": "BE_LOCK_+10%",
                    "settled_pnl_nat": be_pnl_nat,
                    "settled_pnl_mid": be_pnl_mid,
                }
            )

    return signal.model_copy(
        update={
            "be_armed": be_armed,
            "be_armed_time_cst": be_armed_time,
            "mfe_pct": cur_mfe,
            "current_value_nat": val_nat,
            "current_value_mid": val_mid,
            "live_pnl_nat": pnl_nat,
            "live_pnl_mid": pnl_mid,
            "live_roi_nat_pct": roi,
        }
    )


def format_long_strangle_alert_event(
    triggered: LongStrangleTriggeredAlert,
    ticker: str = "SPX",
) -> AlertEvent:
    sig = triggered.signal
    t_upper = ticker.strip().upper() or "SPX"
    tag = "PRIMARY 10:30" if sig.tranche == "PRIMARY_1030" else "BONUS 14:45"
    if sig.tp_target_pts and sig.be_arm_pts and sig.be_floor_pts:
        tp_txt = (
            f" · Resting Limit Sell @ ${sig.tp_target_pts:.2f} (+200%)"
            f" · BE Ratchet: Arm @ ${sig.be_arm_pts:.2f} (+75%) → Floor ${sig.be_floor_pts:.2f} (+10%)"
        )
    elif sig.tp_target_pts:
        tp_txt = f" · Resting Limit Sell @ ${sig.tp_target_pts:.2f} (+200%)"
    else:
        tp_txt = " · Hold 15m to 15:00 CST Close"
    msg = (
        f"[LONG STRANGLE · MONTH-END · {tag}] {t_upper} {sig.expiration} · "
        f"BUY {_fk(sig.call_strike)}C + BUY {_fk(sig.put_strike)}P (25Δ) @ "
        f"${sig.debit_natural:.2f} Ask (${sig.debit_mid:.2f} Mid) Debit "
        f"[${sig.debit_natural_contract:,.0f}/ct]{tp_txt}\n"
        f"TICKET: {sig.order_ticket}\n"
        f"{sig.xsp_reference}"
    )
    return AlertEvent(
        timestamp=triggered.fired_at_iso,
        ticker=t_upper,
        event_type="NEW_TICKET",
        strategy="LONG_STRANGLE",
        title=f"LONG STRANGLE (MONTH-END · {tag}) • BUY {_fk(sig.call_strike)}C + {_fk(sig.put_strike)}P",
        message=msg,
        details={
            "source_tag": "LONG_STRANGLE_ME",
            "alert_kind": "ENTRY",
            "session_date": triggered.date,
            "tranche": sig.tranche,
            "tranche_label": sig.tranche_label,
            "triggered_cst": triggered.fired_at_cst,
            "call_strike": sig.call_strike,
            "put_strike": sig.put_strike,
            "debit_natural": sig.debit_natural,
            "debit_mid": sig.debit_mid,
            "tp_target_pts": sig.tp_target_pts,
            "be_arm_pts": sig.be_arm_pts,
            "be_floor_pts": sig.be_floor_pts,
            "exit_rule": sig.exit_rule_label,
            "is_quarter_end": sig.is_quarter_end,
            "spot_price": sig.spot_at_entry,
            "net_gex_0dte_b": sig.net_gex_0dte_b,
            "iv_to_vix": sig.iv_to_vix,
            "mtd_ret_pct": sig.mtd_ret_pct,
        },
    )


def format_long_strangle_ratchet_event(
    triggered: LongStrangleTriggeredAlert,
    event_kind: Literal["BE_ARMED", "BE_LOCK", "TP_HIT"],
    now_iso: str,
    now_cst_lbl: str,
    ticker: str = "SPX",
) -> AlertEvent:
    """Format live Gmail/Webhook AlertEvent for Primary Breakeven Ratchet arming or exit."""
    sig = triggered.signal
    t_upper = ticker.strip().upper() or "SPX"
    tag = "PRIMARY 10:30" if sig.tranche == "PRIMARY_1030" else "BONUS 14:45"
    cur_v = sig.current_value_nat if sig.current_value_nat is not None else sig.debit_natural
    pnl_v = sig.settled_pnl_nat if sig.settled_pnl_nat is not None else (sig.live_pnl_nat or 0.0)
    floor_pts = sig.be_floor_pts or round(sig.debit_natural * PRIMARY_BE_FLOOR_MULT, 2)

    if event_kind == "BE_ARMED":
        title = (
            f"LONG STRANGLE ({tag}) • BE RATCHET ARMED (+75% MFE) → Set Floor @ ${floor_pts:.2f} (+10%)"
        )
        msg = (
            f"[ACTION REQUIRED · BE RATCHET ARMED] {t_upper} {sig.expiration} "
            f"{_fk(sig.put_strike)}P / {_fk(sig.call_strike)}C reached +{sig.mfe_pct:.0f}% MFE "
            f"(Current Bid ${cur_v:.2f} vs Entry ${sig.debit_natural:.2f} · Live P&L ${pnl_v:+,.0f}).\n"
            f"ACTION: Keep resting +200% TP Limit Sell @ ${sig.tp_target_pts:.2f}, and set your protective "
            f"Breakeven Floor at ${floor_pts:.2f} (+10% above entry) to prevent round-trip whiplash."
        )
    elif event_kind == "BE_LOCK":
        title = (
            f"LONG STRANGLE ({tag}) • BE LOCK EXIT (+10% Floor Hit) @ ${cur_v:.2f} (${pnl_v:+,.0f})"
        )
        msg = (
            f"[EXIT · BE LOCK +10% TRIGGERED] {t_upper} {sig.expiration} "
            f"{_fk(sig.put_strike)}P / {_fk(sig.call_strike)}C pulled back from +{sig.mfe_pct:.0f}% MFE "
            f"to protective floor ${cur_v:.2f} (<= ${floor_pts:.2f}).\n"
            f"ACTION: Close both legs at market/limit — Est. Realized P&L ${pnl_v:+,.0f} (Natural Bid)."
        )
    else:
        title = (
            f"LONG STRANGLE ({tag}) • +200% TP HIT @ ${cur_v:.2f} (${pnl_v:+,.0f})"
        )
        msg = (
            f"[EXIT · +200% TAKE-PROFIT HIT] {t_upper} {sig.expiration} "
            f"{_fk(sig.put_strike)}P / {_fk(sig.call_strike)}C hit target ${cur_v:.2f} "
            f"(Entry ${sig.debit_natural:.2f}). Est. Realized P&L ${pnl_v:+,.0f} (Natural Bid)."
        )

    return AlertEvent(
        timestamp=now_iso,
        ticker=t_upper,
        event_type="EXIT_TAKE_PROFIT",
        strategy="LONG_STRANGLE",
        title=title,
        message=msg,
        details={
            "source_tag": "LONG_STRANGLE_ME",
            "alert_kind": event_kind,
            "session_date": triggered.date,
            "tranche": sig.tranche,
            "tranche_label": sig.tranche_label,
            "time_cst": now_cst_lbl,
            "call_strike": sig.call_strike,
            "put_strike": sig.put_strike,
            "entry_debit": sig.debit_natural,
            "current_bid": cur_v,
            "be_floor_pts": floor_pts,
            "tp_target_pts": sig.tp_target_pts,
            "mfe_pct": sig.mfe_pct,
            "pnl_natural": pnl_v,
            "status": sig.status,
        },
    )


def evaluate_long_strangle_live(
    *,
    ticker: str,
    snapshot: Optional[RawMarketSnapshot],
    data_source: Last30mDataSource,
    now_utc: datetime,
    fired_primary: Optional[LongStrangleTriggeredAlert] = None,
    fired_bonus: Optional[LongStrangleTriggeredAlert] = None,
    mtd_ret_pct: Optional[float] = None,
    day_open: Optional[float] = None,
    kill_switch_status: Optional[LongStrangleKillSwitchStatus] = None,
) -> LongStrangleLiveResponse:
    dt_cst = now_utc.astimezone(CENTRAL_TZ)
    session_date = dt_cst.strftime("%Y-%m-%d")
    ts_cst = dt_cst.strftime("%H:%M:%S CST")
    cur_mins = dt_cst.hour * 60 + dt_cst.minute

    is_me = is_month_end_trading_date(session_date)
    is_qe = is_quarter_end_date(session_date)
    is_dec_nye = is_december_year_end_date(session_date)
    is_fomc_today = is_fomc_month_end_date(session_date)
    next_me, next_me_qe, days_until = next_month_end_info(session_date)

    spot = round(float(snapshot.spot), 2) if snapshot is not None else 0.0
    vix = round(float(snapshot.vix), 2) if snapshot is not None else 0.0
    vix1d = round(float(snapshot.vix1d), 2) if snapshot is not None else 0.0

    net_gex_0dte_b: Optional[float] = None
    call_wall: Optional[float] = None
    put_wall: Optional[float] = None
    spot_in_walls: Optional[bool] = None
    atm_iv_pct: Optional[float] = None
    iv_to_vix: Optional[float] = None
    if snapshot is not None and not snapshot.chain.is_empty() and spot > 0.0:
        chain_0dte = _extract_0dte_chain_df(snapshot, session_date)
        net_gex_0dte_b, call_wall, put_wall, spot_in_walls = _compute_0dte_gex_snapshot(chain_0dte, spot)
        c_rows, p_rows = _extract_0dte_rows_from_snapshot(snapshot, session_date)
        atm_iv_pct, iv_to_vix = _compute_atm_iv_and_ratio(c_rows, p_rows, spot, vix)

    # --- Primary 10:30 CST Readiness (Plan 2C: Month-End, Non-Dec NYE, No-FOMC, AM Exhaust < 1.90x, No POS-GEX Wall Pin) ---
    p_eligible = is_me and not is_fomc_today and not is_dec_nye
    p_pin_blocked = (
        False
        if fired_primary is not None
        else is_primary_pos_gex_pin_blocked(net_gex_0dte_b, spot_in_walls)
    )
    p_preview: Optional[LongStrangleSignal] = None
    if snapshot is not None and p_eligible and fired_primary is None:
        p_preview = build_long_strangle_signal(
            snapshot=snapshot,
            session_date=session_date,
            entry_time_cst=dt_cst.strftime("%H:%M CST"),
            tranche="PRIMARY_1030",
            mtd_ret_pct=mtd_ret_pct,
        )

    p_imp_pct: Optional[float] = (
        fired_primary.signal.implied_move_pct
        if fired_primary is not None
        else (p_preview.implied_move_pct if p_preview is not None else None)
    )
    if p_imp_pct is None and snapshot is not None and not snapshot.chain.is_empty() and spot > 0.0:
        atm_p_live = _pick_legs_from_rows(c_rows, p_rows, spot, "STRADDLE")
        if atm_p_live is not None:
            p_imp_pct = round(100.0 * (float(atm_p_live[0]["mid"]) + float(atm_p_live[1]["mid"])) / spot, 3)

    p_am_ratio = compute_am_exhaust_ratio(spot, day_open, p_imp_pct)
    p_am_blocked = (
        False
        if fired_primary is not None
        else is_primary_am_exhaustion_blocked(spot, day_open, p_imp_pct)
    )
    p_am_ret_pct = (
        round((spot - float(day_open)) / float(day_open) * 100.0, 2)
        if (day_open is not None and day_open > 0 and spot > 0)
        else None
    )

    p_gex_val = (
        f"{net_gex_0dte_b:+.2f}B"
        if net_gex_0dte_b is not None
        else "--"
    )
    p_gex_detail = (
        f"BLOCKED — 0DTE GEX {net_gex_0dte_b:+.2f}B > +$1.0B & Spot inside [{put_wall:.0f}–{call_wall:.0f}]"
        if p_pin_blocked and net_gex_0dte_b is not None and put_wall is not None and call_wall is not None
        else (
            f"Clear — 0DTE GEX {net_gex_0dte_b:+.2f}B ({'In Walls' if spot_in_walls else 'Outside Walls'})"
            if net_gex_0dte_b is not None
            else "Awaiting 0DTE GEX snapshot"
        )
    )

    p_gates = [
        Last30mGateItem(
            key="month_end",
            label="Month-End Trading Day",
            status="PASS" if is_me else "FAIL",
            value="ACTIVE" if is_me else f"Next {next_me}",
            detail="Month-End Rebalance active today" if is_me else f"Not Month-End ({days_until}d until {next_me})",
        ),
        Last30mGateItem(
            key="non_dec_nye",
            label="Non-December NYE (Skip Holiday Dead-Flow)",
            status="PASS" if not is_dec_nye else "FAIL",
            value="Clear" if not is_dec_nye else "DEC NYE",
            detail="Clear — Non-December Month-End" if not is_dec_nye else "December Year-End — skipped (books close T-1; holiday dead-flow)",
        ),
        Last30mGateItem(
            key="no_fomc",
            label="No FOMC Decision Day Overlap",
            status="PASS" if not is_fomc_today else "FAIL",
            value="Clear" if not is_fomc_today else "FOMC",
            detail="Clear of FOMC decision day" if not is_fomc_today else "FOMC overlap — skipped (pre-Fed IV crush guard)",
        ),
        Last30mGateItem(
            key="am_exhaustion",
            label="Morning Move Exhaustion Guard (|AM Ret| / Rem EM < 1.90×)",
            status=(
                "PASS"
                if (fired_primary is not None or (p_am_ratio is not None and not p_am_blocked))
                else ("FAIL" if p_am_blocked else "WAIT")
            ),
            value=f"{p_am_ratio:.2f}×" if p_am_ratio is not None else "--",
            detail=(
                f"BLOCKED — AM {p_am_ret_pct:+.2f}% = {p_am_ratio:.2f}× Rem EM (>= {PRIMARY_DEFAULT_MAX_AM_EXHAUST_RATIO:.2f}×)"
                if (p_am_blocked and p_am_ratio is not None and p_am_ret_pct is not None)
                else (
                    f"Clear — AM {p_am_ret_pct:+.2f}% = {p_am_ratio:.2f}× Rem EM (< {PRIMARY_DEFAULT_MAX_AM_EXHAUST_RATIO:.2f}×)"
                    if (p_am_ratio is not None and p_am_ret_pct is not None)
                    else "Awaiting 08:30 open & 0DTE ATM straddle quotes"
                )
            ),
        ),
        Last30mGateItem(
            key="pos_gex_pin",
            label="Dealer Positive-Gamma Pin Guard",
            status="PASS" if (fired_primary is not None or not p_pin_blocked) else "FAIL",
            value=p_gex_val,
            detail=p_gex_detail,
        ),
        Last30mGateItem(
            key="entry_window",
            label="10:30–10:34 CST Entry Window",
            status="PASS" if ((PRIMARY_ENTRY_MINS <= cur_mins <= PRIMARY_WINDOW_END_MINS) or fired_primary is not None) else "WAIT",
            value="FIRED" if fired_primary else dt_cst.strftime("%H:%M CST"),
            detail="Fired" if fired_primary else ("Inside 10:30–10:34 CST window" if PRIMARY_ENTRY_MINS <= cur_mins <= PRIMARY_WINDOW_END_MINS else f"Current time {dt_cst.strftime('%H:%M CST')}"),
        ),
        Last30mGateItem(
            key="chain_25d",
            label="0DTE 25Δ Strangle Quotes (+200% TP + BE Ratchet)",
            status="PASS" if ((fired_primary is not None) or (p_preview is not None)) else "WAIT",
            value=(
                f"${fired_primary.signal.debit_natural:.2f}"
                if fired_primary
                else (f"${p_preview.debit_natural:.2f}" if p_preview else "--")
            ),
            detail=(
                f"{_fk(fired_primary.signal.call_strike)}C / {_fk(fired_primary.signal.put_strike)}P @ ${fired_primary.signal.debit_natural:.2f}"
                + (
                    f" · BE ARMED (Floor ${fired_primary.signal.be_floor_pts:.2f})"
                    if fired_primary.signal.be_armed and fired_primary.signal.be_floor_pts
                    else ""
                )
                if fired_primary
                else (
                    f"Preview {_fk(p_preview.call_strike)}C / {_fk(p_preview.put_strike)}P @ ${p_preview.debit_natural:.2f} Ask"
                    if p_preview
                    else "Waiting for live 0DTE option chain"
                )
            ),
        ),
    ]

    p_ks = (
        next((x for x in kill_switch_status.tranches if x.tranche == "PRIMARY_1030"), None)
        if kill_switch_status is not None
        else None
    )
    p_ks_blocked = bool(p_ks is not None and p_ks.tripped and fired_primary is None)
    if p_ks is not None:
        p_gates.append(
            Last30mGateItem(
                key="kill_switch",
                label="Edge-Decay Kill Switch (8t)",
                status="FAIL" if p_ks.tripped else "PASS",
                value="TRIPPED" if p_ks.tripped else "ARMED",
                detail=p_ks.reason,
            )
        )

    if fired_primary is not None:
        p_state: Last30mReadinessState = "ACTIONABLE"
        be_note = (
            f" · BE ARMED @ ${fired_primary.signal.be_floor_pts:.2f}"
            if fired_primary.signal.status == "OPEN" and fired_primary.signal.be_armed and fired_primary.signal.be_floor_pts
            else ""
        )
        p_reason = f"Primary 10:30 fired at {fired_primary.fired_at_cst} ({fired_primary.signal.status}{be_note})"
    elif p_ks_blocked and p_ks is not None:
        p_state = "STAND_DOWN"
        p_reason = f"BLOCKED by Edge-Decay Kill Switch: {p_ks.reason}"
        p_preview = None
    elif not is_me:
        p_state = "STAND_DOWN"
        p_reason = f"Stand down — not a Month-End day (next: {next_me})"
    elif is_dec_nye:
        p_state = "STAND_DOWN"
        p_reason = "December Year-End (NYE) — Primary 10:30 stands down (fiscal books close T-1; holiday dead-flow)"
    elif is_fomc_today:
        p_state = "STAND_DOWN"
        p_reason = "FOMC Decision Day overlap — Primary 10:30 stands down (pre-Fed IV guard)"
    elif cur_mins < PRIMARY_ENTRY_MINS:
        if p_am_blocked and p_am_ratio is not None:
            p_state = "STAND_DOWN"
            p_reason = f"Morning Move Exhaustion warning ({p_am_ratio:.2f}× Rem EM >= {PRIMARY_DEFAULT_MAX_AM_EXHAUST_RATIO:.2f}×)"
        else:
            p_state = "READY_BEFORE_WINDOW"
            p_reason = (
                "Pre-armed for 10:30 CST Primary 25Δ Long Strangle (Plan 2C)"
                if cur_mins >= PRIMARY_PRE_ARM_MINS
                else "Month-End active — waiting for 10:30 CST Primary entry"
            )
    elif cur_mins <= PRIMARY_WINDOW_END_MINS:
        if p_am_blocked and p_am_ratio is not None:
            p_state = "STAND_DOWN"
            p_reason = f"Blocked by Morning Move Exhaustion Guard ({p_am_ratio:.2f}× Rem EM >= {PRIMARY_DEFAULT_MAX_AM_EXHAUST_RATIO:.2f}×)"
        elif p_pin_blocked:
            p_state = "STAND_DOWN"
            p_reason = f"Blocked by Dealer Positive-Gamma Pin Guard ({p_gex_detail})"
        elif p_preview is None:
            p_state = "NO_DATA"
            p_reason = "Waiting for 25Δ quotes"
        else:
            p_state = "ACTIONABLE"
            p_reason = "Primary 10:30 entry window LIVE — Plan 2C gates clear"
    else:
        p_state = "POST_WINDOW"
        p_reason = "10:30–10:34 CST Primary entry window closed for today"

    primary_readiness = LongStrangleTrancheReadiness(
        tranche="PRIMARY_1030",
        label="Primary Retail Pick (10:30 CST · Plan 2C: Non-Dec NYE · AM Exhaust <1.9× · No POS-GEX Pin)",
        entry_window_cst="10:30–10:34 CST",
        state=p_state,
        state_reason=p_reason,
        eligible_today=p_eligible,
        is_fired=fired_primary is not None,
        gates=p_gates,
        preview_signal=p_preview,
        triggered_alert=fired_primary,
    )

    # --- Bonus 14:45 CST Readiness (Plan 2B: Non-QE, No-FOMC, Spread <= 10%, IV/VIX <= 1.80, No Neg-GEX Up-Month) ---
    b_eligible = is_me and not is_qe and not is_fomc_today
    b_preview: Optional[LongStrangleSignal] = None
    if snapshot is not None and b_eligible and fired_bonus is None:
        b_preview = build_long_strangle_signal(
            snapshot=snapshot,
            session_date=session_date,
            entry_time_cst=dt_cst.strftime("%H:%M CST"),
            tranche="BONUS_1445",
            mtd_ret_pct=mtd_ret_pct,
        )
    b_spread_ok = (
        True
        if fired_bonus is not None
        else (b_preview is not None and b_preview.spread_pct <= BONUS_DEFAULT_MAX_SPREAD_PCT)
    )
    b_iv_blocked = (
        False
        if fired_bonus is not None
        else is_bonus_iv_vix_blocked(iv_to_vix)
    )
    b_neg_gex_up_blocked = (
        False
        if fired_bonus is not None
        else is_bonus_neg_gex_up_month_blocked(net_gex_0dte_b, mtd_ret_pct)
    )

    b_gates = [
        Last30mGateItem(
            key="month_end",
            label="Month-End Trading Day",
            status="PASS" if is_me else "FAIL",
            value="ACTIVE" if is_me else f"Next {next_me}",
            detail="Month-End active today" if is_me else f"Next Month-End: {next_me}",
        ),
        Last30mGateItem(
            key="non_quarter_end",
            label="Non-Quarter-End Month (Excl. Mar/Jun/Sep/Dec)",
            status="PASS" if not is_qe else "FAIL",
            value="Non-QE" if not is_qe else "Quarter-End",
            detail="Non-Quarter-End — 14:45 MOC edge active (+201.0% 5Y ROI)" if not is_qe else "Quarter-End — skipped (JPM Collar resolves earlier)",
        ),
        Last30mGateItem(
            key="no_fomc",
            label="No FOMC Decision Day Overlap",
            status="PASS" if not is_fomc_today else "FAIL",
            value="Clear" if not is_fomc_today else "FOMC",
            detail="Clear of FOMC decision day" if not is_fomc_today else "FOMC overlap — skipped (0/2 historical WR, elevated post-Fed IV)",
        ),
        Last30mGateItem(
            key="iv_vix_cap",
            label="Overpriced 0DTE IV Guard (ATM IV / VIX ≤ 1.80×)",
            status="PASS" if (fired_bonus is not None or not b_iv_blocked) else "FAIL",
            value=f"{iv_to_vix:.2f}×" if iv_to_vix is not None else "--",
            detail=(
                f"BLOCKED — ATM IV {atm_iv_pct:.1f}% / VIX {vix:.1f} = {iv_to_vix:.2f}× > 1.80×"
                if b_iv_blocked and atm_iv_pct is not None and iv_to_vix is not None
                else (
                    f"Fair IV — ATM IV {atm_iv_pct:.1f}% / VIX {vix:.1f} = {iv_to_vix:.2f}× ≤ 1.80×"
                    if atm_iv_pct is not None and iv_to_vix is not None
                    else "Awaiting ATM IV quote"
                )
            ),
        ),
        Last30mGateItem(
            key="neg_gex_up_month",
            label="Up-Month Neg-GEX d-Quote Guard (Skip GEX < 0 & MTD > +1.5%)",
            status="PASS" if (fired_bonus is not None or not b_neg_gex_up_blocked) else "FAIL",
            value=(
                f"GEX {net_gex_0dte_b:+.1f}B · MTD {mtd_ret_pct:+.1f}%"
                if net_gex_0dte_b is not None and mtd_ret_pct is not None
                else (f"GEX {net_gex_0dte_b:+.1f}B" if net_gex_0dte_b is not None else "--")
            ),
            detail=(
                f"BLOCKED — Neg 0DTE GEX ({net_gex_0dte_b:+.2f}B) on Up-Month (MTD {mtd_ret_pct:+.2f}% > +1.5%)"
                if b_neg_gex_up_blocked and net_gex_0dte_b is not None and mtd_ret_pct is not None
                else (
                    f"Clear — 0DTE GEX {net_gex_0dte_b:+.2f}B · Prior-Day MTD {mtd_ret_pct:+.2f}%"
                    if net_gex_0dte_b is not None and mtd_ret_pct is not None
                    else "Clear (awaiting MTD/GEX telemetry)"
                )
            ),
        ),
        Last30mGateItem(
            key="entry_window",
            label="14:45–14:48 CST Entry Window",
            status="PASS" if ((BONUS_ENTRY_MINS <= cur_mins <= BONUS_WINDOW_END_MINS) or fired_bonus is not None) else "WAIT",
            value="FIRED" if fired_bonus else dt_cst.strftime("%H:%M CST"),
            detail="Fired" if fired_bonus else ("Inside 14:45–14:48 CST window" if BONUS_ENTRY_MINS <= cur_mins <= BONUS_WINDOW_END_MINS else f"Current time {dt_cst.strftime('%H:%M CST')}"),
        ),
        Last30mGateItem(
            key="spread_liquidity",
            label="Liquidity Guard (Bid-Ask Spread ≤ 10%)",
            status=(
                "PASS"
                if (fired_bonus is not None or (b_preview is not None and b_spread_ok))
                else ("FAIL" if b_preview is not None else "WAIT")
            ),
            value=(
                f"{fired_bonus.signal.spread_pct:.1f}%"
                if fired_bonus
                else (f"{b_preview.spread_pct:.1f}%" if b_preview else "--")
            ),
            detail=(
                f"{_fk(fired_bonus.signal.call_strike)}C / {_fk(fired_bonus.signal.put_strike)}P · Spread {fired_bonus.signal.spread_pct:.1f}% ≤ 10%"
                if fired_bonus
                else (
                    f"Preview {_fk(b_preview.call_strike)}C / {_fk(b_preview.put_strike)}P · Spread {b_preview.spread_pct:.1f}% ({'OK' if b_spread_ok else '> 10% BLOCKED'})"
                    if b_preview
                    else "Waiting for live 0DTE 25Δ quotes"
                )
            ),
        ),
    ]

    b_ks = (
        next((x for x in kill_switch_status.tranches if x.tranche == "BONUS_1445"), None)
        if kill_switch_status is not None
        else None
    )
    b_ks_blocked = bool(b_ks is not None and b_ks.tripped and fired_bonus is None)
    if b_ks is not None:
        b_gates.append(
            Last30mGateItem(
                key="kill_switch",
                label="Edge-Decay Kill Switch (8t)",
                status="FAIL" if b_ks.tripped else "PASS",
                value="TRIPPED" if b_ks.tripped else "ARMED",
                detail=b_ks.reason,
            )
        )

    if fired_bonus is not None:
        b_state: Last30mReadinessState = "ACTIONABLE"
        b_reason = f"Bonus 14:45 fired at {fired_bonus.fired_at_cst} ({fired_bonus.signal.status})"
    elif b_ks_blocked and b_ks is not None:
        b_state = "STAND_DOWN"
        b_reason = f"BLOCKED by Edge-Decay Kill Switch: {b_ks.reason}"
        b_preview = None
    elif not is_me:
        b_state = "STAND_DOWN"
        b_reason = f"Stand down — not a Month-End day (next: {next_me})"
    elif is_qe:
        b_state = "STAND_DOWN"
        b_reason = "Quarter-End Month-End — Bonus 14:45 stands down (10:30 Primary only)"
    elif is_fomc_today:
        b_state = "STAND_DOWN"
        b_reason = "FOMC Decision Day overlap — Bonus 14:45 stands down (post-Fed IV guard)"
    elif cur_mins < BONUS_ENTRY_MINS:
        b_state = "READY_BEFORE_WINDOW"
        b_reason = (
            "Pre-armed for 14:45 CST Ultra-Low-Cost Bonus 25Δ Strangle (Plan 2B)"
            if cur_mins >= BONUS_PRE_ARM_MINS
            else "Non-QE Month-End active — waiting for 14:45 CST Bonus entry"
        )
    elif cur_mins <= BONUS_WINDOW_END_MINS:
        if b_iv_blocked:
            b_state = "STAND_DOWN"
            b_reason = f"Blocked by Overpriced 0DTE IV Guard (ATM IV / VIX {iv_to_vix:.2f}× > 1.80×)"
        elif b_neg_gex_up_blocked:
            b_state = "STAND_DOWN"
            b_reason = (
                f"Blocked by Up-Month Neg-GEX d-Quote Guard "
                f"(0DTE GEX {net_gex_0dte_b:+.2f}B < 0 & MTD {mtd_ret_pct:+.2f}% > +1.5%)"
            )
        elif b_preview is None:
            b_state = "NO_DATA"
            b_reason = "Waiting for 25Δ quotes"
        elif not b_spread_ok:
            b_state = "STAND_DOWN"
            b_reason = f"Blocked by Liquidity Guard — bid-ask spread {b_preview.spread_pct:.1f}% > 10%"
        else:
            b_state = "ACTIONABLE"
            b_reason = "Bonus 14:45 entry window LIVE — Plan 2B gates clear"
    else:
        b_state = "POST_WINDOW"
        b_reason = "14:45–14:48 CST Bonus entry window closed for today"

    bonus_readiness = LongStrangleTrancheReadiness(
        tranche="BONUS_1445",
        label="Ultra-Low-Cost Bonus (14:45 CST · Plan 2B: Non-QE · IV≤1.8× · No Neg-GEX Up-Mo)",
        entry_window_cst="14:45–14:48 CST",
        state=b_state,
        state_reason=b_reason,
        eligible_today=b_eligible,
        is_fired=fired_bonus is not None,
        gates=b_gates,
        preview_signal=b_preview,
        triggered_alert=fired_bonus,
    )

    triggered_list: list[LongStrangleTriggeredAlert] = []
    if fired_primary is not None:
        triggered_list.append(fired_primary)
    if fired_bonus is not None:
        triggered_list.append(fired_bonus)

    # Top-level desk state
    if triggered_list:
        top_state: Last30mReadinessState = "ACTIONABLE"
        top_reason = f"{len(triggered_list)} Month-End Long Strangle tranche(s) active today"
    elif p_state == "ACTIONABLE" or b_state == "ACTIONABLE":
        top_state = "ACTIONABLE"
        top_reason = p_reason if p_state == "ACTIONABLE" else b_reason
    elif p_state == "READY_BEFORE_WINDOW" or b_state == "READY_BEFORE_WINDOW":
        top_state = "READY_BEFORE_WINDOW"
        top_reason = f"Month-End Rebalance Day ({'Quarter-End: Primary 10:30 only' if is_qe else 'Non-QE: Both 10:30 & 14:45 armed'})"
    elif is_me:
        top_state = "POST_WINDOW"
        top_reason = "Both Month-End entry windows closed for today"
    else:
        top_state = "STAND_DOWN"
        qe_tag = "Quarter-End (10:30 Primary only)" if next_me_qe else "Non-QE (10:30 Primary + 14:45 Bonus)"
        top_reason = f"Next Month-End: {next_me} ({days_until}d away) · {qe_tag}"

    notes = [
        "Plan 2C 5Y Natural Parity (Combined 2-Tranche): 56 trades (42W/14L) · 75.0% WR · +$51,405 · PF 7.77 · 5/5 Green Years.",
        "Primary 10:30 Plan 2C guards: Skip December Year-End (NYE dead-flow) + Morning Exhaustion Guard (|AM Ret| / Rem EM < 1.90x) + Skip FOMC + Skip Dealer POS-GEX Wall Pin — lifts Primary WR 60.5% -> 68.8% & PF 3.91 -> 6.00 with zero +200% winners lost.",
        "Primary 10:30 exit: resting +200% TP (3.0x debit) + Breakeven Ratchet (+75% MFE arms live Gmail/Webhook alert to set protective +10% floor; auto-alerts on BE Lock or TP hit).",
        "Bonus 14:45 Plan 2B/2C guards: Non-Quarter-End + No FOMC + Spread <=10% + ATM IV/VIX <=1.80x + Skip Neg-GEX Up-Month (0DTE GEX < 0 & MTD > +1.5%) — 83.3% WR · +201.0% ROI · PF 26.87 · Max DD $285.",
    ]

    return LongStrangleLiveResponse(
        ticker=ticker.strip().upper(),
        timestamp_cst=ts_cst,
        session_date=session_date,
        data_source=data_source,
        is_month_end=is_me,
        is_quarter_end=is_qe,
        next_month_end_date=next_me,
        next_month_end_is_quarter_end=next_me_qe,
        days_until_next_month_end=days_until,
        spot=spot,
        vix=vix,
        vix1d=vix1d,
        net_gex_0dte_b=net_gex_0dte_b,
        call_wall=call_wall,
        put_wall=put_wall,
        spot_in_walls=spot_in_walls,
        mtd_ret_pct=mtd_ret_pct,
        state=top_state,
        state_reason=top_reason,
        primary_1030=primary_readiness,
        bonus_1445=bonus_readiness,
        triggered_alerts=triggered_list,
        kill_switch=kill_switch_status,
        notes=notes,
    )


# =============================================================================
# Live Edge-Decay Kill Switch Manager (Rolling 8-Trade Window per Tranche)
# =============================================================================
LS_KS_WINDOW = 8
LS_KS_MIN_SAMPLE = 4
LS_KS_MIN_REAL_IMP_RATIO = 1.05
LS_KS_PRIMARY_MIN_WR = 45.0
LS_KS_BONUS_MIN_WR = 60.0

_LS_KS_TRANCHE_META: tuple[tuple[LongStrangleTranche, str, float], ...] = (
    ("PRIMARY_1030", "Primary 10:30 CST (25Δ)", LS_KS_PRIMARY_MIN_WR),
    ("BONUS_1445", "Bonus 14:45 CST (Non-QE)", LS_KS_BONUS_MIN_WR),
)


class LongStrangleKillSwitchManager:
    """Rolling 8-trade edge-decay kill switch for Month-End Long Strangles.

    Trips a tranche automatically (hard STAND_DOWN) when >= 4 trades in its
    rolling 8-trade window breach ANY of:
      1. Rolling mean Realized / Implied move ratio < 1.05x (dealers priced in MOC move)
      2. Rolling 8-trade Natural P&L < $0
      3. Rolling 8-trade Win Rate < 45% (Primary 10:30) or < 60% (Bonus 14:45)
    """

    def __init__(
        self,
        cache_dir: Optional[Path] = None,
        state_path: Optional[Path] = None,
        ticker: str = "SPX",
    ) -> None:
        self._cache_dir = cache_dir
        self._state_path = state_path
        self._ticker = ticker.strip().upper() or "SPX"
        self._lock = threading.Lock()
        self._seeded = False
        self._seed_trades: list[dict[str, Any]] = []
        self._live_trades: list[dict[str, Any]] = []
        self._rearm_watermark_iso: Optional[str] = None
        self._rearmed_tranches: dict[str, str] = {}
        self._load_state()

    def _load_state(self) -> None:
        from app.safety_utils import safe_read_json

        if not self._state_path:
            return
        raw = safe_read_json(self._state_path, context="LongStrangleKillSwitchManager")
        if isinstance(raw, dict):
            self._live_trades = list(raw.get("live_trades", []))
            self._rearm_watermark_iso = raw.get("rearm_watermark_iso")
            self._rearmed_tranches = dict(raw.get("rearmed_tranches", {}))

    def _save_state_locked(self) -> None:
        from app.safety_utils import atomic_write_json

        if not self._state_path:
            return
        try:
            payload = {
                "live_trades": self._live_trades[-200:],
                "rearm_watermark_iso": self._rearm_watermark_iso,
                "rearmed_tranches": self._rearmed_tranches,
            }
            atomic_write_json(self._state_path, payload)
        except Exception:
            pass

    def _ensure_seed_locked(self) -> None:
        if self._seeded:
            return
        self._seeded = True
        if not self._cache_dir or not self._cache_dir.exists():
            return
        try:
            res = run_long_strangle_backtest(
                LongStrangleBacktestRequest(
                    ticker=self._ticker,
                    start_date="2022-01-01",
                    end_date=date.today().isoformat(),
                ),
                cache_dir=self._cache_dir,
            )
            self._seed_trades = [
                {
                    "date": t.date,
                    "tranche": t.tranche,
                    "nat_pnl": float(t.natural_pnl),
                    "realized_move_pct": abs(float(t.realized_move_pct)),
                    "implied_move_pct": float(t.implied_move_pct),
                    "recorded_at_iso": f"{t.date}T21:00:00+00:00",
                }
                for t in res.trades
            ]
        except Exception:
            self._seed_trades = []

    def record_live_trade(
        self,
        trade_date: str,
        tranche: LongStrangleTranche,
        nat_pnl_usd: float,
        realized_move_pct: Optional[float] = None,
        implied_move_pct: Optional[float] = None,
    ) -> LongStrangleKillSwitchStatus:
        with self._lock:
            now_iso = datetime.now(timezone.utc).isoformat()
            # Deduplicate by (date, tranche)
            self._live_trades = [
                t
                for t in self._live_trades
                if not (t.get("date") == trade_date and t.get("tranche") == tranche)
            ]
            self._live_trades.append(
                {
                    "date": trade_date,
                    "tranche": tranche,
                    "nat_pnl": round(float(nat_pnl_usd), 2),
                    "realized_move_pct": abs(float(realized_move_pct)) if realized_move_pct is not None else None,
                    "implied_move_pct": float(implied_move_pct) if implied_move_pct is not None else None,
                    "recorded_at_iso": now_iso,
                }
            )
            self._save_state_locked()
            return self._evaluate_locked()

    def rearm(self, target: Literal["ALL", "PRIMARY_1030", "BONUS_1445"] = "ALL") -> LongStrangleKillSwitchStatus:
        with self._lock:
            now_iso = datetime.now(timezone.utc).isoformat()
            if target == "ALL":
                self._rearm_watermark_iso = now_iso
                for tid, _, _ in _LS_KS_TRANCHE_META:
                    self._rearmed_tranches[tid] = now_iso
            else:
                self._rearmed_tranches[target] = now_iso
            self._save_state_locked()
            return self._evaluate_locked()

    def evaluate(self) -> LongStrangleKillSwitchStatus:
        with self._lock:
            return self._evaluate_locked()

    def is_tranche_blocked(self, tranche: LongStrangleTranche) -> bool:
        st = self.evaluate()
        tr = next((x for x in st.tranches if x.tranche == tranche), None)
        return bool(tr is not None and tr.tripped)

    def _evaluate_locked(self) -> LongStrangleKillSwitchStatus:
        self._ensure_seed_locked()
        merged_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for rec in self._seed_trades:
            merged_by_key[(str(rec["date"]), str(rec["tranche"]))] = rec
        for rec in self._live_trades:
            merged_by_key[(str(rec["date"]), str(rec["tranche"]))] = rec

        all_trades = sorted(
            merged_by_key.values(),
            key=lambda r: (str(r["date"]), str(r.get("recorded_at_iso", ""))),
        )

        tranche_statuses: list[LongStrangleKillSwitchTrancheStatus] = []
        any_tripped = False

        for tid, lbl, min_wr in _LS_KS_TRANCHE_META:
            wm = max(
                [x for x in (self._rearm_watermark_iso, self._rearmed_tranches.get(tid)) if x],
                default=None,
            )
            t_list = [
                r
                for r in all_trades
                if r["tranche"] == tid and (wm is None or str(r.get("recorded_at_iso", "")) > wm)
            ]
            win_slice = t_list[-LS_KS_WINDOW:]
            n = len(win_slice)
            wins = sum(1 for r in win_slice if float(r["nat_pnl"]) > 0.0)
            wr = round((wins / n * 100.0) if n > 0 else 0.0, 1)
            rolling_pnl = round(sum(float(r["nat_pnl"]) for r in win_slice), 2)

            ratios = [
                float(r["realized_move_pct"]) / float(r["implied_move_pct"])
                for r in win_slice
                if r.get("realized_move_pct") is not None
                and r.get("implied_move_pct") is not None
                and float(r["implied_move_pct"]) > 0.0
            ]
            avg_ratio = round(sum(ratios) / len(ratios), 2) if ratios else None

            reasons: list[str] = []
            tripped = False
            if n >= LS_KS_MIN_SAMPLE:
                if avg_ratio is not None and avg_ratio < LS_KS_MIN_REAL_IMP_RATIO:
                    tripped = True
                    reasons.append(f"Real/Imp {avg_ratio:.2f}x < {LS_KS_MIN_REAL_IMP_RATIO:.2f}x")
                if rolling_pnl < 0.0:
                    tripped = True
                    reasons.append(f"8t P&L ${rolling_pnl:,.0f} < $0")
                if wr < min_wr:
                    tripped = True
                    reasons.append(f"WR {wr:.1f}% < {min_wr:.0f}%")

            if tripped:
                any_tripped = True
                reason_txt = "TRIPPED: " + " · ".join(reasons)
            elif n < LS_KS_MIN_SAMPLE:
                reason_txt = f"ARMED (warmup {n}/{LS_KS_MIN_SAMPLE}t)"
            else:
                r_str = f"{avg_ratio:.2f}x" if avg_ratio is not None else "n/a"
                reason_txt = f"ARMED · Real/Imp {r_str} · WR {wr:.0f}% · ${rolling_pnl:+,.0f}"

            tranche_statuses.append(
                LongStrangleKillSwitchTrancheStatus(
                    tranche=tid,
                    tranche_label=lbl,
                    window_size=LS_KS_WINDOW,
                    trades_in_window=n,
                    win_rate_pct=wr,
                    min_win_rate_pct=min_wr,
                    rolling_pnl_usd=rolling_pnl,
                    avg_real_imp_ratio=avg_ratio,
                    min_real_imp_ratio=LS_KS_MIN_REAL_IMP_RATIO,
                    tripped=tripped,
                    manually_rearmed=bool(wm),
                    reason=reason_txt,
                )
            )

        return LongStrangleKillSwitchStatus(
            any_tripped=any_tripped,
            live_trades_recorded=len(self._live_trades),
            rearm_watermark_iso=self._rearm_watermark_iso,
            tranches=tranche_statuses,
        )
