"""Broken-Wing Butterfly (BWB) Desk B-OPT-HOLD — 3 Zero-One-Side-Risk Cash-Settled Tranches.

100% Options Level 3 defined-risk, zero intraday babysitting (hold to 15:00 CST cash settlement):
  1. B1_0900_PUT_BWB     (09:00–09:15 CST): Buy ATM P / Sell 2 (ATM-10)P / Buy (ATM-30)P
     Gates: UP_VOL_BID (Spot >= Open & dVIX_AM > 0) + Put Slope > +1.5v + MaxRisk <= $1,050
  2. B2_1200_PUT_BWB_25D (12:00–12:15 CST): Buy (K25+10)P / Sell 2 K25 P / Buy (K25-20)P
     Gates: Put Slope > +2.0v + VIX <= 25.0 + MaxRisk <= $1,050
  3. B3_1300_CALL_BWB    (13:00–13:15 CST): Buy ATM C / Sell 2 (ATM+10)C / Buy (ATM+30)C
     Gates: Flat Smile (Bfly <= +1.0v) + Intraday RV <= 15.0% + MaxRisk <= $1,050

1:1 parity across Live, Simulated, Historical, and Consolidated Alerts.
"""

from __future__ import annotations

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

from app.last30m import DEFAULT_FEE_PER_LEG, _fmt_gex
from app.models import (
    AlertEvent,
    BwbBacktestRequest,
    BwbBacktestResponse,
    BwbBacktestSummary,
    BwbCandidate,
    BwbLiveResponse,
    BwbSimFrame,
    BwbSimPosition,
    BwbSimRequest,
    BwbSimResponse,
    BwbTradeRecord,
    BwbTrancheId,
    BwbTrancheMode,
    BwbTrancheReadiness,
    BwbTriggeredAlert,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    RawMarketSnapshot,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")

BWB_INDEX_VERSION = 1
BWB_DEFAULT_MAX_RISK = 1050.0
BWB_B1_MIN_PUT_SLOPE = 1.5
BWB_B2_MIN_PUT_SLOPE = 2.0
BWB_B2_MAX_VIX = 25.0
BWB_B3_MAX_SMILE = 1.0
BWB_B3_MAX_RV = 15.0
BWB_SETTLE_SECS = 15 * 3600

# B1 (09:00 Put BWB) and B2 (12:00 25D Put BWB) failed 2022–2023 blind OOS (-$7,375 COB / -$8,923 Harsh)
# and are demoted to PAPER / SHADOW ONLY. Only B3 (13:00 Call BWB) is live-active.
BWB_SHADOW_TRANCHES: set[BwbTrancheId] = {"B1_0900_PUT_BWB", "B2_1200_PUT_BWB_25D"}

TRANCHE_SPECS: list[tuple[BwbTrancheId, str, str, int, int]] = [
    ("B1_0900_PUT_BWB", "B1 · 09:00 Put BWB (ATM/−10/−30)", "09:00", 9 * 3600, 9 * 3600 + 15 * 60),
    ("B2_1200_PUT_BWB_25D", "B2 · 12:00 25Δ Put BWB (+10/0/−20)", "12:00", 12 * 3600, 12 * 3600 + 15 * 60),
    ("B3_1300_CALL_BWB", "B3 · 13:00 Call BWB (ATM/+10/+30)", "13:00", 13 * 3600, 13 * 3600 + 15 * 60),
]

_INDEX_LOCK = threading.Lock()
_INDEX_MEM_CACHE: dict[str, dict[str, dict[str, Any]]] = {}


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def _norm_iv_pct(v: float) -> float:
    if not math.isfinite(v) or v <= 0.0:
        return 0.0
    return v if v > 3.0 else v * 100.0


def _extract_0dte_map(
    chain_df: pl.DataFrame,
) -> tuple[Optional[str], dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]]:
    """Return (exp0, map[(strike, right)] -> (bid, ask, mid, delta, gamma, iv, oi))."""
    if chain_df.is_empty() or "expiration" not in chain_df.columns:
        return None, {}
    exps = sorted(str(e) for e in chain_df["expiration"].unique().to_list() if e is not None)
    if not exps:
        return None, {}
    exp0 = exps[0]
    sub = chain_df.filter(pl.col("expiration") == exp0)
    out: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]] = {}
    cols = ["strike", "right", "bid", "ask", "mid", "delta", "gamma", "iv", "open_interest"]
    for k, r_raw, b, a, m, dl, gm, iv, oi in sub.select(cols).iter_rows():
        r = str(r_raw).upper()[:1]
        if r not in ("C", "P"):
            continue
        out[(float(k), r)] = (
            float(b or 0.0), float(a or 0.0), float(m or 0.0),
            float(dl or 0.0), float(gm or 0.0), float(iv or 0.0), float(oi or 0.0),
        )
    return exp0, out


def _compute_vol_metrics(
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    spot: float,
) -> dict[str, float]:
    """Compute 0DTE ATM IV, 25Δ Put/Call IV, Put Slope, Smile Curvature, 25Δ Put strike, and Net GEX ($)."""
    atm = round(spot / 5.0) * 5.0 if spot > 0 else 0.0
    net_gex = 0.0
    for (_k, r), (_b, _a, _m, _d, gm, _iv, oi) in c0.items():
        if oi > 0.0 and gm > 0.0:
            g = gm * oi * 100.0 * spot * spot * 0.01
            net_gex += g if r == "C" else -g

    qc = c0.get((atm, "C"))
    qp = c0.get((atm, "P"))
    iv_c = _norm_iv_pct(qc[5]) if qc else 0.0
    iv_p = _norm_iv_pct(qp[5]) if qp else 0.0
    iv_atm = 0.5 * (iv_c + iv_p) if (iv_c > 0 and iv_p > 0) else max(iv_c, iv_p)

    p25 = min(
        [(abs(abs(v[3]) - 0.25), _norm_iv_pct(v[5]), k[0]) for k, v in c0.items() if k[1] == "P" and k[0] <= spot and v[0] > 0 and v[5] > 0],
        key=lambda x: x[0],
        default=None,
    )
    c25 = min(
        [(abs(abs(v[3]) - 0.25), _norm_iv_pct(v[5]), k[0]) for k, v in c0.items() if k[1] == "C" and k[0] >= spot and v[0] > 0 and v[5] > 0],
        key=lambda x: x[0],
        default=None,
    )
    iv_25p = p25[1] if p25 else iv_atm
    iv_25c = c25[1] if c25 else iv_atm
    k_25p = round(p25[2] / 5.0) * 5.0 if p25 else (atm - 15.0)
    return {
        "net_gex": net_gex,
        "iv_atm": iv_atm,
        "put_skew_slope": iv_25p - iv_atm,
        "smile_bfly": 0.5 * (iv_25p + iv_25c) - iv_atm,
        "k_25p": k_25p,
    }


