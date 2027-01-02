"""Call Condor Pin Desk — 3-Tranche 100% Cash-Settled All-Call Condor Engine.

Unified 4-strike Options Level 3 defined-risk structure across all 3 tranches:
  Buy (ATM-20)C / Sell (ATM-10)C / Sell (ATM+10)C / Buy (ATM+20)C
  Hold to 15:00 CST European Cash Settlement ($0 exit slippage / $0 exit fee).

  1. C2_1100_VOL_COMP   (11:00–11:10 CST): HV5/HV20 < 0.85 & Skew25 > +3.0v
  2. C3_1300_FLAT_SMILE (13:00–13:10 CST): Smile_Bfly <= +0.5v & Skew25 > +3.0v
  3. C1_1430_TERM_SPIKE (14:30–14:35 CST): Pre-30m Range < 8.0pt & Term_Slope > +2.0v
     (Exact 0-overlap mirror of Non-ME Strangle E2 at 14:30 CST)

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
from typing import Any, Optional
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from app.last30m import DEFAULT_FEE_PER_LEG
from app.models import (
    AlertEvent,
    CallCondorBacktestRequest,
    CallCondorBacktestResponse,
    CallCondorBacktestSummary,
    CallCondorCandidate,
    CallCondorLiveResponse,
    CallCondorSimFrame,
    CallCondorSimPosition,
    CallCondorSimRequest,
    CallCondorSimResponse,
    CallCondorTradeRecord,
    CallCondorTrancheId,
    CallCondorTrancheReadiness,
    CallCondorTriggeredAlert,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    RawMarketSnapshot,
)
from app.non_me_strangle import (
    _compute_prior_hv_map,
    _extract_0dte_and_1dte_iv,
    _norm_iv_pct,
    get_live_prior_hv,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")

INDEX_VERSION = 4
C1_MAX_COMB_SPREAD_PTS = 1.25
CALL_CONDOR_SHADOW_TRANCHES: set[CallCondorTrancheId] = {
    "C2_1100_VOL_COMP",
    "C3_1300_FLAT_SMILE",
}
MAX_RISK_CAP_DEFAULT = 1050.0

C2_ENTRY_SECS = 11 * 3600
C2_END_SECS = 11 * 3600 + 10 * 60
C3_ENTRY_SECS = 13 * 3600
C3_END_SECS = 13 * 3600 + 10 * 60
C1_ENTRY_SECS = 14 * 3600 + 30 * 60
C1_END_SECS = 14 * 3600 + 35 * 60

C2_MAX_HV_RATIO = 0.85
C2_MIN_SKEW = 3.0
C3_MAX_SMILE = 0.5
C3_MIN_SKEW = 3.0
C1_MAX_PRE30_RNG = 8.0
C1_MIN_TERM_SLOPE = 2.0

_INDEX_LOCK = threading.Lock()
_INDEX_MEM_CACHE: dict[str, dict[str, dict[str, Any]]] = {}


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def _compute_skew_and_smile(
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    spot: float,
) -> dict[str, float]:
    atm = round(spot / 5.0) * 5.0 if spot > 0.0 else 0.0
    qc = c0.get((atm, "C"))
    qp = c0.get((atm, "P"))
    iv_c = _norm_iv_pct(qc[5]) if qc else 0.0
    iv_p = _norm_iv_pct(qp[5]) if qp else 0.0
    iv_atm = 0.5 * (iv_c + iv_p) if (iv_c > 0.0 and iv_p > 0.0) else max(iv_c, iv_p)

    p25 = min(
        [(abs(abs(v[3]) - 0.25), _norm_iv_pct(v[5])) for k, v in c0.items() if k[1] == "P" and k[0] <= spot and v[0] > 0 and v[5] > 0],
        key=lambda x: x[0],
        default=None,
    )
    c25 = min(
        [(abs(abs(v[3]) - 0.25), _norm_iv_pct(v[5])) for k, v in c0.items() if k[1] == "C" and k[0] >= spot and v[0] > 0 and v[5] > 0],
        key=lambda x: x[0],
        default=None,
    )
    iv_25p = p25[1] if p25 else iv_atm
    iv_25c = c25[1] if c25 else iv_atm
    return {
        "iv_atm": round(iv_atm, 2),
        "skew_25d": round(iv_25p - iv_25c, 2),
        "smile_bfly": round(0.5 * (iv_25p + iv_25c) - iv_atm, 2),
    }


def _condor_payoff_pts(k1: float, k2: float, k3: float, k4: float, settle_spot: float) -> float:
    return (
        max(0.0, settle_spot - k1)
        - max(0.0, settle_spot - k2)
        - max(0.0, settle_spot - k3)
        + max(0.0, settle_spot - k4)
    )


def _build_condor_candidate(
    c0: dict[tuple[float, str], tuple[float, float, float, float, float, float, float]],
    spot: float,
    tranche: CallCondorTrancheId,
    max_risk_cap: float = MAX_RISK_CAP_DEFAULT,
) -> Optional[CallCondorCandidate]:
    atm = round(spot / 5.0) * 5.0
    k1, k2, k3, k4 = atm - 20.0, atm - 10.0, atm + 10.0, atm + 20.0
    legs = [(k1, "C", 1), (k2, "C", -1), (k3, "C", -1), (k4, "C", 1)]

    debit_mid_pts = 0.0
    comb_sp_pts = 0.0
    for strike, right, qty in legs:
        q = c0.get((strike, right))
        if not q:
            return None
        b, a, m = q[0], q[1], q[2]
        if a <= 0.0 or b < 0.0 or a < b:
            return None
        if (a - b) > max(2.5, 0.45 * max(m, 0.5)):
            return None
        debit_mid_pts += qty * m
        comb_sp_pts += abs(qty) * (a - b)

    if tranche == "C1_1430_TERM_SPIKE" and comb_sp_pts > C1_MAX_COMB_SPREAD_PTS:
        return None

    test_pts = [0.0, k1 - 100.0, k1, k2, k3, k4, k4 + 100.0]
    payoffs = [_condor_payoff_pts(k1, k2, k3, k4, sp) - debit_mid_pts for sp in test_pts]
    max_risk_usd = round(max(0.0, -min(payoffs)) * 100.0, 2)
    max_reward_usd = round(max(0.0, max(payoffs)) * 100.0, 2)
    if max_risk_usd < 30.0 or max_risk_usd > max_risk_cap or max_reward_usd < 50.0:
        return None

    cob_slip = min(0.10 * comb_sp_pts, 0.15) * 100.0
    harsh_slip = 0.50 * comb_sp_pts * 100.0
    debit_mid_usd = round(debit_mid_pts * 100.0, 2)
    debit_cob_usd = round(debit_mid_usd + cob_slip, 2)
    debit_harsh_usd = round(debit_mid_usd + harsh_slip, 2)

    t_label = {
        "C2_1100_VOL_COMP": "C2 · 11:00 Vol-Compression Pin",
        "C3_1300_FLAT_SMILE": "C3 · 13:00 Flat-Smile Skew Pin",
        "C1_1430_TERM_SPIKE": "C1 · 14:30 Term-Spike Close Pin",
    }[tranche]
    ticket = (
        f"Buy {_fk(k1)}C / Sell {_fk(k2)}C / Sell {_fk(k3)}C / Buy {_fk(k4)}C "
        f"@ ${debit_cob_usd / 100.0:.2f} COB (${debit_cob_usd:,.0f} Risk · Max +${max_reward_usd:,.0f}) · Hold to 15:00 CST"
    )
    return CallCondorCandidate(
        tranche=tranche,
        tranche_label=t_label,
        k1_long_low=k1,
        k2_short_low=k2,
        k3_short_high=k3,
        k4_long_high=k4,
        debit_mid_usd=debit_mid_usd,
        debit_cob_usd=debit_cob_usd,
        debit_harsh_usd=debit_harsh_usd,
        max_risk_contract=max_risk_usd,
        max_reward_contract=max_reward_usd,
        order_ticket_text=ticket,
    )


def evaluate_call_condor_live(
    snapshot: RawMarketSnapshot,
    cache_dir: Path,
    pre30m_range_pts: Optional[float] = None,
    triggered_by_tranche: Optional[dict[CallCondorTrancheId, CallCondorTriggeredAlert]] = None,
    webhooks_configured: bool = False,
    now_utc: Optional[datetime] = None,
    source: Last30mDataSource = "LIVE_FEED",
) -> CallCondorLiveResponse:
    now_dt = now_utc or datetime.now(timezone.utc)
    dt_cst = now_dt.astimezone(CENTRAL_TZ)
    session_date = dt_cst.strftime("%Y-%m-%d")
    time_cst = dt_cst.strftime("%H:%M:%S CST")
    cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

    spot = float(snapshot.spot or 0.0)
    vix = float(snapshot.vix or 0.0)
    eff_pre30 = float(pre30m_range_pts if pre30m_range_pts is not None else 0.0)
    hv5, hv20, hv_ratio = get_live_prior_hv(cache_dir, session_date, snapshot.ticker)
    _exp0, c0, iv_1dte = _extract_0dte_and_1dte_iv(snapshot.chain, spot)
    sk = _compute_skew_and_smile(c0, spot)
    iv_atm = sk["iv_atm"]
    skew_25d = sk["skew_25d"]
    smile_bfly = sk["smile_bfly"]
    term_slope = round(iv_atm - iv_1dte, 2) if (iv_atm > 0.0 and iv_1dte > 0.0) else 0.0

    trig_map = triggered_by_tranche or {}
    tranches: list[CallCondorTrancheReadiness] = []

    specs: list[tuple[CallCondorTrancheId, str, str, int, int, list[Last30mGateItem]]] = [
        (
            "C2_1100_VOL_COMP",
            "C2 · 11:00 Vol-Compression Pin",
            "11:00 CST",
            C2_ENTRY_SECS,
            C2_END_SECS,
            [
                Last30mGateItem(
                    key="hv_compress",
                    label="HV5 / HV20 < 0.85",
                    status="PASS" if hv_ratio < C2_MAX_HV_RATIO else "FAIL",
                    value=f"{hv_ratio:.2f}x (HV5 {hv5:.1f} / HV20 {hv20:.1f})",
                    detail="Prior-day realized volatility compression",
                ),
                Last30mGateItem(
                    key="skew_c2",
                    label="25Δ Skew > +3.0v",
                    status="PASS" if skew_25d > C2_MIN_SKEW else "FAIL",
                    value=f"{skew_25d:+.2f}v",
                    detail="Steep skew subsidizes short inner call body",
                ),
            ],
        ),
        (
            "C3_1300_FLAT_SMILE",
            "C3 · 13:00 Flat-Smile Skew Pin",
            "13:00 CST",
            C3_ENTRY_SECS,
            C3_END_SECS,
            [
                Last30mGateItem(
                    key="smile_c3",
                    label="Smile Bfly <= +0.5v",
                    status="PASS" if smile_bfly <= C3_MAX_SMILE else "FAIL",
                    value=f"{smile_bfly:+.2f}v",
                    detail="Flat smile curvature = cheap outer call wings",
                ),
                Last30mGateItem(
                    key="skew_c3",
                    label="25Δ Skew > +3.0v",
                    status="PASS" if skew_25d > C3_MIN_SKEW else "FAIL",
                    value=f"{skew_25d:+.2f}v",
                    detail="Steep put-call skew regime",
                ),
            ],
        ),
        (
            "C1_1430_TERM_SPIKE",
            "C1 · 14:30 Term-Spike Close Pin",
            "14:30 CST",
            C1_ENTRY_SECS,
            C1_END_SECS,
            [
                Last30mGateItem(
                    key="pre30_dead",
                    label="Pre-30m Range < 8.0pt",
                    status=(
                        "WAIT"
                        if cur_secs < 14 * 3600
                        else ("PASS" if eff_pre30 < C1_MAX_PRE30_RNG else "FAIL")
                    ),
                    value=f"{eff_pre30:.1f} pts" if cur_secs >= 14 * 3600 else "Measured 14:00–14:30",
                    detail="Dead afternoon tape (exact mirror of Non-ME Strangle E2)",
                ),
                Last30mGateItem(
                    key="term_spike",
                    label="Term Slope > +2.0v",
                    status="PASS" if (iv_1dte > 0.0 and term_slope > C1_MIN_TERM_SLOPE) else "FAIL",
                    value=f"{term_slope:+.2f}v (0D {iv_atm:.1f} vs 1D {iv_1dte:.1f})" if iv_1dte > 0.0 else "No 1DTE IV",
                    detail="0DTE IV spiked above 1DTE — overpricing a dead close",
                ),
            ],
        ),
    ]

    for tid, t_lbl, t_str, start_s, end_s, gates in specs:
        is_shadow = tid in CALL_CONDOR_SHADOW_TRANCHES
        cand = _build_condor_candidate(c0, spot, tid, MAX_RISK_CAP_DEFAULT) if spot > 0.0 else None
        if is_shadow:
            gates.insert(
                0,
                Last30mGateItem(
                    key="shadow_only",
                    label="Live Desk Status",
                    status="FAIL",
                    value="PAPER / SHADOW ONLY",
                    detail="Demoted after failing 2022–2023 blind OOS (-$7,074 COB / -$12,319 Harsh). Live alerts & webhooks disabled.",
                ),
            )
        gates.append(
            Last30mGateItem(
                key="risk_cap",
                label="Max Risk <= $1,050",
                status="PASS" if cand is not None else "FAIL",
                value=f"${cand.max_risk_contract:,.0f} (Max +${cand.max_reward_contract:,.0f})" if cand else "No quote / >$1,050",
                detail="Options Level 3 defined-risk 10w/20b Call Condor",
            )
        )
        all_ok = (not is_shadow) and all(g.status == "PASS" for g in gates)
        trig = None if is_shadow else trig_map.get(tid)
        if is_shadow:
            st_r: Last30mReadinessState = "STAND_DOWN"
            hl = "PAPER / SHADOW ONLY · Demoted (Failed 2022–2023 Blind OOS)"
            mins = None
        elif trig is not None:
            st_r = "ACTIONABLE"
            hl = f"FIRED · {trig.candidate.order_ticket_text}"
            mins = 0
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
            CallCondorTrancheReadiness(
                tranche=tid,
                tranche_label=t_lbl,
                entry_time_cst=t_str,
                readiness=st_r,
                headline=hl,
                minutes_to_entry=mins,
                is_shadow_only=is_shadow,
                gates=gates,
                recommendation=cand if all_ok else None,
                triggered_alert=trig,
            )
        )

    active_states = [t.readiness for t in tranches if not t.is_shadow_only]
    if "ACTIONABLE" in active_states:
        overall: Last30mReadinessState = "ACTIONABLE"
    elif "READY_BEFORE_WINDOW" in active_states:
        overall = "READY_BEFORE_WINDOW"
    elif active_states and all(s == "POST_WINDOW" for s in active_states):
        overall = "POST_WINDOW"
    else:
        overall = "STAND_DOWN"

    overall_hl = (
        f"Call Condor Pin (C1 14:30 Live) · {len(trig_map)} tranche(s) fired today"
        if trig_map
        else f"Call Condor Pin (C1 14:30 Live · C2/C3 Paper/Shadow Only) · {overall.replace('_', ' ')}"
    )

    return CallCondorLiveResponse(
        ticker=snapshot.ticker,
        timestamp=now_dt.isoformat(),
        time_cst=time_cst,
        session_date=session_date,
        source=source,
        overall_readiness=overall,
        headline=overall_hl,
        spot=round(spot, 2),
        vix=round(vix, 2),
        hv5=hv5,
        hv20=hv20,
        hv5_hv20_ratio=hv_ratio,
        iv_atm=iv_atm,
        iv_1dte=iv_1dte,
        term_slope=term_slope,
        skew_25d=skew_25d,
        smile_bfly=smile_bfly,
        pre30m_range_pts=round(eff_pre30, 2),
        tranches=tranches,
        triggered_alerts=list(trig_map.values()),
        webhooks_configured=webhooks_configured,
    )


def build_call_condor_alert_event(
    trig: CallCondorTriggeredAlert,
    live: CallCondorLiveResponse,
) -> AlertEvent:
    c = trig.candidate
    return AlertEvent(
        timestamp=trig.triggered_at,
        ticker=trig.ticker,
        event_type="NEW_TICKET",
        strategy="IRON_CONDOR",
        title=f"CALL CONDOR PIN · {c.tranche_label} ({_fk(c.k1_long_low)}/{_fk(c.k2_short_low)}/{_fk(c.k3_short_high)}/{_fk(c.k4_long_high)}C)",
        message=c.order_ticket_text,
        details={
            "source_tag": "CALL_CONDOR_PIN",
            "session_date": trig.session_date,
            "tranche": trig.tranche,
            "k1": c.k1_long_low,
            "k2": c.k2_short_low,
            "k3": c.k3_short_high,
            "k4": c.k4_long_high,
            "debit_cob_usd": c.debit_cob_usd,
            "max_risk_contract": c.max_risk_contract,
            "hv5_hv20_ratio": trig.hv5_hv20_ratio,
            "skew_25d": trig.skew_25d,
            "smile_bfly": trig.smile_bfly,
            "term_slope": trig.term_slope,
            "pre30m_range_pts": trig.pre30m_range_pts,
            "spot": live.spot,
            "vix": live.vix,
        },
    )


class CallCondorLiveAlertTracker:
    """Tracks 14:00–14:30 range and once-per-tranche live alerts with mid-day restart hardening."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session_date: str = ""
        self._high_1400: float = 0.0
        self._low_1400: float = 0.0
        self._triggered: dict[CallCondorTrancheId, CallCondorTriggeredAlert] = {}
        self._fired_keys_from_db: set[tuple[str, str]] = set()

    def _reset(self, session_date: str) -> None:
        self._session_date = session_date
        self._high_1400 = 0.0
        self._low_1400 = 0.0
        self._triggered = {}

    def mark_fired_from_db(self, session_date: str, tranche: str) -> None:
        with self._lock:
            if session_date and tranche:
                self._fired_keys_from_db.add((session_date, tranche))

    def seed_intraday_context(self, session_date: str, high_1400: float = 0.0, low_1400: float = 0.0) -> None:
        with self._lock:
            if self._session_date != session_date:
                self._reset(session_date)
            if high_1400 > 0.0 and (self._high_1400 <= 0.0 or high_1400 > self._high_1400):
                self._high_1400 = high_1400
            if low_1400 > 0.0 and (self._low_1400 <= 0.0 or low_1400 < self._low_1400):
                self._low_1400 = low_1400

    def get_pre30m_range(self) -> float:
        with self._lock:
            if self._high_1400 > 0.0 and self._low_1400 > 0.0:
                return round(self._high_1400 - self._low_1400, 2)
            return 0.0

    def get_triggered_map(self, session_date: str) -> dict[CallCondorTrancheId, CallCondorTriggeredAlert]:
        with self._lock:
            if self._session_date != session_date:
                return {}
            return {k: v.model_copy(deep=True) for k, v in self._triggered.items()}

    def mark_dispatched(self, tranche: CallCondorTrancheId, alert_id: int, ok: bool) -> None:
        with self._lock:
            t = self._triggered.get(tranche)
            if t is not None:
                t.alert_id = alert_id
                t.webhook_dispatched = ok

    def process_snapshot(
        self,
        snapshot: RawMarketSnapshot,
        cache_dir: Path,
        source: Last30mDataSource = "LIVE_FEED",
        webhooks_configured: bool = False,
    ) -> tuple[CallCondorLiveResponse, list[tuple[CallCondorTrancheId, AlertEvent]]]:
        ts_utc = snapshot.timestamp
        if ts_utc.tzinfo is None:
            ts_utc = ts_utc.replace(tzinfo=timezone.utc)
        dt_cst = ts_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.strftime("%Y-%m-%d")
        cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

        with self._lock:
            if self._session_date != session_date:
                self._reset(session_date)
            spot = float(snapshot.spot or 0.0)
            if 14 * 3600 <= cur_secs <= C1_ENTRY_SECS and spot > 0.0:
                if self._high_1400 <= 0.0 or spot > self._high_1400:
                    self._high_1400 = spot
                if self._low_1400 <= 0.0 or spot < self._low_1400:
                    self._low_1400 = spot
            pre30 = round(self._high_1400 - self._low_1400, 2) if (self._high_1400 > 0.0 and self._low_1400 > 0.0) else 0.0
            fired_copy = {k: v.model_copy(deep=True) for k, v in self._triggered.items()}

        resp = evaluate_call_condor_live(
            snapshot=snapshot,
            cache_dir=cache_dir,
            pre30m_range_pts=pre30,
            triggered_by_tranche=fired_copy,
            webhooks_configured=webhooks_configured,
            now_utc=ts_utc,
            source=source,
        )

        events: list[tuple[CallCondorTrancheId, AlertEvent]] = []
        with self._lock:
            for tr in resp.tranches:
                if tr.tranche in CALL_CONDOR_SHADOW_TRANCHES or tr.is_shadow_only:
                    continue
                if (
                    tr.tranche not in self._triggered
                    and (session_date, tr.tranche) not in self._fired_keys_from_db
                    and tr.readiness == "ACTIONABLE"
                    and tr.recommendation is not None
                ):
                    trig = CallCondorTriggeredAlert(
                        session_date=session_date,
                        tranche=tr.tranche,
                        triggered_at=ts_utc.isoformat(),
                        triggered_time_cst=dt_cst.strftime("%H:%M:%S CST"),
                        ticker=snapshot.ticker,
                        spot_at_trigger=round(spot, 2),
                        vix=resp.vix,
                        hv5_hv20_ratio=resp.hv5_hv20_ratio,
                        skew_25d=resp.skew_25d,
                        smile_bfly=resp.smile_bfly,
                        term_slope=resp.term_slope,
                        pre30m_range_pts=resp.pre30m_range_pts,
                        candidate=tr.recommendation,
                    )
                    self._triggered[tr.tranche] = trig
                    tr.triggered_alert = trig.model_copy(deep=True)
                    events.append((tr.tranche, build_call_condor_alert_event(trig, resp)))
            resp.triggered_alerts = [v.model_copy(deep=True) for v in self._triggered.values()]

        return resp, events


