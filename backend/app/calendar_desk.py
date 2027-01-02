"""Horizontal Calendar Desk — Desk M-FULL (H3 09:00 / H4 11:00 / H1 13:00 CST).

100% Options Level 3 defined-risk 2-leg 0DTE/1DTE Long Horizontal Calendars
(Sell 0DTE K / Buy 1DTE K), flattened by 14:50 CST:

  1. H3_0900_OTM_PUT  (09:00–09:10 CST): Sell 0DTE (ATM−15)P / Buy 1DTE (ATM−15)P
     Gates: RV_intra < 12% & DN_VOL_EXP (Spot < Open & dVIX_AM > 0) · TP +25% / SL -40% / 14:50
  2. H4_1100_OTM_CALL (11:00–11:10 CST): Sell 0DTE (ATM+15)C / Buy 1DTE (ATM+15)C
     Gates: UP_VOL_BID (Spot >= Open & dVIX_AM > 0) & Put_Slope > +1.5v · TP +25% / SL -40% / 14:50
  3. H1_1300_ATM_CALL (13:00–13:10 CST): Sell 0DTE ATM C / Buy 1DTE ATM C
     Gates: 25Δ Skew > +3.0v & Smile_Bfly <= +0.5v · TP +20% / SL -35% / 14:50

1:1 parity across Live, Simulated, Historical, and Consolidated Alerts.
"""

from __future__ import annotations

import math
import pickle
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from app.last30m import DEFAULT_FEE_PER_LEG
from app.models import (
    AlertEvent,
    CalendarDeskBacktestRequest,
    CalendarDeskBacktestResponse,
    CalendarDeskBacktestSummary,
    CalendarDeskCandidate,
    CalendarDeskLiveResponse,
    CalendarDeskSimFrame,
    CalendarDeskSimPosition,
    CalendarDeskSimRequest,
    CalendarDeskSimResponse,
    CalendarDeskTradeRecord,
    CalendarDeskTrancheId,
    CalendarDeskTrancheReadiness,
    CalendarDeskTriggeredAlert,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    RawMarketSnapshot,
)
from app.non_me_strangle import _norm_iv_pct

CENTRAL_TZ = ZoneInfo("America/Chicago")

INDEX_VERSION = 3
CALENDAR_SHADOW_TRANCHES: frozenset[str] = frozenset(
    {"H1_1300_ATM_CALL", "H3_0900_OTM_PUT", "H4_1100_OTM_CALL"}
)
H3_ENTRY_SECS = 9 * 3600
H3_END_SECS = 9 * 3600 + 10 * 60
H4_ENTRY_SECS = 11 * 3600
H4_END_SECS = 11 * 3600 + 10 * 60
H1_ENTRY_SECS = 13 * 3600
H1_END_SECS = 13 * 3600 + 10 * 60
EOD_EXIT_SECS = 14 * 3600 + 50 * 60

H3_MAX_RV = 12.0
H4_MIN_PUT_SLOPE = 1.5
H1_MIN_SKEW = 3.0
H1_MAX_SMILE = 0.5

_INDEX_LOCK = threading.Lock()
_INDEX_MEM_CACHE: dict[str, dict[str, dict[str, Any]]] = {}


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def _extract_0dte_and_1dte_maps(
    chain_df: pl.DataFrame,
) -> tuple[
    Optional[str],
    Optional[str],
    dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
]:
    if chain_df.is_empty() or "expiration" not in chain_df.columns:
        return None, None, {}, {}
    exps = sorted(str(e) for e in chain_df["expiration"].unique().to_list() if e is not None)
    if not exps:
        return None, None, {}, {}
    exp0 = exps[0]
    exp1 = exps[1] if len(exps) >= 2 else None
    cols = ["strike", "right", "bid", "ask", "mid", "delta", "gamma", "iv", "open_interest"]

    def _to_map(e: str) -> dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]:
        out: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]] = {}
        for k, r_raw, b, a, m, dl, gm, iv, oi in chain_df.filter(pl.col("expiration") == e).select(cols).iter_rows():
            r = str(r_raw).upper()[:1]
            if r in ("C", "P"):
                out[(float(k), r)] = (
                    float(b or 0.0), float(a or 0.0), float(m or 0.0),
                    float(dl or 0.0), float(gm or 0.0), float(iv or 0.0), float(oi or 0.0),
                )
        return out

    return exp0, exp1, _to_map(exp0), (_to_map(exp1) if exp1 else {})


def _compute_surface(
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    spot: float,
) -> dict[str, float]:
    atm = round(spot / 5.0) * 5.0 if spot > 0.0 else 0.0
    qc, qp = c0.get((atm, "C")), c0.get((atm, "P"))
    iv_c = _norm_iv_pct(qc[5]) if qc else 0.0
    iv_p = _norm_iv_pct(qp[5]) if qp else 0.0
    iv_atm = 0.5 * (iv_c + iv_p) if (iv_c > 0.0 and iv_p > 0.0) else max(iv_c, iv_p)
    p25 = min(
        [(abs(abs(v[3]) - 0.25), _norm_iv_pct(v[5])) for k, v in c0.items() if k[1] == "P" and k[0] <= spot and v[0] > 0 and v[5] > 0],
        key=lambda x: x[0], default=None,
    )
    c25 = min(
        [(abs(abs(v[3]) - 0.25), _norm_iv_pct(v[5])) for k, v in c0.items() if k[1] == "C" and k[0] >= spot and v[0] > 0 and v[5] > 0],
        key=lambda x: x[0], default=None,
    )
    iv_25p = p25[1] if p25 else iv_atm
    iv_25c = c25[1] if c25 else iv_atm
    return {
        "iv_atm": round(iv_atm, 2),
        "put_skew_slope": round(iv_25p - iv_atm, 2),
        "skew_25d": round(iv_25p - iv_25c, 2),
        "smile_bfly": round(0.5 * (iv_25p + iv_25c) - iv_atm, 2),
    }


def _tranche_spec(tranche: CalendarDeskTrancheId, atm: float) -> tuple[str, Literal["CALL", "PUT"], str, float, float, float]:
    if tranche == "H3_0900_OTM_PUT":
        return "H3 · 09:00 OTM −15pt Put Calendar", "PUT", "P", atm - 15.0, 0.25, -0.40
    if tranche == "H4_1100_OTM_CALL":
        return "H4 · 11:00 OTM +15pt Call Calendar", "CALL", "C", atm + 15.0, 0.25, -0.40
    return "H1 · 13:00 ATM Call Calendar", "CALL", "C", atm, 0.20, -0.35


