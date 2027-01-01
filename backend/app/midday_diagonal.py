"""Midday Diagonal (0DTE / 1DTE) Strategy Engine — SF-2b (Pos GEX) & PT-1b (Neg GEX).

Two mutually exclusive, zero-overlap 12:00 CST midday diagonal regimes (closed by 14:50 CST):
  1. SF-2b (Pos GEX > +$200M, VIX >= 15, Spot >= TWAP, dVIX_AM <= +1.0):
     Short 0DTE ATM Put / Long 1DTE (ATM - 15pt) Put · +25% TP / -45% SL / 14:50 CST EOD.
  2. PT-1b (Neg GEX < -$200M, VIX >= 20, Same Dir as Open):
     Bull (Spot >= TWAP & Open): Long 1DTE ~60Δ Call / Short 0DTE ~30Δ Call
     Bear (Spot < TWAP & Open):  Long 1DTE ~60Δ Put  / Short 0DTE ~30Δ Put
     Symmetric +30% TP / -30% SL / 14:50 CST EOD.

1:1 parity across Live, Simulated, Historical, and Consolidated Alerts.
"""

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

import numpy as np
import polars as pl

from app.last30m import DEFAULT_FEE_PER_LEG, _fmt_gex, _parse_cst_mins
from app.models import (
    AlertEvent,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    MiddayDiagonalBacktestRequest,
    MiddayDiagonalBacktestResponse,
    MiddayDiagonalBacktestSummary,
    MiddayDiagonalCandidate,
    MiddayDiagonalExitReason,
    MiddayDiagonalLiveResponse,
    MiddayDiagonalMode,
    MiddayDiagonalRegime,
    MiddayDiagonalSimFrame,
    MiddayDiagonalSimPositionState,
    MiddayDiagonalSimRequest,
    MiddayDiagonalSimResponse,
    MiddayDiagonalTradeRecord,
    MiddayDiagonalTriggeredAlert,
    RawMarketSnapshot,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")

# Locked production defaults
DIAGONAL_ENTRY_TIME_CST = "12:00"
DIAGONAL_EXIT_TIME_CST = "14:50"
DIAGONAL_WINDOW_START_SECS = 12 * 3600
DIAGONAL_WINDOW_CUTOFF_SECS = 12 * 3600 + 15 * 60  # 12:00:00-12:14:59 CST
DIAGONAL_EXIT_SECS = 14 * 3600 + 50 * 60           # 14:50:00 CST

DIAGONAL_POS_GEX_MIN = 200_000_000.0               # +$200M
DIAGONAL_NEG_GEX_MAX = -200_000_000.0              # -$200M
DIAGONAL_SF_OFFSET_PTS = 15.0
DIAGONAL_SF_MIN_VIX = 15.0
DIAGONAL_SF_MAX_DVIX_AM = 1.0
DIAGONAL_SF_TP_PCT = 0.25
DIAGONAL_SF_SL_PCT = 0.45

DIAGONAL_PT_MIN_VIX = 20.0
DIAGONAL_PT_LONG_DELTA = 0.60
DIAGONAL_PT_SHORT_DELTA = 0.30
DIAGONAL_PT_TP_PCT = 0.30
DIAGONAL_PT_SL_PCT = 0.30

DIAGONAL_COB_SLIP_PER_SIDE = 0.05                  # $0.05/side ($10 RT) on CBOE COB
DIAGONAL_INDEX_VERSION = 2

_INDEX_LOCK = threading.Lock()
_INDEX_MEM_CACHE: dict[str, dict[str, dict[str, Any]]] = {}


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def _extract_0dte_and_1dte_maps(
    chain_df: pl.DataFrame,
) -> tuple[
    Optional[str],
    Optional[str],
    dict[tuple[float, str], tuple[float, float, float, float, float, float]],
    dict[tuple[float, str], tuple[float, float, float, float, float, float]],
]:
    """Extract (exp0, exp1, chain0_map, chain1_map) where each value is (bid, ask, mid, delta, gamma, oi)."""
    if chain_df.is_empty() or "expiration" not in chain_df.columns:
        return None, None, {}, {}
    exps = sorted(str(e) for e in chain_df["expiration"].unique().to_list() if e is not None)
    if not exps:
        return None, None, {}, {}
    exp0 = exps[0]
    exp1 = exps[1] if len(exps) >= 2 else None

    def _to_map(sub: pl.DataFrame) -> dict[tuple[float, str], tuple[float, float, float, float, float, float]]:
        out: dict[tuple[float, str], tuple[float, float, float, float, float, float]] = {}
        cols = ["strike", "right", "bid", "ask", "mid", "delta", "gamma", "open_interest"]
        for k, r_raw, b, a, m, dl, gm, oi in sub.select(cols).iter_rows():
            r = str(r_raw).upper()[:1]
            if r not in ("C", "P"):
                continue
            out[(float(k), r)] = (
                float(b or 0.0),
                float(a or 0.0),
                float(m or 0.0),
                float(dl or 0.0),
                float(gm or 0.0),
                float(oi or 0.0),
            )
        return out

    c0 = _to_map(chain_df.filter(pl.col("expiration") == exp0))
    c1 = _to_map(chain_df.filter(pl.col("expiration") == exp1)) if exp1 else {}
    return exp0, exp1, c0, c1


def _compute_0dte_net_gex(
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float]],
    spot: float,
) -> float:
    """Compute exact 0DTE dealer Net GEX in dollars (consistent with 3-year forensic study)."""
    if spot <= 0.0 or not c0:
        return 0.0
    net_gex = 0.0
    for (_strike, right), (_b, _a, _m, _d, gamma, oi) in c0.items():
        if oi <= 0.0 or gamma <= 0.0:
            continue
        g = gamma * oi * 100.0 * spot * spot * 0.01
        net_gex += g if right == "C" else -g
    return net_gex


def _nearest_delta_strike(
    chain_map: dict[tuple[float, str], tuple[float, float, float, float, float, float]],
    right: str,
    target_abs_delta: float,
) -> Optional[float]:
    cands = [
        (k[0], abs(abs(v[3]) - target_abs_delta))
        for k, v in chain_map.items()
        if k[1] == right and v[0] > 0.0 and v[1] > v[0] and abs(v[3]) > 0.02
    ]
    if not cands:
        return None
    return min(cands, key=lambda x: x[1])[0]


def _quote_is_sane(b: float, a: float, m: float, max_abs_spread: float, max_rel_spread: float) -> bool:
    if b <= 0.0 or a <= b or m <= 0.0:
        return False
    return (a - b) <= max(max_abs_spread, max_rel_spread * m)