# ---------------------------------------------------------------------------
# Fast Disk Index Builder (11:00 / 13:00 / 14:30 snapshots)
# ---------------------------------------------------------------------------

def _index_path(cache_dir: Path, ticker: str) -> Path:
    d = cache_dir / f".call_condor_index_v{INDEX_VERSION}"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"_index_{ticker.upper()}.pkl"


def _index_one_session(folder: Path, hv5: float, hv20: float) -> Optional[tuple[str, dict[str, Any]]]:
    parts = folder.name.split("_")
    if len(parts) < 3:
        return None
    ds = parts[1]
    bp = folder / "bars.parquet"
    cp = folder / "chains.parquet"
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
    if not exps or exps[0] != ds:
        return None
    exp0 = exps[0]
    exp1 = exps[1] if len(exps) >= 2 else None

    closes = b_df["close"].to_list()
    highs = b_df["high"].to_list()
    lows = b_df["low"].to_list()
    vixs = [float(x or 0.0) for x in b_df["vix"].to_list()]
    epochs = b_df["bar_epoch"].to_list()
    settle_spot = float(closes[-1])

    cst_map: dict[tuple[int, int], tuple[int, int]] = {}
    for i, ep in enumerate(epochs):
        dt_c = datetime.fromtimestamp(int(ep), tz=timezone.utc).astimezone(CENTRAL_TZ)
        cst_map[(dt_c.hour, dt_c.minute)] = (int(ep), i)

    target_times = [("C2_1100_VOL_COMP", 11, 0), ("C3_1300_FLAT_SMILE", 13, 0), ("C1_1430_TERM_SPIKE", 14, 30)]
    target_eps = {cst_map[(h, m)][0] for _, h, m in target_times if (h, m) in cst_map}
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

    iv1_1430 = 0.0
    if exp1 and (14, 30) in cst_map:
        ep1430, i1430 = cst_map[(14, 30)]
        atm1430 = round(float(closes[i1430]) / 5.0) * 5.0
        c1_sub = c_df.filter(
            (pl.col("expiration") == exp1)
            & (pl.col("bar_epoch") == ep1430)
            & (pl.col("strike").is_between(atm1430 - 5.0, atm1430 + 5.0))
        )
        vals = [_norm_iv_pct(float(iv or 0.0)) for (iv,) in c1_sub.select(["iv"]).iter_rows()]
        vals = [v for v in vals if v > 0.0]
        if vals:
            iv1_1430 = round(float(np.mean(vals)), 2)

    rec: dict[str, Any] = {
        "date": ds,
        "hv5": hv5,
        "hv20": hv20,
        "hv_ratio": round(hv5 / hv20, 3) if hv20 > 0.0 else 1.0,
        "settle_spot": settle_spot,
        "slots": {},
    }

    for tid, hh, mm in target_times:
        if (hh, mm) not in cst_map:
            continue
        ep, i_b = cst_map[(hh, mm)]
        # Causal fill: closes[i_b] is known at ep + 60 -> pair with chain[ep + 60] (fallback ep if absent)
        c0 = chain_by_ep.get(ep + 60) or chain_by_ep.get(ep)
        if not c0 or len(c0) < 20:
            continue
        sp = float(closes[i_b])
        sk = _compute_skew_and_smile(c0, sp)
        cand = _build_condor_candidate(c0, sp, tid, max_risk_cap=2000.0)
        if cand is None:
            continue
        i_pre = max(0, i_b - 30)
        pre30 = round(max(highs[i_pre : i_b + 1]) - min(lows[i_pre : i_b + 1]), 2)
        tslope = round(sk["iv_atm"] - iv1_1430, 2) if (tid == "C1_1430_TERM_SPIKE" and sk["iv_atm"] > 0.0 and iv1_1430 > 0.0) else 0.0
        exp_val_usd = _condor_payoff_pts(cand.k1_long_low, cand.k2_short_low, cand.k3_short_high, cand.k4_long_high, settle_spot) * 100.0
        ent_fee = 4.0 * DEFAULT_FEE_PER_LEG
        rec["slots"][tid] = {
            "spot": round(sp, 2),
            "vix": round(vixs[i_b], 2),
            "iv_atm": sk["iv_atm"],
            "skew_25d": sk["skew_25d"],
            "smile_bfly": sk["smile_bfly"],
            "term_slope": tslope,
            "pre30m_range_pts": pre30,
            "k1": cand.k1_long_low,
            "k2": cand.k2_short_low,
            "k3": cand.k3_short_high,
            "k4": cand.k4_long_high,
            "debit_mid_usd": cand.debit_mid_usd,
            "max_risk": cand.max_risk_contract,
            "max_reward": cand.max_reward_contract,
            "cob_pnl": round(exp_val_usd - cand.debit_cob_usd - ent_fee, 2),
            "harsh_pnl": round(exp_val_usd - cand.debit_harsh_usd - ent_fee, 2),
        }

    return ds, rec


