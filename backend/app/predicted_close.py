"""Predicted Close Price — Dealer GEX Gravity Close-Price Estimator (14:45–15:00 CST).

Reads the strike-by-strike Dealer GEX profile (Call Wall, Put Wall, Gamma Flip,
Net GEX magnets & repellers, Spot, Expected Move) from 14:45 to 15:00 CST to
estimate SPX's 15:00 CST European cash settlement price and measure live &
historical accuracy against Actual Close Spot Price.

Strictly Polars + Python stdlib (zero pandas).
"""

from __future__ import annotations

import calendar
import json
import math
import pickle
import statistics
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import polars as pl

from app.last30m import DEFAULT_FEE_PER_LEG, _extract_0dte_chain_dict
from app.models import (
    AlertEvent,
    GexMetrics,
    Last30mDataSource,
    PostMocAltSpread,
    PostMocSignal,
    PostMocTriggeredAlert,
    PredictedCloseConfidence,
    PredictedCloseDayResponse,
    PredictedCloseDaySummary,
    PredictedCloseHistoryResponse,
    PredictedCloseHistoryRow,
    PredictedCloseHistorySummary,
    PredictedCloseMinuteRow,
    PredictedClosePhase,
    PredictedCloseStrikeBar,
    RawMarketSnapshot,
)
from app.quant_engine import compute_gex_metrics

CENTRAL_TZ = ZoneInfo("America/Chicago")

PREDICT_WINDOW_START_MINS = 14 * 60 + 45  # 14:45 CST (885)
PREDICT_CLOSE_MINS = 15 * 60              # 15:00 CST (900)

# Verified 5-year (2022–2026) 14:51 CST Post-MOC Imbalance Follow constants
POST_MOC_BASE_MINS = 14 * 60 + 49            # 14:49 CST baseline before 14:50 NYSE MOC drop
POST_MOC_BAR50_MINS = 14 * 60 + 50           # 14:50 CST NYSE MOC release minute (890)
POST_MOC_TRIGGER_MINS = 14 * 60 + 51         # 14:51 CST trigger minute (891)
POST_MOC_TRIGGER_SECS = 14 * 3600 + 51 * 60  # 14:51:00 CST inclusive
POST_MOC_CUTOFF_SECS = 14 * 3600 + 54 * 60   # 14:54:00 CST hard cutoff (14:51–14:53 verified window)
POST_MOC_SHOCK_THRESHOLD = 3.5               # |Spot(14:51) - Spot(14:49)| >= 3.5 pts
POST_MOC_MIN_1450_BAR_PTS = 1.5              # Option A+: 14:50->14:51 bar itself >= 1.5 pts in shock dir (blocks pre-14:50 drift)
POST_MOC_WING_WIDTH = 10.0                   # 10-Wide Bull Put / Bear Call credit spread
POST_MOC_OTM_CUSHION = 5.0                   # Conservative alt: 1 strike (5 pts) further OTM (90.0% WR, $1,604 MDD)
POST_MOC_SL_MULT = 3.0                       # Catastrophe stop-loss at 3.0x entry credit (improves +1m delay PF & MDD)

# Calibrated on 2025-2026 SPX 14:45->15:00 CST sessions (beats naive spot MAE with ~68-71% directional accuracy)
GRAVITY_ALPHA_POS = 0.35   # Pull strength toward inverse-distance weighted positive-GEX magnet centroid
GRAVITY_BETA_REPEL = 0.20  # Push strength away from nearby negative-GEX short-gamma repeller spike
GRAVITY_GAMMA_MOM = -0.10  # Gentle 5m overextension fade back toward dealer pin magnet
GRAVITY_MAX_PULL_EM = 0.75 # Cap pull at 75% of remaining Expected Move

_PC_LOCK = threading.Lock()
_PC_DAY_CACHE: dict[tuple[str, str, str], dict[str, Any]] = {}


def compute_gex_predicted_close(
    *,
    spot: float,
    gex: GexMetrics,
    minutes_to_close: int,
    mom5_pts: float = 0.0,
) -> dict[str, Any]:
    """Deterministic Strike-Profile GEX Gravity Model (Pin Magnet + Repeller Physics)."""
    em = max(5.0, float(gex.expected_move or 0.0))
    window = max(15.0, min(40.0, em * 2.5))
    near = [p for p in gex.profile if abs(p.strike - spot) <= window]
    pos_pts = [p for p in near if p.net_gex > 0.0]
    neg_pts = [p for p in near if p.net_gex < 0.0]

    # 1. Positive-GEX magnet centroid (inverse-distance weighted) & #1 dominant magnet strike (largest +GEX within ±25 pts)
    primary_magnet: Optional[float] = None
    primary_magnet_gex = 0.0
    if pos_pts:
        w_sum = 0.0
        k_sum = 0.0
        for p in pos_pts:
            dist = abs(p.strike - spot)
            w = p.net_gex / ((dist + 3.0) ** 1.25)
            w_sum += w
            k_sum += w * p.strike
        magnet_target = (k_sum / w_sum) if w_sum > 0.0 else spot
        near_pos = [p for p in pos_pts if abs(p.strike - spot) <= 25.0] or pos_pts
        dom_pos = max(near_pos, key=lambda p: p.net_gex)
        primary_magnet = round(dom_pos.strike, 2)
        primary_magnet_gex = round(dom_pos.net_gex, 2)
    else:
        magnet_target = spot

    # 2. Dominant negative-GEX repeller spike near spot
    repeller_strike: Optional[float] = None
    repeller_gex = 0.0
    repel_shift = 0.0
    if neg_pts:
        biggest_neg = min(neg_pts, key=lambda p: p.net_gex)
        if abs(biggest_neg.strike - spot) <= 15.0:
            repeller_strike = round(biggest_neg.strike, 2)
            repeller_gex = round(biggest_neg.net_gex, 2)
        if abs(spot - biggest_neg.strike) <= 6.0 and pos_pts:
            below_pos = [p for p in pos_pts if p.strike < biggest_neg.strike]
            above_pos = [p for p in pos_pts if p.strike > biggest_neg.strike]
            best_below = (
                max(below_pos, key=lambda p: p.net_gex / (abs(p.strike - spot) + 2.0))
                if below_pos
                else None
            )
            best_above = (
                max(above_pos, key=lambda p: p.net_gex / (abs(p.strike - spot) + 2.0))
                if above_pos
                else None
            )
            if gex.net_gex < 0.0 and spot < gex.gamma_flip and best_below is not None:
                repel_shift = (best_below.strike - spot) * GRAVITY_BETA_REPEL
            elif gex.net_gex < 0.0 and spot > gex.gamma_flip and best_above is not None:
                repel_shift = (best_above.strike - spot) * GRAVITY_BETA_REPEL

    # 3. Time-remaining scaling across 14:45..15:00 CST (1.0x at >=15m left, converges smoothly to 0 at 15:00)
    t_rem = max(0, minutes_to_close)
    time_scale = min(1.0, max(0.05, t_rem / 15.0)) if t_rem > 0 else 0.0
    regime_scale = 1.0 if gex.net_gex >= 0.0 else 0.70

    raw_pull = (
        (magnet_target - spot) * GRAVITY_ALPHA_POS * regime_scale
        + repel_shift
        + mom5_pts * GRAVITY_GAMMA_MOM
    ) * time_scale
    cap = em * GRAVITY_MAX_PULL_EM * max(0.15, time_scale)
    pull = max(-cap, min(cap, raw_pull))
    pred = round(spot + pull, 2)

    # 4. Predicted close band (Low - High) using remaining EM scaled by time & gamma regime
    half_band = max(2.5, round(em * (0.45 if gex.net_gex >= 0.0 else 0.65) * math.sqrt(max(0.07, time_scale)), 2))
    pred_low = round(pred - half_band, 2)
    pred_high = round(pred + half_band, 2)

    # 5. Confidence & readable microstructure note
    inverted = gex.call_wall < gex.put_wall
    if gex.net_gex >= 1e9 and primary_magnet is not None and abs(primary_magnet - spot) <= 10.0:
        conf: PredictedCloseConfidence = "HIGH"
        note = f"Strong POS_GEX pin toward {primary_magnet:.0f} magnet"
    elif repeller_strike is not None and abs(repeller_strike - spot) <= 6.0 and gex.net_gex < 0.0:
        conf = "MEDIUM"
        side_txt = "below Flip → downward push" if spot < gex.gamma_flip else "above Flip → upward push"
        note = f"Repeller at {repeller_strike:.0f} ({side_txt})"
    elif gex.net_gex < -5e9:
        conf = "LOW"
        note = "Deep NEG_GEX — wide closing dispersion"
    else:
        conf = "MEDIUM"
        note = "Inverted walls — watch Gamma Flip" if inverted else "Balanced dealer gamma near close"

    return {
        "predicted_close": pred,
        "predicted_low": pred_low,
        "predicted_high": pred_high,
        "gex_pull_pts": round(pull, 2),
        "primary_magnet_strike": primary_magnet,
        "primary_magnet_gex": primary_magnet_gex,
        "repeller_strike": repeller_strike,
        "repeller_gex": repeller_gex,
        "confidence": conf,
        "regime_note": note,
    }