def _payoff_bwb_pts(
    k_in: float, k_mid: float, k_out: float, right: str, settle_spot: float
) -> float:
    def _intr(k: float) -> float:
        return max(0.0, settle_spot - k) if right == "C" else max(0.0, k - settle_spot)
    return _intr(k_in) - 2.0 * _intr(k_mid) + _intr(k_out)


def _bwb_max_risk_reward_pts(
    k_in: float, k_mid: float, k_out: float, right: str, debit_mid_pts: float
) -> tuple[float, float]:
    ks = sorted([k_in, k_mid, k_out])
    pts = [0.0, ks[0] - 500.0] + ks + [ks[-1] + 500.0]
    pnls = [_payoff_bwb_pts(k_in, k_mid, k_out, right, sp) - debit_mid_pts for sp in pts]
    return max(0.0, -min(pnls)), max(0.0, max(pnls))


def build_bwb_candidate(
    tranche: BwbTrancheId,
    spot: float,
    exp0: str,
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    k_25p: float,
    max_risk_cap: float = BWB_DEFAULT_MAX_RISK,
) -> Optional[tuple[BwbCandidate, float]]:
    """Build a Level-3 Broken-Wing Butterfly candidate and return (candidate, combined_spread_pts)."""
    if not c0 or spot <= 0.0:
        return None
    atm = round(spot / 5.0) * 5.0

    if tranche == "B1_0900_PUT_BWB":
        right = "P"
        k_in, k_mid, k_out = atm, atm - 10.0, atm - 30.0
        lbl = "B1 · 09:00 Put BWB (ATM/−10/−30)"
        ent_t = "09:00"
        direction: Literal["BULLISH", "BEARISH", "NEUTRAL"] = "BULLISH"
    elif tranche == "B2_1200_PUT_BWB_25D":
        right = "P"
        k_in, k_mid, k_out = k_25p + 10.0, k_25p, k_25p - 20.0
        lbl = "B2 · 12:00 25Δ Put BWB (+10/0/−20)"
        ent_t = "12:00"
        direction = "BULLISH"
    else:
        right = "C"
        k_in, k_mid, k_out = atm, atm + 10.0, atm + 30.0
        lbl = "B3 · 13:00 Call BWB (ATM/+10/+30)"
        ent_t = "13:00"
        direction = "BEARISH"

    legs = [(k_in, 1), (k_mid, -2), (k_out, 1)]
    debit_mid_pts = 0.0
    comb_spread_pts = 0.0
    mids: list[float] = []
    for k, qty in legs:
        q = c0.get((k, right))
        if not q:
            return None
        b, a, m = q[0], q[1], q[2]
        if a <= 0.0 or b < 0.0 or a < b:
            return None
        if (a - b) > max(2.5, 0.45 * max(m, 0.5)):
            return None
        debit_mid_pts += qty * m
        comb_spread_pts += abs(qty) * (a - b)
        mids.append(m)

    max_loss_pts, max_prof_pts = _bwb_max_risk_reward_pts(k_in, k_mid, k_out, right, debit_mid_pts)
    max_risk_usd = max_loss_pts * 100.0
    max_rew_usd = max_prof_pts * 100.0
    if max_risk_usd < 40.0 or max_risk_usd > max_risk_cap or max_rew_usd < 60.0:
        return None

    cob_slip_pts = min(0.10 * comb_spread_pts, 0.15)
    debit_cob_pts = debit_mid_pts + cob_slip_pts

    zero_side: Literal["UPSIDE", "DOWNSIDE", "NONE"] = "NONE"
    if debit_mid_pts <= 0.0:
        zero_side = "UPSIDE" if right == "P" else "DOWNSIDE"

    px_lbl = f"Net Credit ${abs(debit_cob_pts):.2f}" if debit_cob_pts <= 0.0 else f"Net Debit ${debit_cob_pts:.2f}"
    ticket = (
        f"Buy 1 {_fk(k_in)}{right} / Sell 2 {_fk(k_mid)}{right} / Buy 1 {_fk(k_out)}{right} ({exp0}) "
        f"| {px_lbl} | Max Risk ${max_risk_usd:,.0f} / Max Reward ${max_rew_usd:,.0f} | Hold to 15:00 CST Cash Settle"
    )

    cand = BwbCandidate(
        tranche=tranche,
        tranche_label=lbl,
        entry_time_cst=ent_t,
        option_type="CALL" if right == "C" else "PUT",
        direction=direction,
        expiration=exp0,
        long_inner_strike=k_in,
        short_center_strike=k_mid,
        long_outer_strike=k_out,
        inner_width=abs(k_mid - k_in),
        outer_width=abs(k_out - k_mid),
        long_inner_mid=round(mids[0], 2),
        short_center_mid=round(mids[1], 2),
        long_outer_mid=round(mids[2], 2),
        net_debit_mid=round(debit_mid_pts, 2),
        net_debit_cob=round(debit_cob_pts, 2),
        max_risk_contract=round(max_risk_usd, 2),
        max_reward_contract=round(max_rew_usd, 2),
        zero_risk_side=zero_side,
        order_ticket_text=ticket,
    )
    return cand, comb_spread_pts