def build_midday_diagonal_candidate(
    regime: MiddayDiagonalRegime,
    spot: float,
    trend_up: bool,
    exp0: str,
    exp1: str,
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float]],
    c1: dict[tuple[float, str], tuple[float, float, float, float, float, float]],
    sf_offset_pts: float = DIAGONAL_SF_OFFSET_PTS,
    sf_tp_pct: float = DIAGONAL_SF_TP_PCT,
    sf_sl_pct: float = DIAGONAL_SF_SL_PCT,
    pt_long_delta: float = DIAGONAL_PT_LONG_DELTA,
    pt_short_delta: float = DIAGONAL_PT_SHORT_DELTA,
    pt_tp_pct: float = DIAGONAL_PT_TP_PCT,
    pt_sl_pct: float = DIAGONAL_PT_SL_PCT,
    cob_slip_per_side: float = DIAGONAL_COB_SLIP_PER_SIDE,
) -> Optional[MiddayDiagonalCandidate]:
    """Construct a validated SF-2b or PT-1b 0DTE/1DTE diagonal candidate."""
    if not c0 or not c1 or spot <= 0.0:
        return None

    if regime == "SF_2B_POS_GEX":
        atm = round(spot / 5.0) * 5.0
        right = "P"
        k_short = atm
        k_long = atm - sf_offset_pts
        tp_pct = sf_tp_pct
        sl_pct = sf_sl_pct
        direction: Literal["BULLISH", "BEARISH", "NEUTRAL"] = "NEUTRAL"
        regime_label = f"SF-2b Pos-GEX Put Diagonal ({int(sf_offset_pts)}pt)"
    else:
        right = "C" if trend_up else "P"
        k_long_opt = _nearest_delta_strike(c1, right, pt_long_delta)
        k_short_opt = _nearest_delta_strike(c0, right, pt_short_delta)
        if k_long_opt is None or k_short_opt is None:
            return None
        if (right == "C" and k_short_opt <= k_long_opt) or (right == "P" and k_short_opt >= k_long_opt):
            return None
        k_short = k_short_opt
        k_long = k_long_opt
        tp_pct = pt_tp_pct
        sl_pct = pt_sl_pct
        direction = "BULLISH" if right == "C" else "BEARISH"
        regime_label = f"PT-1b Neg-GEX {'Bull Call' if right == 'C' else 'Bear Put'} Diagonal"

    q0 = c0.get((k_short, right))
    q1 = c1.get((k_long, right))
    if not q0 or not q1:
        return None
    b0, a0, m0, d0, _g0, _oi0 = q0
    b1, a1, m1, d1, _g1, _oi1 = q1
    if not _quote_is_sane(b0, a0, m0, 2.5, 0.40) or not _quote_is_sane(b1, a1, m1, 3.5, 0.40):
        return None

    debit_mid = m1 - m0
    debit_cob = debit_mid + cob_slip_per_side
    ent_slip_pts = 0.50 * ((a0 - b0) + (a1 - b1))
    debit_harsh = debit_mid + ent_slip_pts

    debit_contract = debit_mid * 100.0
    width_risk = 0.0
    if right == "C" and k_long > k_short:
        width_risk = (k_long - k_short) * 100.0
    elif right == "P" and k_long < k_short:
        width_risk = (k_short - k_long) * 100.0
    risk_basis_contract = max(abs(debit_contract), width_risk + max(0.0, debit_contract), 500.0)

    tp_target_val = round(debit_mid + (tp_pct * risk_basis_contract) / 100.0, 2)
    sl_stop_val = round(debit_mid - (sl_pct * risk_basis_contract) / 100.0, 2)
    opt_word: Literal["CALL", "PUT"] = "CALL" if right == "C" else "PUT"

    ticket = (
        f"Sell 1 {exp0} {_fk(k_short)}{right} @ ${m0:.2f} / "
        f"Buy 1 {exp1} {_fk(k_long)}{right} @ ${m1:.2f} "
        f"| Limit Debit ${debit_cob:.2f} (Mid ${debit_mid:.2f}) "
        f"| TP +{int(round(tp_pct * 100))}% (${tp_target_val:.2f}) / SL -{int(round(sl_pct * 100))}% (${sl_stop_val:.2f}) or 14:50 CST"
    )

    return MiddayDiagonalCandidate(
        regime=regime,
        regime_label=regime_label,
        direction=direction,
        option_type=opt_word,
        short_expiration=exp0,
        long_expiration=exp1,
        short_strike=k_short,
        long_strike=k_long,
        strike_offset_pts=round(abs(k_short - k_long), 2),
        short_bid=round(b0, 2),
        short_ask=round(a0, 2),
        short_mid=round(m0, 2),
        short_delta=round(d0, 4),
        long_bid=round(b1, 2),
        long_ask=round(a1, 2),
        long_mid=round(m1, 2),
        long_delta=round(d1, 4),
        debit_mid=round(debit_mid, 2),
        debit_cob=round(debit_cob, 2),
        debit_harsh=round(debit_harsh, 2),
        debit_contract=round(debit_contract, 2),
        risk_basis_contract=round(risk_basis_contract, 2),
        tp_pct=tp_pct,
        sl_pct=sl_pct,
        tp_target_value=tp_target_val,
        sl_stop_value=sl_stop_val,
        order_ticket_text=ticket,
    )


def evaluate_midday_diagonal_gates(
    *,
    spot: float,
    open_price: float,
    twap: float,
    net_gex: float,
    vix: float,
    dvix_am: float,
    has_1dte_chain: bool,
    mode: MiddayDiagonalMode = "BOTH",
    sf_min_vix: float = DIAGONAL_SF_MIN_VIX,
    sf_max_dvix_am: float = DIAGONAL_SF_MAX_DVIX_AM,
    pt_min_vix: float = DIAGONAL_PT_MIN_VIX,
    pt_require_same_dir_open: bool = True,
    in_entry_window: bool = True,
) -> tuple[Optional[MiddayDiagonalRegime], bool, list[Last30mGateItem]]:
    """Evaluate strictly causal SF-2b (Pos GEX) and PT-1b (Neg GEX) gates.

    Returns (selected_regime, all_gates_passed, gate_items).
    """
    is_pos_gex = net_gex > DIAGONAL_POS_GEX_MIN
    is_neg_gex = net_gex < DIAGONAL_NEG_GEX_MAX
    is_above_twap = spot >= twap
    same_dir_open = (spot >= twap and spot >= open_price) or (spot < twap and spot < open_price)

    gates: list[Last30mGateItem] = [
        Last30mGateItem(
            key="window",
            label="12:00–12:15 CST Window",
            status="PASS" if in_entry_window else "WAIT",
            value="IN WINDOW" if in_entry_window else "OUTSIDE",
            detail="Inside 12:00–12:15 CST trigger window" if in_entry_window else "Outside 12:00–12:15 CST entry window",
        ),
        Last30mGateItem(
            key="chain_1dte",
            label="0DTE + 1DTE Chains Ready",
            status="PASS" if has_1dte_chain else "FAIL",
            value="READY" if has_1dte_chain else "MISSING",
            detail="Both 0DTE & next-day 1DTE quotes live" if has_1dte_chain else "Missing 1DTE chain quotes",
        ),
    ]

    # Determine regime branch (mutually exclusive by Net GEX sign)
    selected_regime: Optional[MiddayDiagonalRegime] = None
    if is_pos_gex and mode in ("BOTH", "SF_2B_ONLY"):
        selected_regime = "SF_2B_POS_GEX"
        g_gex = True
        g_vix = vix >= sf_min_vix
        g_twap = is_above_twap
        g_dvix = dvix_am <= sf_max_dvix_am
        gates.extend([
            Last30mGateItem(
                key="regime_gex",
                label="SF-2b: Pos GEX (> +$200M)",
                status="PASS",
                value=_fmt_gex(net_gex),
                detail=f"Net GEX {_fmt_gex(net_gex)} -> Pos-GEX Put Diagonal branch",
            ),
            Last30mGateItem(
                key="sf_vix",
                label=f"SF-2b: VIX >= {sf_min_vix:.0f}",
                status="PASS" if g_vix else "FAIL",
                value=f"{vix:.2f}",
                detail=f"VIX {vix:.2f} ({'OK' if g_vix else 'Low-vol theta starvation'})",
            ),
            Last30mGateItem(
                key="sf_twap",
                label="SF-2b: Spot >= TWAP (Put-Only)",
                status="PASS" if g_twap else "FAIL",
                value=f"{spot - twap:+.2f}",
                detail=f"Spot {spot:.2f} vs TWAP {twap:.2f} ({'Put fade armed' if g_twap else 'Below TWAP — Call fade blocked'})",
            ),
            Last30mGateItem(
                key="sf_dvix",
                label=f"SF-2b: ΔVIX_AM <= +{sf_max_dvix_am:.1f}",
                status="PASS" if g_dvix else "FAIL",
                value=f"{dvix_am:+.2f}",
                detail=f"ΔVIX since open {dvix_am:+.2f} ({'Calm' if g_dvix else 'Morning VIX spike blocked'})",
            ),
        ])
        all_ok = in_entry_window and has_1dte_chain and g_gex and g_vix and g_twap and g_dvix
        return selected_regime, all_ok, gates

    if is_neg_gex and mode in ("BOTH", "PT_1B_ONLY"):
        selected_regime = "PT_1B_NEG_GEX"
        g_gex = True
        g_vix = vix >= pt_min_vix
        g_dir = (same_dir_open if pt_require_same_dir_open else True)
        dir_lbl = "BULL (Spot >= TWAP & Open)" if (spot >= twap and spot >= open_price) else (
            "BEAR (Spot < TWAP & Open)" if (spot < twap and spot < open_price) else "MIXED (TWAP vs Open conflict)"
        )
        gates.extend([
            Last30mGateItem(
                key="regime_gex",
                label="PT-1b: Neg GEX (< -$200M)",
                status="PASS",
                value=_fmt_gex(net_gex),
                detail=f"Net GEX {_fmt_gex(net_gex)} -> Neg-GEX Trend Diagonal branch",
            ),
            Last30mGateItem(
                key="pt_vix",
                label=f"PT-1b: VIX >= {pt_min_vix:.0f}",
                status="PASS" if g_vix else "FAIL",
                value=f"{vix:.2f}",
                detail=f"VIX {vix:.2f} ({'Elevated vol trend OK' if g_vix else 'Requires VIX >= 20'})",
            ),
            Last30mGateItem(
                key="pt_same_dir",
                label="PT-1b: Same Dir as Open",
                status="PASS" if g_dir else "FAIL",
                value="ALIGNED" if g_dir else "MIXED",
                detail=f"{dir_lbl} (Spot {spot:.2f}, TWAP {twap:.2f}, Open {open_price:.2f})",
            ),
        ])
        all_ok = in_entry_window and has_1dte_chain and g_gex and g_vix and g_dir
        return selected_regime, all_ok, gates

    # Neutral GEX zone (-$200M..+$200M) or regime disabled by mode
    gates.append(
        Last30mGateItem(
            key="regime_gex",
            label="Dealer Net GEX Regime",
            status="FAIL",
            value=_fmt_gex(net_gex),
            detail=f"Net GEX {_fmt_gex(net_gex)} — outside active {mode} GEX threshold (±$200M)",
        )
    )
    return None, False, gates