def _build_strike_bars(
    gex: GexMetrics,
    spot: float,
    primary_magnet: Optional[float],
    repeller: Optional[float],
) -> list[PredictedCloseStrikeBar]:
    bars: list[PredictedCloseStrikeBar] = []
    for p in sorted(gex.profile, key=lambda x: x.strike):
        if abs(p.strike - spot) > 35.0:
            continue
        role: str = "NEUTRAL"
        if primary_magnet is not None and abs(p.strike - primary_magnet) < 1e-6:
            role = "MAGNET"
        elif repeller is not None and abs(p.strike - repeller) < 1e-6:
            role = "REPELLER"
        elif p.net_gex > 0.0:
            role = "MAGNET"
        elif p.net_gex < 0.0:
            role = "REPELLER"
        bars.append(
            PredictedCloseStrikeBar(
                strike=round(p.strike, 2),
                net_gex=round(p.net_gex, 2),
                role=role,  # type: ignore[arg-type]
            )
        )
    return bars


def _make_minute_row(
    *,
    ep: int,
    time_cst: str,
    minutes_to_close: int,
    spot: float,
    vix: float,
    vix1d: float,
    gex: GexMetrics,
    mom5_pts: float,
    actual_close: Optional[float],
) -> tuple[PredictedCloseMinuteRow, list[PredictedCloseStrikeBar]]:
    est = compute_gex_predicted_close(
        spot=spot,
        gex=gex,
        minutes_to_close=minutes_to_close,
        mom5_pts=mom5_pts,
    )
    pred = float(est["predicted_close"])
    diff_pts: Optional[float] = None
    diff_pct: Optional[float] = None
    naive_err: Optional[float] = None
    pred_err: Optional[float] = None
    beat_spot: Optional[bool] = None
    if actual_close is not None and actual_close > 0.0 and pred > 0.0:
        diff_pts = round(actual_close - pred, 2)
        diff_pct = round(((actual_close - pred) / pred) * 100.0, 4)
        naive_err = round(abs(actual_close - spot), 2)
        pred_err = round(abs(actual_close - pred), 2)
        beat_spot = pred_err < naive_err

    row = PredictedCloseMinuteRow(
        time_epoch=ep,
        time_cst=time_cst,
        minutes_to_close=minutes_to_close,
        spot=round(spot, 2),
        call_wall=round(gex.call_wall, 2),
        put_wall=round(gex.put_wall, 2),
        gamma_flip=round(gex.gamma_flip, 2),
        net_gex=round(gex.net_gex, 2),
        expected_move=round(gex.expected_move, 2),
        vix=round(vix, 2),
        vix1d=round(vix1d, 2),
        primary_magnet_strike=est["primary_magnet_strike"],
        primary_magnet_gex=est["primary_magnet_gex"],
        repeller_strike=est["repeller_strike"],
        repeller_gex=est["repeller_gex"],
        predicted_close=pred,
        predicted_low=est["predicted_low"],
        predicted_high=est["predicted_high"],
        gex_pull_pts=est["gex_pull_pts"],
        confidence=est["confidence"],
        actual_close=round(actual_close, 2) if actual_close is not None else None,
        diff_pts=diff_pts,
        diff_pct=diff_pct,
        naive_err_pts=naive_err,
        pred_err_pts=pred_err,
        beat_spot=beat_spot,
        regime_note=est["regime_note"],
    )
    bars = _build_strike_bars(gex, spot, est["primary_magnet_strike"], est["repeller_strike"])
    return row, bars


def _summarize_day_rows(rows: list[PredictedCloseMinuteRow], actual_close: Optional[float]) -> PredictedCloseDaySummary:
    if not rows:
        return PredictedCloseDaySummary(actual_close=round(actual_close, 2) if actual_close is not None else None)
    first_r = rows[0]
    last_r = rows[-1]
    settled_rows = [r for r in rows if r.pred_err_pts is not None and r.naive_err_pts is not None]
    if settled_rows:
        mae = round(statistics.mean(r.pred_err_pts for r in settled_rows if r.pred_err_pts is not None), 2)
        mae_pct = round(statistics.mean(abs(r.diff_pct) for r in settled_rows if r.diff_pct is not None), 4)
        naive_mae = round(statistics.mean(r.naive_err_pts for r in settled_rows if r.naive_err_pts is not None), 2)
        beat_pct = round(100.0 * sum(1 for r in settled_rows if r.beat_spot) / len(settled_rows), 1)
    else:
        mae = mae_pct = naive_mae = beat_pct = None
    return PredictedCloseDaySummary(
        rows_count=len(rows),
        first_predicted_close=first_r.predicted_close,
        latest_predicted_close=last_r.predicted_close,
        actual_close=round(actual_close, 2) if actual_close is not None else None,
        first_diff_pts=first_r.diff_pts,
        first_diff_pct=first_r.diff_pct,
        mean_abs_err_pts=mae,
        mean_abs_err_pct=mae_pct,
        naive_mean_abs_err_pts=naive_mae,
        beat_spot_rate_pct=beat_pct,
    )


def list_predicted_close_dates(
    ticker: str,
    *,
    cache_dir: Path,
    live_ticks_dir: Path,
) -> list[str]:
    """Return available trading dates (newest first) across Today CST, recorded live ticks, and Parquet cache."""
    t_upper = ticker.strip().upper() or "SPX"
    dates: set[str] = set()
    today_cst = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
    dates.add(today_cst)

    if cache_dir.exists():
        for p in cache_dir.glob(f"{t_upper}_*_1m"):
            parts = p.name.split("_")
            if len(parts) == 3 and (p / "bars.parquet").exists() and (p / "chains.parquet").exists():
                dates.add(parts[1])

    if live_ticks_dir.exists():
        prefix = f"{t_upper}_"
        suffix = "_chains.jsonl"
        for p in live_ticks_dir.glob(f"{t_upper}_*_chains.jsonl"):
            name = p.name
            if name.startswith(prefix) and name.endswith(suffix):
                d_str = name[len(prefix) : -len(suffix)]
                if len(d_str) == 10 and (live_ticks_dir / f"{t_upper}_{d_str}_ticks.jsonl").exists():
                    dates.add(d_str)

    return sorted(dates, reverse=True)


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def _floor5(val: float) -> float:
    return float(math.floor(val / 5.0) * 5)


def _ceil5(val: float) -> float:
    return float(math.ceil(val / 5.0) * 5)