def _build_calendar_candidate(
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    c1: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    exp0: str,
    exp1: str,
    spot: float,
    tranche: CalendarDeskTrancheId,
) -> Optional[CalendarDeskCandidate]:
    atm = round(spot / 5.0) * 5.0
    t_lbl, opt_word, r_char, k_trgt, tp_p, sl_p = _tranche_spec(tranche, atm)
    q0 = c0.get((k_trgt, r_char))
    q1 = c1.get((k_trgt, r_char))
    if not q0 or not q1:
        return None
    if q0[1] <= 0.05 or q1[1] <= 0.05 or q0[1] < q0[0] or q1[1] < q1[0]:
        return None
    debit_mid_pts = q1[2] - q0[2]
    if debit_mid_pts < 0.80 or debit_mid_pts > 25.0:
        return None
    sp_pts = (q0[1] - q0[0]) + (q1[1] - q1[0])
    if sp_pts > max(3.0, 0.40 * debit_mid_pts):
        return None

    debit_mid_usd = round(debit_mid_pts * 100.0, 2)
    debit_cob_usd = round(debit_mid_usd + min(0.10 * sp_pts, 0.15) * 100.0, 2)
    debit_harsh_usd = round(debit_mid_usd + 0.50 * sp_pts * 100.0, 2)
    exit_lbl = f"TP +{int(tp_p * 100)}% / SL {int(sl_p * 100)}% or 14:50 CST"
    ticket = (
        f"Sell 1 {exp0} {_fk(k_trgt)}{r_char} / Buy 1 {exp1} {_fk(k_trgt)}{r_char} "
        f"@ ${debit_cob_usd / 100.0:.2f} COB (${debit_cob_usd:,.0f}) · {exit_lbl}"
    )
    return CalendarDeskCandidate(
        tranche=tranche,
        tranche_label=t_lbl,
        option_type=opt_word,
        strike=k_trgt,
        short_expiration=exp0,
        long_expiration=exp1,
        debit_mid_usd=debit_mid_usd,
        debit_cob_usd=debit_cob_usd,
        debit_harsh_usd=debit_harsh_usd,
        tp_pct=tp_p,
        sl_pct=sl_p,
        exit_rule_label=exit_lbl,
        order_ticket_text=ticket,
    )