def evaluate_midday_diagonal_live(
    snapshot: RawMarketSnapshot,
    *,
    source: Last30mDataSource,
    open_price: float,
    open_vix: float,
    twap: float,
    triggered_alert: Optional[MiddayDiagonalTriggeredAlert] = None,
    webhooks_configured: bool = False,
) -> MiddayDiagonalLiveResponse:
    """Evaluate real-time Midday Diagonal readiness, gates, and live candidate."""
    ts_utc = snapshot.timestamp
    if ts_utc.tzinfo is None:
        ts_utc = ts_utc.replace(tzinfo=timezone.utc)
    dt_cst = ts_utc.astimezone(CENTRAL_TZ)
    session_date = dt_cst.strftime("%Y-%m-%d")
    time_cst = dt_cst.strftime("%H:%M:%S CST")
    cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

    exp0, exp1, c0, c1 = _extract_0dte_and_1dte_maps(snapshot.chain)
    has_1dte = bool(exp0 and exp1 and c0 and c1)
    spot = float(snapshot.spot)
    vix = float(snapshot.vix)
    vix1d = float(snapshot.vix1d)
    eff_open = open_price if open_price > 0 else spot
    eff_twap = twap if twap > 0 else spot
    eff_open_vix = open_vix if open_vix > 0 else vix
    dvix_am = vix - eff_open_vix
    net_gex = _compute_0dte_net_gex(c0, spot)

    in_window = DIAGONAL_WINDOW_START_SECS <= cur_secs < DIAGONAL_WINDOW_CUTOFF_SECS
    mins_to_entry: Optional[int] = None
    if cur_secs < DIAGONAL_WINDOW_START_SECS:
        mins_to_entry = max(1, (DIAGONAL_WINDOW_START_SECS - cur_secs + 59) // 60)

    regime, all_ok, gates = evaluate_midday_diagonal_gates(
        spot=spot,
        open_price=eff_open,
        twap=eff_twap,
        net_gex=net_gex,
        vix=vix,
        dvix_am=dvix_am,
        has_1dte_chain=has_1dte,
        mode="SF_2B_ONLY",
        in_entry_window=in_window,
    )
    if net_gex < DIAGONAL_NEG_GEX_MAX:
        gates.insert(
            0,
            Last30mGateItem(
                key="pt1b_shadow",
                label="PT-1b Neg-GEX Status",
                status="FAIL",
                value="PAPER / SHADOW ONLY",
                detail="PT-1b demoted after failing 2022–2023 blind OOS (-$17,065 Harsh). Live alerts & webhooks disabled; only SF-2b Pos-GEX is active ($10k+ / Spread-Margin Broker).",
            ),
        )

    candidate: Optional[MiddayDiagonalCandidate] = None
    if regime is not None and has_1dte and exp0 and exp1:
        candidate = build_midday_diagonal_candidate(
            regime=regime,
            spot=spot,
            trend_up=(spot >= eff_twap),
            exp0=exp0,
            exp1=exp1,
            c0=c0,
            c1=c1,
        )

    readiness: Last30mReadinessState
    if triggered_alert is not None:
        readiness = "ACTIONABLE"
        headline = f"ALERT FIRED · {triggered_alert.candidate.regime_label}"
        subheadline = triggered_alert.candidate.order_ticket_text
    elif cur_secs >= DIAGONAL_WINDOW_CUTOFF_SECS:
        readiness = "POST_WINDOW"
        headline = "PAST 12:15 CST CUTOFF — NO ENTRY TODAY"
        subheadline = "Midday Diagonal entry window (12:00–12:15 CST) closed without a qualifying trigger."
    elif cur_secs < DIAGONAL_WINDOW_START_SECS:
        non_win_ok = all(g.status == "PASS" for g in gates if g.key != "window")
        readiness = "READY_BEFORE_WINDOW" if non_win_ok else "STAND_DOWN"
        if non_win_ok and regime == "SF_2B_POS_GEX":
            headline = f"PRE-ARMED SF-2b POS-GEX PUT DIAGONAL ({mins_to_entry}m to 12:00 CST)"
            subheadline = f"Net GEX {_fmt_gex(net_gex)}, VIX {vix:.2f}, Spot >= TWAP, ΔVIX {dvix_am:+.2f}."
        elif non_win_ok and regime == "PT_1B_NEG_GEX":
            headline = f"PRE-ARMED PT-1b NEG-GEX TREND DIAGONAL ({mins_to_entry}m to 12:00 CST)"
            subheadline = f"Net GEX {_fmt_gex(net_gex)}, VIX {vix:.2f}, trend aligned with Open & TWAP."
        else:
            headline = f"WAITING FOR 12:00 CST ({mins_to_entry}m) — GATES NOT MET"
            subheadline = "Watching Net GEX, VIX, TWAP, and ΔVIX_AM into 12:00 CST."
    elif all_ok and candidate is not None:
        readiness = "ACTIONABLE"
        headline = f"ACTIONABLE · {candidate.regime_label}"
        subheadline = candidate.order_ticket_text
    else:
        readiness = "STAND_DOWN"
        headline = "STAND DOWN — GUARDRAIL BLOCKED"
        failed = [g.label for g in gates if g.status != "PASS"]
        subheadline = f"Blocked by: {', '.join(failed[:3])}" if failed else "No valid 0DTE/1DTE diagonal quotes."

    return MiddayDiagonalLiveResponse(
        ticker=snapshot.ticker,
        timestamp=ts_utc.isoformat(),
        time_cst=time_cst,
        session_date=session_date,
        source=source,
        readiness=readiness,
        headline=headline,
        subheadline=subheadline,
        entry_time_cst=DIAGONAL_ENTRY_TIME_CST,
        exit_time_cst=DIAGONAL_EXIT_TIME_CST,
        minutes_to_entry=mins_to_entry,
        active_regime=regime,
        spot=round(spot, 2),
        open_price=round(eff_open, 2),
        twap=round(eff_twap, 2),
        net_gex=round(net_gex, 2),
        vix=round(vix, 2),
        vix1d=round(vix1d, 2),
        dvix_am=round(dvix_am, 2),
        is_pos_gex=net_gex > DIAGONAL_POS_GEX_MIN,
        is_neg_gex=net_gex < DIAGONAL_NEG_GEX_MAX,
        is_above_twap=spot >= eff_twap,
        same_dir_as_open=(spot >= eff_twap and spot >= eff_open) or (spot < eff_twap and spot < eff_open),
        has_1dte_chain=has_1dte,
        short_expiration=exp0,
        long_expiration=exp1,
        gates=gates,
        recommendation=candidate,
        triggered_alert=triggered_alert,
        webhooks_configured=webhooks_configured,
    )


class MiddayDiagonalLiveAlertTracker:
    """Stateful live tracker for Midday Diagonal (1 trade/day max, 12:00–12:15 CST, MTM TP/SL/14:50 exit)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session_date: Optional[str] = None
        self._open_price: float = 0.0
        self._open_vix: float = 0.0
        self._twap_sum: float = 0.0
        self._twap_count: int = 0
        self._last_minute_key: Optional[str] = None
        self._triggered: Optional[MiddayDiagonalTriggeredAlert] = None
        self._entry_slip_pts: float = 0.0
        self._fired_dates_from_db: set[str] = set()

    def mark_fired_from_db(self, session_date: str) -> None:
        with self._lock:
            if session_date:
                self._fired_dates_from_db.add(session_date)

    def seed_intraday_context(
        self,
        session_date: str,
        open_price: float = 0.0,
        open_vix: float = 0.0,
        minute_closes: Optional[list[float]] = None,
    ) -> None:
        with self._lock:
            if self._session_date != session_date:
                self.reset_for_session(session_date)
            if open_price > 0.0:
                self._open_price = open_price
            if open_vix > 0.0:
                self._open_vix = open_vix
            if minute_closes and self._twap_count < len(minute_closes):
                valid = [float(c) for c in minute_closes if c > 0.0]
                if valid:
                    self._twap_sum = sum(valid)
                    self._twap_count = len(valid)

    def reset_for_session(self, session_date: str) -> None:
        self._session_date = session_date
        self._open_price = 0.0
        self._open_vix = 0.0
        self._twap_sum = 0.0
        self._twap_count = 0
        self._last_minute_key = None
        self._triggered = None
        self._entry_slip_pts = 0.0

    def get_session_context(self) -> tuple[float, float, float]:
        with self._lock:
            twap = (self._twap_sum / self._twap_count) if self._twap_count > 0 else self._open_price
            return self._open_price, self._open_vix, twap

    def get_triggered_alert(self, session_date: Optional[str] = None) -> Optional[MiddayDiagonalTriggeredAlert]:
        with self._lock:
            if self._triggered is None:
                return None
            if session_date and self._triggered.session_date != session_date:
                return None
            return self._triggered.model_copy(deep=True)

    def mark_dispatched(self, alert_id: int, webhook_dispatched: bool) -> None:
        with self._lock:
            if self._triggered is not None:
                self._triggered.alert_id = alert_id
                self._triggered.webhook_dispatched = webhook_dispatched

    def process_snapshot(
        self,
        snapshot: RawMarketSnapshot,
        source: Last30mDataSource = "LIVE_FEED",
        webhooks_configured: bool = False,
    ) -> tuple[MiddayDiagonalLiveResponse, Optional[AlertEvent]]:
        """Update session TWAP/Open, fire at most 1 entry alert in 12:00-12:15 CST, and mark-to-market exits."""
        ts_utc = snapshot.timestamp
        if ts_utc.tzinfo is None:
            ts_utc = ts_utc.replace(tzinfo=timezone.utc)
        dt_cst = ts_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.strftime("%Y-%m-%d")
        minute_key = dt_cst.strftime("%Y-%m-%d %H:%M")
        cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

        with self._lock:
            if self._session_date != session_date:
                self.reset_for_session(session_date)

            spot = float(snapshot.spot)
            vix = float(snapshot.vix)
            if self._open_price <= 0.0 and spot > 0.0:
                self._open_price = spot
            if self._open_vix <= 0.0 and vix > 0.0:
                self._open_vix = vix
            if spot > 0.0 and minute_key != self._last_minute_key:
                self._twap_sum += spot
                self._twap_count += 1
                self._last_minute_key = minute_key

            twap = (self._twap_sum / self._twap_count) if self._twap_count > 0 else spot
            open_px = self._open_price
            open_vix = self._open_vix
            existing = self._triggered

        resp = evaluate_midday_diagonal_live(
            snapshot,
            source=source,
            open_price=open_px,
            open_vix=open_vix,
            twap=twap,
            triggered_alert=existing,
            webhooks_configured=webhooks_configured,
        )

        event: Optional[AlertEvent] = None
        with self._lock:
            # 1. Check Entry Trigger (never duplicate after a mid-day restart)
            if (
                self._triggered is None
                and session_date not in self._fired_dates_from_db
                and resp.readiness == "ACTIONABLE"
                and resp.recommendation is not None
                and resp.recommendation.regime != "PT_1B_NEG_GEX"
            ):
                cand = resp.recommendation
                trig = MiddayDiagonalTriggeredAlert(
                    session_date=session_date,
                    triggered_at=ts_utc.isoformat(),
                    triggered_time_cst=dt_cst.strftime("%H:%M:%S CST"),
                    ticker=snapshot.ticker,
                    spot_at_trigger=round(spot, 2),
                    twap_at_trigger=round(twap, 2),
                    net_gex=resp.net_gex,
                    vix=resp.vix,
                    vix1d=resp.vix1d,
                    dvix_am=resp.dvix_am,
                    candidate=cand,
                )
                self._triggered = trig
                self._entry_slip_pts = max(0.0, cand.debit_harsh - cand.debit_mid)
                resp.triggered_alert = trig.model_copy(deep=True)
                event = AlertEvent(
                    timestamp=ts_utc.isoformat(),
                    ticker=snapshot.ticker,
                    event_type="NEW_TICKET",
                    strategy="DIAGONAL_SPREAD",
                    title=f"MIDDAY DIAGONAL · {cand.regime_label} ({_fk(cand.short_strike)}/{_fk(cand.long_strike)}{cand.option_type[0]})",
                    message=(
                        f"{cand.order_ticket_text} | Spot {spot:.2f} (TWAP {twap:.2f}) | "
                        f"Net GEX {_fmt_gex(resp.net_gex)} | VIX {resp.vix:.2f} (ΔVIX {resp.dvix_am:+.2f})"
                    ),
                    details={
                        "source_tag": "MIDDAY_DIAGONAL",
                        "session_date": session_date,
                        "triggered_cst": dt_cst.strftime("%H:%M:%S CST"),
                        "regime": cand.regime,
                        "short_expiration": cand.short_expiration,
                        "long_expiration": cand.long_expiration,
                        "short_strike": cand.short_strike,
                        "long_strike": cand.long_strike,
                        "option_type": cand.option_type,
                        "debit_cob": cand.debit_cob,
                    },
                )

            # 2. Check MTM Exit (TP / SL / 14:50 CST EOD)
            elif self._triggered is not None and self._triggered.exit_reason is None:
                cand = self._triggered.candidate
                _e0, _e1, c0, c1 = _extract_0dte_and_1dte_maps(snapshot.chain)
                rt = cand.option_type[0]
                q0 = c0.get((cand.short_strike, rt))
                q1 = c1.get((cand.long_strike, rt))
                if q0 and q1 and q0[1] > 0.0 and q1[2] > 0.0:
                    val_mid = q1[2] - q0[2]
                    pnl_mid = (val_mid - cand.debit_mid) * 100.0
                    pct_r = pnl_mid / max(cand.risk_basis_contract, 1.0)
                    exit_reason: Optional[MiddayDiagonalExitReason] = None
                    if pct_r >= cand.tp_pct:
                        exit_reason = "TAKE_PROFIT"
                    elif pct_r <= -cand.sl_pct:
                        exit_reason = "STOP_LOSS"
                    elif cur_secs >= DIAGONAL_EXIT_SECS:
                        exit_reason = "EOD_CLOSE"

                    if exit_reason is not None:
                        ex_slip_pts = 0.50 * (max(0.0, q0[1] - q0[0]) + max(0.0, q1[1] - q1[0]))
                        cob_pnl = pnl_mid - (2.0 * DIAGONAL_COB_SLIP_PER_SIDE * 100.0 + 2.0 * DEFAULT_FEE_PER_LEG)
                        harsh_pnl = pnl_mid - ((self._entry_slip_pts + ex_slip_pts) * 100.0 + 2.0 * DEFAULT_FEE_PER_LEG)
                        self._triggered.exit_time_cst = dt_cst.strftime("%H:%M:%S CST")
                        self._triggered.exit_reason = exit_reason
                        self._triggered.exit_spot = round(spot, 2)
                        self._triggered.exit_value_mid = round(val_mid, 2)
                        self._triggered.settled_cob_pnl = round(cob_pnl, 2)
                        self._triggered.settled_harsh_pnl = round(harsh_pnl, 2)
                        resp.triggered_alert = self._triggered.model_copy(deep=True)

        return resp, event


# ---------------------------------------------------------------------------
# Fast Disk-Indexed Historical Backtest & Single-Day Simulation
# ---------------------------------------------------------------------------

def _index_path(cache_dir: Path, ticker: str) -> Path:
    d = cache_dir / ".midday_diagonal_index_v1"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"_index_{ticker.upper()}.pkl"


def _list_cached_dates(cache_dir: Path, ticker: str) -> list[tuple[str, Path]]:
    t = ticker.upper()
    out: list[tuple[str, Path]] = []
    if not cache_dir.exists():
        return out
    for p in sorted(cache_dir.glob(f"{t}_????-??-??_1m")):
        if not p.is_dir():
            continue
        if (p / "bars.parquet").exists() and (p / "chains.parquet").exists():
            date_str = p.name.split("_")[1]
            out.append((date_str, p))
    return out


def _index_one_session(
    date_str: str,
    folder: Path,
) -> Optional[dict[str, Any]]:
    """Extract compact per-day 12:00 CST Midday Diagonal snapshot + minute MTM curve for SF-2b & PT-1b."""
    bars_p = folder / "bars.parquet"
    chains_p = folder / "chains.parquet"
    try:
        c_df = pl.read_parquet(chains_p)
        exps = sorted(str(e) for e in c_df["expiration"].unique().to_list() if e is not None)
        if len(exps) < 2 or exps[0] != date_str:
            return {"date": date_str, "multi_exp": False}
        exp0_str, exp1_str = exps[0], exps[1]

        b_df = pl.read_parquet(bars_p).sort("bar_epoch")
        if len(b_df) < 120:
            return {"date": date_str, "multi_exp": False}
    except Exception:
        return None

    sorted_epochs: list[int] = []
    cst_hm_map: dict[tuple[int, int], int] = {}
    ep_to_cst: dict[int, str] = {}
    ep_to_spot: dict[int, float] = {}
    closes: list[float] = []
    vix_map: dict[int, float] = {}
    vix1d_map: dict[int, float] = {}
    open_px = float(b_df["open"][0])
    open_vix = float(b_df["vix"][0] or 0.0)

    ent_idx: Optional[int] = None
    for i_bar, row in enumerate(b_df.iter_rows(named=True)):
        ep = int(row["bar_epoch"])
        px = float(row["close"])
        sorted_epochs.append(ep)
        closes.append(px)
        ep_to_spot[ep] = px
        vix_map[ep] = float(row["vix"] or 0.0)
        vix1d_map[ep] = float(row["vix1d"] or 0.0)
        dt_cst = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        hm = (dt_cst.hour, dt_cst.minute)
        cst_hm_map[hm] = ep
        ep_to_cst[ep] = dt_cst.strftime("%H:%M")
        if hm == (12, 0):
            ent_idx = i_bar

    ent_ep = cst_hm_map.get((12, 0))
    exit_ep = cst_hm_map.get((14, 50))
    if ent_ep is None or ent_idx is None:
        return {"date": date_str, "multi_exp": True, "valid_1200": False}
    if exit_ep is None:
        cands = [ep for ep in sorted_epochs if ep > ent_ep]
        if not cands:
            return {"date": date_str, "multi_exp": True, "valid_1200": False}
        exit_ep = cands[-1]

    spot = closes[ent_idx]
    twap = float(np.mean(closes[: ent_idx + 1]))
    vix = vix_map[ent_ep]
    vix1d = vix1d_map[ent_ep]
    dvix_am = vix - open_vix

    c_sub = c_df.filter(pl.col("bar_epoch") >= ent_ep)
    c0_df = c_sub.filter(pl.col("expiration") == exp0_str)
    c1_df = c_sub.filter(pl.col("expiration") == exp1_str)

    chain_0: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float]]] = {}
    chain_1: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float]]] = {}
    cols = ["bar_epoch", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "open_interest"]
    for ep, k, r, b, a, m, dl, gm, oi in c0_df.select(cols).iter_rows():
        chain_0.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
            float(b or 0.0), float(a or 0.0), float(m or 0.0), float(dl or 0.0), float(gm or 0.0), float(oi or 0.0)
        )
    for ep, k, r, b, a, m, dl, gm, oi in c1_df.select(cols).iter_rows():
        chain_1.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
            float(b or 0.0), float(a or 0.0), float(m or 0.0), float(dl or 0.0), float(gm or 0.0), float(oi or 0.0)
        )

    # Causal t+60s chain pairing: bars[12:00].close is known at 12:01:00 CST, so fill on 12:01 chain if available
    fill_ep = cst_hm_map.get((12, 1))
    if fill_ep is None or fill_ep not in chain_0 or fill_ep not in chain_1:
        fill_ep = ent_ep
    c0_ent = chain_0.get(fill_ep, {})
    c1_ent = chain_1.get(fill_ep, {})
    if not c0_ent or not c1_ent:
        return {"date": date_str, "multi_exp": True, "valid_1200": False}

    net_gex = _compute_0dte_net_gex(c0_ent, spot)
    trend_up = spot >= twap
    same_dir_open = (spot >= twap and spot >= open_px) or (spot < twap and spot < open_px)

    def _trace_pair(cand: Optional[MiddayDiagonalCandidate]) -> Optional[dict[str, Any]]:
        if cand is None:
            return None
        rt = cand.option_type[0]
        ent_slip_pts = max(0.0, cand.debit_harsh - cand.debit_mid)
        path: list[tuple[str, float, float, float]] = []  # (time_cst, spot, val_mid, ex_slip_pts)
        for ep in sorted_epochs:
            if ep <= ent_ep:
                continue
            if ep > exit_ep:
                break
            q0 = chain_0.get(ep, {}).get((cand.short_strike, rt))
            q1 = chain_1.get(ep, {}).get((cand.long_strike, rt))
            if not q0 or not q1:
                continue
            b0, a0, m0 = q0[0], q0[1], q0[2]
            b1, a1, m1 = q1[0], q1[1], q1[2]
            if a0 <= 0.0 or b1 < 0.0 or m1 <= 0.0:
                continue
            if (a0 - b0) > max(4.0, 0.50 * m0) or (a1 - b1) > max(5.0, 0.50 * m1):
                continue
            val_mid = m1 - m0
            pnl_mid = (val_mid - cand.debit_mid) * 100.0
            if abs(pnl_mid) > 3.0 * cand.risk_basis_contract:
                continue
            ex_slip_pts = 0.50 * (max(0.0, a0 - b0) + max(0.0, a1 - b1))
            path.append((ep_to_cst[ep], ep_to_spot[ep], val_mid, ex_slip_pts))
        if not path:
            return None
        return {
            "cand": cand.model_dump(),
            "ent_slip_pts": ent_slip_pts,
            "path": path,
        }

    # Pre-trace SF-2b offsets (10pt, 15pt) and PT-1b (60/30)
    sf_traces: dict[int, Optional[dict[str, Any]]] = {}
    for off in (10, 15):
        c_sf = build_midday_diagonal_candidate("SF_2B_POS_GEX", spot, trend_up, exp0_str, exp1_str, c0_ent, c1_ent, sf_offset_pts=float(off))
        sf_traces[off] = _trace_pair(c_sf)

    c_pt = build_midday_diagonal_candidate("PT_1B_NEG_GEX", spot, trend_up, exp0_str, exp1_str, c0_ent, c1_ent)
    pt_trace = _trace_pair(c_pt)

    return {
        "date": date_str,
        "multi_exp": True,
        "valid_1200": True,
        "exp0": exp0_str,
        "exp1": exp1_str,
        "spot": spot,
        "open_px": open_px,
        "twap": twap,
        "vix": vix,
        "vix1d": vix1d,
        "dvix_am": dvix_am,
        "net_gex": net_gex,
        "trend_up": trend_up,
        "same_dir_open": same_dir_open,
        "sf_traces": sf_traces,
        "pt_trace": pt_trace,
    }


def _load_or_build_index(cache_dir: Path, ticker: str) -> dict[str, dict[str, Any]]:
    t_key = ticker.upper()
    disk_p = _index_path(cache_dir, t_key)

    with _INDEX_LOCK:
        mem = _INDEX_MEM_CACHE.get(t_key)
        if mem is None:
            if disk_p.exists():
                try:
                    with open(disk_p, "rb") as fh:
                        payload = pickle.load(fh)
                    if isinstance(payload, dict) and payload.get("v") == DIAGONAL_INDEX_VERSION:
                        mem = dict(payload.get("days") or {})
                except Exception:
                    mem = {}
            else:
                mem = {}
            if mem is None:
                mem = {}
            _INDEX_MEM_CACHE[t_key] = mem

        all_cached = _list_cached_dates(cache_dir, t_key)
        missing = [(d, p) for d, p in all_cached if d not in mem]

    if missing:
        new_rows: dict[str, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [(d, pool.submit(_index_one_session, d, p)) for d, p in missing]
            for d, fut in futs:
                res = fut.result()
                if res is not None:
                    new_rows[d] = res

        with _INDEX_LOCK:
            mem = _INDEX_MEM_CACHE.setdefault(t_key, {})
            mem.update(new_rows)
            try:
                tmp_p = disk_p.with_suffix(".tmp")
                with open(tmp_p, "wb") as fh:
                    pickle.dump({"v": DIAGONAL_INDEX_VERSION, "days": mem}, fh, protocol=pickle.HIGHEST_PROTOCOL)
                tmp_p.replace(disk_p)
            except Exception:
                pass

    with _INDEX_LOCK:
        return dict(_INDEX_MEM_CACHE.get(t_key, {}))


def _evaluate_trace_exit(
    trace: dict[str, Any],
    tp_pct: float,
    sl_pct: float,
    exit_time_cst: str,
    cob_slip_per_side: float,
    fee_per_leg: float,
) -> tuple[str, MiddayDiagonalExitReason, float, float, float, float]:
    """Walk pre-indexed minute path and return (exit_time_cst, reason, exit_spot, mid_pnl, cob_pnl, harsh_pnl)."""
    cand = trace["cand"]
    debit_mid = float(cand["debit_mid"])
    risk_basis = float(cand["risk_basis_contract"])
    ent_slip_pts = float(trace["ent_slip_pts"])
    path = trace["path"]
    exit_mins = _parse_cst_mins(exit_time_cst)

    last_bar = path[-1]
    chosen = last_bar
    reason: MiddayDiagonalExitReason = "EOD_CLOSE"

    for bar in path:
        t_str, sp, val_mid, ex_slip = bar
        if _parse_cst_mins(t_str) > exit_mins:
            break
        last_bar = bar
        pnl_mid = (val_mid - debit_mid) * 100.0
        pct_r = pnl_mid / max(risk_basis, 1.0)
        if pct_r >= tp_pct:
            chosen = bar
            reason = "TAKE_PROFIT"
            break
        if pct_r <= -sl_pct:
            chosen = bar
            reason = "STOP_LOSS"
            break
    else:
        chosen = last_bar

    t_out, sp_out, val_out, ex_slip_out = chosen
    mid_pnl = (val_out - debit_mid) * 100.0
    rt_fee = 2.0 * fee_per_leg
    cob_pnl = mid_pnl - (2.0 * cob_slip_per_side * 100.0 + rt_fee)
    harsh_pnl = mid_pnl - ((ent_slip_pts + ex_slip_out) * 100.0 + rt_fee)
    return t_out, reason, sp_out, mid_pnl, cob_pnl, harsh_pnl


def _compute_stats(arr: list[float]) -> tuple[float, float, float]:
    """Return (profit_factor, t_stat, max_drawdown)."""
    if not arr:
        return 0.0, 0.0, 0.0
    a = np.array(arr, dtype=np.float64)
    wins = a[a > 0.0]
    losses = a[a <= 0.0]
    gw = float(wins.sum())
    gl = abs(float(losses.sum()))
    pf = (gw / gl) if gl > 1e-9 else (99.9 if gw > 0.0 else 0.0)
    sd = float(a.std(ddof=1)) if len(a) > 1 else 0.0
    t_stat = (float(a.mean()) / (sd / math.sqrt(len(a)))) if sd > 1e-9 else 0.0
    cum = np.cumsum(a)
    pk = np.maximum.accumulate(np.concatenate([[0.0], cum]))[1:]
    dd = float(np.min(cum - pk))
    return round(pf, 2), round(t_stat, 2), round(dd, 2)


def run_midday_diagonal_backtest(
    req: MiddayDiagonalBacktestRequest,
    cache_dir: Path,
) -> MiddayDiagonalBacktestResponse:
    """Run fast multi-year Midday Diagonal backtest using disk-cached per-day traces."""
    ticker = req.ticker.strip().upper() or "SPX"
    days_map = _load_or_build_index(cache_dir, ticker)
    all_dates = sorted(days_map.keys())

    avail_start = all_dates[0] if all_dates else None
    avail_end = all_dates[-1] if all_dates else None
    start_d = req.start_date or avail_start or "2024-01-01"
    end_d = req.end_date or avail_end or date.today().isoformat()

    selected_dates = [d for d in all_dates if start_d <= d <= end_d]
    sf_off_key = 10 if req.sf_offset_pts <= 12.5 else 15

    trades: list[MiddayDiagonalTradeRecord] = []
    multi_exp_cnt = 0

    for d_str in selected_dates:
        row = days_map[d_str]
        if not row.get("multi_exp"):
            continue
        multi_exp_cnt += 1
        if not row.get("valid_1200"):
            continue

        regime, all_ok, _gates = evaluate_midday_diagonal_gates(
            spot=float(row["spot"]),
            open_price=float(row["open_px"]),
            twap=float(row["twap"]),
            net_gex=float(row["net_gex"]),
            vix=float(row["vix"]),
            dvix_am=float(row["dvix_am"]),
            has_1dte_chain=True,
            mode=req.mode,
            sf_min_vix=req.sf_min_vix,
            sf_max_dvix_am=req.sf_max_dvix_am,
            pt_min_vix=req.pt_min_vix,
            pt_require_same_dir_open=req.pt_require_same_dir_open,
            in_entry_window=True,
        )
        if not all_ok or regime is None:
            continue

        if regime == "SF_2B_POS_GEX":
            trace = (row.get("sf_traces") or {}).get(sf_off_key)
            tp_p, sl_p = req.sf_tp_pct, req.sf_sl_pct
        else:
            trace = row.get("pt_trace")
            tp_p, sl_p = req.pt_tp_pct, req.pt_sl_pct

        if not trace:
            continue

        t_out, reason, sp_out, mid_pnl, cob_pnl, harsh_pnl = _evaluate_trace_exit(
            trace,
            tp_pct=tp_p,
            sl_pct=sl_p,
            exit_time_cst=req.exit_time_cst,
            cob_slip_per_side=req.cob_slippage_per_side,
            fee_per_leg=req.fee_per_leg,
        )
        cand = trace["cand"]
        deb_c = float(cand["debit_contract"])
        roi_cob = (cob_pnl / deb_c * 100.0) if deb_c > 0.0 else 0.0

        trades.append(
            MiddayDiagonalTradeRecord(
                date=d_str,
                regime=regime,
                regime_label=str(cand["regime_label"]),
                option_type=cand["option_type"],
                entry_time_cst=req.entry_time_cst,
                exit_time_cst=t_out,
                exit_reason=reason,
                spot_entry=round(float(row["spot"]), 2),
                spot_exit=round(sp_out, 2),
                move_pts=round(sp_out - float(row["spot"]), 2),
                twap_entry=round(float(row["twap"]), 2),
                net_gex=round(float(row["net_gex"]), 2),
                vix=round(float(row["vix"]), 2),
                vix1d=round(float(row["vix1d"]), 2),
                dvix_am=round(float(row["dvix_am"]), 2),
                short_expiration=str(cand["short_expiration"]),
                long_expiration=str(cand["long_expiration"]),
                short_strike=float(cand["short_strike"]),
                long_strike=float(cand["long_strike"]),
                debit_mid_contract=round(deb_c, 2),
                risk_basis_contract=round(float(cand["risk_basis_contract"]), 2),
                mid_pnl=round(mid_pnl, 2),
                cob_pnl=round(cob_pnl, 2),
                harsh_pnl=round(harsh_pnl, 2),
                roi_cob_pct=round(roi_cob, 2),
                win=cob_pnl > 0.0,
            )
        )

    cob_list = [t.cob_pnl for t in trades]
    harsh_list = [t.harsh_pnl for t in trades]
    pf_cob, t_cob, dd_cob = _compute_stats(cob_list)
    pf_h, t_h, dd_h = _compute_stats(harsh_list)

    wins = sum(1 for t in trades if t.cob_pnl > 0.0)
    losses = len(trades) - wins
    tot_mid = sum(t.mid_pnl for t in trades)
    tot_cob = sum(t.cob_pnl for t in trades)
    tot_harsh = sum(t.harsh_pnl for t in trades)
    tot_deb = sum(t.debit_mid_contract for t in trades)

    sf_list = [t for t in trades if t.regime == "SF_2B_POS_GEX"]
    pt_list = [t for t in trades if t.regime == "PT_1B_NEG_GEX"]
    sf_cob = sum(t.cob_pnl for t in sf_list)
    pt_cob = sum(t.cob_pnl for t in pt_list)
    sf_wr = (sum(1 for t in sf_list if t.cob_pnl > 0.0) / len(sf_list) * 100.0) if sf_list else 0.0
    pt_wr = (sum(1 for t in pt_list if t.cob_pnl > 0.0) / len(pt_list) * 100.0) if pt_list else 0.0

    # Yearly & Monthly aggregation
    by_year: dict[str, list[MiddayDiagonalTradeRecord]] = defaultdict(list)
    by_month: dict[str, list[MiddayDiagonalTradeRecord]] = defaultdict(list)
    for t in trades:
        by_year[t.date[:4]].append(t)
        by_month[t.date[:7]].append(t)

    def _agg(bucket: dict[str, list[MiddayDiagonalTradeRecord]]) -> list[Last30mPeriodPnl]:
        out: list[Last30mPeriodPnl] = []
        for k in sorted(bucket.keys()):
            items = bucket[k]
            w = sum(1 for x in items if x.cob_pnl > 0.0)
            out.append(
                Last30mPeriodPnl(
                    period=k,
                    trades=len(items),
                    wins=w,
                    limit_pnl=round(sum(x.cob_pnl for x in items), 2),
                    natural_pnl=round(sum(x.harsh_pnl for x in items), 2),
                )
            )
        return out

    eq_curve: list[Last30mEquityPoint] = []
    cum_c = 0.0
    cum_h = 0.0
    for t in trades:
        cum_c += t.cob_pnl
        cum_h += t.harsh_pnl
        eq_curve.append(
            Last30mEquityPoint(
                date=t.date,
                daily_limit_pnl=round(t.cob_pnl, 2),
                cumulative_limit_pnl=round(cum_c, 2),
                cumulative_natural_pnl=round(cum_h, 2),
            )
        )

    summary = MiddayDiagonalBacktestSummary(
        total_sessions_scanned=len(selected_dates),
        multi_exp_sessions=multi_exp_cnt,
        total_trades=len(trades),
        sf_trades=len(sf_list),
        pt_trades=len(pt_list),
        wins=wins,
        losses=losses,
        win_rate_pct=round(wins / len(trades) * 100.0, 1) if trades else 0.0,
        total_mid_pnl=round(tot_mid, 2),
        total_cob_pnl=round(tot_cob, 2),
        total_harsh_pnl=round(tot_harsh, 2),
        avg_cob_pnl=round(tot_cob / len(trades), 2) if trades else 0.0,
        avg_debit_contract=round(tot_deb / len(trades), 2) if trades else 0.0,
        roi_cob_pct=round(tot_cob / tot_deb * 100.0, 2) if tot_deb > 0.0 else 0.0,
        profit_factor_cob=pf_cob,
        profit_factor_harsh=pf_h,
        t_stat_cob=t_cob,
        t_stat_harsh=t_h,
        max_drawdown_cob=dd_cob,
        max_drawdown_harsh=dd_h,
        sf_cob_pnl=round(sf_cob, 2),
        sf_win_rate_pct=round(sf_wr, 1),
        pt_cob_pnl=round(pt_cob, 2),
        pt_win_rate_pct=round(pt_wr, 1),
    )

    return MiddayDiagonalBacktestResponse(
        ticker=ticker,
        start_date=start_d,
        end_date=end_d,
        mode=req.mode,
        entry_time_cst=req.entry_time_cst,
        exit_time_cst=req.exit_time_cst,
        available_start_date=avail_start,
        available_end_date=avail_end,
        summary=summary,
        yearly_pnl=_agg(by_year),
        monthly_pnl=_agg(by_month),
        equity_curve=eq_curve,
        trades=trades,
    )


def run_midday_diagonal_simulation(
    req: MiddayDiagonalSimRequest,
    cache_dir: Path,
) -> MiddayDiagonalSimResponse:
    """Single-day minute-by-minute simulation (11:30–14:55 CST) with 1:1 parity to Live & Historical."""
    ticker = req.ticker.strip().upper() or "SPX"
    avail = [d for d, _ in _list_cached_dates(cache_dir, ticker)]
    folder = cache_dir / f"{ticker}_{req.date}_1m"
    bars_p = folder / "bars.parquet"
    chains_p = folder / "chains.parquet"
    if not bars_p.exists() or not chains_p.exists():
        raise FileNotFoundError(f"No cached 1-minute data found for {ticker} on {req.date}.")

    b_df = pl.read_parquet(bars_p).sort("bar_epoch")
    c_df = pl.read_parquet(chains_p)
    exps = sorted(str(e) for e in c_df["expiration"].unique().to_list() if e is not None)
    exp0_str = exps[0] if exps else None
    exp1_str = exps[1] if len(exps) >= 2 else None
    has_1dte = bool(exp0_str and exp1_str and exp0_str == req.date)

    entry_mins = _parse_cst_mins(req.entry_time_cst)
    exit_mins = _parse_cst_mins(req.exit_time_cst)
    replay_start_mins = max(8 * 60 + 30, entry_mins - 30)  # 11:30 CST default

    # Pre-group chains >= replay_start_mins
    chain_0: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float]]] = {}
    chain_1: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float]]] = {}
    if exp0_str:
        c0_df = c_df.filter(pl.col("expiration") == exp0_str)
        cols = ["bar_epoch", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "open_interest"]
        for ep, k, r, b, a, m, dl, gm, oi in c0_df.select(cols).iter_rows():
            chain_0.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
                float(b or 0.0), float(a or 0.0), float(m or 0.0), float(dl or 0.0), float(gm or 0.0), float(oi or 0.0)
            )
    if exp1_str:
        c1_df = c_df.filter(pl.col("expiration") == exp1_str)
        cols = ["bar_epoch", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "open_interest"]
        for ep, k, r, b, a, m, dl, gm, oi in c1_df.select(cols).iter_rows():
            chain_1.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
                float(b or 0.0), float(a or 0.0), float(m or 0.0), float(dl or 0.0), float(gm or 0.0), float(oi or 0.0)
            )

    open_px = float(b_df["open"][0])
    open_vix = float(b_df["vix"][0] or 0.0)
    run_sum = 0.0
    run_cnt = 0

    frames: list[MiddayDiagonalSimFrame] = []
    pos = MiddayDiagonalSimPositionState()
    active_cand: Optional[MiddayDiagonalCandidate] = None
    entry_slip_pts = 0.0
    entry_bar_idx: Optional[int] = None
    exit_bar_idx: Optional[int] = None

    for row in b_df.iter_rows(named=True):
        ep = int(row["bar_epoch"])
        px = float(row["close"])
        run_sum += px
        run_cnt += 1
        twap = run_sum / run_cnt

        dt_utc = datetime.fromtimestamp(ep, tz=timezone.utc)
        dt_cst = dt_utc.astimezone(CENTRAL_TZ)
        cur_mins = dt_cst.hour * 60 + dt_cst.minute
        if cur_mins < replay_start_mins or cur_mins > exit_mins + 5:
            continue

        time_cst = dt_cst.strftime("%H:%M:%S CST")
        vix = float(row["vix"] or 0.0)
        vix1d = float(row["vix1d"] or 0.0)
        dvix_am = vix - open_vix
        c0_bar = chain_0.get(ep, {})
        c1_bar = chain_1.get(ep, {})
        bar_has_1dte = bool(has_1dte and c0_bar and c1_bar)
        net_gex = _compute_0dte_net_gex(c0_bar, px)

        in_window = entry_mins <= cur_mins < entry_mins + 15
        regime, all_ok, gates = evaluate_midday_diagonal_gates(
            spot=px,
            open_price=open_px,
            twap=twap,
            net_gex=net_gex,
            vix=vix,
            dvix_am=dvix_am,
            has_1dte_chain=bar_has_1dte,
            mode=req.mode,
            in_entry_window=in_window,
        )

        cand: Optional[MiddayDiagonalCandidate] = None
        if regime is not None and bar_has_1dte and exp0_str and exp1_str:
            cand = build_midday_diagonal_candidate(
                regime=regime,
                spot=px,
                trend_up=(px >= twap),
                exp0=exp0_str,
                exp1=exp1_str,
                c0=c0_bar,
                c1=c1_bar,
                sf_offset_pts=req.sf_offset_pts,
            )

        event_note: Optional[str] = None
        bar_idx = len(frames)

        # Open position on first qualifying bar at entry_mins (exact 12:00 CST parity)
        if pos.status == "NONE" and cur_mins == entry_mins and all_ok and cand is not None:
            active_cand = cand
            entry_slip_pts = max(0.0, cand.debit_harsh - cand.debit_mid)
            entry_bar_idx = bar_idx
            pos = MiddayDiagonalSimPositionState(
                status="OPEN",
                regime=cand.regime,
                regime_label=cand.regime_label,
                option_type=cand.option_type,
                short_expiration=cand.short_expiration,
                long_expiration=cand.long_expiration,
                short_strike=cand.short_strike,
                long_strike=cand.long_strike,
                entry_time_cst=dt_cst.strftime("%H:%M"),
                debit_mid_contract=cand.debit_contract,
                risk_basis_contract=cand.risk_basis_contract,
                current_value_mid=cand.debit_mid,
                tp_target_value=cand.tp_target_value,
                sl_stop_value=cand.sl_stop_value,
                unrealized_cob_pnl=-round(2.0 * DIAGONAL_COB_SLIP_PER_SIDE * 100.0 + 2.0 * DEFAULT_FEE_PER_LEG, 2),
            )
            event_note = f"OPEN {cand.regime_label} · {_fk(cand.short_strike)}/{_fk(cand.long_strike)}{cand.option_type[0]} @ ${cand.debit_cob:.2f}"

        # Mark-to-market & exit check
        elif pos.status == "OPEN" and active_cand is not None:
            rt = active_cand.option_type[0]
            q0 = c0_bar.get((active_cand.short_strike, rt))
            q1 = c1_bar.get((active_cand.long_strike, rt))
            if q0 and q1 and q0[1] > 0.0 and q1[2] > 0.0:
                val_mid = q1[2] - q0[2]
                pnl_mid = (val_mid - active_cand.debit_mid) * 100.0
                if abs(pnl_mid) <= 3.0 * active_cand.risk_basis_contract:
                    cob_pnl = pnl_mid - (2.0 * DIAGONAL_COB_SLIP_PER_SIDE * 100.0 + 2.0 * DEFAULT_FEE_PER_LEG)
                    ex_slip_pts = 0.50 * (max(0.0, q0[1] - q0[0]) + max(0.0, q1[1] - q1[0]))
                    harsh_pnl = pnl_mid - ((entry_slip_pts + ex_slip_pts) * 100.0 + 2.0 * DEFAULT_FEE_PER_LEG)
                    pct_r = pnl_mid / max(active_cand.risk_basis_contract, 1.0)
                    pos.current_value_mid = round(val_mid, 2)
                    pos.unrealized_cob_pnl = round(cob_pnl, 2)

                    exit_reason: Optional[MiddayDiagonalExitReason] = None
                    if pct_r >= active_cand.tp_pct:
                        exit_reason = "TAKE_PROFIT"
                    elif pct_r <= -active_cand.sl_pct:
                        exit_reason = "STOP_LOSS"
                    elif cur_mins >= exit_mins:
                        exit_reason = "EOD_CLOSE"

                    if exit_reason is not None:
                        pos.status = "CLOSED"
                        pos.exit_time_cst = dt_cst.strftime("%H:%M")
                        pos.exit_reason = exit_reason
                        pos.realized_cob_pnl = round(cob_pnl, 2)
                        pos.realized_harsh_pnl = round(harsh_pnl, 2)
                        exit_bar_idx = bar_idx
                        event_note = f"{exit_reason} @ ${val_mid:.2f} | COB {cob_pnl:+.0f}"

        readiness: Last30mReadinessState
        if pos.status == "OPEN":
            readiness = "ACTIONABLE"
            headline = f"OPEN · {pos.regime_label}"
        elif pos.status == "CLOSED":
            readiness = "ACTIONABLE"
            headline = f"CLOSED ({pos.exit_reason}) · COB {(pos.realized_cob_pnl or 0.0):+.0f}"
        elif cur_mins < entry_mins:
            readiness = "READY_BEFORE_WINDOW"
            headline = f"WAITING FOR {req.entry_time_cst} CST"
        else:
            readiness = "STAND_DOWN"
            headline = "STAND DOWN — GUARDRAIL BLOCKED"

        frames.append(
            MiddayDiagonalSimFrame(
                bar_index=bar_idx,
                timestamp=dt_utc.isoformat(),
                time_cst=time_cst,
                open=round(float(row["open"]), 2),
                high=round(float(row["high"]), 2),
                low=round(float(row["low"]), 2),
                close=round(px, 2),
                twap=round(twap, 2),
                spot=round(px, 2),
                net_gex=round(net_gex, 2),
                vix=round(vix, 2),
                vix1d=round(vix1d, 2),
                dvix_am=round(dvix_am, 2),
                readiness=readiness,
                headline=headline,
                active_regime=regime,
                gates=gates,
                recommendation=cand,
                position=pos.model_copy(deep=True),
                event_note=event_note,
            )
        )

    return MiddayDiagonalSimResponse(
        ticker=ticker,
        date=req.date,
        source="THETADATA_CACHE",
        available_dates=avail,
        mode=req.mode,
        entry_time_cst=req.entry_time_cst,
        exit_time_cst=req.exit_time_cst,
        total_bars=len(frames),
        entry_bar_index=entry_bar_idx,
        exit_bar_index=exit_bar_idx,
        final_position=pos.model_copy(deep=True),
        frames=frames,
    )