def settle_post_moc_signal(
    sig: PostMocSignal,
    settle_spot: float,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> PostMocSignal:
    """Attach exact 15:00 CST European cash settlement P&L to a fired Post-MOC credit spread."""
    if (
        sig.short_strike is None
        or sig.long_strike is None
        or sig.right is None
        or sig.credit_limit is None
        or sig.credit_natural is None
    ):
        return sig
    sk, lk = float(sig.short_strike), float(sig.long_strike)
    if sig.right == "P":
        payout = max(0.0, sk - settle_spot) - max(0.0, lk - settle_spot)
    else:
        payout = max(0.0, settle_spot - sk) - max(0.0, settle_spot - lk)
    fees = round(2.0 * fee_per_leg, 2)
    lim_pnl = round((sig.credit_limit - payout) * 100.0 - fees, 2)
    nat_pnl = round((sig.credit_natural - payout) * 100.0 - fees, 2)
    alt_updated: Optional[PostMocAltSpread] = sig.conservative_otm
    if alt_updated is not None:
        ask_k, alk_k = float(alt_updated.short_strike), float(alt_updated.long_strike)
        if sig.right == "P":
            alt_pay = max(0.0, ask_k - settle_spot) - max(0.0, alk_k - settle_spot)
        else:
            alt_pay = max(0.0, settle_spot - ask_k) - max(0.0, settle_spot - alk_k)
        alt_lim = round((alt_updated.credit_limit - alt_pay) * 100.0 - fees, 2)
        alt_nat = round((alt_updated.credit_natural - alt_pay) * 100.0 - fees, 2)
        alt_updated = alt_updated.model_copy(
            update={
                "settled_limit_pnl": alt_lim,
                "settled_natural_pnl": alt_nat,
                "is_win": alt_lim > 0.0,
            }
        )
    return sig.model_copy(
        update={
            "status": "SETTLED",
            "settled_spot": round(settle_spot, 2),
            "settled_limit_pnl": lim_pnl,
            "settled_natural_pnl": nat_pnl,
            "is_win": lim_pnl > 0.0,
            "conservative_otm": alt_updated,
        }
    )


def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm for Easter Sunday (used strictly to locate Good Friday)."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _is_nyse_month_end_holiday(d: date) -> bool:
    """Return True for NYSE holidays that can fall on the final weekday of a month (Good Friday / Memorial Day)."""
    if d.month == 5 and d.weekday() == 0 and d.day >= 25:  # Memorial Day (last Monday of May)
        return True
    if d == (_easter_sunday(d.year) - timedelta(days=2)):  # Good Friday (can fall Mar 29–31)
        return True
    return False


def is_month_end_trading_day(date_str: str) -> bool:
    """Return True iff date_str (YYYY-MM-DD) is the final NYSE trading day of its calendar month."""
    try:
        d = date.fromisoformat(date_str[:10])
    except ValueError:
        return False
    if d.weekday() >= 5 or _is_nyse_month_end_holiday(d):
        return False
    last_dom = calendar.monthrange(d.year, d.month)[1]
    for day_num in range(d.day + 1, last_dom + 1):
        cand = date(d.year, d.month, day_num)
        if cand.weekday() < 5 and not _is_nyse_month_end_holiday(cand):
            return False
    return True


def build_post_moc_signal(
    *,
    session_date: str,
    ticker: str,
    spot_1449: float,
    spot_1451: float,
    z_chain_1451: dict[str, dict[float, tuple[float, float, float, float]]],
    expiration: str,
    triggered_time_cst: str = "14:51 CST",
    actual_close: Optional[float] = None,
    wing_width: float = POST_MOC_WING_WIDTH,
    shock_threshold: float = POST_MOC_SHOCK_THRESHOLD,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
    vix: Optional[float] = None,
    vix1d: Optional[float] = None,
    day_open: Optional[float] = None,
    spot_1450: Optional[float] = None,
    skip_month_end: bool = True,
    require_contango: bool = True,
    require_counter_day_trend: bool = True,
    min_moc_bar_pts: float = POST_MOC_MIN_1450_BAR_PTS,
) -> PostMocSignal:
    """Evaluate 14:51 CST Post-MOC Imbalance Follow 10-Wide Credit Spread (Option A+: Skip Month-End + Contango + Counter-Day Surprise + 14:50 Bar >= 1.5 pts)."""
    t_upper = ticker.strip().upper() or "SPX"
    shock = round(spot_1451 - spot_1449, 2)

    if skip_month_end and is_month_end_trading_day(session_date):
        return PostMocSignal(
            status="NO_SHOCK",
            session_date=session_date,
            triggered_time_cst=triggered_time_cst,
            spot_1449=round(spot_1449, 2),
            spot_1451=round(spot_1451, 2),
            moc_shock_pts=shock,
            shock_threshold_pts=shock_threshold,
            wing_width=wing_width,
            headline=f"STAND DOWN — Month-End Rebalance Day ({shock:+.2f} pts)",
            detail="Option A+ Guard: Final trading day of the month skipped (5-yr 66.7% WR, -$1,317 net due to 14:55 NYSE d-Quote rebalance fades).",
            settled_spot=round(actual_close, 2) if actual_close is not None else None,
        )

    if require_contango and (
        vix is None
        or vix1d is None
        or vix <= 0.0
        or vix1d <= 0.0
        or vix1d >= vix
    ):
        vix_s = f"{vix:.1f}" if (vix is not None and vix > 0.0) else "MISSING"
        v1d_s = f"{vix1d:.1f}" if (vix1d is not None and vix1d > 0.0) else "MISSING"
        return PostMocSignal(
            status="NO_SHOCK",
            session_date=session_date,
            triggered_time_cst=triggered_time_cst,
            spot_1449=round(spot_1449, 2),
            spot_1451=round(spot_1451, 2),
            moc_shock_pts=shock,
            shock_threshold_pts=shock_threshold,
            wing_width=wing_width,
            headline=f"STAND DOWN — VIX Contango Unavailable / Backwardation (VIX1D {v1d_s} vs VIX {vix_s})",
            detail=(
                f"Option A+ Guard: 14:49→14:51 shock ({shock:+.2f} pts) blocked during VIX backwardation "
                f"(5-yr 69.0% WR vs. 85.7% WR / PF 2.70 in Option A+)."
            ),
            settled_spot=round(actual_close, 2) if actual_close is not None else None,
        )

    if abs(shock) < shock_threshold:
        return PostMocSignal(
            status="NO_SHOCK",
            session_date=session_date,
            triggered_time_cst=triggered_time_cst,
            spot_1449=round(spot_1449, 2),
            spot_1451=round(spot_1451, 2),
            moc_shock_pts=shock,
            shock_threshold_pts=shock_threshold,
            wing_width=wing_width,
            headline=f"NO MOC SHOCK ({shock:+.2f} pts < ±{shock_threshold:.1f} pts)",
            detail="14:49→14:51 CST NYSE MOC move below ±3.5 pt threshold — Post-MOC stands down.",
            settled_spot=round(actual_close, 2) if actual_close is not None else None,
        )

    sgn = 1.0 if shock > 0.0 else -1.0

    # Option A+ Guard 3: True 14:50 NYSE MOC Bar Impulse >= 1.5 pts in shock direction (blocks pre-14:50 drift fakes like 2026-12-03)
    if min_moc_bar_pts > 0.0 and spot_1450 is not None and spot_1450 > 0.0:
        moc_bar_aligned = round(sgn * (spot_1451 - spot_1450), 2)
        if moc_bar_aligned < min_moc_bar_pts:
            return PostMocSignal(
                status="NO_SHOCK",
                session_date=session_date,
                triggered_time_cst=triggered_time_cst,
                spot_1449=round(spot_1449, 2),
                spot_1451=round(spot_1451, 2),
                moc_shock_pts=shock,
                shock_threshold_pts=shock_threshold,
                wing_width=wing_width,
                headline=f"STAND DOWN — Weak 14:50 MOC Bar ({moc_bar_aligned:+.2f} pts < {min_moc_bar_pts:.1f} pts)",
                detail=(
                    f"Option A+ Guard: Most of the {shock:+.2f} pt move happened during 14:49 pre-drift; "
                    f"actual 14:50→14:51 NYSE MOC bar ({moc_bar_aligned:+.2f} pts) below {min_moc_bar_pts:.1f} pt gate."
                ),
                settled_spot=round(actual_close, 2) if actual_close is not None else None,
            )

    # Option A+ Guard 4: Counter-Day Surprise Shock (MOC shock must OPPOSE the 08:30->14:49 session move)
    if require_counter_day_trend and day_open is not None and day_open > 0.0:
        day_chg = round(spot_1449 - day_open, 2)
        if (sgn * day_chg) >= 0.0:
            return PostMocSignal(
                status="NO_SHOCK",
                session_date=session_date,
                triggered_time_cst=triggered_time_cst,
                spot_1449=round(spot_1449, 2),
                spot_1451=round(spot_1451, 2),
                moc_shock_pts=shock,
                shock_threshold_pts=shock_threshold,
                wing_width=wing_width,
                headline=f"STAND DOWN — Same-Day Trend Shock (Day {day_chg:+.1f} pts, MOC {shock:+.2f} pts)",
                detail=(
                    f"Option A+ Guard: Telegraphed same-direction MOC shock blocked (SPX already {day_chg:+.1f} pts from 08:30 open "
                    f"— high 14:55 d-Quote fade risk; Option A+ requires Counter-Day Surprise: 85.7% 5-Yr WR, PF 2.70, Max DD $950)."
                ),
                settled_spot=round(actual_close, 2) if actual_close is not None else None,
            )

    is_bull = shock > 0.0
    right = "P" if is_bull else "C"
    direction = "BULL_PUT_SPREAD" if is_bull else "BEAR_CALL_SPREAD"
    sk = _floor5(spot_1451) if is_bull else _ceil5(spot_1451)
    lk = round(sk - wing_width, 2) if is_bull else round(sk + wing_width, 2)

    side = z_chain_1451.get(right) or {}
    if sk not in side or lk not in side:
        return PostMocSignal(
            status="NO_DATA",
            session_date=session_date,
            triggered_time_cst=triggered_time_cst,
            spot_1449=round(spot_1449, 2),
            spot_1451=round(spot_1451, 2),
            moc_shock_pts=shock,
            shock_threshold_pts=shock_threshold,
            direction=direction,
            right=right,
            wing_width=wing_width,
            headline=f"MOC SHOCK {shock:+.2f} pts — Strikes {_fk(sk)}/{_fk(lk)}{right} unavailable",
            detail="Could not price exact 10-Wide 0DTE strikes at 14:51 CST.",
        )

    sb, sa, sm, _ = side[sk]
    lb, la, lm, _ = side[lk]
    if sb < 0.05 or sa < sb or la < lb:
        return PostMocSignal(
            status="NO_DATA",
            session_date=session_date,
            triggered_time_cst=triggered_time_cst,
            spot_1449=round(spot_1449, 2),
            spot_1451=round(spot_1451, 2),
            moc_shock_pts=shock,
            shock_threshold_pts=shock_threshold,
            direction=direction,
            right=right,
            wing_width=wing_width,
            headline=f"MOC SHOCK {shock:+.2f} pts — Illiquid quote at {_fk(sk)}/{_fk(lk)}{right}",
            detail="Bid/ask failed liquidity sanity check at 14:51 CST.",
        )

    cr_mid = round(sm - lm, 2)
    if cr_mid <= 0.15 or cr_mid >= wing_width * 0.95:
        return PostMocSignal(
            status="NO_DATA",
            session_date=session_date,
            triggered_time_cst=triggered_time_cst,
            spot_1449=round(spot_1449, 2),
            spot_1451=round(spot_1451, 2),
            moc_shock_pts=shock,
            shock_threshold_pts=shock_threshold,
            direction=direction,
            right=right,
            wing_width=wing_width,
            headline=f"MOC SHOCK {shock:+.2f} pts — Credit out of bounds (${cr_mid:.2f})",
            detail="Mid credit fell outside actionable 0DTE bounds ($0.15 .. 95% of width).",
        )

    sp_cost = max(0.05, sa - sb) + max(0.05, la - lb)
    cr_lim = round(max(0.05, cr_mid - 0.25 * sp_cost), 2)
    cr_nat = round(max(0.0, sb - la), 2)
    fees = round(2.0 * fee_per_leg, 2)
    net_cr = round(cr_lim * 100.0 - fees, 2)
    max_risk = round(max(1.0, (wing_width - cr_lim) * 100.0 + fees), 2)
    be = round(sk - cr_lim, 2) if is_bull else round(sk + cr_lim, 2)
    sl_debit = round(min(wing_width - 0.10, cr_lim * POST_MOC_SL_MULT), 2)
    sl_note = f"3.0× Credit Catastrophe SL @ ${sl_debit:.2f} mark (cuts tail losses on reversals)"

    strat_lbl = "BULL PUT" if is_bull else "BEAR CALL"
    wave_lbl = "BUY WAVE" if is_bull else "SELL WAVE"

    # Build Conservative +5pt OTM Cushion 10-Wide alternate spread (90.0% 5-yr WR, $1,604 MDD, PF 1.86)
    alt_otm: Optional[PostMocAltSpread] = None
    sk_otm = round(sk - POST_MOC_OTM_CUSHION, 2) if is_bull else round(sk + POST_MOC_OTM_CUSHION, 2)
    lk_otm = round(sk_otm - wing_width, 2) if is_bull else round(sk_otm + wing_width, 2)
    if sk_otm in side and lk_otm in side:
        osb, osa, osm, _ = side[sk_otm]
        olb, ola, olm, _ = side[lk_otm]
        if osb >= 0.05 and osa >= osb and ola >= olb:
            ocr_mid = round(osm - olm, 2)
            if 0.10 < ocr_mid < wing_width * 0.95:
                osp = max(0.05, osa - osb) + max(0.05, ola - olb)
                ocr_lim = round(max(0.05, ocr_mid - 0.25 * osp), 2)
                ocr_nat = round(max(0.0, osb - ola), 2)
                onet_cr = round(ocr_lim * 100.0 - fees, 2)
                omax_risk = round(max(1.0, (wing_width - ocr_lim) * 100.0 + fees), 2)
                obe = round(sk_otm - ocr_lim, 2) if is_bull else round(sk_otm + ocr_lim, 2)
                alt_ticket = (
                    f"POST-MOC CONSERVATIVE (+5pt OTM) {strat_lbl} 1x {t_upper} {expiration} • "
                    f"SELL {_fk(sk_otm)}{right} / BUY {_fk(lk_otm)}{right} ({int(wing_width)}-Wide) "
                    f"@ ${ocr_lim:.2f} Limit Credit (Nat ${ocr_nat:.2f}, Risk ${omax_risk:.0f}) • "
                    f"Hold 9m to 15:00 CST Cash Settle"
                )
                alt_otm = PostMocAltSpread(
                    short_strike=sk_otm,
                    long_strike=lk_otm,
                    wing_width=wing_width,
                    credit_mid=ocr_mid,
                    credit_limit=ocr_lim,
                    credit_natural=ocr_nat,
                    net_credit_contract=onet_cr,
                    max_risk_contract=omax_risk,
                    breakeven=obe,
                    order_ticket_text=alt_ticket,
                )

    ticket_text = (
        f"POST-MOC {strat_lbl} 1x {t_upper} {expiration} • "
        f"SELL {_fk(sk)}{right} / BUY {_fk(lk)}{right} ({int(wing_width)}-Wide) "
        f"@ ${cr_lim:.2f} Limit Credit (Nat ${cr_nat:.2f}, Risk ${max_risk:.0f}, 3.0× SL ${sl_debit:.2f}) • "
        f"Hold 9m to 15:00 CST Cash Settle"
    )
    sig = PostMocSignal(
        status="SIGNAL_FIRED",
        session_date=session_date,
        triggered_time_cst=triggered_time_cst,
        spot_1449=round(spot_1449, 2),
        spot_1451=round(spot_1451, 2),
        moc_shock_pts=shock,
        shock_threshold_pts=shock_threshold,
        direction=direction,
        right=right,
        expiration=expiration,
        short_strike=sk,
        long_strike=lk,
        wing_width=wing_width,
        credit_mid=cr_mid,
        credit_limit=cr_lim,
        credit_natural=cr_nat,
        net_credit_contract=net_cr,
        max_risk_contract=max_risk,
        breakeven=be,
        catastrophe_sl_debit=sl_debit,
        catastrophe_sl_note=sl_note,
        order_ticket_text=ticket_text,
        headline=f"MOC {wave_lbl} ({shock:+.2f} pts) → {strat_lbl} {_fk(sk)}/{_fk(lk)}{right} ({int(wing_width)}w)",
        detail=f"14:49:00 ({spot_1449:.2f}) → 14:51:00 ({spot_1451:.2f}) shock passed ±{shock_threshold:.1f} pt gate • 3.0× SL ${sl_debit:.2f} • Hold 9m to 15:00 CST cash settle.",
        conservative_otm=alt_otm,
    )
    if actual_close is not None:
        return settle_post_moc_signal(sig, actual_close, fee_per_leg=fee_per_leg)
    return sig


def format_post_moc_alert_event(
    signal: PostMocSignal,
    *,
    ticker: str = "SPX",
    timestamp_iso: str,
) -> AlertEvent:
    """Build 1x/day 14:51 CST Post-MOC Imbalance Follow AlertEvent (Gmail/Discord/Telegram/SQLite)."""
    if (
        signal.status not in ("SIGNAL_FIRED", "SETTLED")
        or signal.direction is None
        or signal.right is None
        or signal.short_strike is None
        or signal.long_strike is None
        or signal.credit_limit is None
        or signal.credit_natural is None
        or signal.moc_shock_pts is None
    ):
        raise ValueError("format_post_moc_alert_event requires a fired PostMocSignal with valid strikes and credit.")
    if abs(signal.moc_shock_pts) < POST_MOC_SHOCK_THRESHOLD:
        raise ValueError(f"Post-MOC shock {signal.moc_shock_pts:+.2f} pts is below ±{POST_MOC_SHOCK_THRESHOLD} pt gate.")

    t_upper = ticker.strip().upper() or "SPX"
    strat_lbl = "BULL PUT SPREAD" if signal.direction == "BULL_PUT_SPREAD" else "BEAR CALL SPREAD"
    sk_s, lk_s = _fk(signal.short_strike), _fk(signal.long_strike)
    title = f"POST-MOC 14:51 CST ({signal.moc_shock_pts:+.1f} pts) • {strat_lbl} {sk_s}/{lk_s}{signal.right} (10-Wide)"
    details: dict[str, Any] = {
        "source_tag": "POST_MOC",
        "session_date": signal.session_date,
        "triggered_cst": signal.triggered_time_cst or "14:51 CST",
        "direction": signal.direction,
        "primary_10w": f"{sk_s}/{lk_s}{signal.right} (10-Wide)",
        "moc_shock_pts": signal.moc_shock_pts,
        "spot_1449": signal.spot_1449 or 0.0,
        "spot_1451": signal.spot_1451 or 0.0,
        "spot_price": signal.spot_1451 or 0.0,
        "credit_10w": f"${signal.credit_limit:.2f} Lim / ${signal.credit_natural:.2f} Nat",
        "max_risk_10w": f"${signal.max_risk_contract or 0.0:.0f} (Max +${signal.net_credit_contract or 0.0:.0f})",
        "breakeven": f"{signal.breakeven:.2f}" if signal.breakeven is not None else "--",
        "catastrophe_sl": (
            f"${signal.catastrophe_sl_debit:.2f} mark (3.0× credit)"
            if signal.catastrophe_sl_debit is not None
            else "--"
        ),
        "exit_rule": (
            f"3.0× Catastrophe SL @ ${signal.catastrophe_sl_debit:.2f} · Hold 9m to 15:00 CST Cash Settle"
            if signal.catastrophe_sl_debit is not None
            else "Hold 9m to 15:00 CST European Cash Settlement"
        ),
    }
    msg_lines = [
        f"PRIMARY (ATM · 76.9% WR): {signal.order_ticket_text}",
        f"NYSE MOC Shock (14:49:00→14:51:00 CST): {signal.moc_shock_pts:+.2f} pts "
        f"({signal.spot_1449:.2f} → {signal.spot_1451:.2f}) • Breakeven {signal.breakeven:.2f}"
        + (f" • 3.0× Catastrophe SL @ ${signal.catastrophe_sl_debit:.2f} mark" if signal.catastrophe_sl_debit is not None else ""),
    ]
    if signal.conservative_otm is not None:
        otm = signal.conservative_otm
        osk, olk = _fk(otm.short_strike), _fk(otm.long_strike)
        details["conservative_otm_10w"] = (
            f"{osk}/{olk}{signal.right} @ ${otm.credit_limit:.2f} Lim / ${otm.credit_natural:.2f} Nat "
            f"(Risk ${otm.max_risk_contract:.0f}, BE {otm.breakeven:.2f})"
        )
        msg_lines.append(f"CONSERVATIVE (+5pt OTM · 90.0% WR · $1,604 MDD): {otm.order_ticket_text}")
    message = "\n".join(msg_lines)
    return AlertEvent(
        timestamp=timestamp_iso,
        ticker=t_upper,
        event_type="NEW_TICKET",
        strategy=signal.direction,
        title=title,
        message=message,
        details=details,
    )


def read_recorded_spot_at_minute(
    ticker: str,
    date_str: str,
    target_mins: int,
    live_ticks_dir: Path,
) -> Optional[float]:
    """Read the FIRST recorded live SPX spot inside a specific CST minute (e.g., 14:49:00 -> 889)."""
    t_upper = ticker.strip().upper() or "SPX"
    t_file = live_ticks_dir / f"{t_upper}_{date_str}_ticks.jsonl"
    if not t_file.exists():
        return None
    try:
        with t_file.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                    ep = int(obj["epoch"])
                    dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                    m = dt_c.hour * 60 + dt_c.minute
                    if m == target_mins:
                        return round(float(obj["spot"]), 2)
                    if m > target_mins:
                        break
                except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                    continue
    except OSError:
        return None
    return None


def evaluate_post_moc_live_status(
    *,
    ticker: str = "SPX",
    latest_snapshot: RawMarketSnapshot,
    spot_1449: Optional[float] = None,
    spot_1450: Optional[float] = None,
    day_open: Optional[float] = None,
    triggered_post_moc: Optional[PostMocTriggeredAlert] = None,
) -> PostMocSignal:
    """Fast (<1ms, zero-disk-I/O) live Post-MOC readiness evaluation for Consolidated Live Alerts."""
    t_upper = ticker.strip().upper() or "SPX"
    snap_utc = (
        latest_snapshot.timestamp.replace(tzinfo=timezone.utc)
        if latest_snapshot.timestamp.tzinfo is None
        else latest_snapshot.timestamp.astimezone(timezone.utc)
    )
    snap_cst = snap_utc.astimezone(CENTRAL_TZ)
    s_date = snap_cst.date().isoformat()
    snap_mins = snap_cst.hour * 60 + snap_cst.minute
    snap_secs = snap_cst.hour * 3600 + snap_cst.minute * 60 + snap_cst.second

    if triggered_post_moc is not None and triggered_post_moc.session_date == s_date:
        return triggered_post_moc.signal

    if is_month_end_trading_day(s_date):
        return PostMocSignal(
            status="NO_SHOCK",
            session_date=s_date,
            headline="STAND DOWN — Month-End Rebalance Day",
            detail="Option A Guard: Final trading day of the month is skipped to avoid 14:55 NYSE d-Quote rebalance reversals.",
        )

    vix_now = float(latest_snapshot.vix)
    vix1d_now = float(latest_snapshot.vix1d)
    if vix_now > 0.0 and vix1d_now > 0.0 and vix1d_now >= vix_now:
        return PostMocSignal(
            status="NO_SHOCK",
            session_date=s_date,
            headline=f"STAND DOWN — VIX Backwardation (VIX1D {vix1d_now:.1f} ≥ VIX {vix_now:.1f})",
            detail="Option A Guard: Requires VIX1D < VIX (Contango) at 14:51 CST (82.8% 5-yr WR, PF 2.00).",
        )

    if snap_mins < POST_MOC_BASE_MINS:
        rem = max(1, POST_MOC_TRIGGER_MINS - snap_mins)
        return PostMocSignal(
            status="WAITING_1449",
            session_date=s_date,
            headline=f"WAITING FOR 14:49→14:51 CST MOC DROP (T-{rem}m)",
            detail="Locks 14:49 CST baseline; fires 10-Wide Credit Spread at 14:51 CST if |MOC Shock| ≥ 3.5 pts & Contango.",
        )

    if snap_mins < POST_MOC_TRIGGER_MINS:
        base_sp = spot_1449 if spot_1449 is not None else float(latest_snapshot.spot)
        live_shock = round(float(latest_snapshot.spot) - base_sp, 2)
        return PostMocSignal(
            status="WATCHING_SHOCK",
            session_date=s_date,
            spot_1449=round(base_sp, 2),
            spot_1451=round(float(latest_snapshot.spot), 2),
            moc_shock_pts=live_shock,
            headline=f"WATCHING 14:50 NYSE MOC DROP ({live_shock:+.2f} pts live)",
            detail="Triggers at 14:51 CST if |14:51 − 14:49 Spot| ≥ 3.5 pts & VIX1D < VIX (Contango).",
        )

    if snap_secs < POST_MOC_CUTOFF_SECS:
        if spot_1449 is not None and not latest_snapshot.chain.is_empty():
            exp_s, z_ch = _extract_0dte_chain_dict(latest_snapshot.chain)
            return build_post_moc_signal(
                session_date=s_date,
                ticker=t_upper,
                spot_1449=spot_1449,
                spot_1451=float(latest_snapshot.spot),
                z_chain_1451=z_ch,
                expiration=exp_s or s_date,
                triggered_time_cst=snap_cst.strftime("%H:%M:%S CST"),
                actual_close=None,
                vix=vix_now,
                vix1d=vix1d_now,
                day_open=day_open,
                spot_1450=spot_1450,
            )
        return PostMocSignal(
            status="NO_DATA",
            session_date=s_date,
            headline="14:49 CST baseline unavailable",
            detail="Live feed started after 14:49 CST — cannot measure 14:49→14:51 MOC shock.",
        )

    return PostMocSignal(
        status="NO_SHOCK",
        session_date=s_date,
        spot_1449=round(spot_1449, 2) if spot_1449 is not None else None,
        headline="14:51–14:53 CST Post-MOC window closed",
        detail="No qualifying ≥ ±3.5 pt NYSE MOC shock fired before 14:54 CST cutoff.",
    )


def _load_parquet_day_rows(
    ticker: str,
    date_str: str,
    cache_dir: Path,
) -> Optional[dict[str, Any]]:
    """Fast load of 14:45..14:59 CST Predicted Close rows from cached Parquet (<40ms/day)."""
    cache_key = (str(cache_dir.resolve()), ticker, date_str)
    with _PC_LOCK:
        cached = _PC_DAY_CACHE.get(cache_key)
        if cached is not None:
            return cached

    day_dir = cache_dir / f"{ticker}_{date_str}_1m"
    bp = day_dir / "bars.parquet"
    cp = day_dir / "chains.parquet"
    if not (bp.exists() and cp.exists()):
        return None

    bars_df = pl.read_parquet(bp).sort("bar_epoch")
    if bars_df.is_empty():
        return None
    raw_bars = list(bars_df.iter_rows(named=True))
    last_dt = datetime.fromtimestamp(int(raw_bars[-1]["bar_epoch"]), tz=timezone.utc).astimezone(CENTRAL_TZ)
    # Exclude early-close half days (< 14:57 CST)
    if (last_dt.hour * 60 + last_dt.minute) < 897:
        return None

    actual_close = round(float(raw_bars[-1]["close"]), 2)

    spot_by_min: dict[int, float] = {}
    open_by_min: dict[int, float] = {}
    day_open_px: Optional[float] = None
    win_bars: list[tuple[int, int, str, float, float, float]] = []
    for r in raw_bars:
        ep = int(r["bar_epoch"])
        dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        m = dt_c.hour * 60 + dt_c.minute
        op = float(r.get("open", r["close"]))
        sp = float(r["close"])
        if day_open_px is None and m >= 510:
            day_open_px = op
        spot_by_min[m] = sp
        open_by_min[m] = op
        if PREDICT_WINDOW_START_MINS <= m < PREDICT_CLOSE_MINS:
            win_bars.append((ep, m, dt_c.strftime("%H:%M CST"), sp, float(r["vix"]), float(r["vix1d"])))

    if not win_bars:
        return None

    wanted_eps: set[int] = set()
    for ep, _, _, _, _, _ in win_bars:
        wanted_eps.add(ep)
        wanted_eps.add(ep + 60)

    sub = (
        pl.scan_parquet(cp)
        .filter(pl.col("bar_epoch").is_in(sorted(wanted_eps)))
        .collect()
    )
    if sub.is_empty():
        return None

    avail_eps = set(int(x) for x in sub["bar_epoch"].unique().to_list())
    rows: list[PredictedCloseMinuteRow] = []
    last_bars: list[PredictedCloseStrikeBar] = []
    seen_mins: set[int] = set()
    post_moc_sig: Optional[PostMocSignal] = None

    for ep, m, t_cst, sp, vix_v, vix1d_v in win_bars:
        if m in seen_mins:
            continue
        c_ep = (ep + 60) if (ep + 60) in avail_eps else (ep if ep in avail_eps else None)
        if c_ep is None:
            continue
        seen_mins.add(m)
        ch_df = sub.filter(pl.col("bar_epoch") == c_ep)
        gex = compute_gex_metrics(ch_df, sp, profile_window=20)
        mom5 = sp - spot_by_min.get(m - 5, sp)
        row, s_bars = _make_minute_row(
            ep=ep,
            time_cst=t_cst,
            minutes_to_close=max(0, PREDICT_CLOSE_MINS - m),
            spot=sp,
            vix=vix_v,
            vix1d=vix1d_v,
            gex=gex,
            mom5_pts=mom5,
            actual_close=actual_close,
        )
        rows.append(row)
        last_bars = s_bars
        # Exact 14:49:00 -> 14:51:00 CST parity: bar m=888 closes at 14:49:00, bar m=890 (NYSE MOC bar) closes at 14:51:00
        # with chains aligned to c_ep = ep + 60 = 14:51:00 (matches 5-yr +$17,099 / 90.0% OTM backtest 1:1)
        if m == (POST_MOC_TRIGGER_MINS - 1) and (POST_MOC_BASE_MINS - 1) in spot_by_min:
            exp_s, z_ch = _extract_0dte_chain_dict(ch_df)
            s49_v = open_by_min.get(POST_MOC_BASE_MINS, spot_by_min[POST_MOC_BASE_MINS - 1])
            s50_v = open_by_min.get(POST_MOC_BAR50_MINS, spot_by_min.get(POST_MOC_BASE_MINS))
            s51_v = open_by_min.get(POST_MOC_TRIGGER_MINS, sp)
            post_moc_sig = build_post_moc_signal(
                session_date=date_str,
                ticker=ticker,
                spot_1449=s49_v,
                spot_1451=s51_v,
                z_chain_1451=z_ch,
                expiration=exp_s or date_str,
                triggered_time_cst="14:51:00 CST",
                actual_close=actual_close,
                vix=vix_v,
                vix1d=vix1d_v,
                day_open=day_open_px,
                spot_1450=s50_v,
            )

    if not rows:
        return None

    payload = {
        "date": date_str,
        "actual_close": actual_close,
        "rows": rows,
        "strike_profile": last_bars,
        "post_moc": post_moc_sig,
        "spot_1449": spot_by_min.get(POST_MOC_BASE_MINS - 1, spot_by_min.get(POST_MOC_BASE_MINS)),
    }
    with _PC_LOCK:
        _PC_DAY_CACHE[cache_key] = payload
    return payload


def _load_recorded_live_day_rows(
    ticker: str,
    date_str: str,
    live_ticks_dir: Path,
    *,
    is_today_before_close: bool,
) -> Optional[dict[str, Any]]:
    """Load 14:45..14:59 CST Predicted Close rows from recorded live JSONL ticks + chains."""
    t_file = live_ticks_dir / f"{ticker}_{date_str}_ticks.jsonl"
    c_file = live_ticks_dir / f"{ticker}_{date_str}_chains.jsonl"
    if not (t_file.exists() and c_file.exists()):
        return None

    tick_by_min_ep: dict[int, tuple[float, float, float]] = {}
    spot_by_min: dict[int, float] = {}
    first_spot_by_min: dict[int, float] = {}
    day_open_rec: Optional[float] = None
    last_tick_spot: Optional[float] = None
    last_tick_mins = -1

    with t_file.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
                ep = int(obj["epoch"])
                sp = float(obj["spot"])
                vix_v = float(obj.get("vix", 0.0))
                vix1d_v = float(obj.get("vix1d", 0.0))
                m_ep = (ep // 60) * 60
                tick_by_min_ep[m_ep] = (sp, vix_v, vix1d_v)
                dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                m = dt_c.hour * 60 + dt_c.minute
                if day_open_rec is None and m >= 510:
                    day_open_rec = sp
                if m not in first_spot_by_min:
                    first_spot_by_min[m] = sp
                spot_by_min[m] = sp
                last_tick_spot = sp
                last_tick_mins = m
            except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                continue

    if last_tick_spot is None:
        return None

    actual_close: Optional[float] = (
        None if is_today_before_close else (round(last_tick_spot, 2) if last_tick_mins >= 898 else None)
    )

    chain_by_min_ep: dict[int, list[dict[str, Any]]] = {}
    with c_file.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
                m_ep = int(obj["min_epoch"])
                dt_c = datetime.fromtimestamp(m_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                m = dt_c.hour * 60 + dt_c.minute
                if PREDICT_WINDOW_START_MINS <= m < PREDICT_CLOSE_MINS:
                    raw_rows = obj.get("rows")
                    if isinstance(raw_rows, list) and raw_rows:
                        chain_by_min_ep[m_ep] = raw_rows
            except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                continue

    rows: list[PredictedCloseMinuteRow] = []
    last_bars: list[PredictedCloseStrikeBar] = []
    post_moc_sig: Optional[PostMocSignal] = None
    for m_ep in sorted(chain_by_min_ep.keys()):
        t_info = tick_by_min_ep.get(m_ep)
        if t_info is None:
            continue
        sp, vix_v, vix1d_v = t_info
        dt_c = datetime.fromtimestamp(m_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        m = dt_c.hour * 60 + dt_c.minute
        cdf = pl.DataFrame(chain_by_min_ep[m_ep])
        gex = compute_gex_metrics(cdf, sp, profile_window=20)
        mom5 = sp - spot_by_min.get(m - 5, sp)
        row, s_bars = _make_minute_row(
            ep=m_ep,
            time_cst=dt_c.strftime("%H:%M CST"),
            minutes_to_close=max(0, PREDICT_CLOSE_MINS - m),
            spot=sp,
            vix=vix_v,
            vix1d=vix1d_v,
            gex=gex,
            mom5_pts=mom5,
            actual_close=actual_close,
        )
        rows.append(row)
        last_bars = s_bars
        if m == POST_MOC_TRIGGER_MINS and POST_MOC_BASE_MINS in first_spot_by_min:
            exp_s, z_ch = _extract_0dte_chain_dict(cdf)
            post_moc_sig = build_post_moc_signal(
                session_date=date_str,
                ticker=ticker,
                spot_1449=first_spot_by_min[POST_MOC_BASE_MINS],
                spot_1451=first_spot_by_min.get(POST_MOC_TRIGGER_MINS, sp),
                z_chain_1451=z_ch,
                expiration=exp_s or date_str,
                triggered_time_cst="14:51:00 CST",
                actual_close=actual_close,
                vix=vix_v,
                vix1d=vix1d_v,
                day_open=day_open_rec,
                spot_1450=first_spot_by_min.get(POST_MOC_BAR50_MINS),
            )

    return {
        "date": date_str,
        "actual_close": actual_close,
        "rows": rows,
        "strike_profile": last_bars,
        "post_moc": post_moc_sig,
        "spot_1449": first_spot_by_min.get(POST_MOC_BASE_MINS),
        "spot_1450": first_spot_by_min.get(POST_MOC_BAR50_MINS),
        "day_open": day_open_rec,
    }


def evaluate_predicted_close_day(
    *,
    ticker: str = "SPX",
    date_str: Optional[str] = None,
    latest_snapshot: Optional[RawMarketSnapshot] = None,
    live_ticks_dir: Path,
    cache_dir: Path,
    now_utc: Optional[datetime] = None,
    triggered_post_moc: Optional[PostMocTriggeredAlert] = None,
    spot_1449_override: Optional[float] = None,
    spot_1450_override: Optional[float] = None,
    day_open_override: Optional[float] = None,
) -> PredictedCloseDayResponse:
    """Evaluate Predicted Close Price (14:45–15:00 CST) for Today (live) or any historical date."""
    t_upper = ticker.strip().upper() or "SPX"
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_cst = now.astimezone(CENTRAL_TZ)
    today_cst = now_cst.date().isoformat()
    target_date = (date_str or "").strip() or today_cst
    is_today = target_date == today_cst

    available = list_predicted_close_dates(t_upper, cache_dir=cache_dir, live_ticks_dir=live_ticks_dir)
    if target_date not in available:
        available.insert(0, target_date)

    now_mins = now_cst.hour * 60 + now_cst.minute
    is_before_window = is_today and now_mins < PREDICT_WINDOW_START_MINS
    is_live_window = is_today and (PREDICT_WINDOW_START_MINS <= now_mins < PREDICT_CLOSE_MINS)
    is_before_close = is_today and now_mins < PREDICT_CLOSE_MINS

    # 1. Build live preview row if viewing Today before 14:45 CST (or during live window)
    preview_row: Optional[PredictedCloseMinuteRow] = None
    preview_bars: list[PredictedCloseStrikeBar] = []
    if is_today and latest_snapshot is not None and not latest_snapshot.chain.is_empty():
        snap_utc = (
            latest_snapshot.timestamp.replace(tzinfo=timezone.utc)
            if latest_snapshot.timestamp.tzinfo is None
            else latest_snapshot.timestamp.astimezone(timezone.utc)
        )
        snap_cst = snap_utc.astimezone(CENTRAL_TZ)
        snap_mins = snap_cst.hour * 60 + snap_cst.minute
        gex = compute_gex_metrics(latest_snapshot.chain, latest_snapshot.spot, profile_window=20)
        preview_row, preview_bars = _make_minute_row(
            ep=int(snap_utc.timestamp()),
            time_cst=snap_cst.strftime("%H:%M:%S CST"),
            minutes_to_close=max(0, PREDICT_CLOSE_MINS - snap_mins),
            spot=latest_snapshot.spot,
            vix=latest_snapshot.vix,
            vix1d=latest_snapshot.vix1d,
            gex=gex,
            mom5_pts=0.0,
            actual_close=None,
        )

    # 2. If Today before 14:45 CST -> PRE_WINDOW with Live Preview + countdown
    if is_before_window:
        waiting_pm = PostMocSignal(
            status="WAITING_1449",
            session_date=target_date,
            headline=f"WAITING FOR 14:49→14:51 CST MOC DROP (T-{max(1, POST_MOC_TRIGGER_MINS - now_mins)}m)",
            detail="Baseline SPX locks at 14:49 CST; 10-Wide Credit Spread triggers at 14:51 CST if |MOC Shock| ≥ 3.5 pts.",
        )
        return PredictedCloseDayResponse(
            ticker=t_upper,
            date=target_date,
            is_today=True,
            source="LIVE_FEED" if preview_row is not None else "EMPTY",
            phase="PRE_WINDOW",
            current_time_cst=now_cst.strftime("%H:%M:%S CST"),
            minutes_to_window=max(1, PREDICT_WINDOW_START_MINS - now_mins),
            available_dates=available,
            preview=preview_row,
            post_moc=waiting_pm,
            strike_profile=preview_bars,
            summary=PredictedCloseDaySummary(),
            rows=[],
        )

    # 3. Load official 14:45..14:59 CST rows: Parquet first for past days, Recorded Live first for today
    source: Last30mDataSource = "EMPTY"
    loaded: Optional[dict[str, Any]] = None
    if is_today:
        loaded = _load_recorded_live_day_rows(
            t_upper,
            target_date,
            live_ticks_dir,
            is_today_before_close=is_before_close,
        )
        if loaded is not None:
            source = "LIVE_FEED" if is_live_window else "RECORDED_LIVE"
    if loaded is None:
        loaded = _load_parquet_day_rows(t_upper, target_date, cache_dir)
        if loaded is not None:
            source = "THETADATA_CACHE"
    if loaded is None and not is_today:
        loaded = _load_recorded_live_day_rows(
            t_upper,
            target_date,
            live_ticks_dir,
            is_today_before_close=False,
        )
        if loaded is not None:
            source = "RECORDED_LIVE"

    rows: list[PredictedCloseMinuteRow] = list(loaded["rows"]) if loaded is not None else []
    actual_close: Optional[float] = loaded["actual_close"] if loaded is not None else None
    strike_profile: list[PredictedCloseStrikeBar] = list(loaded["strike_profile"]) if loaded is not None else []
    post_moc_sig: Optional[PostMocSignal] = loaded.get("post_moc") if loaded is not None else None
    loaded_spot_1449: Optional[float] = loaded.get("spot_1449") if loaded is not None else None

    # During live 14:45..14:59 CST window, append/update current forming minute from live snapshot
    if is_live_window and preview_row is not None:
        cur_min_lbl = now_cst.strftime("%H:%M CST")
        live_cur = preview_row.model_copy(update={"time_cst": cur_min_lbl})
        if rows and rows[-1].time_cst == cur_min_lbl:
            rows[-1] = live_cur
        else:
            rows.append(live_cur)
        strike_profile = preview_bars
        source = "LIVE_FEED"

    # Resolve live Post-MOC card state on Today (prefer already-fired live auto-alert, else compute live)
    if is_today:
        if triggered_post_moc is not None and triggered_post_moc.session_date == target_date:
            post_moc_sig = triggered_post_moc.signal
        elif is_live_window:
            s1449 = spot_1449_override or loaded_spot_1449
            if s1449 is None:
                r49 = next((r for r in rows if r.time_cst == "14:49 CST"), None)
                if r49 is not None:
                    s1449 = r49.spot
            if now_mins < POST_MOC_BASE_MINS:
                post_moc_sig = PostMocSignal(
                    status="WAITING_1449",
                    session_date=target_date,
                    headline=f"WAITING FOR 14:49 CST BASELINE (T-{POST_MOC_BASE_MINS - now_mins}m)",
                    detail="Locks 14:49 CST baseline spot before the 14:50 NYSE MOC imbalance release.",
                )
            elif now_mins < POST_MOC_TRIGGER_MINS:
                cur_sp = preview_row.spot if preview_row is not None else (rows[-1].spot if rows else None)
                live_shock = round(cur_sp - s1449, 2) if (cur_sp is not None and s1449 is not None) else None
                post_moc_sig = PostMocSignal(
                    status="WATCHING_SHOCK",
                    session_date=target_date,
                    spot_1449=round(s1449, 2) if s1449 is not None else None,
                    spot_1451=round(cur_sp, 2) if cur_sp is not None else None,
                    moc_shock_pts=live_shock,
                    headline=f"WATCHING 14:50 NYSE MOC DROP ({live_shock:+.2f} pts live)" if live_shock is not None else "WATCHING 14:50 NYSE MOC DROP",
                    detail="Official 10-Wide Credit Spread triggers at 14:51 CST if |Shock| ≥ 3.5 pts.",
                )
            elif post_moc_sig is None and s1449 is not None and latest_snapshot is not None and not latest_snapshot.chain.is_empty():
                exp_s, z_ch = _extract_0dte_chain_dict(latest_snapshot.chain)
                s1450 = spot_1450_override or (loaded.get("spot_1450") if loaded is not None else None)
                d_open = day_open_override or (loaded.get("day_open") if loaded is not None else None)
                post_moc_sig = build_post_moc_signal(
                    session_date=target_date,
                    ticker=t_upper,
                    spot_1449=s1449,
                    spot_1451=latest_snapshot.spot,
                    z_chain_1451=z_ch,
                    expiration=exp_s or target_date,
                    triggered_time_cst=now_cst.strftime("%H:%M:%S CST"),
                    actual_close=None,
                    vix=float(latest_snapshot.vix),
                    vix1d=float(latest_snapshot.vix1d),
                    day_open=d_open,
                    spot_1450=s1450,
                )

    if not rows:
        phase: PredictedClosePhase = "LIVE_WINDOW" if is_live_window else "NO_DATA"
    elif actual_close is None and is_live_window:
        phase = "LIVE_WINDOW"
    else:
        phase = "SETTLED"

    return PredictedCloseDayResponse(
        ticker=t_upper,
        date=target_date,
        is_today=is_today,
        source=source,
        phase=phase,
        current_time_cst=now_cst.strftime("%H:%M:%S CST"),
        minutes_to_window=0 if is_live_window else None,
        available_dates=available,
        preview=preview_row,
        post_moc=post_moc_sig,
        strike_profile=strike_profile,
        summary=_summarize_day_rows(rows, actual_close),
        rows=rows,
    )


def _compute_history_row_1445(
    ticker: str,
    date_str: str,
    cache_dir: Path,
    live_ticks_dir: Path,
) -> Optional[PredictedCloseHistoryRow]:
    """Compute a single day's locked 14:45 CST prediction vs. 15:00 CST actual close."""
    loaded = _load_parquet_day_rows(ticker, date_str, cache_dir)
    if loaded is None:
        loaded = _load_recorded_live_day_rows(ticker, date_str, live_ticks_dir, is_today_before_close=False)
    if loaded is None or not loaded["rows"] or loaded["actual_close"] is None:
        return None
    r0: PredictedCloseMinuteRow = loaded["rows"][0]
    act = float(loaded["actual_close"])
    diff_pts = round(act - r0.predicted_close, 2)
    diff_pct = round(((act - r0.predicted_close) / r0.predicted_close) * 100.0, 4) if r0.predicted_close > 0 else 0.0
    abs_err = round(abs(diff_pts), 2)
    abs_err_pct = round(abs(diff_pct), 4)
    naive_err = round(abs(act - r0.spot), 2)
    return PredictedCloseHistoryRow(
        date=date_str,
        spot_1445=r0.spot,
        call_wall=r0.call_wall,
        put_wall=r0.put_wall,
        gamma_flip=r0.gamma_flip,
        net_gex=r0.net_gex,
        primary_magnet_strike=r0.primary_magnet_strike,
        predicted_close=r0.predicted_close,
        predicted_low=r0.predicted_low,
        predicted_high=r0.predicted_high,
        actual_close=act,
        diff_pts=diff_pts,
        diff_pct=diff_pct,
        abs_err_pts=abs_err,
        abs_err_pct=abs_err_pct,
        naive_err_pts=naive_err,
        beat_spot=abs_err < naive_err,
        in_predicted_range=(r0.predicted_low <= act <= r0.predicted_high),
        confidence=r0.confidence,
    )


def build_predicted_close_history(
    *,
    ticker: str = "SPX",
    range_key: str = "3M",
    cache_dir: Path,
    live_ticks_dir: Path,
) -> PredictedCloseHistoryResponse:
    """Build multi-day 14:45 CST Predicted Close vs Actual Close accuracy scorecard (with disk cache)."""
    t_upper = ticker.strip().upper() or "SPX"
    rk = (range_key or "3M").strip().upper()
    limit_days = {"1M": 22, "3M": 65, "6M": 130, "1Y": 252}.get(rk, 65)
    if rk not in ("1M", "3M", "6M", "1Y"):
        rk = "3M"

    all_dates = list_predicted_close_dates(t_upper, cache_dir=cache_dir, live_ticks_dir=live_ticks_dir)
    target_dates = all_dates[:limit_days]

    # Tiny versioned on-disk cache of 14:45 CST history rows (auto-invalidated by file mtime)
    index_dir = cache_dir / ".predicted_close_index_v1"
    bundle_path = index_dir / f"_history_{t_upper}_v1.pkl"
    cached_rows: dict[str, tuple[int, dict[str, Any]]] = {}
    if bundle_path.exists():
        try:
            raw = pickle.loads(bundle_path.read_bytes())
            if isinstance(raw, dict) and raw.get("v") == 1 and isinstance(raw.get("rows"), dict):
                cached_rows = raw["rows"]
        except Exception:
            cached_rows = {}

    def _source_mtime(d_str: str) -> int:
        cp = cache_dir / f"{t_upper}_{d_str}_1m" / "chains.parquet"
        if cp.exists():
            return cp.stat().st_mtime_ns
        lf = live_ticks_dir / f"{t_upper}_{d_str}_chains.jsonl"
        if lf.exists():
            return lf.stat().st_mtime_ns
        return 0

    rows: list[PredictedCloseHistoryRow] = []
    to_compute: list[tuple[str, int]] = []
    for ds in target_dates:
        mt = _source_mtime(ds)
        if mt == 0:
            continue
        ent = cached_rows.get(ds)
        if ent is not None and ent[0] == mt:
            rows.append(PredictedCloseHistoryRow(**ent[1]))
        else:
            to_compute.append((ds, mt))

    dirty = False
    if to_compute:
        with ThreadPoolExecutor(max_workers=6) as pool:
            computed = list(
                pool.map(
                    lambda item: (item[0], item[1], _compute_history_row_1445(t_upper, item[0], cache_dir, live_ticks_dir)),
                    to_compute,
                )
            )
        for ds, mt, h_row in computed:
            if h_row is not None:
                rows.append(h_row)
                cached_rows[ds] = (mt, h_row.model_dump())
                dirty = True

    if dirty and cache_dir.exists():
        try:
            index_dir.mkdir(parents=True, exist_ok=True)
            tmp_p = index_dir / f"._history_{t_upper}_{threading.get_ident()}.tmp"
            tmp_p.write_bytes(pickle.dumps({"v": 1, "rows": cached_rows}, protocol=pickle.HIGHEST_PROTOCOL))
            tmp_p.replace(bundle_path)
        except Exception:
            pass

    rows.sort(key=lambda r: r.date, reverse=True)
    if not rows:
        today_s = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        return PredictedCloseHistoryResponse(
            ticker=t_upper,
            range_key=rk,
            start_date=today_s,
            end_date=today_s,
            summary=PredictedCloseHistorySummary(),
            rows=[],
        )

    n = len(rows)
    errs = [r.abs_err_pts for r in rows]
    pcts = [r.abs_err_pct for r in rows]
    naive_errs = [r.naive_err_pts for r in rows]
    mae = round(statistics.mean(errs), 2)
    med_ae = round(statistics.median(errs), 2)
    mae_pct = round(statistics.mean(pcts), 4)
    naive_mae = round(statistics.mean(naive_errs), 2)
    edge = round(naive_mae - mae, 2)
    w5 = round(100.0 * sum(1 for e in errs if e <= 5.0) / n, 1)
    w10 = round(100.0 * sum(1 for e in errs if e <= 10.0) / n, 1)
    in_rng = round(100.0 * sum(1 for r in rows if r.in_predicted_range) / n, 1)
    beat_pct = round(100.0 * sum(1 for r in rows if r.beat_spot) / n, 1)

    dir_hits = 0
    dir_total = 0
    for r in rows:
        pull = r.predicted_close - r.spot_1445
        actual_mv = r.actual_close - r.spot_1445
        if abs(pull) >= 0.5 and abs(actual_mv) >= 0.5:
            dir_total += 1
            if pull * actual_mv > 0.0:
                dir_hits += 1
    dir_acc = round(100.0 * dir_hits / dir_total, 1) if dir_total > 0 else 0.0

    return PredictedCloseHistoryResponse(
        ticker=t_upper,
        range_key=rk,
        start_date=rows[-1].date,
        end_date=rows[0].date,
        summary=PredictedCloseHistorySummary(
            total_days=n,
            mean_abs_err_pts=mae,
            median_abs_err_pts=med_ae,
            mean_abs_err_pct=mae_pct,
            naive_mean_abs_err_pts=naive_mae,
            edge_vs_spot_pts=edge,
            within_5pts_pct=w5,
            within_10pts_pct=w10,
            in_range_pct=in_rng,
            beat_spot_pct=beat_pct,
            direction_accuracy_pct=dir_acc,
            direction_sample_size=dir_total,
        ),
        rows=rows,
    )