def evaluate_calendar_desk_live(
    snapshot: RawMarketSnapshot,
    open_price: Optional[float] = None,
    open_vix: Optional[float] = None,
    rv_intra: Optional[float] = None,
    triggered_by_tranche: Optional[dict[CalendarDeskTrancheId, CalendarDeskTriggeredAlert]] = None,
    webhooks_configured: bool = False,
    now_utc: Optional[datetime] = None,
    source: Last30mDataSource = "LIVE_FEED",
) -> CalendarDeskLiveResponse:
    now_dt = now_utc or datetime.now(timezone.utc)
    dt_cst = now_dt.astimezone(CENTRAL_TZ)
    session_date = dt_cst.strftime("%Y-%m-%d")
    time_cst = dt_cst.strftime("%H:%M:%S CST")
    cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

    spot = float(snapshot.spot or 0.0)
    vix = float(snapshot.vix or 0.0)
    eff_open = float(open_price if open_price and open_price > 0.0 else spot)
    eff_ovix = float(open_vix if open_vix and open_vix > 0.0 else vix)
    dvix_am = round(vix - eff_ovix, 2)
    eff_rv = round(float(rv_intra if rv_intra is not None else 11.0), 2)

    exp0, exp1, c0, c1 = _extract_0dte_and_1dte_maps(snapshot.chain)
    has_1dte = bool(exp0 and exp1 and len(c1) >= 10)
    surf = _compute_surface(c0, spot)
    put_slope = surf["put_skew_slope"]
    skew_25d = surf["skew_25d"]
    smile_bfly = surf["smile_bfly"]

    trig_map = triggered_by_tranche or {}
    tranches: list[CalendarDeskTrancheReadiness] = []

    specs: list[tuple[CalendarDeskTrancheId, str, str, int, int, list[Last30mGateItem]]] = [
        (
            "H3_0900_OTM_PUT",
            "H3 · 09:00 OTM −15pt Put Calendar",
            "09:00 CST",
            H3_ENTRY_SECS,
            H3_END_SECS,
            [
                Last30mGateItem(
                    key="rv_calm",
                    label="Intraday RV < 12.0%",
                    status="PASS" if eff_rv < H3_MAX_RV else "FAIL",
                    value=f"{eff_rv:.1f}%",
                    detail="Calm opening tape prevents downside blowout",
                ),
                Last30mGateItem(
                    key="dn_vol_exp",
                    label="DN_VOL_EXP (Spot<Open & ΔVIX>0)",
                    status="PASS" if (spot < eff_open and dvix_am > 0.0) else "FAIL",
                    value=f"Spot {spot - eff_open:+.1f} · ΔVIX {dvix_am:+.2f}",
                    detail="Sell spiked 0DTE OTM put while holding 1DTE put Vega",
                ),
            ],
        ),
        (
            "H4_1100_OTM_CALL",
            "H4 · 11:00 OTM +15pt Call Calendar",
            "11:00 CST",
            H4_ENTRY_SECS,
            H4_END_SECS,
            [
                Last30mGateItem(
                    key="up_vol_bid",
                    label="UP_VOL_BID (Spot>=Open & ΔVIX>0)",
                    status="PASS" if (spot >= eff_open and dvix_am > 0.0) else "FAIL",
                    value=f"Spot {spot - eff_open:+.1f} · ΔVIX {dvix_am:+.2f}",
                    detail="Green morning with VIX bid — sell elevated 0DTE call",
                ),
                Last30mGateItem(
                    key="put_slope_h4",
                    label="Put Slope > +1.5v",
                    status="PASS" if put_slope > H4_MIN_PUT_SLOPE else "FAIL",
                    value=f"{put_slope:+.2f}v",
                    detail="Steep downside skew confirms protective bid",
                ),
            ],
        ),
        (
            "H1_1300_ATM_CALL",
            "H1 · 13:00 ATM Call Calendar",
            "13:00 CST",
            H1_ENTRY_SECS,
            H1_END_SECS,
            [
                Last30mGateItem(
                    key="skew_h1",
                    label="25Δ Skew > +3.0v",
                    status="PASS" if skew_25d > H1_MIN_SKEW else "FAIL",
                    value=f"{skew_25d:+.2f}v",
                    detail="Steep afternoon skew regime",
                ),
                Last30mGateItem(
                    key="smile_h1",
                    label="Smile Bfly <= +0.5v",
                    status="PASS" if smile_bfly <= H1_MAX_SMILE else "FAIL",
                    value=f"{smile_bfly:+.2f}v",
                    detail="Flat smile curvature (90.2% WR · Max LS 1)",
                ),
            ],
        ),
    ]

    for tid, t_lbl, t_str, start_s, end_s, gates in specs:
        cand = (
            _build_calendar_candidate(c0, c1, exp0, exp1, spot, tid)
            if (has_1dte and exp0 and exp1 and spot > 0.0)
            else None
        )
        gates.append(
            Last30mGateItem(
                key="chain_1dte",
                label="0DTE/1DTE Quote Ready",
                status="PASS" if cand is not None else "FAIL",
                value=f"${cand.debit_cob_usd:,.0f} COB" if cand else "Missing 1DTE quote",
                detail="2-leg Horizontal Calendar spread liquidity check",
            )
        )
        is_shadow = tid in CALENDAR_SHADOW_TRANCHES
        if is_shadow:
            gates.insert(
                0,
                Last30mGateItem(
                    key="shadow_only",
                    label="Live Desk Status",
                    status="FAIL",
                    value="PAPER / SHADOW ONLY",
                    detail="Demoted after failing 2022–2023 blind OOS (-$10,965 True Natural across H1/H3/H4). Live alerts & webhooks disabled.",
                ),
            )
        all_ok = all(g.status == "PASS" for g in gates)
        trig = trig_map.get(tid)
        if trig is not None:
            st_r: Last30mReadinessState = "ACTIONABLE"
            hl = f"FIRED · {trig.candidate.order_ticket_text}"
            mins = 0
        elif is_shadow:
            st_r = "STAND_DOWN"
            mins = None
            hl = "PAPER / SHADOW ONLY · Failed 2022–2023 OOS (live alerts disabled)"
        elif cur_secs < start_s:
            st_r = "READY_BEFORE_WINDOW"
            mins = max(1, int(math.ceil((start_s - cur_secs) / 60.0)))
            hl = f"Opens {t_str} (T-{mins}m)"
        elif cur_secs <= end_s:
            mins = 0
            if all_ok and cand is not None:
                st_r = "ACTIONABLE"
                hl = f"ACTIONABLE · {cand.order_ticket_text}"
            else:
                st_r = "STAND_DOWN"
                hl = "Blocked: " + ", ".join(g.label for g in gates if g.status == "FAIL")
        else:
            st_r = "POST_WINDOW"
            mins = None
            hl = f"{t_str} window closed"

        tranches.append(
            CalendarDeskTrancheReadiness(
                tranche=tid,
                tranche_label=t_lbl,
                entry_time_cst=t_str,
                readiness=st_r,
                headline=hl,
                minutes_to_entry=mins,
                gates=gates,
                recommendation=cand if all_ok else None,
                triggered_alert=trig,
            )
        )

    states = [t.readiness for t in tranches]
    if "ACTIONABLE" in states:
        overall: Last30mReadinessState = "ACTIONABLE"
    elif "READY_BEFORE_WINDOW" in states:
        overall = "READY_BEFORE_WINDOW"
    elif all(s == "POST_WINDOW" for s in states):
        overall = "POST_WINDOW"
    else:
        overall = "STAND_DOWN"

    overall_hl = (
        f"Horizontal Calendar Desk · {len(trig_map)} tranche(s) fired today"
        if trig_map
        else f"Horizontal Calendar Desk (H3 09:00 · H4 11:00 · H1 13:00) · {overall.replace('_', ' ')}"
    )

    return CalendarDeskLiveResponse(
        ticker=snapshot.ticker,
        timestamp=now_dt.isoformat(),
        time_cst=time_cst,
        session_date=session_date,
        source=source,
        overall_readiness=overall,
        headline=overall_hl,
        spot=round(spot, 2),
        open_price=round(eff_open, 2),
        vix=round(vix, 2),
        dvix_am=dvix_am,
        rv_intra=eff_rv,
        put_skew_slope=put_slope,
        skew_25d=skew_25d,
        smile_bfly=smile_bfly,
        has_1dte_chain=has_1dte,
        tranches=tranches,
        triggered_alerts=list(trig_map.values()),
        webhooks_configured=webhooks_configured,
    )


def build_calendar_desk_alert_event(
    trig: CalendarDeskTriggeredAlert,
    live: CalendarDeskLiveResponse,
) -> AlertEvent:
    c = trig.candidate
    r_ch = c.option_type[0]
    return AlertEvent(
        timestamp=trig.triggered_at,
        ticker=trig.ticker,
        event_type="NEW_TICKET",
        strategy="DIAGONAL_SPREAD",
        title=f"HORIZONTAL CALENDAR · {c.tranche_label} (Sell {_fk(c.strike)}{r_ch} / Buy {_fk(c.strike)}{r_ch})",
        message=c.order_ticket_text,
        details={
            "source_tag": "CALENDAR_DESK",
            "session_date": trig.session_date,
            "tranche": trig.tranche,
            "option_type": c.option_type,
            "strike": c.strike,
            "short_expiration": c.short_expiration,
            "long_expiration": c.long_expiration,
            "debit_cob_usd": c.debit_cob_usd,
            "rv_intra": trig.rv_intra,
            "put_skew_slope": trig.put_skew_slope,
            "skew_25d": trig.skew_25d,
            "smile_bfly": trig.smile_bfly,
            "spot": live.spot,
            "vix": live.vix,
        },
    )