def load_or_build_call_condor_index(cache_dir: Path, ticker: str = "SPX") -> dict[str, dict[str, Any]]:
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

    folders = sorted(cache_dir.glob(f"{t_up}_202[2-9]-*_1m"))
    missing = [f for f in folders if len(f.name.split("_")) >= 3 and f.name.split("_")[1] not in data]
    if missing:
        hv_map, _ = _compute_prior_hv_map(cache_dir, t_up)
        args = [(f, hv_map.get(f.name.split("_")[1], (15.0, 15.0))[0], hv_map.get(f.name.split("_")[1], (15.0, 15.0))[1]) for f in missing]
        with ThreadPoolExecutor(max_workers=4) as ex:
            for res in ex.map(lambda a: _index_one_session(*a), args):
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


def list_call_condor_dates(cache_dir: Path, ticker: str = "SPX") -> list[str]:
    return sorted(load_or_build_call_condor_index(cache_dir, ticker).keys())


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


def run_call_condor_backtest(
    req: CallCondorBacktestRequest,
    cache_dir: Path,
) -> CallCondorBacktestResponse:
    idx = load_or_build_call_condor_index(cache_dir, req.ticker)
    all_dates = sorted(idx.keys())
    avail_start = all_dates[0] if all_dates else None
    avail_end = all_dates[-1] if all_dates else None
    start_d = req.start_date or avail_start or "2024-01-01"
    end_d = req.end_date or avail_end or "2026-12-31"
    dates = [d for d in all_dates if start_d <= d <= end_d]
    fee_adj = 4.0 * (req.fee_per_leg - DEFAULT_FEE_PER_LEG)

    labels = {
        "C2_1100_VOL_COMP": ("C2 · 11:00 Vol-Compression Pin", "11:00 CST"),
        "C3_1300_FLAT_SMILE": ("C3 · 13:00 Flat-Smile Skew Pin", "13:00 CST"),
        "C1_1430_TERM_SPIKE": ("C1 · 14:30 Term-Spike Close Pin", "14:30 CST"),
    }

    from app.market_calendar import get_macro_blackout_reason

    trades: list[CallCondorTradeRecord] = []
    for ds in dates:
        if (
            get_macro_blackout_reason(
                ds,
                et_mins=15 * 60 + 30,
                block_fomc_full_day=True,
                block_cpi_nfp_morning=False,
                block_auction_midday=False,
                block_half_day_afternoon=True,
            )
            is not None
        ):
            continue
        s = idx[ds]
        slots = s.get("slots", {})
        for tid in ("C2_1100_VOL_COMP", "C3_1300_FLAT_SMILE", "C1_1430_TERM_SPIKE"):
            if req.tranche_mode not in ("ALL", tid) or tid not in slots:
                continue
            sl = slots[tid]
            if sl["max_risk"] > req.max_risk_cap:
                continue
            if tid == "C2_1100_VOL_COMP":
                if not (s["hv_ratio"] < req.c2_max_hv_ratio and sl["skew_25d"] > req.c2_min_skew):
                    continue
            elif tid == "C3_1300_FLAT_SMILE":
                if not (sl["smile_bfly"] <= req.c3_max_smile_bfly and sl["skew_25d"] > req.c3_min_skew):
                    continue
            elif tid == "C1_1430_TERM_SPIKE":
                if not (sl["pre30m_range_pts"] < req.c1_max_pre30m_range and sl["term_slope"] > req.c1_min_term_slope):
                    continue

            cob_p = round(sl["cob_pnl"] - fee_adj, 2)
            harsh_p = round(sl["harsh_pnl"] - fee_adj, 2)
            t_lbl, ent_t = labels[tid]
            trades.append(
                CallCondorTradeRecord(
                    date=ds,
                    tranche=tid,  # type: ignore[arg-type]
                    tranche_label=t_lbl,
                    entry_time_cst=ent_t,
                    spot_entry=sl["spot"],
                    settle_spot=round(s["settle_spot"], 2),
                    move_pts=round(s["settle_spot"] - sl["spot"], 2),
                    vix=sl["vix"],
                    hv5_hv20_ratio=s["hv_ratio"],
                    skew_25d=sl["skew_25d"],
                    smile_bfly=sl["smile_bfly"],
                    term_slope=sl["term_slope"],
                    pre30m_range_pts=sl["pre30m_range_pts"],
                    k1_long_low=sl["k1"],
                    k2_short_low=sl["k2"],
                    k3_short_high=sl["k3"],
                    k4_long_high=sl["k4"],
                    debit_mid_usd=sl["debit_mid_usd"],
                    max_risk_contract=sl["max_risk"],
                    max_reward_contract=sl["max_reward"],
                    cob_pnl=cob_p,
                    harsh_pnl=harsh_p,
                    roi_cob_pct=round((cob_p / sl["max_risk"]) * 100.0, 1) if sl["max_risk"] > 0 else 0.0,
                    win=cob_p > 0.0,
                )
            )

    cobs = [t.cob_pnl for t in trades]
    har = [t.harsh_pnl for t in trades]
    rsks = [t.max_risk_contract for t in trades]
    wins = sum(1 for t in trades if t.win)
    c2_l = [t for t in trades if t.tranche == "C2_1100_VOL_COMP"]
    c3_l = [t for t in trades if t.tranche == "C3_1300_FLAT_SMILE"]
    c1_l = [t for t in trades if t.tranche == "C1_1430_TERM_SPIKE"]

    max_ls = cur_ls = 0
    for p in cobs:
        if p <= 0.0:
            cur_ls += 1
            max_ls = max(max_ls, cur_ls)
        else:
            cur_ls = 0

    by_yr: dict[str, list[CallCondorTradeRecord]] = defaultdict(list)
    by_mo: dict[str, list[CallCondorTradeRecord]] = defaultdict(list)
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
    tot_r = sum(rsks)
    summary = CallCondorBacktestSummary(
        total_sessions_scanned=len(dates),
        total_trades=len(trades),
        c2_trades=len(c2_l),
        c3_trades=len(c3_l),
        c1_trades=len(c1_l),
        wins=wins,
        losses=len(trades) - wins,
        win_rate_pct=round((wins / len(trades)) * 100.0, 1) if trades else 0.0,
        total_cob_pnl=tot_c,
        total_harsh_pnl=tot_h,
        avg_cob_pnl=round(tot_c / len(trades), 2) if trades else 0.0,
        avg_max_risk=round(tot_r / len(trades), 2) if trades else 0.0,
        roi_cob_pct=round((tot_c / tot_r) * 100.0, 1) if tot_r > 0 else 0.0,
        profit_factor_cob=_pf(cobs),
        profit_factor_harsh=_pf(har),
        t_stat_cob=_tstat(cobs),
        t_stat_harsh=_tstat(har),
        max_drawdown_cob=_dd(cobs),
        max_drawdown_harsh=_dd(har),
        max_losing_streak=max_ls,
        green_months=sum(1 for m in monthly_pnl if m.limit_pnl > 0.0),
        total_months=len(monthly_pnl),
        c2_cob_pnl=round(sum(x.cob_pnl for x in c2_l), 2),
        c2_win_rate_pct=round((sum(1 for x in c2_l if x.win) / len(c2_l)) * 100.0, 1) if c2_l else 0.0,
        c3_cob_pnl=round(sum(x.cob_pnl for x in c3_l), 2),
        c3_win_rate_pct=round((sum(1 for x in c3_l if x.win) / len(c3_l)) * 100.0, 1) if c3_l else 0.0,
        c1_cob_pnl=round(sum(x.cob_pnl for x in c1_l), 2),
        c1_win_rate_pct=round((sum(1 for x in c1_l if x.win) / len(c1_l)) * 100.0, 1) if c1_l else 0.0,
    )

    return CallCondorBacktestResponse(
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


def run_call_condor_simulation(req: CallCondorSimRequest, cache_dir: Path) -> CallCondorSimResponse:
    t_up = req.ticker.upper()
    avail_dates = list_call_condor_dates(cache_dir, t_up)
    folder = cache_dir / f"{t_up}_{req.date}_1m"
    bp, cp = folder / "bars.parquet", folder / "chains.parquet"
    if not bp.exists() or not cp.exists():
        raise FileNotFoundError(f"No cached 1-minute data found for {t_up} on {req.date}.")

    b_df = pl.read_parquet(bp).sort("bar_epoch")
    c_df = pl.read_parquet(cp)
    exps = sorted(str(e) for e in c_df["expiration"].unique().to_list() if e is not None)
    if not exps or exps[0] != req.date:
        raise ValueError(f"No 0DTE expiration chain found for {t_up} on {req.date}.")
    exp0 = exps[0]
    exp1 = exps[1] if len(exps) >= 2 else None
    hv5, hv20, hv_ratio = get_live_prior_hv(cache_dir, req.date, t_up)

    c0_df = c_df.filter(pl.col("expiration") == exp0)
    chain_0: dict[int, dict[tuple[float, str], tuple[float, float, float, float, float, float, float]]] = {}
    cols = ["bar_epoch", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "iv", "open_interest"]
    for ep, k, r, b, a, m, dl, gm, iv, oi in c0_df.select(cols).iter_rows():
        chain_0.setdefault(int(ep), {})[(float(k), str(r).upper()[:1])] = (
            float(b or 0.0), float(a or 0.0), float(m or 0.0),
            float(dl or 0.0), float(gm or 0.0), float(iv or 0.0), float(oi or 0.0),
        )

    c1_iv_by_ep: dict[int, list[tuple[float, float]]] = {}
    if exp1:
        for ep, k, iv in c_df.filter(pl.col("expiration") == exp1).select(["bar_epoch", "strike", "iv"]).iter_rows():
            iv_p = _norm_iv_pct(float(iv or 0.0))
            if iv_p > 0.0:
                c1_iv_by_ep.setdefault(int(ep), []).append((float(k), iv_p))

    settle_spot = float(b_df["close"][-1])
    ent_fee = 4.0 * DEFAULT_FEE_PER_LEG
    open_pos: dict[CallCondorTrancheId, dict[str, Any]] = {}
    frames: list[CallCondorSimFrame] = []
    highs_1400: list[float] = []
    lows_1400: list[float] = []

    for i_b, row in enumerate(b_df.iter_rows(named=True)):
        ep = int(row["bar_epoch"])
        dt_utc = datetime.fromtimestamp(ep, tz=timezone.utc)
        dt_cst = dt_utc.astimezone(CENTRAL_TZ)
        t_cst = dt_cst.strftime("%H:%M CST")
        secs = dt_cst.hour * 3600 + dt_cst.minute * 60
        spot = float(row["close"])
        vix = float(row.get("vix") or 0.0)
        if 14 * 3600 <= secs <= C1_ENTRY_SECS:
            highs_1400.append(float(row["high"]))
            lows_1400.append(float(row["low"]))
        pre30 = round(max(highs_1400) - min(lows_1400), 2) if highs_1400 else 0.0

        c_now = chain_0.get(ep, {})
        sk = _compute_skew_and_smile(c_now, spot) if c_now else {"iv_atm": 0.0, "skew_25d": 0.0, "smile_bfly": 0.0}
        iv_1dte = 0.0
        if ep in c1_iv_by_ep:
            atm = round(spot / 5.0) * 5.0
            near = [v for k, v in c1_iv_by_ep[ep] if abs(k - atm) <= 5.0]
            if near:
                iv_1dte = round(float(np.mean(near)), 2)
        tslope = round(sk["iv_atm"] - iv_1dte, 2) if (sk["iv_atm"] > 0.0 and iv_1dte > 0.0) else 0.0
        note: Optional[str] = None

        # Check tranche entries
        checks: list[tuple[CallCondorTrancheId, int, bool]] = [
            ("C2_1100_VOL_COMP", C2_ENTRY_SECS, hv_ratio < C2_MAX_HV_RATIO and sk["skew_25d"] > C2_MIN_SKEW),
            ("C3_1300_FLAT_SMILE", C3_ENTRY_SECS, sk["smile_bfly"] <= C3_MAX_SMILE and sk["skew_25d"] > C3_MIN_SKEW),
            ("C1_1430_TERM_SPIKE", C1_ENTRY_SECS, pre30 < C1_MAX_PRE30_RNG and iv_1dte > 0.0 and tslope > C1_MIN_TERM_SLOPE),
        ]
        for tid, target_s, cond_ok in checks:
            if secs == target_s and cond_ok and req.tranche_mode in ("ALL", tid) and tid not in open_pos:
                cand = _build_condor_candidate(c_now, spot, tid, MAX_RISK_CAP_DEFAULT)
                if cand is not None:
                    open_pos[tid] = {"cand": cand, "entry_t": t_cst, "status": "OPEN", "s_cob": None, "s_harsh": None}
                    note = f"OPEN {cand.tranche_label}: {cand.order_ticket_text}"

        is_last = i_b == len(b_df) - 1
        f_pos: list[CallCondorSimPosition] = []
        for tid, st in open_pos.items():
            c: CallCondorCandidate = st["cand"]
            q1, q2, q3, q4 = c_now.get((c.k1_long_low, "C")), c_now.get((c.k2_short_low, "C")), c_now.get((c.k3_short_high, "C")), c_now.get((c.k4_long_high, "C"))
            val_usd = ((q1[2] - q2[2] - q3[2] + q4[2]) * 100.0) if (q1 and q2 and q3 and q4) else c.debit_mid_usd
            if is_last:
                exp_v = _condor_payoff_pts(c.k1_long_low, c.k2_short_low, c.k3_short_high, c.k4_long_high, settle_spot) * 100.0
                st["status"] = "SETTLED"
                st["s_cob"] = round(exp_v - c.debit_cob_usd - ent_fee, 2)
                st["s_harsh"] = round(exp_v - c.debit_harsh_usd - ent_fee, 2)
                val_usd = exp_v
            cur_pnl = st["s_cob"] if st["s_cob"] is not None else round(val_usd - c.debit_cob_usd - ent_fee, 2)
            f_pos.append(
                CallCondorSimPosition(
                    tranche=tid,
                    tranche_label=c.tranche_label,
                    status=st["status"],
                    entry_time_cst=st["entry_t"],
                    k1_long_low=c.k1_long_low,
                    k2_short_low=c.k2_short_low,
                    k3_short_high=c.k3_short_high,
                    k4_long_high=c.k4_long_high,
                    debit_mid_usd=c.debit_mid_usd,
                    max_risk_contract=c.max_risk_contract,
                    current_value_usd=round(val_usd, 2),
                    unrealized_cob_pnl=cur_pnl,
                    settled_cob_pnl=st["s_cob"],
                    settled_harsh_pnl=st["s_harsh"],
                )
            )

        if note is not None or is_last or i_b % 2 == 0 or secs in (C2_ENTRY_SECS, C3_ENTRY_SECS, C1_ENTRY_SECS):
            frames.append(
                CallCondorSimFrame(
                    bar_index=i_b,
                    timestamp=dt_utc.isoformat(),
                    time_cst=t_cst,
                    spot=round(spot, 2),
                    vix=round(vix, 2),
                    skew_25d=sk["skew_25d"],
                    smile_bfly=sk["smile_bfly"],
                    term_slope=tslope,
                    pre30m_range_pts=pre30,
                    positions=f_pos,
                    event_note=note,
                )
            )

    final_pos = frames[-1].positions if frames else []
    return CallCondorSimResponse(
        ticker=t_up,
        date=req.date,
        source="THETADATA_CACHE",
        available_dates=avail_dates,
        tranche_mode=req.tranche_mode,
        hv5=hv5,
        hv20=hv20,
        hv5_hv20_ratio=hv_ratio,
        total_bars=len(b_df),
        settle_spot=round(settle_spot, 2),
        total_settled_cob_pnl=round(sum(float(p.settled_cob_pnl or 0.0) for p in final_pos), 2),
        total_settled_harsh_pnl=round(sum(float(p.settled_harsh_pnl or 0.0) for p in final_pos), 2),
        final_positions=final_pos,
        frames=frames,
    )