def evaluate_bwb_tranche_gates(
    tranche: BwbTrancheId,
    *,
    spot: float,
    open_price: float,
    vix: float,
    dvix_am: float,
    put_skew_slope: float,
    smile_bfly: float,
    rv_intra: float,
    has_valid_candidate: bool,
    in_window: bool = True,
    b1_min_put_slope: float = BWB_B1_MIN_PUT_SLOPE,
    b2_min_put_slope: float = BWB_B2_MIN_PUT_SLOPE,
    b2_max_vix: float = BWB_B2_MAX_VIX,
    b3_max_smile: float = BWB_B3_MAX_SMILE,
    b3_max_rv: float = BWB_B3_MAX_RV,
) -> tuple[bool, list[Last30mGateItem]]:
    """Evaluate strictly causal Desk B-OPT-HOLD gates for one tranche."""
    gates: list[Last30mGateItem] = [
        Last30mGateItem(
            key="window",
            label="Trigger Window",
            status="PASS" if in_window else "WAIT",
            value="IN WINDOW" if in_window else "WAITING",
            detail="Inside 15-minute CST entry window" if in_window else "Outside 15-minute CST entry window",
        ),
        Last30mGateItem(
            key="risk_cap",
            label="Level-3 Risk <= $1,050",
            status="PASS" if has_valid_candidate else "FAIL",
            value="DEFINED" if has_valid_candidate else "OVER CAP",
            detail="Credit / tiny-debit BWB within $1,050 defined max risk" if has_valid_candidate else "BWB quotes missing or risk > $1,050",
        ),
    ]

    if tranche == "B1_0900_PUT_BWB":
        g_up = (spot >= open_price) and (dvix_am > 0.0)
        g_sk = put_skew_slope > b1_min_put_slope
        gates.extend([
            Last30mGateItem(
                key="b1_up_vol_bid",
                label="Spot >= Open & ΔVIX > 0 (UP_VOL_BID)",
                status="PASS" if g_up else "FAIL",
                value=f"{spot - open_price:+.1f} / {dvix_am:+.2f}",
                detail="Green open with bid VIX — put hedges overbid" if g_up else "Requires Spot >= Open and ΔVIX > 0",
            ),
            Last30mGateItem(
                key="b1_put_slope",
                label=f"Put Skew Slope > +{b1_min_put_slope:.1f}v",
                status="PASS" if g_sk else "FAIL",
                value=f"{put_skew_slope:+.2f}v",
                detail=f"25Δ Put IV − ATM IV = {put_skew_slope:+.2f}v",
            ),
        ])
        return (in_window and has_valid_candidate and g_up and g_sk), gates

    if tranche == "B2_1200_PUT_BWB_25D":
        g_sk = put_skew_slope > b2_min_put_slope
        g_vix = vix <= b2_max_vix
        gates.extend([
            Last30mGateItem(
                key="b2_put_slope",
                label=f"Rich Put Skew Slope > +{b2_min_put_slope:.1f}v",
                status="PASS" if g_sk else "FAIL",
                value=f"{put_skew_slope:+.2f}v",
                detail=f"25Δ Put IV − ATM IV = {put_skew_slope:+.2f}v",
            ),
            Last30mGateItem(
                key="b2_vix_cap",
                label=f"VIX <= {b2_max_vix:.0f} (No Panic)",
                status="PASS" if g_vix else "FAIL",
                value=f"{vix:.2f}",
                detail=f"VIX {vix:.2f} ({'Orderly' if g_vix else 'Panic vol blocked'})",
            ),
        ])
        return (in_window and has_valid_candidate and g_sk and g_vix), gates

    # B3_1300_CALL_BWB
    g_sm = smile_bfly <= b3_max_smile
    g_rv = rv_intra <= b3_max_rv
    gates.extend([
        Last30mGateItem(
            key="b3_flat_smile",
            label=f"Flat Smile Curvature <= +{b3_max_smile:.1f}v",
            status="PASS" if g_sm else "FAIL",
            value=f"{smile_bfly:+.2f}v",
            detail=f"25Δ Butterfly Smile = {smile_bfly:+.2f}v",
        ),
        Last30mGateItem(
            key="b3_calm_rv",
            label=f"Intraday RV <= {b3_max_rv:.0f}%",
            status="PASS" if g_rv else "FAIL",
            value=f"{rv_intra:.1f}%",
            detail=f"Annualized intraday 1m RV = {rv_intra:.1f}%",
        ),
    ])
    return (in_window and has_valid_candidate and g_sm and g_rv), gates