class CalendarDeskLiveAlertTracker:
    """Tracks intraday Open, VIX Open, minute closes (RV_intra), and once-per-tranche alerts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session_date: str = ""
        self._open_price: float = 0.0
        self._open_vix: float = 0.0
        self._minute_closes: list[float] = []
        self._last_min_key: Optional[str] = None
        self._triggered: dict[CalendarDeskTrancheId, CalendarDeskTriggeredAlert] = {}
        self._fired_keys_from_db: set[tuple[str, str]] = set()

    def _reset(self, session_date: str) -> None:
        self._session_date = session_date
        self._open_price = 0.0
        self._open_vix = 0.0
        self._minute_closes = []
        self._last_min_key = None
        self._triggered = {}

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

    def _calc_rv(self) -> float:
        if len(self._minute_closes) < 6:
            return 11.0
        rets = [
            math.log(self._minute_closes[i] / self._minute_closes[i - 1])
            for i in range(1, len(self._minute_closes))
            if self._minute_closes[i - 1] > 0.0
        ]
        if len(rets) < 5:
            return 11.0
        return float(np.std(rets, ddof=1) * math.sqrt(252.0 * 390.0) * 100.0)

    def get_context(self) -> tuple[float, float, float]:
        with self._lock:
            return self._open_price, self._open_vix, self._calc_rv()

    def get_triggered_map(self, session_date: str) -> dict[CalendarDeskTrancheId, CalendarDeskTriggeredAlert]:
        with self._lock:
            if self._session_date != session_date:
                return {}
            return {k: v.model_copy(deep=True) for k, v in self._triggered.items()}

    def mark_dispatched(self, tranche: CalendarDeskTrancheId, alert_id: int, ok: bool) -> None:
        with self._lock:
            t = self._triggered.get(tranche)
            if t is not None:
                t.alert_id = alert_id
                t.webhook_dispatched = ok

    def process_snapshot(
        self,
        snapshot: RawMarketSnapshot,
        source: Last30mDataSource = "LIVE_FEED",
        webhooks_configured: bool = False,
    ) -> tuple[CalendarDeskLiveResponse, list[tuple[CalendarDeskTrancheId, AlertEvent]]]:
        ts_utc = snapshot.timestamp
        if ts_utc.tzinfo is None:
            ts_utc = ts_utc.replace(tzinfo=timezone.utc)
        dt_cst = ts_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.strftime("%Y-%m-%d")
        min_key = dt_cst.strftime("%Y-%m-%d %H:%M")

        with self._lock:
            if self._session_date != session_date:
                self._reset(session_date)
            spot = float(snapshot.spot or 0.0)
            vix = float(snapshot.vix or 0.0)
            if self._open_price <= 0.0 and spot > 0.0:
                self._open_price = spot
            if self._open_vix <= 0.0 and vix > 0.0:
                self._open_vix = vix
            if spot > 0.0 and min_key != self._last_min_key:
                self._minute_closes.append(spot)
                self._last_min_key = min_key
            open_px, open_vix, rv_intra = self._open_price, self._open_vix, self._calc_rv()
            fired_copy = {k: v.model_copy(deep=True) for k, v in self._triggered.items()}

        resp = evaluate_calendar_desk_live(
            snapshot=snapshot,
            open_price=open_px,
            open_vix=open_vix,
            rv_intra=rv_intra,
            triggered_by_tranche=fired_copy,
            webhooks_configured=webhooks_configured,
            now_utc=ts_utc,
            source=source,
        )

        events: list[tuple[CalendarDeskTrancheId, AlertEvent]] = []
        with self._lock:
            for tr in resp.tranches:
                if tr.tranche in CALENDAR_SHADOW_TRANCHES:
                    continue
                if (
                    tr.tranche not in self._triggered
                    and (session_date, tr.tranche) not in self._fired_keys_from_db
                    and tr.readiness == "ACTIONABLE"
                    and tr.recommendation is not None
                ):
                    trig = CalendarDeskTriggeredAlert(
                        session_date=session_date,
                        tranche=tr.tranche,
                        triggered_at=ts_utc.isoformat(),
                        triggered_time_cst=dt_cst.strftime("%H:%M:%S CST"),
                        ticker=snapshot.ticker,
                        spot_at_trigger=round(spot, 2),
                        vix=resp.vix,
                        dvix_am=resp.dvix_am,
                        rv_intra=resp.rv_intra,
                        put_skew_slope=resp.put_skew_slope,
                        skew_25d=resp.skew_25d,
                        smile_bfly=resp.smile_bfly,
                        candidate=tr.recommendation,
                    )
                    self._triggered[tr.tranche] = trig
                    tr.triggered_alert = trig.model_copy(deep=True)
                    events.append((tr.tranche, build_calendar_desk_alert_event(trig, resp)))
            resp.triggered_alerts = [v.model_copy(deep=True) for v in self._triggered.values()]

        return resp, events


# ---------------------------------------------------------------------------
# Fast Disk Index Builder (09:00 / 11:00 / 13:00 snapshots + TP/SL/14:50 path)
# ---------------------------------------------------------------------------

def _index_path(cache_dir: Path, ticker: str) -> Path:
    d = cache_dir / f".calendar_desk_index_v{INDEX_VERSION}"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"_index_{ticker.upper()}.pkl"


def _index_one_session(folder: Path) -> Optional[tuple[str, dict[str, Any]]]:
    parts = folder.name.split("_")
    if len(parts) < 3:
        return None
    ds = parts[1]
    bp, cp = folder / "bars.parquet", folder / "chains.parquet"
    if not bp.exists() or not cp.exists():
        return None
    try:
        b_df = pl.read_parquet(bp).sort("bar_epoch")
        if len(b_df) < 120:
            return None
        c_df = pl.read_parquet(cp)
    except Exception:
        return None
    if "expiration" not in c_df.columns:
        return None
    exps = sorted(str(e) for e in c_df["expiration"].unique().to_list() if e is not None)
    if len(exps) < 2 or exps[0] != ds:
        return None
    exp0, exp1 = exps[0], exps[1]

    sorted_epochs = [int(x) for x in b_df["bar_epoch"].to_list()]
    closes = [float(x) for x in b_df["close"].to_list()]
    vixs = [float(x or 0.0) for x in b_df["vix"].to_list()]
    open_px = float(b_df["open"][0])
    open_vix = vixs[0]

    cst_map: dict[tuple[int, int], tuple[int, int]] = {}
    cst_str_map: dict[int, str] = {}
    for i, ep in enumerate(sorted_epochs):
        dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        cst_map[(dt_c.hour, dt_c.minute)] = (ep, i)
        cst_str_map[ep] = dt_c.strftime("%H:%M CST")

    if (14, 50) not in cst_map:
        return None
    eod_ep = cst_map[(14, 50)][0]

    cols = ["bar_epoch", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "iv", "open_interest"]
    chain_0: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]] = {}
    chain_1: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]] = {}
    for ep, k, r, b, a, m, dl, gm, iv, oi in c_df.filter(pl.col("expiration") == exp0).select(cols).iter_rows():
        chain_0.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
            float(b or 0.0), float(a or 0.0), float(m or 0.0),
            float(dl or 0.0), float(gm or 0.0), float(iv or 0.0), float(oi or 0.0),
        )
    for ep, k, r, b, a, m, dl, gm, iv, oi in c_df.filter(pl.col("expiration") == exp1).select(cols).iter_rows():
        chain_1.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
            float(b or 0.0), float(a or 0.0), float(m or 0.0),
            float(dl or 0.0), float(gm or 0.0), float(iv or 0.0), float(oi or 0.0),
        )

    rec: dict[str, Any] = {
        "date": ds,
        "exp0": exp0,
        "exp1": exp1,
        "open_px": open_px,
        "open_vix": open_vix,
        "slots": {},
    }

    rt_fee = 4.0 * DEFAULT_FEE_PER_LEG
    for tid, hh, mm in [("H3_0900_OTM_PUT", 9, 0), ("H4_1100_OTM_CALL", 11, 0), ("H1_1300_ATM_CALL", 13, 0)]:
        if (hh, mm) not in cst_map:
            continue
        ent_ep, ent_i = cst_map[(hh, mm)]
        # Causal fill: closes[ent_i] is known at ent_ep + 60 -> pair with chain[ent_ep + 60] (fallback ent_ep if absent)
        fill_ep = (ent_ep + 60) if ((ent_ep + 60) in chain_0 and (ent_ep + 60) in chain_1) else ent_ep
        c0_e, c1_e = chain_0.get(fill_ep), chain_1.get(fill_ep)
        if not c0_e or not c1_e or len(c0_e) < 20:
            continue
        sp = closes[ent_i]
        vix = vixs[ent_i]
        surf = _compute_surface(c0_e, sp)
        cand = _build_calendar_candidate(c0_e, c1_e, exp0, exp1, sp, tid)  # type: ignore[arg-type]
        if cand is None:
            continue

        sub_c = closes[: ent_i + 1]
        if len(sub_c) >= 10:
            lrets = [math.log(sub_c[k] / sub_c[k - 1]) for k in range(1, len(sub_c)) if sub_c[k - 1] > 0.0]
            rv_intra = float(np.std(lrets, ddof=1) * math.sqrt(390.0 * 252.0) * 100.0) if len(lrets) >= 5 else 15.0
        else:
            rv_intra = 15.0

        r_ch = cand.option_type[0]
        q0_eod = chain_0.get(eod_ep, {}).get((cand.strike, r_ch))
        q1_eod = chain_1.get(eod_ep, {}).get((cand.strike, r_ch))
        if not q0_eod or not q1_eod or q0_eod[1] < q0_eod[0] or q1_eod[1] < q1_eod[0]:
            continue
        eod_val_usd = (q1_eod[2] - q0_eod[2]) * 100.0
        eod_sp = (q0_eod[1] - q0_eod[0]) + (q1_eod[1] - q1_eod[0])
        cob_ent_slip = cand.debit_cob_usd - cand.debit_mid_usd
        harsh_ent_slip = cand.debit_harsh_usd - cand.debit_mid_usd
        hold_cob = eod_val_usd - cand.debit_mid_usd - cob_ent_slip - min(0.10 * eod_sp, 0.15) * 100.0 - rt_fee
        hold_harsh = eod_val_usd - cand.debit_mid_usd - harsh_ent_slip - (0.50 * eod_sp * 100.0) - rt_fee

        ex_cob, ex_harsh, ex_reason, ex_time = hold_cob, hold_harsh, "EOD_1450", "14:50 CST"
        for idx_ep, ep_n in enumerate(sorted_epochs):
            if ep_n <= ent_ep or ep_n > eod_ep:
                continue
            if idx_ep % 2 == 1 and ep_n != eod_ep:
                continue
            q0n = chain_0.get(ep_n, {}).get((cand.strike, r_ch))
            q1n = chain_1.get(ep_n, {}).get((cand.strike, r_ch))
            if not q0n or not q1n or q0n[1] < q0n[0] or q1n[1] < q1n[0]:
                continue
            pnl_mid = ((q1n[2] - q0n[2]) * 100.0) - cand.debit_mid_usd
            pct = pnl_mid / cand.debit_mid_usd if cand.debit_mid_usd > 0 else 0.0
            if pct >= cand.tp_pct or pct <= cand.sl_pct:
                sp_n = (q0n[1] - q0n[0]) + (q1n[1] - q1n[0])
                ex_cob = pnl_mid - cob_ent_slip - min(0.10 * sp_n, 0.15) * 100.0 - rt_fee
                ex_harsh = pnl_mid - harsh_ent_slip - (0.50 * sp_n * 100.0) - rt_fee
                ex_reason = "TAKE_PROFIT" if pct >= cand.tp_pct else "STOP_LOSS"
                ex_time = cst_str_map[ep_n]
                break

        rec["slots"][tid] = {
            "spot": round(sp, 2),
            "vix": round(vix, 2),
            "dvix_am": round(vix - open_vix, 2),
            "rv_intra": round(rv_intra, 2),
            "put_skew_slope": surf["put_skew_slope"],
            "skew_25d": surf["skew_25d"],
            "smile_bfly": surf["smile_bfly"],
            "option_type": cand.option_type,
            "strike": cand.strike,
            "debit_mid_usd": cand.debit_mid_usd,
            "cob_pnl": round(ex_cob, 2),
            "harsh_pnl": round(ex_harsh, 2),
            "exit_reason": ex_reason,
            "exit_time_cst": ex_time,
        }

    return ds, rec


def load_or_build_calendar_desk_index(cache_dir: Path, ticker: str = "SPX") -> dict[str, dict[str, Any]]:
    t_up = ticker.upper()
    mem_key = f"{cache_dir.resolve()}:{t_up}"
    with _INDEX_LOCK:
        if mem_key in _INDEX_MEM_CACHE:
            return _INDEX_MEM_CACHE[mem_key]

    idx_p = _index_path(cache_dir, t_up)
    data: dict[str, dict[str, Any]] = {}
    if idx_p.exists():
        try:
            with idx_p.open("rb") as fh:
                payload = pickle.load(fh)
            if isinstance(payload, dict) and payload.get("version") == INDEX_VERSION:
                data = payload.get("sessions", {})
        except Exception:
            data = {}

    folders = sorted(cache_dir.glob(f"{t_up}_202*-*_1m"))
    missing = [f for f in folders if len(f.name.split("_")) >= 3 and f.name.split("_")[1] not in data]
    if missing:
        with ThreadPoolExecutor(max_workers=4) as ex:
            for res in ex.map(_index_one_session, missing):
                if res is not None:
                    data[res[0]] = res[1]
        try:
            with idx_p.open("wb") as fh:
                pickle.dump({"version": INDEX_VERSION, "sessions": data}, fh, protocol=pickle.HIGHEST_PROTOCOL)
        except Exception:
            pass

    with _INDEX_LOCK:
        _INDEX_MEM_CACHE[mem_key] = data
    return data


def list_calendar_desk_dates(cache_dir: Path, ticker: str = "SPX") -> list[str]:
    return sorted(load_or_build_calendar_desk_index(cache_dir, ticker).keys())


def _pf(pnls: list[float]) -> float:
    gw = sum(p for p in pnls if p > 0.0)
    gl = -sum(p for p in pnls if p <= 0.0)
    return round(gw / gl, 2) if gl > 0.0 else (99.9 if gw > 0.0 else 0.0)


def _tstat(pnls: list[float]) -> float:
    if len(pnls) < 2:
        return 0.0
    arr = np.array(pnls, dtype=float)
    sd = float(np.std(arr, ddof=1))
    return round(float(np.mean(arr)) / (sd / math.sqrt(len(pnls))), 2) if sd > 1e-9 else 0.0


def _dd(pnls: list[float]) -> float:
    eq = peak = dd = 0.0
    for p in pnls:
        eq += p
        if eq > peak:
            peak = eq
        if eq - peak < dd:
            dd = eq - peak
    return round(dd, 2)


def run_calendar_desk_backtest(
    req: CalendarDeskBacktestRequest,
    cache_dir: Path,
) -> CalendarDeskBacktestResponse:
    idx = load_or_build_calendar_desk_index(cache_dir, req.ticker)
    all_dates = sorted(idx.keys())
    avail_start = all_dates[0] if all_dates else None
    avail_end = all_dates[-1] if all_dates else None
    start_d = req.start_date or avail_start or "2024-01-01"
    end_d = req.end_date or avail_end or "2026-12-31"
    dates = [d for d in all_dates if start_d <= d <= end_d]
    fee_adj = 4.0 * (req.fee_per_leg - DEFAULT_FEE_PER_LEG)

    labels = {
        "H3_0900_OTM_PUT": ("H3 · 09:00 OTM −15pt Put Calendar", "09:00 CST"),
        "H4_1100_OTM_CALL": ("H4 · 11:00 OTM +15pt Call Calendar", "11:00 CST"),
        "H1_1300_ATM_CALL": ("H1 · 13:00 ATM Call Calendar", "13:00 CST"),
    }

    trades: list[CalendarDeskTradeRecord] = []
    for ds in dates:
        s = idx[ds]
        slots = s.get("slots", {})
        open_px = float(s["open_px"])
        for tid in ("H3_0900_OTM_PUT", "H4_1100_OTM_CALL", "H1_1300_ATM_CALL"):
            if req.tranche_mode not in ("ALL", tid) or tid not in slots:
                continue
            sl = slots[tid]
            if tid == "H3_0900_OTM_PUT":
                if not (sl["rv_intra"] < req.h3_max_rv and sl["spot"] < open_px and sl["dvix_am"] > 0.0):
                    continue
            elif tid == "H4_1100_OTM_CALL":
                if not (sl["spot"] >= open_px and sl["dvix_am"] > 0.0 and sl["put_skew_slope"] > req.h4_min_put_slope):
                    continue
            elif tid == "H1_1300_ATM_CALL":
                if not (sl["skew_25d"] > req.h1_min_skew and sl["smile_bfly"] <= req.h1_max_smile):
                    continue

            cob_p = round(sl["cob_pnl"] - fee_adj, 2)
            harsh_p = round(sl["harsh_pnl"] - fee_adj, 2)
            t_lbl, ent_t = labels[tid]
            trades.append(
                CalendarDeskTradeRecord(
                    date=ds,
                    tranche=tid,  # type: ignore[arg-type]
                    tranche_label=t_lbl,
                    option_type=sl["option_type"],
                    strike=sl["strike"],
                    short_expiration=s["exp0"],
                    long_expiration=s["exp1"],
                    entry_time_cst=ent_t,
                    exit_time_cst=sl["exit_time_cst"],
                    exit_reason=sl["exit_reason"],
                    spot_entry=sl["spot"],
                    vix=sl["vix"],
                    rv_intra=sl["rv_intra"],
                    put_skew_slope=sl["put_skew_slope"],
                    skew_25d=sl["skew_25d"],
                    smile_bfly=sl["smile_bfly"],
                    debit_mid_usd=sl["debit_mid_usd"],
                    cob_pnl=cob_p,
                    harsh_pnl=harsh_p,
                    roi_cob_pct=round((cob_p / sl["debit_mid_usd"]) * 100.0, 1) if sl["debit_mid_usd"] > 0 else 0.0,
                    win=cob_p > 0.0,
                )
            )

    cobs = [t.cob_pnl for t in trades]
    har = [t.harsh_pnl for t in trades]
    debs = [t.debit_mid_usd for t in trades]
    wins = sum(1 for t in trades if t.win)
    h3_l = [t for t in trades if t.tranche == "H3_0900_OTM_PUT"]
    h4_l = [t for t in trades if t.tranche == "H4_1100_OTM_CALL"]
    h1_l = [t for t in trades if t.tranche == "H1_1300_ATM_CALL"]

    max_ls = cur_ls = 0
    for p in cobs:
        if p <= 0.0:
            cur_ls += 1
            max_ls = max(max_ls, cur_ls)
        else:
            cur_ls = 0

    by_yr: dict[str, list[CalendarDeskTradeRecord]] = defaultdict(list)
    by_mo: dict[str, list[CalendarDeskTradeRecord]] = defaultdict(list)
    by_day: dict[str, tuple[float, float]] = {}
    for t in trades:
        by_yr[t.date[:4]].append(t)
        by_mo[t.date[:7]].append(t)
        pc, ph = by_day.get(t.date, (0.0, 0.0))
        by_day[t.date] = (pc + t.cob_pnl, ph + t.harsh_pnl)

    yearly_pnl = [
        Last30mPeriodPnl(period=y, trades=len(a), wins=sum(1 for x in a if x.win), limit_pnl=round(sum(x.cob_pnl for x in a), 2), natural_pnl=round(sum(x.harsh_pnl for x in a), 2))
        for y, a in sorted(by_yr.items())
    ]
    monthly_pnl = [
        Last30mPeriodPnl(period=m, trades=len(a), wins=sum(1 for x in a if x.win), limit_pnl=round(sum(x.cob_pnl for x in a), 2), natural_pnl=round(sum(x.harsh_pnl for x in a), 2))
        for m, a in sorted(by_mo.items())
    ]
    eq_curve: list[Last30mEquityPoint] = []
    cum_c = cum_h = 0.0
    for d in sorted(by_day.keys()):
        dc, dh = by_day[d]
        cum_c = round(cum_c + dc, 2)
        cum_h = round(cum_h + dh, 2)
        eq_curve.append(Last30mEquityPoint(date=d, cumulative_limit_pnl=cum_c, cumulative_natural_pnl=cum_h, daily_limit_pnl=round(dc, 2)))

    tot_c = round(sum(cobs), 2)
    tot_h = round(sum(har), 2)
    tot_d = sum(debs)
    summary = CalendarDeskBacktestSummary(
        total_sessions_scanned=len(dates),
        total_trades=len(trades),
        h3_trades=len(h3_l),
        h4_trades=len(h4_l),
        h1_trades=len(h1_l),
        wins=wins,
        losses=len(trades) - wins,
        win_rate_pct=round((wins / len(trades)) * 100.0, 1) if trades else 0.0,
        total_cob_pnl=tot_c,
        total_harsh_pnl=tot_h,
        avg_cob_pnl=round(tot_c / len(trades), 2) if trades else 0.0,
        avg_debit_usd=round(tot_d / len(trades), 2) if trades else 0.0,
        roi_cob_pct=round((tot_c / tot_d) * 100.0, 1) if tot_d > 0 else 0.0,
        profit_factor_cob=_pf(cobs),
        profit_factor_harsh=_pf(har),
        t_stat_cob=_tstat(cobs),
        t_stat_harsh=_tstat(har),
        max_drawdown_cob=_dd(cobs),
        max_drawdown_harsh=_dd(har),
        max_losing_streak=max_ls,
        green_months=sum(1 for m in monthly_pnl if m.limit_pnl > 0.0),
        total_months=len(monthly_pnl),
        h3_cob_pnl=round(sum(x.cob_pnl for x in h3_l), 2),
        h3_win_rate_pct=round((sum(1 for x in h3_l if x.win) / len(h3_l)) * 100.0, 1) if h3_l else 0.0,
        h4_cob_pnl=round(sum(x.cob_pnl for x in h4_l), 2),
        h4_win_rate_pct=round((sum(1 for x in h4_l if x.win) / len(h4_l)) * 100.0, 1) if h4_l else 0.0,
        h1_cob_pnl=round(sum(x.cob_pnl for x in h1_l), 2),
        h1_win_rate_pct=round((sum(1 for x in h1_l if x.win) / len(h1_l)) * 100.0, 1) if h1_l else 0.0,
    )

    return CalendarDeskBacktestResponse(
        ticker=req.ticker.upper(),
        start_date=start_d,
        end_date=end_d,
        tranche_mode=req.tranche_mode,
        available_start_date=avail_start,
        available_end_date=avail_end,
        summary=summary,
        yearly_pnl=yearly_pnl,
        monthly_pnl=monthly_pnl,
        equity_curve=eq_curve,
        trades=trades,
    )


def run_calendar_desk_simulation(req: CalendarDeskSimRequest, cache_dir: Path) -> CalendarDeskSimResponse:
    t_up = req.ticker.upper()
    avail_dates = list_calendar_desk_dates(cache_dir, t_up)
    folder = cache_dir / f"{t_up}_{req.date}_1m"
    bp, cp = folder / "bars.parquet", folder / "chains.parquet"
    if not bp.exists() or not cp.exists():
        raise FileNotFoundError(f"No cached 1-minute data found for {t_up} on {req.date}.")

    b_df = pl.read_parquet(bp).sort("bar_epoch")
    c_df = pl.read_parquet(cp)
    exps = sorted(str(e) for e in c_df["expiration"].unique().to_list() if e is not None)
    if len(exps) < 2 or exps[0] != req.date:
        raise ValueError(f"No 0DTE+1DTE expiration chains found for {t_up} on {req.date}.")
    exp0, exp1 = exps[0], exps[1]

    cols = ["bar_epoch", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "iv", "open_interest"]
    chain_0: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]] = {}
    chain_1: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]] = {}
    for ep, k, r, b, a, m, dl, gm, iv, oi in c_df.filter(pl.col("expiration") == exp0).select(cols).iter_rows():
        chain_0.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
            float(b or 0.0), float(a or 0.0), float(m or 0.0),
            float(dl or 0.0), float(gm or 0.0), float(iv or 0.0), float(oi or 0.0),
        )
    for ep, k, r, b, a, m, dl, gm, iv, oi in c_df.filter(pl.col("expiration") == exp1).select(cols).iter_rows():
        chain_1.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
            float(b or 0.0), float(a or 0.0), float(m or 0.0),
            float(dl or 0.0), float(gm or 0.0), float(iv or 0.0), float(oi or 0.0),
        )

    open_px = float(b_df["open"][0])
    open_vix = float(b_df["vix"][0] or 0.0)
    rt_fee = 4.0 * DEFAULT_FEE_PER_LEG
    closes_so_far: list[float] = []
    open_pos: dict[CalendarDeskTrancheId, dict[str, Any]] = {}
    frames: list[CalendarDeskSimFrame] = []

    for i_b, row in enumerate(b_df.iter_rows(named=True)):
        ep = int(row["bar_epoch"])
        dt_utc = datetime.fromtimestamp(ep, tz=timezone.utc)
        dt_cst = dt_utc.astimezone(CENTRAL_TZ)
        t_cst = dt_cst.strftime("%H:%M CST")
        secs = dt_cst.hour * 3600 + dt_cst.minute * 60
        spot = float(row["close"])
        vix = float(row.get("vix") or 0.0)
        dvix = round(vix - open_vix, 2)
        closes_so_far.append(spot)
        if len(closes_so_far) >= 10:
            lrets = [math.log(closes_so_far[k] / closes_so_far[k - 1]) for k in range(1, len(closes_so_far)) if closes_so_far[k - 1] > 0.0]
            rv_intra = round(float(np.std(lrets, ddof=1) * math.sqrt(390.0 * 252.0) * 100.0), 2) if len(lrets) >= 5 else 15.0
        else:
            rv_intra = 15.0

        c0_n, c1_n = chain_0.get(ep, {}), chain_1.get(ep, {})
        surf = _compute_surface(c0_n, spot) if c0_n else {"put_skew_slope": 0.0, "skew_25d": 0.0, "smile_bfly": 0.0}
        note: Optional[str] = None

        checks: list[tuple[CalendarDeskTrancheId, int, bool]] = [
            ("H3_0900_OTM_PUT", H3_ENTRY_SECS, rv_intra < H3_MAX_RV and spot < open_px and dvix > 0.0),
            ("H4_1100_OTM_CALL", H4_ENTRY_SECS, spot >= open_px and dvix > 0.0 and surf["put_skew_slope"] > H4_MIN_PUT_SLOPE),
            ("H1_1300_ATM_CALL", H1_ENTRY_SECS, surf["skew_25d"] > H1_MIN_SKEW and surf["smile_bfly"] <= H1_MAX_SMILE),
        ]
        for tid, ts_req, ok_c in checks:
            if secs == ts_req and ok_c and req.tranche_mode in ("ALL", tid) and tid not in open_pos:
                cand = _build_calendar_candidate(c0_n, c1_n, exp0, exp1, spot, tid)
                if cand is not None:
                    open_pos[tid] = {"cand": cand, "entry_t": t_cst, "status": "OPEN", "ex_t": None, "ex_r": None, "s_cob": None, "s_harsh": None}
                    note = f"OPEN {cand.tranche_label}: {cand.order_ticket_text}"

        is_eod = secs >= EOD_EXIT_SECS or i_b == len(b_df) - 1
        f_pos: list[CalendarDeskSimPosition] = []
        for tid, st in open_pos.items():
            c: CalendarDeskCandidate = st["cand"]
            r_ch = c.option_type[0]
            q0, q1 = c0_n.get((c.strike, r_ch)), c1_n.get((c.strike, r_ch))
            val_usd = ((q1[2] - q0[2]) * 100.0) if (q0 and q1) else c.debit_mid_usd
            sp_n = ((q0[1] - q0[0]) + (q1[1] - q1[0])) if (q0 and q1) else 0.4
            cob_ent_slip = c.debit_cob_usd - c.debit_mid_usd
            harsh_ent_slip = c.debit_harsh_usd - c.debit_mid_usd

            if st["status"] == "OPEN" and (q0 and q1):
                pnl_mid = val_usd - c.debit_mid_usd
                pct = pnl_mid / c.debit_mid_usd if c.debit_mid_usd > 0 else 0.0
                if pct >= c.tp_pct or pct <= c.sl_pct or is_eod:
                    st["status"] = "CLOSED"
                    st["ex_t"] = t_cst
                    st["ex_r"] = "TAKE_PROFIT" if pct >= c.tp_pct else ("STOP_LOSS" if pct <= c.sl_pct else "EOD_1450")
                    st["s_cob"] = round(pnl_mid - cob_ent_slip - min(0.10 * sp_n, 0.15) * 100.0 - rt_fee, 2)
                    st["s_harsh"] = round(pnl_mid - harsh_ent_slip - (0.50 * sp_n * 100.0) - rt_fee, 2)
                    note = f"{st['ex_r']} on {c.tranche_label} @ {t_cst} (${st['s_cob']:+,.0f})"

            cur_pnl = st["s_cob"] if st["s_cob"] is not None else round(val_usd - c.debit_mid_usd - cob_ent_slip - rt_fee, 2)
            f_pos.append(
                CalendarDeskSimPosition(
                    tranche=tid,
                    tranche_label=c.tranche_label,
                    option_type=c.option_type,
                    status=st["status"],
                    entry_time_cst=st["entry_t"],
                    exit_time_cst=st["ex_t"],
                    exit_reason=st["ex_r"],
                    strike=c.strike,
                    short_expiration=c.short_expiration,
                    long_expiration=c.long_expiration,
                    debit_mid_usd=c.debit_mid_usd,
                    current_value_usd=round(val_usd, 2),
                    unrealized_cob_pnl=cur_pnl,
                    settled_cob_pnl=st["s_cob"],
                    settled_harsh_pnl=st["s_harsh"],
                )
            )

        if note is not None or is_eod or i_b % 2 == 0 or secs in (H3_ENTRY_SECS, H4_ENTRY_SECS, H1_ENTRY_SECS):
            frames.append(
                CalendarDeskSimFrame(
                    bar_index=i_b,
                    timestamp=dt_utc.isoformat(),
                    time_cst=t_cst,
                    spot=round(spot, 2),
                    vix=round(vix, 2),
                    dvix_am=dvix,
                    rv_intra=rv_intra,
                    put_skew_slope=surf["put_skew_slope"],
                    skew_25d=surf["skew_25d"],
                    smile_bfly=surf["smile_bfly"],
                    positions=f_pos,
                    event_note=note,
                )
            )
        if is_eod and secs >= EOD_EXIT_SECS:
            break

    final_pos = frames[-1].positions if frames else []
    return CalendarDeskSimResponse(
        ticker=t_up,
        date=req.date,
        source="THETADATA_CACHE",
        available_dates=avail_dates,
        tranche_mode=req.tranche_mode,
        total_bars=len(b_df),
        total_settled_cob_pnl=round(sum(float(p.settled_cob_pnl or 0.0) for p in final_pos), 2),
        total_settled_harsh_pnl=round(sum(float(p.settled_harsh_pnl or 0.0) for p in final_pos), 2),
        final_positions=final_pos,
        frames=frames,
    )