def evaluate_bwb_live(
    snapshot: RawMarketSnapshot,
    *,
    source: Last30mDataSource,
    open_price: float,
    open_vix: float,
    rv_intra: float,
    triggered_by_tranche: Optional[dict[BwbTrancheId, BwbTriggeredAlert]] = None,
    webhooks_configured: bool = False,
) -> BwbLiveResponse:
    """Evaluate all 3 Desk B-OPT-HOLD tranches on a live snapshot."""
    ts_utc = snapshot.timestamp
    if ts_utc.tzinfo is None:
        ts_utc = ts_utc.replace(tzinfo=timezone.utc)
    dt_cst = ts_utc.astimezone(CENTRAL_TZ)
    session_date = dt_cst.strftime("%Y-%m-%d")
    time_cst = dt_cst.strftime("%H:%M:%S CST")
    cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

    exp0, c0 = _extract_0dte_map(snapshot.chain)
    spot = float(snapshot.spot)
    vix = float(snapshot.vix)
    vix1d = float(snapshot.vix1d)
    eff_open = open_price if open_price > 0 else spot
    eff_open_vix = open_vix if open_vix > 0 else vix
    dvix_am = vix - eff_open_vix
    vm = _compute_vol_metrics(c0, spot)

    fired_map = triggered_by_tranche or {}
    tranches_out: list[BwbTrancheReadiness] = []

    for tid, tlabel, ent_str, start_s, end_s in TRANCHE_SPECS:
        is_shadow = tid in BWB_SHADOW_TRANCHES
        in_win = start_s <= cur_secs < end_s
        mins_to: Optional[int] = max(1, (start_s - cur_secs + 59) // 60) if cur_secs < start_s else None
        built = build_bwb_candidate(tid, spot, exp0 or session_date, c0, vm["k_25p"]) if (exp0 and c0) else None
        cand = built[0] if built else None
        all_ok, gates = evaluate_bwb_tranche_gates(
            tid,
            spot=spot,
            open_price=eff_open,
            vix=vix,
            dvix_am=dvix_am,
            put_skew_slope=vm["put_skew_slope"],
            smile_bfly=vm["smile_bfly"],
            rv_intra=rv_intra,
            has_valid_candidate=(cand is not None),
            in_window=in_win,
        )
        fired = fired_map.get(tid)
        rd: Last30mReadinessState
        if is_shadow:
            gates.insert(
                0,
                Last30mGateItem(
                    key="shadow_only",
                    label="Live Desk Status",
                    status="FAIL",
                    value="PAPER / SHADOW ONLY",
                    detail="Demoted after failing 2022–2023 blind OOS (-$7,375 COB / -$8,923 Harsh). Live alerts & webhooks disabled.",
                ),
            )
            rd = "STAND_DOWN"
            hl = "PAPER / SHADOW ONLY · Demoted (Failed 2022–2023 Blind OOS)"
            mins_to = None
            cand = None
            fired = None
        elif fired is not None:
            rd = "ACTIONABLE"
            hl = f"FIRED @ {fired.triggered_time_cst} · {fired.candidate.order_ticket_text}"
        elif cur_secs >= end_s:
            rd = "POST_WINDOW"
            hl = f"Window closed ({ent_str}–{ent_str[:2]}:15 CST)"
        elif cur_secs < start_s:
            non_win_ok = all(g.status == "PASS" for g in gates if g.key != "window")
            rd = "READY_BEFORE_WINDOW" if non_win_ok else "STAND_DOWN"
            hl = f"Pre-Armed (T-{mins_to}m)" if non_win_ok else f"Waiting (T-{mins_to}m) — Gates not met"
        elif all_ok and cand is not None:
            rd = "ACTIONABLE"
            hl = f"ACTIONABLE · {cand.order_ticket_text}"
        else:
            rd = "STAND_DOWN"
            hl = "Stand down — guardrail blocked"

        tranches_out.append(
            BwbTrancheReadiness(
                tranche=tid,
                tranche_label=tlabel,
                entry_time_cst=ent_str,
                readiness=rd,
                headline=hl,
                minutes_to_entry=mins_to,
                is_shadow_only=is_shadow,
                gates=gates,
                recommendation=cand,
                triggered_alert=fired,
            )
        )

    active_tranches = [t for t in tranches_out if not t.is_shadow_only]
    active_fired = [v for k, v in fired_map.items() if k not in BWB_SHADOW_TRANCHES]

    if any(t.triggered_alert is not None or t.readiness == "ACTIONABLE" for t in active_tranches):
        overall: Last30mReadinessState = "ACTIONABLE"
        headline = (
            "B3 · 13:00 Call BWB Active · Hold to 15:00 CST Cash Settlement"
            if active_fired
            else "B3 · 13:00 Call BWB Actionable Now"
        )
    elif any(t.readiness == "READY_BEFORE_WINDOW" for t in active_tranches):
        overall = "READY_BEFORE_WINDOW"
        headline = "B3 · 13:00 Call BWB Pre-Armed — Awaiting 13:00 CST Window (B1/B2 Shadow Only)"
    elif active_tranches and all(t.readiness == "POST_WINDOW" for t in active_tranches):
        overall = "POST_WINDOW"
        headline = "B3 · 13:00 Call BWB Entry Window Closed for Today (B1/B2 Shadow Only)"
    else:
        overall = "STAND_DOWN"
        headline = "Monitoring B3 (13:00 Call BWB) · Smile & Intraday RV (B1/B2 Shadow Only)"

    return BwbLiveResponse(
        ticker=snapshot.ticker,
        timestamp=ts_utc.isoformat(),
        time_cst=time_cst,
        session_date=session_date,
        source=source,
        overall_readiness=overall,
        headline=headline,
        spot=round(spot, 2),
        open_price=round(eff_open, 2),
        vix=round(vix, 2),
        vix1d=round(vix1d, 2),
        dvix_am=round(dvix_am, 2),
        iv_atm=round(vm["iv_atm"], 2),
        put_skew_slope=round(vm["put_skew_slope"], 2),
        smile_bfly=round(vm["smile_bfly"], 2),
        rv_intra=round(rv_intra, 2),
        net_gex=round(vm["net_gex"], 2),
        tranches=tranches_out,
        triggered_alerts=list(fired_map.values()),
        webhooks_configured=webhooks_configured,
    )


class BwbLiveAlertTracker:
    """Stateful live tracker for Desk B-OPT-HOLD (up to 1 trade per tranche/day, cash-settled at 15:00 CST)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session_date: Optional[str] = None
        self._open_price: float = 0.0
        self._open_vix: float = 0.0
        self._minute_closes: list[float] = []
        self._last_min_key: Optional[str] = None
        self._triggered: dict[BwbTrancheId, BwbTriggeredAlert] = {}
        self._entry_spreads: dict[BwbTrancheId, float] = {}
        self._fired_keys_from_db: set[tuple[str, str]] = set()

    def mark_fired_from_db(self, session_date: str, tranche: str) -> None:
        with self._lock:
            if session_date and tranche:
                self._fired_keys_from_db.add((session_date, tranche))

    def seed_intraday_context(
        self,
        session_date: str,
        open_price: float = 0.0,
        open_vix: float = 0.0,
        minute_closes: Optional[list[float]] = None,
    ) -> None:
        with self._lock:
            if self._session_date != session_date:
                self._reset(session_date)
            if open_price > 0.0:
                self._open_price = open_price
            if open_vix > 0.0:
                self._open_vix = open_vix
            if minute_closes and len(self._minute_closes) < len(minute_closes):
                valid = [float(c) for c in minute_closes if c > 0.0]
                if valid:
                    self._minute_closes = valid

    def _reset(self, session_date: str) -> None:
        self._session_date = session_date
        self._open_price = 0.0
        self._open_vix = 0.0
        self._minute_closes = []
        self._last_min_key = None
        self._triggered = {}
        self._entry_spreads = {}

    def get_context(self) -> tuple[float, float, float]:
        with self._lock:
            rv = self._calc_rv()
            return self._open_price, self._open_vix, rv

    def _calc_rv(self) -> float:
        if len(self._minute_closes) < 6:
            return 12.0
        rets = [
            math.log(self._minute_closes[i] / self._minute_closes[i - 1])
            for i in range(1, len(self._minute_closes))
            if self._minute_closes[i - 1] > 0
        ]
        if len(rets) < 5:
            return 12.0
        return float(np.std(rets, ddof=1) * math.sqrt(252.0 * 390.0) * 100.0)

    def get_triggered_map(self, session_date: Optional[str] = None) -> dict[BwbTrancheId, BwbTriggeredAlert]:
        with self._lock:
            if session_date and self._session_date != session_date:
                return {}
            return {k: v.model_copy(deep=True) for k, v in self._triggered.items()}

    def mark_dispatched(self, tranche: BwbTrancheId, alert_id: int, dispatched: bool) -> None:
        with self._lock:
            if tranche in self._triggered:
                self._triggered[tranche].alert_id = alert_id
                self._triggered[tranche].webhook_dispatched = dispatched

    def process_snapshot(
        self,
        snapshot: RawMarketSnapshot,
        source: Last30mDataSource = "LIVE_FEED",
        webhooks_configured: bool = False,
    ) -> tuple[BwbLiveResponse, list[tuple[BwbTrancheId, AlertEvent]]]:
        ts_utc = snapshot.timestamp
        if ts_utc.tzinfo is None:
            ts_utc = ts_utc.replace(tzinfo=timezone.utc)
        dt_cst = ts_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.strftime("%Y-%m-%d")
        min_key = dt_cst.strftime("%Y-%m-%d %H:%M")
        cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

        with self._lock:
            if self._session_date != session_date:
                self._reset(session_date)
            spot = float(snapshot.spot)
            vix = float(snapshot.vix)
            if self._open_price <= 0.0 and spot > 0.0:
                self._open_price = spot
            if self._open_vix <= 0.0 and vix > 0.0:
                self._open_vix = vix
            if spot > 0.0 and min_key != self._last_min_key:
                self._minute_closes.append(spot)
                self._last_min_key = min_key
            open_px = self._open_price
            open_vix = self._open_vix
            rv_intra = self._calc_rv()
            fired_copy = {k: v.model_copy(deep=True) for k, v in self._triggered.items()}

        resp = evaluate_bwb_live(
            snapshot,
            source=source,
            open_price=open_px,
            open_vix=open_vix,
            rv_intra=rv_intra,
            triggered_by_tranche=fired_copy,
            webhooks_configured=webhooks_configured,
        )

        events: list[tuple[BwbTrancheId, AlertEvent]] = []
        exp0, c0 = _extract_0dte_map(snapshot.chain)
        vm = _compute_vol_metrics(c0, spot)

        with self._lock:
            for tr in resp.tranches:
                if tr.tranche in BWB_SHADOW_TRANCHES or tr.is_shadow_only:
                    continue
                if (
                    tr.tranche not in self._triggered
                    and (session_date, tr.tranche) not in self._fired_keys_from_db
                    and tr.readiness == "ACTIONABLE"
                    and tr.recommendation is not None
                ):
                    cand = tr.recommendation
                    built = build_bwb_candidate(tr.tranche, spot, exp0 or session_date, c0, vm["k_25p"])
                    comb_sp = built[1] if built else 0.40
                    trig = BwbTriggeredAlert(
                        session_date=session_date,
                        tranche=tr.tranche,
                        triggered_at=ts_utc.isoformat(),
                        triggered_time_cst=dt_cst.strftime("%H:%M:%S CST"),
                        ticker=snapshot.ticker,
                        spot_at_trigger=round(spot, 2),
                        vix=resp.vix,
                        vix1d=resp.vix1d,
                        dvix_am=resp.dvix_am,
                        put_skew_slope=resp.put_skew_slope,
                        smile_bfly=resp.smile_bfly,
                        rv_intra=resp.rv_intra,
                        candidate=cand,
                    )
                    self._triggered[tr.tranche] = trig
                    self._entry_spreads[tr.tranche] = comb_sp
                    tr.triggered_alert = trig.model_copy(deep=True)
                    opt_c = cand.option_type[0]
                    ev = AlertEvent(
                        timestamp=ts_utc.isoformat(),
                        ticker=snapshot.ticker,
                        event_type="NEW_TICKET",
                        strategy="BROKEN_WING_BUTTERFLY",
                        title=f"BWB DESK · {cand.tranche_label} ({_fk(cand.long_inner_strike)}/{_fk(cand.short_center_strike)}/{_fk(cand.long_outer_strike)}{opt_c})",
                        message=cand.order_ticket_text,
                        details={
                            "source_tag": "BWB_DESK",
                            "tranche": tr.tranche,
                            "session_date": session_date,
                            "triggered_cst": dt_cst.strftime("%H:%M:%S CST"),
                            "option_type": cand.option_type,
                            "long_inner_strike": cand.long_inner_strike,
                            "short_center_strike": cand.short_center_strike,
                            "long_outer_strike": cand.long_outer_strike,
                            "net_debit_cob": cand.net_debit_cob,
                            "max_risk_contract": cand.max_risk_contract,
                        },
                    )
                    events.append((tr.tranche, ev))

            # Cash settle at >= 15:00 CST
            if cur_secs >= BWB_SETTLE_SECS:
                for tid, trig in self._triggered.items():
                    if trig.settled_cob_pnl is None:
                        c = trig.candidate
                        pay_pts = _payoff_bwb_pts(c.long_inner_strike, c.short_center_strike, c.long_outer_strike, c.option_type[0], spot)
                        mid_pnl = (pay_pts - c.net_debit_mid) * 100.0
                        comb_sp = self._entry_spreads.get(tid, 0.40)
                        fee = 4.0 * DEFAULT_FEE_PER_LEG
                        trig.settled_spot = round(spot, 2)
                        trig.settled_cob_pnl = round(mid_pnl - min(0.10 * comb_sp, 0.15) * 100.0 - fee, 2)
                        trig.settled_harsh_pnl = round(mid_pnl - (0.50 * comb_sp) * 100.0 - fee, 2)

            resp.triggered_alerts = [v.model_copy(deep=True) for v in self._triggered.values()]

        return resp, events


# ---------------------------------------------------------------------------
# Fast Disk-Indexed 3-Year Historical Backtest & Single-Day Simulation
# ---------------------------------------------------------------------------

def _index_path(cache_dir: Path, ticker: str) -> Path:
    d = cache_dir / ".bwb_desk_index_v1"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"_index_{ticker.upper()}.pkl"


def list_bwb_cached_dates(cache_dir: Path, ticker: str) -> list[tuple[str, Path]]:
    t = ticker.upper()
    out: list[tuple[str, Path]] = []
    if not cache_dir.exists():
        return out
    for p in sorted(cache_dir.glob(f"{t}_????-??-??_1m")):
        if p.is_dir() and (p / "bars.parquet").exists() and (p / "chains.parquet").exists():
            out.append((p.name.split("_")[1], p))
    return out


def _index_one_session(date_str: str, folder: Path) -> Optional[dict[str, Any]]:
    try:
        b_df = pl.read_parquet(folder / "bars.parquet").sort("bar_epoch")
        if len(b_df) < 120:
            return None
        c_df = pl.read_parquet(folder / "chains.parquet")
        exps = sorted(str(e) for e in c_df["expiration"].unique().to_list() if e is not None)
        if not exps or exps[0] != date_str:
            return None
        exp0 = exps[0]
    except Exception:
        return None

    closes: list[float] = []
    vix_map: dict[int, float] = {}
    vix1d_map: dict[int, float] = {}
    cst_hm: dict[tuple[int, int], tuple[int, int]] = {}
    open_px = float(b_df["open"][0])
    open_vix = float(b_df["vix"][0] or 0.0)
    settle_spot = float(b_df["close"][-1])

    for i_b, row in enumerate(b_df.iter_rows(named=True)):
        ep = int(row["bar_epoch"])
        closes.append(float(row["close"]))
        vix_map[ep] = float(row["vix"] or 0.0)
        vix1d_map[ep] = float(row["vix1d"] or 0.0)
        dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        cst_hm[(dt_c.hour, dt_c.minute)] = (ep, i_b)

    target_hms = [(9, 0), (12, 0), (13, 0)]
    target_eps = {cst_hm[hm][0] for hm in target_hms if hm in cst_hm}
    if not target_eps:
        return None

    c0_sub = c_df.filter((pl.col("expiration") == exp0) & pl.col("bar_epoch").is_in(list(target_eps)))
    chain_by_ep: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]] = {}
    cols = ["bar_epoch", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "iv", "open_interest"]
    for ep, k, r, b, a, m, dl, gm, iv, oi in c0_sub.select(cols).iter_rows():
        dl_f = float(dl) if (dl is not None and math.isfinite(float(dl))) else 0.0
        chain_by_ep.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
            float(b or 0.0), float(a or 0.0), float(m or 0.0),
            dl_f, float(gm or 0.0), float(iv or 0.0), float(oi or 0.0),
        )

    snaps: dict[BwbTrancheId, dict[str, Any]] = {}
    hm_to_tranche: dict[tuple[int, int], BwbTrancheId] = {
        (9, 0): "B1_0900_PUT_BWB",
        (12, 0): "B2_1200_PUT_BWB_25D",
        (13, 0): "B3_1300_CALL_BWB",
    }
    for hm, tid in hm_to_tranche.items():
        if hm not in cst_hm:
            continue
        ep, idx_b = cst_hm[hm]
        # Causal fill: closes[idx_b] is known at ep + 60 -> pair with chain[ep + 60] (fallback ep if absent)
        c0 = chain_by_ep.get(ep + 60) or chain_by_ep.get(ep)
        if not c0 or idx_b < 5:
            continue
        spot = closes[idx_b]
        sub_px = closes[: idx_b + 1]
        r1m = [math.log(sub_px[i] / sub_px[i - 1]) for i in range(1, len(sub_px)) if sub_px[i - 1] > 0]
        rv_intra = float(np.std(r1m, ddof=1) * math.sqrt(252.0 * 390.0) * 100.0) if len(r1m) > 5 else 15.0
        vm = _compute_vol_metrics(c0, spot)
        built = build_bwb_candidate(tid, spot, exp0, c0, vm["k_25p"], max_risk_cap=2000.0)
        snaps[tid] = {
            "spot": spot,
            "open_px": open_px,
            "vix": vix_map[ep],
            "vix1d": vix1d_map[ep],
            "dvix_am": vix_map[ep] - open_vix,
            "put_skew_slope": vm["put_skew_slope"],
            "smile_bfly": vm["smile_bfly"],
            "rv_intra": rv_intra,
            "cand": built[0].model_dump() if built else None,
            "comb_spread_pts": built[1] if built else 0.0,
        }

    return {"date": date_str, "settle_spot": settle_spot, "snaps": snaps}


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
                    if isinstance(payload, dict) and payload.get("v") == BWB_INDEX_VERSION:
                        mem = dict(payload.get("days") or {})
                except Exception:
                    mem = {}
            else:
                mem = {}
            if mem is None:
                mem = {}
            _INDEX_MEM_CACHE[t_key] = mem

        all_cached = list_bwb_cached_dates(cache_dir, t_key)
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
                    pickle.dump({"v": BWB_INDEX_VERSION, "days": mem}, fh, protocol=pickle.HIGHEST_PROTOCOL)
                tmp_p.replace(disk_p)
            except Exception:
                pass

    with _INDEX_LOCK:
        return dict(_INDEX_MEM_CACHE.get(t_key, {}))


def _calc_stats(arr: list[float]) -> tuple[float, float, float]:
    if not arr:
        return 0.0, 0.0, 0.0
    a = np.array(arr, dtype=np.float64)
    w, l = a[a > 0.0], a[a <= 0.0]
    pf = float(w.sum()) / abs(float(l.sum())) if l.sum() != 0.0 else (99.9 if w.sum() > 0 else 0.0)
    sd = float(a.std(ddof=1)) if len(a) > 1 else 0.0
    t = (float(a.mean()) / (sd / math.sqrt(len(a)))) if sd > 1e-9 else 0.0
    c = np.cumsum(a)
    dd = float(np.min(c - np.maximum.accumulate(np.concatenate([[0.0], c]))[1:]))
    return round(pf, 2), round(t, 2), round(dd, 2)


def run_bwb_backtest(req: BwbBacktestRequest, cache_dir: Path) -> BwbBacktestResponse:
    ticker = req.ticker.strip().upper() or "SPX"
    days_map = _load_or_build_index(cache_dir, ticker)
    all_dates = sorted(days_map.keys())
    avail_start = all_dates[0] if all_dates else None
    avail_end = all_dates[-1] if all_dates else None
    start_d = req.start_date or avail_start or "2024-01-01"
    end_d = req.end_date or avail_end or date.today().isoformat()
    selected = [d for d in all_dates if start_d <= d <= end_d]

    allowed: list[BwbTrancheId] = (
        ["B1_0900_PUT_BWB"] if req.tranche_mode == "B1_ONLY" else
        ["B2_1200_PUT_BWB_25D"] if req.tranche_mode == "B2_ONLY" else
        ["B3_1300_CALL_BWB"] if req.tranche_mode == "B3_ONLY" else
        ["B1_0900_PUT_BWB", "B2_1200_PUT_BWB_25D", "B3_1300_CALL_BWB"]
    )

    trades: list[BwbTradeRecord] = []
    ent_fee = 4.0 * req.fee_per_leg

    from app.market_calendar import get_macro_blackout_reason

    for d_str in selected:
        if (
            get_macro_blackout_reason(
                d_str,
                et_mins=14 * 60,
                block_fomc_full_day=True,
                block_cpi_nfp_morning=False,
                block_auction_midday=True,
                block_half_day_afternoon=True,
            )
            is not None
        ):
            continue
        day = days_map[d_str]
        settle = float(day["settle_spot"])
        snaps = day.get("snaps") or {}
        for tid in allowed:
            sn = snaps.get(tid)
            if not sn or not sn.get("cand"):
                continue
            cand = sn["cand"]
            if float(cand["max_risk_contract"]) > req.max_risk_cap:
                continue
            ok, _gates = evaluate_bwb_tranche_gates(
                tid,
                spot=float(sn["spot"]),
                open_price=float(sn["open_px"]),
                vix=float(sn["vix"]),
                dvix_am=float(sn["dvix_am"]),
                put_skew_slope=float(sn["put_skew_slope"]),
                smile_bfly=float(sn["smile_bfly"]),
                rv_intra=float(sn["rv_intra"]),
                has_valid_candidate=True,
                in_window=True,
                b1_min_put_slope=req.b1_min_put_slope,
                b2_min_put_slope=req.b2_min_put_slope,
                b2_max_vix=req.b2_max_vix,
                b3_max_smile=req.b3_max_smile_bfly,
                b3_max_rv=req.b3_max_rv_intra,
            )
            if not ok:
                continue

            opt_c = str(cand["option_type"])[0]
            pay_pts = _payoff_bwb_pts(
                float(cand["long_inner_strike"]),
                float(cand["short_center_strike"]),
                float(cand["long_outer_strike"]),
                opt_c,
                settle,
            )
            mid_pnl = (pay_pts - float(cand["net_debit_mid"])) * 100.0
            comb_sp = float(sn["comb_spread_pts"])
            cob_pnl = mid_pnl - min(0.10 * comb_sp, 0.15) * 100.0 - ent_fee
            harsh_pnl = mid_pnl - (0.50 * comb_sp) * 100.0 - ent_fee
            rk = float(cand["max_risk_contract"])
            roi = (cob_pnl / rk * 100.0) if rk > 0 else 0.0

            trades.append(
                BwbTradeRecord(
                    date=d_str,
                    tranche=tid,
                    tranche_label=str(cand["tranche_label"]),
                    entry_time_cst=str(cand["entry_time_cst"]),
                    option_type=cand["option_type"],
                    spot_entry=round(float(sn["spot"]), 2),
                    settle_spot=round(settle, 2),
                    move_pts=round(settle - float(sn["spot"]), 2),
                    vix=round(float(sn["vix"]), 2),
                    dvix_am=round(float(sn["dvix_am"]), 2),
                    put_skew_slope=round(float(sn["put_skew_slope"]), 2),
                    smile_bfly=round(float(sn["smile_bfly"]), 2),
                    rv_intra=round(float(sn["rv_intra"]), 2),
                    long_inner_strike=float(cand["long_inner_strike"]),
                    short_center_strike=float(cand["short_center_strike"]),
                    long_outer_strike=float(cand["long_outer_strike"]),
                    net_debit_usd=round(float(cand["net_debit_mid"]) * 100.0, 2),
                    max_risk_contract=round(rk, 2),
                    max_reward_contract=round(float(cand["max_reward_contract"]), 2),
                    mid_pnl=round(mid_pnl, 2),
                    cob_pnl=round(cob_pnl, 2),
                    harsh_pnl=round(harsh_pnl, 2),
                    roi_cob_pct=round(roi, 2),
                    win=cob_pnl > 0.0,
                )
            )

    pf_c, t_c, dd_c = _calc_stats([t.cob_pnl for t in trades])
    pf_h, t_h, dd_h = _calc_stats([t.harsh_pnl for t in trades])
    wins = sum(1 for t in trades if t.cob_pnl > 0.0)
    tot_mid = sum(t.mid_pnl for t in trades)
    tot_cob = sum(t.cob_pnl for t in trades)
    tot_h = sum(t.harsh_pnl for t in trades)
    tot_rk = sum(t.max_risk_contract for t in trades)

    def _tr_stats(tid: BwbTrancheId) -> tuple[int, float, float]:
        sub = [t for t in trades if t.tranche == tid]
        if not sub:
            return 0, 0.0, 0.0
        w = sum(1 for t in sub if t.cob_pnl > 0.0)
        return len(sub), round(sum(t.cob_pnl for t in sub), 2), round(w / len(sub) * 100.0, 1)

    b1_n, b1_p, b1_w = _tr_stats("B1_0900_PUT_BWB")
    b2_n, b2_p, b2_w = _tr_stats("B2_1200_PUT_BWB_25D")
    b3_n, b3_p, b3_w = _tr_stats("B3_1300_CALL_BWB")

    by_y: dict[str, list[BwbTradeRecord]] = defaultdict(list)
    by_m: dict[str, list[BwbTradeRecord]] = defaultdict(list)
    for t in trades:
        by_y[t.date[:4]].append(t)
        by_m[t.date[:7]].append(t)

    def _agg(bucket: dict[str, list[BwbTradeRecord]]) -> list[Last30mPeriodPnl]:
        return [
            Last30mPeriodPnl(
                period=k,
                trades=len(items),
                wins=sum(1 for x in items if x.cob_pnl > 0.0),
                limit_pnl=round(sum(x.cob_pnl for x in items), 2),
                natural_pnl=round(sum(x.harsh_pnl for x in items), 2),
            )
            for k, items in sorted(bucket.items())
        ]

    eq: list[Last30mEquityPoint] = []
    cc = ch = 0.0
    for t in trades:
        cc += t.cob_pnl
        ch += t.harsh_pnl
        eq.append(Last30mEquityPoint(date=t.date, daily_limit_pnl=round(t.cob_pnl, 2), cumulative_limit_pnl=round(cc, 2), cumulative_natural_pnl=round(ch, 2)))

    summary = BwbBacktestSummary(
        total_sessions_scanned=len(selected),
        total_trades=len(trades),
        b1_trades=b1_n,
        b2_trades=b2_n,
        b3_trades=b3_n,
        wins=wins,
        losses=len(trades) - wins,
        win_rate_pct=round(wins / len(trades) * 100.0, 1) if trades else 0.0,
        total_mid_pnl=round(tot_mid, 2),
        total_cob_pnl=round(tot_cob, 2),
        total_harsh_pnl=round(tot_h, 2),
        avg_cob_pnl=round(tot_cob / len(trades), 2) if trades else 0.0,
        avg_max_risk=round(tot_rk / len(trades), 2) if trades else 0.0,
        roi_cob_pct=round(tot_cob / tot_rk * 100.0, 2) if tot_rk > 0 else 0.0,
        profit_factor_cob=pf_c,
        profit_factor_harsh=pf_h,
        t_stat_cob=t_c,
        t_stat_harsh=t_h,
        max_drawdown_cob=dd_c,
        max_drawdown_harsh=dd_h,
        b1_cob_pnl=b1_p,
        b1_win_rate_pct=b1_w,
        b2_cob_pnl=b2_p,
        b2_win_rate_pct=b2_w,
        b3_cob_pnl=b3_p,
        b3_win_rate_pct=b3_w,
    )

    return BwbBacktestResponse(
        ticker=ticker,
        start_date=start_d,
        end_date=end_d,
        tranche_mode=req.tranche_mode,
        available_start_date=avail_start,
        available_end_date=avail_end,
        summary=summary,
        yearly_pnl=_agg(by_y),
        monthly_pnl=_agg(by_m),
        equity_curve=eq,
        trades=trades,
    )


def run_bwb_simulation(req: BwbSimRequest, cache_dir: Path) -> BwbSimResponse:
    """Single-day minute-by-minute simulation (08:45–15:00 CST) across all 3 Desk B-OPT-HOLD tranches."""
    ticker = req.ticker.strip().upper() or "SPX"
    avail = [d for d, _ in reversed(list_bwb_cached_dates(cache_dir, ticker))]
    folder = cache_dir / f"{ticker}_{req.date}_1m"
    bars_p = folder / "bars.parquet"
    chains_p = folder / "chains.parquet"
    if not bars_p.exists() or not chains_p.exists():
        raise FileNotFoundError(f"No cached 1-minute data found for {ticker} on {req.date}.")

    b_df = pl.read_parquet(bars_p).sort("bar_epoch")
    c_df = pl.read_parquet(chains_p)
    exps = sorted(str(e) for e in c_df["expiration"].unique().to_list() if e is not None)
    exp0 = exps[0] if exps else req.date

    c0_df = c_df.filter(pl.col("expiration") == exp0)
    chain_by_ep: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]] = {}
    cols = ["bar_epoch", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "iv", "open_interest"]
    for ep, k, r, b, a, m, dl, gm, iv, oi in c0_df.select(cols).iter_rows():
        chain_by_ep.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
            float(b or 0.0), float(a or 0.0), float(m or 0.0),
            float(dl or 0.0), float(gm or 0.0), float(iv or 0.0), float(oi or 0.0),
        )

    allowed: set[BwbTrancheId] = (
        {"B1_0900_PUT_BWB"} if req.tranche_mode == "B1_ONLY" else
        {"B2_1200_PUT_BWB_25D"} if req.tranche_mode == "B2_ONLY" else
        {"B3_1300_CALL_BWB"} if req.tranche_mode == "B3_ONLY" else
        {"B1_0900_PUT_BWB", "B2_1200_PUT_BWB_25D", "B3_1300_CALL_BWB"}
    )
    hm_to_tid: dict[tuple[int, int], BwbTrancheId] = {
        (9, 0): "B1_0900_PUT_BWB",
        (12, 0): "B2_1200_PUT_BWB_25D",
        (13, 0): "B3_1300_CALL_BWB",
    }

    open_px = float(b_df["open"][0])
    open_vix = float(b_df["vix"][0] or 0.0)
    settle_spot = float(b_df["close"][-1])
    closes: list[float] = []
    positions: dict[BwbTrancheId, BwbSimPosition] = {}
    spreads: dict[BwbTrancheId, float] = {}
    frames: list[BwbSimFrame] = []
    ent_fee = 4.0 * DEFAULT_FEE_PER_LEG

    for i_row, row in enumerate(b_df.iter_rows(named=True)):
        ep = int(row["bar_epoch"])
        px = float(row["close"])
        closes.append(px)
        dt_utc = datetime.fromtimestamp(ep, tz=timezone.utc)
        dt_cst = dt_utc.astimezone(CENTRAL_TZ)
        hm = (dt_cst.hour, dt_cst.minute)
        if dt_cst.hour < 8 or (dt_cst.hour == 8 and dt_cst.minute < 45):
            continue

        r1m = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes)) if closes[i - 1] > 0]
        rv_intra = float(np.std(r1m, ddof=1) * math.sqrt(252.0 * 390.0) * 100.0) if len(r1m) > 5 else 15.0
        vix = float(row["vix"] or 0.0)
        dvix = vix - open_vix
        c0 = chain_by_ep.get(ep, {})
        vm = _compute_vol_metrics(c0, px)
        note: Optional[str] = None

        # Entry check at exact tranche clock minute
        tid = hm_to_tid.get(hm)
        if tid and tid in allowed and tid not in positions and c0:
            built = build_bwb_candidate(tid, px, exp0, c0, vm["k_25p"])
            if built:
                cand, comb_sp = built
                ok, _ = evaluate_bwb_tranche_gates(
                    tid,
                    spot=px,
                    open_price=open_px,
                    vix=vix,
                    dvix_am=dvix,
                    put_skew_slope=vm["put_skew_slope"],
                    smile_bfly=vm["smile_bfly"],
                    rv_intra=rv_intra,
                    has_valid_candidate=True,
                    in_window=True,
                )
                if ok:
                    spreads[tid] = comb_sp
                    positions[tid] = BwbSimPosition(
                        tranche=tid,
                        tranche_label=cand.tranche_label,
                        status="OPEN",
                        option_type=cand.option_type,
                        entry_time_cst=cand.entry_time_cst,
                        long_inner_strike=cand.long_inner_strike,
                        short_center_strike=cand.short_center_strike,
                        long_outer_strike=cand.long_outer_strike,
                        net_debit_usd=round(cand.net_debit_mid * 100.0, 2),
                        max_risk_contract=cand.max_risk_contract,
                        current_value_usd=round(cand.net_debit_mid * 100.0, 2),
                        unrealized_cob_pnl=-round(min(0.10 * comb_sp, 0.15) * 100.0 + ent_fee, 2),
                    )
                    note = f"OPEN {cand.tranche_label} · {_fk(cand.long_inner_strike)}/{_fk(cand.short_center_strike)}/{_fk(cand.long_outer_strike)}{cand.option_type[0]}"

        # Mark-to-market open positions (and cash settle on last bar)
        is_last = (i_row == len(b_df) - 1)
        for p_tid, pos in positions.items():
            if pos.status == "SETTLED":
                continue
            rt = pos.option_type[0]
            comb_sp = spreads.get(p_tid, 0.40)
            cob_cost = min(0.10 * comb_sp, 0.15) * 100.0 + ent_fee
            harsh_cost = (0.50 * comb_sp) * 100.0 + ent_fee
            if is_last:
                pay_usd = _payoff_bwb_pts(pos.long_inner_strike, pos.short_center_strike, pos.long_outer_strike, rt, settle_spot) * 100.0
                mid_pnl = pay_usd - pos.net_debit_usd
                pos.status = "SETTLED"
                pos.current_value_usd = round(pay_usd, 2)
                pos.unrealized_cob_pnl = round(mid_pnl - cob_cost, 2)
                pos.settled_cob_pnl = round(mid_pnl - cob_cost, 2)
                pos.settled_harsh_pnl = round(mid_pnl - harsh_cost, 2)
            elif c0:
                q_in = c0.get((pos.long_inner_strike, rt))
                q_mid = c0.get((pos.short_center_strike, rt))
                q_out = c0.get((pos.long_outer_strike, rt))
                if q_in and q_mid and q_out:
                    val_usd = (q_in[2] - 2.0 * q_mid[2] + q_out[2]) * 100.0
                    pos.current_value_usd = round(val_usd, 2)
                    pos.unrealized_cob_pnl = round((val_usd - pos.net_debit_usd) - cob_cost, 2)

        frames.append(
            BwbSimFrame(
                bar_index=len(frames),
                timestamp=dt_utc.isoformat(),
                time_cst=dt_cst.strftime("%H:%M:%S CST"),
                spot=round(px, 2),
                vix=round(vix, 2),
                dvix_am=round(dvix, 2),
                put_skew_slope=round(vm["put_skew_slope"], 2),
                smile_bfly=round(vm["smile_bfly"], 2),
                rv_intra=round(rv_intra, 2),
                positions=[p.model_copy(deep=True) for p in positions.values()],
                event_note=note,
            )
        )

    final_pos = [p.model_copy(deep=True) for p in positions.values()]
    tot_cob = round(sum(p.settled_cob_pnl or 0.0 for p in final_pos), 2)
    tot_harsh = round(sum(p.settled_harsh_pnl or 0.0 for p in final_pos), 2)

    return BwbSimResponse(
        ticker=ticker,
        date=req.date,
        source="THETADATA_CACHE",
        available_dates=avail,
        tranche_mode=req.tranche_mode,
        total_bars=len(frames),
        settle_spot=round(settle_spot, 2),
        total_settled_cob_pnl=tot_cob,
        total_settled_harsh_pnl=tot_harsh,
        final_positions=final_pos,
        frames=frames,
    )
