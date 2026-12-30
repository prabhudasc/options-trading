"""VWAP Theta Desk — Dual-Tranche High-Frequency 0DTE Credit Spread Desk.

Strictly excluded from 3K & 5K Challenge; routed to Consolidated Alerts + Email/Push:
  - Tranche 1 (09:35 CST Post-IB VWAP):
      * SPX >= Intraday VWAP -> Sell 0DTE 15Δ (or 12Δ) Bull Put Credit Spread (10w/15w/20w).
      * SPX <  Intraday VWAP -> Sell 0DTE 15Δ (or 12Δ) Bear Call Credit Spread (10w/15w/20w).
      * Displays advisory "Gap-Up Trap Bear Call active" badge when Gap-Up Trap already fired at 09:30 CST,
        while firing independently so Live & Historical remain 100% consistent.
  - Tranche 2 (13:00 CST Afternoon Theta-Cliff Bull Put):
      * SPX >= Intraday VWAP -> Sell 0DTE 15Δ (or 12Δ) Bull Put Credit Spread (10w/15w/20w).

Pareto Guardrail Modes (Default: CORE):
  - CORE ("Core Pareto"):
      1. 15m VWAP Slope Agreement (Bull Put: VWAP[m] - VWAP[m-15] >= -0.30; Bear Call: <= +0.30)
      2. Intraday VIX Surge Cap (VIX[m] - VIX[08:30] <= +0.80)
  - STRICT_SNIPER ("Strict Sniper"):
      1. Core Pareto gates
      2. 15m Momentum Not Fading (Bull Put: Spot[m] - Spot[m-15] >= -4.0; Bear Call: <= +4.0)
      3. 13:00 Tranche Rubber-Band Guard (Spot >= Open_0830 and (Spot - VWAP) <= 0.30 * EM_pts)
  - UNFILTERED ("Unfiltered"):
      Original baseline (Spot >= VWAP / Spot < VWAP).

Exit Modes (Default: CASH_SETTLE):
  - CASH_SETTLE: Hold to 15:00 CST Cash Settle ($0 exit slippage).
  - DEEP_BREACH_8PT: Emergency buy-to-close stop if 1m SPX Spot breaches SPX Short Strike by >= 8.0 pts
    (honest causal +1m OPRA fill in Backtest/Simulator; live EXIT_STOP_LOSS alert in Live Tracker).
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
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from app.models import (
    AlertEvent,
    DeskSimpleState,
    Last30mEquityPoint,
    Last30mPeriodPnl,
    RawMarketSnapshot,
    SimpleGateItem,
    SimpleKillSwitchStatus,
    VwapThetaBacktestRequest,
    VwapThetaBacktestResponse,
    VwapThetaBacktestSummary,
    VwapThetaCandidate,
    VwapThetaConfig,
    VwapThetaConfigUpdate,
    VwapThetaDeltaTier,
    VwapThetaExitMode,
    VwapThetaGuardrailMode,
    VwapThetaInstrument,
    VwapThetaLiveResponse,
    VwapThetaSimFrame,
    VwapThetaSimRequest,
    VwapThetaSimResponse,
    VwapThetaSubStats,
    VwapThetaTradeRecord,
    VwapThetaTrancheId,
    VwapThetaTrancheLiveStatus,
    VwapThetaTriggeredTicket,
    VwapThetaWidth,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")

T1_START_MINS = 9 * 60 + 35   # 09:35 CST
T1_END_MINS = 9 * 60 + 36     # 09:35–09:36:59 CST
T2_START_MINS = 13 * 60       # 13:00 CST
T2_END_MINS = 13 * 60 + 1     # 13:00–13:01:59 CST
SETTLE_MINS = 15 * 60         # 15:00 CST

SPX_FEE_RT = 2.60
XSP_FEE_RT = 2.60  # $1.30/leg x 2 legs for a vertical spread

SLOPE_15M_TOL_PTS = 0.30
MAX_DVIX_OPEN = 0.80
MAX_FADE_MOM_15M_PTS = 4.0
T1_BC_MAX_ABOVE_OPEN_EM_FRAC = 0.10
T2_MAX_OVEREXT_EM_FRAC = 0.30
DEEP_BREACH_STOP_PTS = 8.0

KS_WINDOW_SIZE = 20
KS_MIN_TRADES = 10
KS_PNL_FLOOR_USD = -5000.0
KS_WR_FLOOR_PCT = 80.0

_INDEX_LOCK = threading.Lock()
_INDEX_MEM: Optional[dict[str, dict[str, Any]]] = None
_INDEX_CHECKED_AT: float = 0.0
_INDEX_SKIPPED_DATES: set[str] = set()
_BT_RESP_CACHE: dict[tuple[Any, ...], VwapThetaBacktestResponse] = {}
_INDEX_TTL_SECS = 60.0


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def _min_credit_spx(width_pts: int, tranche: VwapThetaTrancheId) -> float:
    if tranche == "T2_1300":
        return 0.45 if width_pts == 10 else (0.60 if width_pts == 15 else 0.75)
    return 0.50 if width_pts == 10 else (0.70 if width_pts == 15 else 0.90)


def _live_xsp_width(width_pts: int) -> float:
    # Real XSP strikes trade in $1 increments: 10w -> $1w, 15w -> $2w, 20w -> $2w
    return 1.0 if width_pts <= 10 else 2.0


def _compute_em_pts(spot: float, vix: float) -> float:
    if spot <= 0.0 or vix <= 0.0:
        return 25.0
    return max(10.0, spot * (vix / 100.0) / math.sqrt(252.0))


def check_vwap_theta_guardrails(
    *,
    tranche: VwapThetaTrancheId,
    right: Literal["P", "C"],
    mode: VwapThetaGuardrailMode,
    spot: float,
    vwap: float,
    open_0830: Optional[float],
    dvix_open: float,
    vw_slope15: float,
    mom15: float,
    em_pts: float,
) -> tuple[bool, list[SimpleGateItem]]:
    """Shared causal Pareto guardrail check across Live, Simulator, and 5Y OPRA Backtest."""
    prefix = "t1" if tranche == "T1_0935" else "t2"
    if mode == "UNFILTERED":
        return True, [
            SimpleGateItem(
                key=f"{prefix}_guardrail_mode",
                label="Pareto Guardrails (Unfiltered)",
                passed=True,
                value=f"Slope {vw_slope15:+.2f} · ΔVIX {dvix_open:+.2f}",
                requirement="Unfiltered baseline (all VWAP signals enabled)",
            )
        ]

    is_put = right == "P"
    slope_ok = (vw_slope15 >= -SLOPE_15M_TOL_PTS) if is_put else (vw_slope15 <= SLOPE_15M_TOL_PTS)
    dvix_ok = dvix_open <= MAX_DVIX_OPEN

    gates: list[SimpleGateItem] = [
        SimpleGateItem(
            key=f"{prefix}_vwap_slope",
            label="15m VWAP Slope Agreement",
            passed=slope_ok,
            value=f"{vw_slope15:+.2f} pts / 15m",
            requirement=(
                f"Bull Put requires >= -{SLOPE_15M_TOL_PTS:.2f} pts"
                if is_put
                else f"Bear Call requires <= +{SLOPE_15M_TOL_PTS:.2f} pts"
            ),
        ),
        SimpleGateItem(
            key=f"{prefix}_dvix_open",
            label="Intraday VIX Surge Cap",
            passed=dvix_ok,
            value=f"ΔVIX {dvix_open:+.2f} vs 08:30",
            requirement=f"VIX - VIX_0830 <= +{MAX_DVIX_OPEN:.2f}",
        ),
    ]

    if mode == "CORE":
        return (slope_ok and dvix_ok), gates

    # STRICT_SNIPER
    mom_ok = (mom15 >= -MAX_FADE_MOM_15M_PTS) if is_put else (mom15 <= MAX_FADE_MOM_15M_PTS)
    gates.append(
        SimpleGateItem(
            key=f"{prefix}_mom_15m",
            label="15m Momentum Not Fading",
            passed=mom_ok,
            value=f"{mom15:+.1f} pts / 15m",
            requirement=(
                f"Bull Put requires >= -{MAX_FADE_MOM_15M_PTS:.1f} pts"
                if is_put
                else f"Bear Call requires <= +{MAX_FADE_MOM_15M_PTS:.1f} pts"
            ),
        )
    )

    if tranche == "T1_0935" and not is_put:
        ref_open = open_0830 if (open_0830 is not None and open_0830 > 0.0) else spot
        bc_cap = T1_BC_MAX_ABOVE_OPEN_EM_FRAC * em_pts
        above_open = spot - ref_open
        bc_open_ok = above_open <= bc_cap
        gates.append(
            SimpleGateItem(
                key="t1_bc_open_guard",
                label="09:35 Bear Call Green-Open Guard",
                passed=bc_open_ok,
                value=f"vs Open {above_open:+.1f}p (Cap +{bc_cap:.1f}p · 10% EM)",
                requirement="Spot <= 08:30 Open + 0.10 * EM (Skip Bear Call on strong green open)",
            )
        )
        return (slope_ok and dvix_ok and mom_ok and bc_open_ok), gates

    if tranche == "T2_1300":
        ref_open = open_0830 if (open_0830 is not None and open_0830 > 0.0) else spot
        open_ok = spot >= ref_open
        overext_cap = T2_MAX_OVEREXT_EM_FRAC * em_pts
        dist_vw = spot - vwap
        overext_ok = dist_vw <= overext_cap
        rb_ok = open_ok and overext_ok
        gates.append(
            SimpleGateItem(
                key="t2_rubber_band",
                label="13:00 Green-vs-Open & Rubber-Band Cap",
                passed=rb_ok,
                value=f"vs Open {(spot - ref_open):+.1f} · +{dist_vw:.1f}/{overext_cap:.1f}p (30% EM)",
                requirement="Spot >= 08:30 Open & (Spot - VWAP) <= 0.30 * EM",
            )
        )
        return (slope_ok and dvix_ok and mom_ok and rb_ok), gates

    return (slope_ok and dvix_ok and mom_ok), gates


def list_vwap_theta_dates(cache_dir: Path, ticker: str = "SPX") -> list[str]:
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


def _find_vert_credit(
    qmap: dict[tuple[str, float], tuple[float, float, float]],
    right: Literal["P", "C"],
    target_delta: float,
    width: float,
    min_cr: float,
) -> Optional[tuple[float, float, float, float, float]]:
    """Return (short_k, long_k, credit_nat, credit_cob, short_delta) or None."""
    best_k: Optional[float] = None
    best_err = 999.0
    for (r, k), (b, a, dl) in qmap.items():
        if r != right or b <= 0.05 or a <= 0.05:
            continue
        kl = (k - width) if right == "P" else (k + width)
        if (right, kl) not in qmap:
            continue
        if abs(abs(dl) - target_delta) <= 0.07:
            err = abs(abs(dl) - target_delta)
            if err < best_err:
                best_err = err
                best_k = k
    if best_k is None:
        return None
    kl = (best_k - width) if right == "P" else (best_k + width)
    bs, as_, dls = qmap[(right, best_k)]
    bl, al, _ = qmap[(right, kl)]
    cr_nat = round(bs - al, 2)
    cr_mid = 0.5 * (bs + as_) - 0.5 * (bl + al)
    sp = max(0.0, as_ - bs) + max(0.0, al - bl)
    cr_cob = round(max(cr_nat, cr_mid - min(0.10 * sp, 0.15)), 2)
    if cr_nat < min_cr:
        return None
    return best_k, kl, cr_nat, cr_cob, round(dls, 4)


def _build_candidate(
    tranche: VwapThetaTrancheId,
    right: Literal["P", "C"],
    qmap: dict[tuple[str, float], tuple[float, float, float]],
    session_date: str,
    instrument: VwapThetaInstrument,
    width_pts: VwapThetaWidth,
    delta_tier: VwapThetaDeltaTier,
    exit_mode: VwapThetaExitMode = "CASH_SETTLE",
) -> Optional[VwapThetaCandidate]:
    target_d = float(delta_tier) / 100.0
    min_cr = _min_credit_spx(int(width_pts), tranche)
    found = _find_vert_credit(qmap, right, target_d, float(width_pts), min_cr)
    if found is None:
        return None
    ks, kl, cr_nat, cr_cob, dls = found
    side: Literal["BULL_PUT", "BEAR_CALL"] = "BULL_PUT" if right == "P" else "BEAR_CALL"
    tr_lbl = "09:35 Post-IB VWAP" if tranche == "T1_0935" else "13:00 Afternoon Bull Put"
    side_lbl = "Bull Put" if right == "P" else "Bear Call"

    # Live XSP integer-strike ticket ($1 increments)
    xsp_w = _live_xsp_width(int(width_pts))
    xsp_ks = float(round(ks / 10.0))
    xsp_kl = (xsp_ks - xsp_w) if right == "P" else (xsp_ks + xsp_w)
    scale_ratio = xsp_w / (float(width_pts) / 10.0)
    xsp_cr_nat = round(max(0.05, (cr_nat / 10.0) * scale_ratio - 0.01), 2)
    xsp_cr_cob = round(max(xsp_cr_nat, (cr_cob / 10.0) * scale_ratio), 2)

    prefix = "BP" if right == "P" else "BC"
    exit_lbl = (
        f"Hold to 15:00 CST or -8pt Stop ({'SPX <= ' + _fk(ks - 8.0) if right == 'P' else 'SPX >= ' + _fk(ks + 8.0)})"
        if exit_mode == "DEEP_BREACH_8PT"
        else "Hold to 15:00 CST Cash Settle"
    )
    spx_ticket = (
        f"{prefix} SPX {_fk(ks)}{right} / Buy {_fk(kl)}{right} ({int(width_pts)}w) "
        f"@ ${cr_cob:.2f} COB Limit (Nat ${cr_nat:.2f}) · {exit_lbl}"
    )
    xsp_ticket = (
        f"{prefix} XSP {_fk(xsp_ks)}{right} / Buy {_fk(xsp_kl)}{right} (${int(xsp_w)}w) "
        f"@ ${xsp_cr_cob:.2f} Limit (Nat ${xsp_cr_nat:.2f}) · {exit_lbl}"
    )

    is_xsp = instrument == "XSP"
    disp_ks = xsp_ks if is_xsp else ks
    disp_kl = xsp_kl if is_xsp else kl
    disp_w = xsp_w if is_xsp else float(width_pts)
    disp_nat = xsp_cr_nat if is_xsp else cr_nat
    disp_cob = xsp_cr_cob if is_xsp else cr_cob
    max_risk = round(max(25.0, (disp_w - disp_nat) * 100.0), 2)

    return VwapThetaCandidate(
        tranche=tranche,
        tranche_label=tr_lbl,
        side=side,
        right=right,
        instrument=instrument,
        expiration=session_date,
        spx_short_strike=ks,
        spx_long_strike=kl,
        display_short_strike=disp_ks,
        display_long_strike=disp_kl,
        display_width_pts=disp_w,
        short_delta=dls,
        credit_nat=disp_nat,
        credit_cob=disp_cob,
        max_risk_nat_usd=max_risk,
        order_ticket_text=xsp_ticket if is_xsp else spx_ticket,
        xsp_order_ticket_text=xsp_ticket,
    )


# ---------------------------------------------------------------------------
# Config & Advisory Kill-Switch Managers
# ---------------------------------------------------------------------------


def load_saved_vwap_theta_config(data_dir: Path) -> VwapThetaConfig:
    """Read persisted vwap_theta_config.json safely for Consolidated Replay parity."""
    cfg_p = data_dir / "vwap_theta_config.json"
    if not cfg_p.exists():
        return VwapThetaConfig()
    try:
        raw = json.loads(cfg_p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return VwapThetaConfig.model_validate(raw)
    except Exception:
        pass
    return VwapThetaConfig()


class VwapThetaConfigManager:
    def __init__(self, config_path: Path) -> None:
        self._path = config_path
        self._lock = threading.Lock()
        self._cfg = VwapThetaConfig()
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._cfg = VwapThetaConfig.model_validate(raw)
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(self._cfg.model_dump_json(indent=2), encoding="utf-8")
        except Exception:
            pass

    def get_config(self) -> VwapThetaConfig:
        with self._lock:
            return self._cfg.model_copy()

    def update_config(self, upd: VwapThetaConfigUpdate) -> VwapThetaConfig:
        with self._lock:
            self._cfg = VwapThetaConfig(
                instrument=upd.instrument if upd.instrument is not None else self._cfg.instrument,
                width_pts=upd.width_pts if upd.width_pts is not None else self._cfg.width_pts,
                delta_tier=upd.delta_tier if upd.delta_tier is not None else self._cfg.delta_tier,
                guardrail_mode=upd.guardrail_mode if upd.guardrail_mode is not None else self._cfg.guardrail_mode,
                exit_mode=upd.exit_mode if upd.exit_mode is not None else self._cfg.exit_mode,
                enable_0935=upd.enable_0935 if upd.enable_0935 is not None else self._cfg.enable_0935,
                enable_1300=upd.enable_1300 if upd.enable_1300 is not None else self._cfg.enable_1300,
                updated_at=datetime.now(timezone.utc).isoformat(),
            )
            self._save()
            return self._cfg.model_copy()


class VwapThetaKillSwitchManager:
    """Rolling 20-trade Advisory Kill Switch (SPX P&L < -$5,000 or WR < 80%)."""

    def __init__(self, state_path: Path) -> None:
        self._path = state_path
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []
        self._updated_at: Optional[str] = None
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._records = list(raw.get("records", []))[-KS_WINDOW_SIZE:]
                self._updated_at = raw.get("updated_at")
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps({"records": self._records[-KS_WINDOW_SIZE:], "updated_at": self._updated_at}, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def record_trade(self, trade_key: str, spx_net_pnl: float) -> SimpleKillSwitchStatus:
        with self._lock:
            self._records = [r for r in self._records if r.get("key") != trade_key]
            self._records.append({"key": trade_key, "pnl": round(float(spx_net_pnl), 2)})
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
                reason = f"Rolling {n}-trade SPX P&L (${tot:,.0f}) < ${KS_PNL_FLOOR_USD:,.0f}"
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


# ---------------------------------------------------------------------------
# Live Intraday VWAP Tracker & Dual-Tranche Alert Emitter
# ---------------------------------------------------------------------------


def format_vwap_theta_alert_event(
    ticket: VwapThetaTriggeredTicket, ks_active: bool = False
) -> AlertEvent:
    strat: Literal["BULL_PUT_SPREAD", "BEAR_CALL_SPREAD"] = (
        "BULL_PUT_SPREAD" if ticket.side == "BULL_PUT" else "BEAR_CALL_SPREAD"
    )
    prefix = "BP" if ticket.side == "BULL_PUT" else "BC"
    caution = " [KS ADVISORY]" if ks_active else ""
    overlap = " [Gap-Up Trap Bear Call Active]" if ticket.gap_up_trap_overlap else ""
    return AlertEvent(
        timestamp=ticket.triggered_at,
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy=strat,
        title=(
            f"VWAP Theta ({ticket.tranche_label}){caution}: {prefix} SPX "
            f"{_fk(ticket.spx_short_strike)}{ticket.right} / Buy {_fk(ticket.spx_long_strike)}{ticket.right} "
            f"({int(ticket.width_pts)}w) @ ${ticket.spx_credit_cob:.2f} COB{overlap}"
        ),
        message=(
            f"{ticket.order_ticket_text} | XSP Ref: {ticket.xsp_order_ticket_text} | "
            f"Guardrail: {ticket.guardrail_mode} · Exit: {ticket.exit_mode} | "
            f"Spot {ticket.spot_at_trigger:,.1f} vs VWAP {ticket.vwap_at_trigger:,.1f} | "
            f"VIX {ticket.vix_at_trigger:.2f} | Max Risk ${ticket.max_risk_spx_usd:,.0f}"
        ),
        details={
            "strategy_id": "VWAP_THETA",
            "source_tag": "VWAP_THETA",
            "session_date": ticket.session_date,
            "tranche": ticket.tranche,
            "side": ticket.side,
            "triggered_cst": ticket.triggered_time_cst,
            "spot": ticket.spot_at_trigger,
            "vwap": ticket.vwap_at_trigger,
            "short_strike": ticket.spx_short_strike,
            "long_strike": ticket.spx_long_strike,
            "width_pts": int(ticket.width_pts),
            "delta_tier": int(ticket.delta_tier),
            "guardrail_mode": ticket.guardrail_mode,
            "exit_mode": ticket.exit_mode,
            "credit_nat": ticket.spx_credit_nat,
            "credit_cob": ticket.spx_credit_cob,
            "gap_up_trap_overlap": ticket.gap_up_trap_overlap,
            "ks_advisory": ks_active,
        },
    )


def format_vwap_theta_stop_alert_event(
    ticket: VwapThetaTriggeredTicket, ts_iso: str
) -> AlertEvent:
    strat: Literal["BULL_PUT_SPREAD", "BEAR_CALL_SPREAD"] = (
        "BULL_PUT_SPREAD" if ticket.side == "BULL_PUT" else "BEAR_CALL_SPREAD"
    )
    side_lbl = "Bull Put" if ticket.side == "BULL_PUT" else "Bear Call"
    deb = ticket.exit_debit_nat if ticket.exit_debit_nat is not None else 0.0
    pnl_spx = ticket.spx_nat_pnl if ticket.spx_nat_pnl is not None else 0.0
    return AlertEvent(
        timestamp=ts_iso,
        ticker="SPX",
        event_type="EXIT_STOP_LOSS",
        strategy=strat,
        title=(
            f"VWAP Theta STOP (-8pt Breach · {ticket.tranche_label}): Close {side_lbl} "
            f"{_fk(ticket.spx_short_strike)}/{_fk(ticket.spx_long_strike)}{ticket.right} "
            f"@ ~${deb:.2f} Debit (${pnl_spx:+,.0f})"
        ),
        message=(
            f"Buy-to-Close 1 SPX {_fk(ticket.spx_short_strike)}{ticket.right} / "
            f"Sell-to-Close 1 SPX {_fk(ticket.spx_long_strike)}{ticket.right} @ ~${deb:.2f} "
            f"(XSP {_fk(ticket.xsp_short_strike)}/{_fk(ticket.xsp_long_strike)}{ticket.right}) | "
            f"SPX Spot {ticket.settled_spot or 0.0:,.1f} breached short strike {_fk(ticket.spx_short_strike)} by >= 8.0 pts."
        ),
        details={
            "strategy_id": "VWAP_THETA",
            "source_tag": "VWAP_THETA",
            "session_date": ticket.session_date,
            "tranche": ticket.tranche,
            "side": ticket.side,
            "exit_reason": "-8pt Breach Stop",
            "exit_time_cst": ticket.exit_time_cst,
            "exit_spot": ticket.settled_spot,
            "exit_debit_nat": deb,
            "spx_nat_pnl": pnl_spx,
        },
    )


class VwapThetaLiveTracker:
    """Tracks causal intraday 1m VWAP, VIX_0830, 15m VWAP slope/momentum, and 09:35 & 13:00 tickets."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # session_date -> minute_cst -> [open, high, low, close]
        self._bars_by_date: dict[str, dict[int, list[float]]] = {}
        # session_date -> minute_cst -> vix
        self._vix_by_date: dict[str, dict[int, float]] = {}
        # session_date -> tranche -> VwapThetaTriggeredTicket
        self._tickets_by_date: dict[str, dict[VwapThetaTrancheId, VwapThetaTriggeredTicket]] = {}

    def get_tickets(self, session_date: str) -> list[VwapThetaTriggeredTicket]:
        with self._lock:
            dmap = self._tickets_by_date.get(session_date, {})
            return [dmap[k].model_copy() for k in ("T1_0935", "T2_1300") if k in dmap]

    def _ingest_bar_unlocked(
        self, session_date: str, m: int, spot: float, vix: float
    ) -> tuple[dict[int, list[float]], dict[int, float]]:
        day_bars = self._bars_by_date.setdefault(session_date, {})
        day_vix = self._vix_by_date.setdefault(session_date, {})
        if 510 <= m <= 905 and spot > 0.0:
            if m not in day_bars:
                day_bars[m] = [spot, spot, spot, spot]
            else:
                b = day_bars[m]
                if spot > b[1]:
                    b[1] = spot
                if spot < b[2]:
                    b[2] = spot
                b[3] = spot
            if vix > 0.0:
                day_vix[m] = vix
        return day_bars, day_vix

    def evaluate_and_step(
        self,
        snapshot: RawMarketSnapshot,
        cfg: VwapThetaConfig,
        ks_status: SimpleKillSwitchStatus,
        gap_up_trap_active: bool = False,
        allow_auto_fire: bool = False,
        override_instrument: Optional[VwapThetaInstrument] = None,
        override_width: Optional[VwapThetaWidth] = None,
        override_delta: Optional[VwapThetaDeltaTier] = None,
        override_guardrail_mode: Optional[VwapThetaGuardrailMode] = None,
        override_exit_mode: Optional[VwapThetaExitMode] = None,
    ) -> tuple[VwapThetaLiveResponse, list[AlertEvent], list[tuple[str, float]]]:
        """Returns (live_response, emitted_alert_events, newly_settled_ks_records)."""
        dt_utc = snapshot.timestamp
        if dt_utc.tzinfo is None:
            dt_utc = dt_utc.replace(tzinfo=timezone.utc)
        dt_cst = dt_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.date().isoformat()
        time_cst = dt_cst.strftime("%H:%M:%S CST")
        cur_mins = dt_cst.hour * 60 + dt_cst.minute

        inst = override_instrument or cfg.instrument
        width = override_width or cfg.width_pts
        dtier = override_delta or cfg.delta_tier
        gmode = override_guardrail_mode or cfg.guardrail_mode
        emode = override_exit_mode or cfg.exit_mode

        spot = float(snapshot.spot or 0.0)
        vix = float(snapshot.vix or 0.0)

        chain_0dte = (
            snapshot.chain.filter(pl.col("expiration").cast(pl.Utf8) == session_date)
            if not snapshot.chain.is_empty()
            else pl.DataFrame()
        )
        qmap: dict[tuple[str, float], tuple[float, float, float]] = {}
        if not chain_0dte.is_empty() and spot > 0.0:
            near = chain_0dte.filter(((pl.col("strike") - spot).abs() <= 240.0) & (pl.col("ask") > 0.02))
            for row in near.iter_rows(named=True):
                rc: Literal["C", "P"] = "C" if str(row["right"]).upper().startswith("C") else "P"
                qmap[(rc, float(row["strike"]))] = (
                    float(row["bid"] or 0.0),
                    float(row["ask"] or 0.0),
                    float(row["delta"] or 0.0),
                )

        emitted: list[AlertEvent] = []
        settled_ks: list[tuple[str, float]] = []

        with self._lock:
            day_bars, day_vix = self._ingest_bar_unlocked(session_date, cur_mins, spot, vix)
            ordered_m = sorted(m for m in day_bars.keys() if 510 <= m <= cur_mins)
            open_0830 = day_bars[ordered_m[0]][0] if ordered_m else (spot if spot > 0 else None)

            ordered_vx_m = sorted(m for m in day_vix.keys() if 510 <= m <= cur_mins)
            vix_0830 = day_vix[ordered_vx_m[0]] if ordered_vx_m else (vix if vix > 0 else None)
            dvix_open = round(vix - vix_0830, 2) if (vix_0830 is not None and vix > 0) else 0.0

            vwap_by_m: dict[int, float] = {}
            if ordered_m:
                tp_run = 0.0
                for idx_m, m_k in enumerate(ordered_m):
                    tp_run += (day_bars[m_k][1] + day_bars[m_k][2] + day_bars[m_k][3]) / 3.0
                    vwap_by_m[m_k] = tp_run / (idx_m + 1)
                vwap = vwap_by_m[ordered_m[-1]]
                prior_15 = [m_k for m_k in ordered_m if m_k <= cur_mins - 15]
                ref_m15 = prior_15[-1] if prior_15 else ordered_m[0]
                vw_slope15 = round(vwap - vwap_by_m[ref_m15], 2)
                mom15 = round(spot - day_bars[ref_m15][3], 2)
                ib_ms = [m_k for m_k in ordered_m if m_k <= 570]
                ib_hi = max(day_bars[m_k][1] for m_k in ib_ms) if ib_ms else max(day_bars[m_k][1] for m_k in ordered_m)
                ib_lo = min(day_bars[m_k][2] for m_k in ib_ms) if ib_ms else min(day_bars[m_k][2] for m_k in ordered_m)
            else:
                vwap = spot
                vw_slope15 = 0.0
                mom15 = 0.0
                ib_hi = spot if spot > 0 else None
                ib_lo = spot if spot > 0 else None

            em_pts = round(_compute_em_pts(spot, vix), 2)
            dmap = self._tickets_by_date.setdefault(session_date, {})

            # 1. Monitor active tickets for -8pt Deep-Breach Emergency Stop before 15:00 CST
            if allow_auto_fire and cur_mins < SETTLE_MINS and spot > 0.0:
                for tr_id, tk in dmap.items():
                    if tk.settled or tk.exit_mode != "DEEP_BREACH_8PT":
                        continue
                    breached = (
                        (spot <= tk.spx_short_strike - DEEP_BREACH_STOP_PTS)
                        if tk.right == "P"
                        else (spot >= tk.spx_short_strike + DEEP_BREACH_STOP_PTS)
                    )
                    if breached:
                        w_f = float(tk.width_pts)
                        qs = qmap.get((tk.right, tk.spx_short_strike))
                        ql = qmap.get((tk.right, tk.spx_long_strike))
                        if qs and ql:
                            bs, as_, _ = qs
                            bl, al, _ = ql
                            deb_nat = round(max(0.0, min(w_f, as_ - bl)), 2)
                            deb_mid = 0.5 * (bs + as_) - 0.5 * (bl + al)
                            sp_s = max(0.0, as_ - bs) + max(0.0, al - bl)
                            deb_cob = round(max(0.0, min(deb_nat, deb_mid + min(0.10 * sp_s, 0.15))), 2)
                        else:
                            intr_now = (
                                max(0.0, min(w_f, tk.spx_short_strike - spot))
                                if tk.right == "P"
                                else max(0.0, min(w_f, spot - tk.spx_short_strike))
                            )
                            deb_nat = round(min(w_f, intr_now + 0.35), 2)
                            deb_cob = round(min(w_f, intr_now + 0.20), 2)

                        tk.settled = True
                        tk.settled_spot = round(spot, 2)
                        tk.exit_reason = "-8pt Breach Stop"
                        tk.exit_time_cst = time_cst
                        tk.exit_debit_nat = deb_nat
                        tk.spx_nat_pnl = round((tk.spx_credit_nat - deb_nat) * 100.0 - SPX_FEE_RT, 2)
                        tk.spx_cob_pnl = round((tk.spx_credit_cob - deb_cob) * 100.0 - SPX_FEE_RT, 2)
                        xsp_deb = round(min(tk.xsp_width_pts, deb_nat / 10.0 * (tk.xsp_width_pts / (w_f / 10.0)) + 0.01), 3)
                        tk.xsp_nat_pnl = round((tk.xsp_credit_nat - xsp_deb) * 100.0 - XSP_FEE_RT, 2)
                        settled_ks.append((f"{session_date}:{tr_id}", tk.spx_nat_pnl))
                        emitted.append(format_vwap_theta_stop_alert_event(tk, dt_utc.isoformat()))

            # 2. Settle open tickets at >= 15:00 CST
            if cur_mins >= SETTLE_MINS and spot > 0.0:
                for tr_id, tk in dmap.items():
                    if not tk.settled:
                        w_f = float(tk.width_pts)
                        intr = (
                            max(0.0, min(w_f, tk.spx_short_strike - spot))
                            if tk.right == "P"
                            else max(0.0, min(w_f, spot - tk.spx_short_strike))
                        )
                        tk.settled = True
                        tk.settled_spot = round(spot, 2)
                        tk.exit_reason = "15:00 Cash Settle"
                        tk.exit_time_cst = "15:00 CST"
                        tk.exit_debit_nat = round(intr, 2)
                        tk.spx_nat_pnl = round((tk.spx_credit_nat - intr) * 100.0 - SPX_FEE_RT, 2)
                        tk.spx_cob_pnl = round((tk.spx_credit_cob - intr) * 100.0 - SPX_FEE_RT, 2)
                        xsp_intr = round(intr / 10.0 * (tk.xsp_width_pts / (w_f / 10.0)), 3)
                        tk.xsp_nat_pnl = round((tk.xsp_credit_nat - xsp_intr) * 100.0 - XSP_FEE_RT, 2)
                        settled_ks.append((f"{session_date}:{tr_id}", tk.spx_nat_pnl))

            # --- Tranche 1: 09:35 CST Post-IB VWAP (Bull Put if Spot >= VWAP, Bear Call if Spot < VWAP) ---
            t1_right: Literal["P", "C"] = "P" if spot >= vwap else "C"
            t1_guard_ok_ui, t1_guard_gates = check_vwap_theta_guardrails(
                tranche="T1_0935",
                right=t1_right,
                mode=gmode,
                spot=spot,
                vwap=vwap,
                open_0830=open_0830,
                dvix_open=dvix_open,
                vw_slope15=vw_slope15,
                mom15=mom15,
                em_pts=em_pts,
            )
            t1_cand = _build_candidate("T1_0935", t1_right, qmap, session_date, inst, width, dtier, emode)
            t1_ticket = dmap.get("T1_0935")
            t1_in_win = T1_START_MINS <= cur_mins <= T1_END_MINS
            t1_overlap = bool(gap_up_trap_active and t1_right == "C")

            t1_gates = [
                SimpleGateItem(
                    key="t1_window",
                    label="09:35–09:36 Entry Window",
                    passed=t1_in_win,
                    value=time_cst,
                    requirement="09:35–09:36 CST (Post-IB & Post-09:00 Macro)",
                ),
                SimpleGateItem(
                    key="t1_vwap",
                    label="Intraday VWAP Alignment",
                    passed=spot > 0.0 and vwap > 0.0,
                    value=f"Spot {spot:,.1f} {'>=' if spot >= vwap else '<'} VWAP {vwap:,.1f} ({'Bull Put' if t1_right == 'P' else 'Bear Call'})",
                    requirement="Spot >= VWAP -> Bull Put · Spot < VWAP -> Bear Call",
                ),
                *t1_guard_gates,
                SimpleGateItem(
                    key="t1_credit",
                    label=f"0DTE {dtier}Δ/{int(width)}w Spread Liquidity",
                    passed=t1_cand is not None,
                    value=f"${t1_cand.credit_nat:.2f} Nat / ${t1_cand.credit_cob:.2f} COB" if t1_cand else "No qualifying spread",
                    requirement=f"SPX Nat Credit >= ${_min_credit_spx(int(width), 'T1_0935'):.2f}",
                ),
            ]

            if allow_auto_fire and cfg.enable_0935 and t1_in_win and t1_ticket is None and spot > 0.0:
                t1_guard_ok_cfg, _ = check_vwap_theta_guardrails(
                    tranche="T1_0935",
                    right=t1_right,
                    mode=cfg.guardrail_mode,
                    spot=spot,
                    vwap=vwap,
                    open_0830=open_0830,
                    dvix_open=dvix_open,
                    vw_slope15=vw_slope15,
                    mom15=mom15,
                    em_pts=em_pts,
                )
                if t1_guard_ok_cfg:
                    spx_c = _build_candidate("T1_0935", t1_right, qmap, session_date, "SPX", cfg.width_pts, cfg.delta_tier, cfg.exit_mode)
                    xsp_c = _build_candidate("T1_0935", t1_right, qmap, session_date, "XSP", cfg.width_pts, cfg.delta_tier, cfg.exit_mode)
                    if spx_c is not None and xsp_c is not None:
                        new_t1 = VwapThetaTriggeredTicket(
                            session_date=session_date,
                            tranche="T1_0935",
                            tranche_label="09:35 Post-IB VWAP",
                            side=spx_c.side,
                            right=spx_c.right,
                            triggered_at=dt_utc.isoformat(),
                            triggered_time_cst=time_cst,
                            spot_at_trigger=round(spot, 2),
                            vwap_at_trigger=round(vwap, 2),
                            vix_at_trigger=round(vix, 2),
                            width_pts=cfg.width_pts,
                            delta_tier=cfg.delta_tier,
                            guardrail_mode=cfg.guardrail_mode,
                            exit_mode=cfg.exit_mode,
                            spx_short_strike=spx_c.spx_short_strike,
                            spx_long_strike=spx_c.spx_long_strike,
                            xsp_short_strike=xsp_c.display_short_strike,
                            xsp_long_strike=xsp_c.display_long_strike,
                            xsp_width_pts=xsp_c.display_width_pts,
                            short_delta=spx_c.short_delta,
                            spx_credit_nat=spx_c.credit_nat,
                            spx_credit_cob=spx_c.credit_cob,
                            xsp_credit_nat=xsp_c.credit_nat,
                            xsp_credit_cob=xsp_c.credit_cob,
                            max_risk_spx_usd=spx_c.max_risk_nat_usd,
                            gap_up_trap_overlap=t1_overlap,
                            order_ticket_text=spx_c.order_ticket_text,
                            xsp_order_ticket_text=xsp_c.xsp_order_ticket_text,
                        )
                        dmap["T1_0935"] = new_t1
                        t1_ticket = new_t1
                        emitted.append(format_vwap_theta_alert_event(new_t1, ks_status.active))

            if t1_ticket is not None:
                t1_state: DeskSimpleState = "CLOSED" if t1_ticket.settled else "TRIGGERED"
                if t1_ticket.settled and t1_ticket.spx_nat_pnl is not None:
                    tag = "STOPPED" if t1_ticket.exit_reason == "-8pt Breach Stop" else "SETTLED"
                    t1_lbl = f"{tag} (${t1_ticket.spx_nat_pnl:+,.0f})"
                else:
                    hold_s = "15:00 / -8pt Stop" if t1_ticket.exit_mode == "DEEP_BREACH_8PT" else "Hold to 15:00"
                    t1_lbl = f"ACTIVE {t1_ticket.side.replace('_', ' ')} — {hold_s}"
            elif not cfg.enable_0935:
                t1_state, t1_lbl = "SKIPPED", "Disabled in Live Config"
            elif cur_mins < T1_START_MINS:
                t1_state, t1_lbl = "WAITING_WINDOW", "Waiting for 09:35 CST"
            elif cur_mins > T1_END_MINS:
                t1_state, t1_lbl = ("CLOSED" if cur_mins >= SETTLE_MINS else "SKIPPED"), "09:35 Window Passed"
            elif not t1_guard_ok_ui:
                t1_state, t1_lbl = "SKIPPED", f"Blocked by {gmode} Guardrail"
            elif t1_cand is not None:
                t1_state, t1_lbl = "ARMED", f"ARMED — {t1_cand.side.replace('_', ' ')}"
            else:
                t1_state, t1_lbl = "SCANNING", "Scanning 09:35 Liquidity"

            # --- Tranche 2: 13:00 CST Afternoon Bull Put (Only when Spot >= VWAP) ---
            t2_vwap_ok = spot > 0.0 and vwap > 0.0 and spot >= vwap
            t2_guard_ok_ui, t2_guard_gates = check_vwap_theta_guardrails(
                tranche="T2_1300",
                right="P",
                mode=gmode,
                spot=spot,
                vwap=vwap,
                open_0830=open_0830,
                dvix_open=dvix_open,
                vw_slope15=vw_slope15,
                mom15=mom15,
                em_pts=em_pts,
            )
            t2_cand = (
                _build_candidate("T2_1300", "P", qmap, session_date, inst, width, dtier, emode)
                if t2_vwap_ok
                else None
            )
            t2_ticket = dmap.get("T2_1300")
            t2_in_win = T2_START_MINS <= cur_mins <= T2_END_MINS

            t2_gates = [
                SimpleGateItem(
                    key="t2_window",
                    label="13:00–13:01 Entry Window",
                    passed=t2_in_win,
                    value=time_cst,
                    requirement="13:00–13:01 CST (Afternoon Theta Cliff)",
                ),
                SimpleGateItem(
                    key="t2_vwap",
                    label="Bullish VWAP Trend Gate",
                    passed=t2_vwap_ok,
                    value=f"Spot {spot:,.1f} vs VWAP {vwap:,.1f} ({(spot - vwap):+.1f} pts)",
                    requirement="Spot >= Intraday VWAP (Bull Put Only)",
                ),
                *t2_guard_gates,
                SimpleGateItem(
                    key="t2_credit",
                    label=f"0DTE {dtier}Δ/{int(width)}w Bull Put Liquidity",
                    passed=t2_cand is not None,
                    value=f"${t2_cand.credit_nat:.2f} Nat / ${t2_cand.credit_cob:.2f} COB" if t2_cand else "No qualifying spread",
                    requirement=f"SPX Nat Credit >= ${_min_credit_spx(int(width), 'T2_1300'):.2f}",
                ),
            ]

            if allow_auto_fire and cfg.enable_1300 and t2_in_win and t2_ticket is None and t2_vwap_ok:
                t2_guard_ok_cfg, _ = check_vwap_theta_guardrails(
                    tranche="T2_1300",
                    right="P",
                    mode=cfg.guardrail_mode,
                    spot=spot,
                    vwap=vwap,
                    open_0830=open_0830,
                    dvix_open=dvix_open,
                    vw_slope15=vw_slope15,
                    mom15=mom15,
                    em_pts=em_pts,
                )
                if t2_guard_ok_cfg:
                    spx_c2 = _build_candidate("T2_1300", "P", qmap, session_date, "SPX", cfg.width_pts, cfg.delta_tier, cfg.exit_mode)
                    xsp_c2 = _build_candidate("T2_1300", "P", qmap, session_date, "XSP", cfg.width_pts, cfg.delta_tier, cfg.exit_mode)
                    if spx_c2 is not None and xsp_c2 is not None:
                        new_t2 = VwapThetaTriggeredTicket(
                            session_date=session_date,
                            tranche="T2_1300",
                            tranche_label="13:00 Afternoon Bull Put",
                            side="BULL_PUT",
                            right="P",
                            triggered_at=dt_utc.isoformat(),
                            triggered_time_cst=time_cst,
                            spot_at_trigger=round(spot, 2),
                            vwap_at_trigger=round(vwap, 2),
                            vix_at_trigger=round(vix, 2),
                            width_pts=cfg.width_pts,
                            delta_tier=cfg.delta_tier,
                            guardrail_mode=cfg.guardrail_mode,
                            exit_mode=cfg.exit_mode,
                            spx_short_strike=spx_c2.spx_short_strike,
                            spx_long_strike=spx_c2.spx_long_strike,
                            xsp_short_strike=xsp_c2.display_short_strike,
                            xsp_long_strike=xsp_c2.display_long_strike,
                            xsp_width_pts=xsp_c2.display_width_pts,
                            short_delta=spx_c2.short_delta,
                            spx_credit_nat=spx_c2.credit_nat,
                            spx_credit_cob=spx_c2.credit_cob,
                            xsp_credit_nat=xsp_c2.credit_nat,
                            xsp_credit_cob=xsp_c2.credit_cob,
                            max_risk_spx_usd=spx_c2.max_risk_nat_usd,
                            gap_up_trap_overlap=False,
                            order_ticket_text=spx_c2.order_ticket_text,
                            xsp_order_ticket_text=xsp_c2.xsp_order_ticket_text,
                        )
                        dmap["T2_1300"] = new_t2
                        t2_ticket = new_t2
                        emitted.append(format_vwap_theta_alert_event(new_t2, ks_status.active))

            if t2_ticket is not None:
                t2_state: DeskSimpleState = "CLOSED" if t2_ticket.settled else "TRIGGERED"
                if t2_ticket.settled and t2_ticket.spx_nat_pnl is not None:
                    tag2 = "STOPPED" if t2_ticket.exit_reason == "-8pt Breach Stop" else "SETTLED"
                    t2_lbl = f"{tag2} (${t2_ticket.spx_nat_pnl:+,.0f})"
                else:
                    hold_s2 = "15:00 / -8pt Stop" if t2_ticket.exit_mode == "DEEP_BREACH_8PT" else "Hold to 15:00"
                    t2_lbl = f"ACTIVE BULL PUT — {hold_s2}"
            elif not cfg.enable_1300:
                t2_state, t2_lbl = "SKIPPED", "Disabled in Live Config"
            elif cur_mins < T2_START_MINS:
                t2_state, t2_lbl = "WAITING_WINDOW", "Waiting for 13:00 CST"
            elif cur_mins > T2_END_MINS:
                t2_state, t2_lbl = ("CLOSED" if cur_mins >= SETTLE_MINS else "SKIPPED"), "13:00 Window Passed"
            elif not t2_vwap_ok:
                t2_state, t2_lbl = "SCANNING", "Spot < VWAP (Stand Down)"
            elif not t2_guard_ok_ui:
                t2_state, t2_lbl = "SKIPPED", f"Blocked by {gmode} Guardrail"
            elif t2_cand is not None:
                t2_state, t2_lbl = "ARMED", "ARMED — BULL PUT READY"
            else:
                t2_state, t2_lbl = "SCANNING", "Scanning 13:00 Liquidity"

            # Top-level desk state
            if t1_state == "TRIGGERED" or t2_state == "TRIGGERED":
                desk_state: DeskSimpleState = "TRIGGERED"
                desk_lbl = (
                    "ACTIVE POSITION — 15:00 Settle / -8pt Breach Stop"
                    if emode == "DEEP_BREACH_8PT"
                    else "ACTIVE POSITION — Hold to 15:00 Cash Settle"
                )
            elif t1_state == "ARMED" or t2_state == "ARMED":
                desk_state = "ARMED"
                desk_lbl = t1_lbl if t1_state == "ARMED" else t2_lbl
            elif cur_mins >= SETTLE_MINS:
                desk_state = "CLOSED"
                desk_lbl = "Session Settled (15:00 CST)"
            elif cur_mins < T1_START_MINS:
                desk_state = "WAITING_WINDOW"
                desk_lbl = "Waiting for 09:35 CST Post-IB VWAP"
            elif cur_mins < T2_START_MINS:
                desk_state = "WAITING_WINDOW"
                desk_lbl = "Next Window: 13:00 CST Afternoon Bull Put"
            else:
                desk_state = "SCANNING"
                desk_lbl = "Monitoring Intraday VWAP & 0DTE Chain"

            rationale = (
                f"Spot {spot:,.1f} vs VWAP {vwap:,.1f} ({(spot - vwap):+.1f} pts · 15m Slope {vw_slope15:+.2f}) · "
                f"ΔVIX {dvix_open:+.2f} · Mode {gmode} · 09:35: {t1_lbl} · 13:00: {t2_lbl}."
            )

            resp = VwapThetaLiveResponse(
                session_date=session_date,
                timestamp=dt_utc.isoformat(),
                time_cst=time_cst,
                state=desk_state,
                state_label=desk_lbl,
                instrument=inst,
                width_pts=width,
                delta_tier=dtier,
                guardrail_mode=gmode,
                exit_mode=emode,
                config=cfg.model_copy(),
                spot=round(spot, 2),
                vwap=round(vwap, 2),
                spot_vs_vwap_pts=round(spot - vwap, 2),
                open_0830=round(open_0830, 2) if open_0830 else None,
                ib_high=round(ib_hi, 2) if ib_hi else None,
                ib_low=round(ib_lo, 2) if ib_lo else None,
                vix=round(vix, 2),
                vix_0830=round(vix_0830, 2) if vix_0830 else None,
                dvix_open=dvix_open,
                vwap_slope_15m=vw_slope15,
                mom_15m=mom15,
                em_pts=em_pts,
                gap_up_trap_active=gap_up_trap_active,
                tranche_0935=VwapThetaTrancheLiveStatus(
                    tranche="T1_0935",
                    label="Tranche 1 · 09:35 CST Post-IB VWAP",
                    window_cst="09:35–09:36 CST",
                    enabled=cfg.enable_0935,
                    state=t1_state,
                    state_label=t1_lbl,
                    gates=t1_gates,
                    candidate=t1_cand,
                    triggered=t1_ticket.model_copy() if t1_ticket else None,
                    gap_up_trap_overlap=t1_overlap,
                ),
                tranche_1300=VwapThetaTrancheLiveStatus(
                    tranche="T2_1300",
                    label="Tranche 2 · 13:00 CST Afternoon Bull Put",
                    window_cst="13:00–13:01 CST",
                    enabled=cfg.enable_1300,
                    state=t2_state,
                    state_label=t2_lbl,
                    gates=t2_gates,
                    candidate=t2_cand,
                    triggered=t2_ticket.model_copy() if t2_ticket else None,
                    gap_up_trap_overlap=False,
                ),
                kill_switch=ks_status,
                rationale=rationale,
            )
            return resp, emitted, settled_ks


# ---------------------------------------------------------------------------
# Fast Cached 5-Year (2022–2026) OPRA Index v2, Backtester & Simulator
# ---------------------------------------------------------------------------


def _index_path(cache_dir: Path) -> Path:
    return cache_dir / ".vwap_theta_index_v2_SPX.pkl"


def _pack_0dte_qmap(df: pl.DataFrame, d_str: str, spot: float) -> dict[tuple[str, float], tuple[float, float, float]]:
    sub = df.filter(
        (pl.col("expiration").cast(pl.Utf8) == d_str)
        & (pl.col("ask") > 0.02)
        & ((pl.col("strike") - spot).abs() <= 240.0)
    )
    if sub.is_empty():
        return {}
    out: dict[tuple[str, float], tuple[float, float, float]] = {}
    for r, k, b, a, dl in zip(
        sub["right"].to_list(),
        sub["strike"].to_numpy(),
        sub["bid"].to_numpy(),
        sub["ask"].to_numpy(),
        sub["delta"].to_numpy(),
    ):
        rc = "C" if str(r).upper().startswith("C") else "P"
        bf = float(b) if (b is not None and not math.isnan(float(b))) else 0.0
        af = float(a) if (a is not None and not math.isnan(float(a))) else 0.0
        dlf = float(dl) if (dl is not None and not math.isnan(float(dl))) else 0.0
        out[(rc, float(k))] = (round(bf, 2), round(af, 2), round(dlf, 4))
    return out


def _build_session_record(day_dir: Path, d_str: str) -> Optional[dict[str, Any]]:
    bp, cp = day_dir / "bars.parquet", day_dir / "chains.parquet"
    if not bp.exists() or not cp.exists():
        return None
    try:
        b = pl.read_parquet(bp).sort("bar_epoch")
    except Exception:
        return None
    if b.height < 60:
        return None

    eps = b["bar_epoch"].to_numpy()
    opens = b["open"].to_numpy()
    highs = b["high"].to_numpy()
    lows = b["low"].to_numpy()
    closes = b["close"].to_numpy()
    vixs = b["vix"].to_numpy()

    ep_by_min: dict[int, int] = {}
    c_by_min: dict[int, float] = {}
    vw_by_min: dict[int, float] = {}
    vx_by_min: dict[int, float] = {}
    open_0830: Optional[float] = None
    vix_0830: Optional[float] = None
    tp_sum = 0.0
    tp_cnt = 0

    for j in range(len(eps)):
        dt = datetime.fromtimestamp(int(eps[j]), tz=timezone.utc).astimezone(CENTRAL_TZ)
        m = dt.hour * 60 + dt.minute
        if 510 <= m <= 900:
            if open_0830 is None:
                open_0830 = float(opens[j])
                vix_0830 = float(vixs[j])
            c_val = float(closes[j])
            vx_val = float(vixs[j])
            tp_sum += (float(highs[j]) + float(lows[j]) + c_val) / 3.0
            tp_cnt += 1
            ep_by_min[m] = int(eps[j])
            c_by_min[m] = c_val
            vw_by_min[m] = tp_sum / tp_cnt
            vx_by_min[m] = vx_val

    if open_0830 is None:
        open_0830 = float(opens[0])
    if vix_0830 is None:
        vix_0830 = float(vixs[0])

    # stats[m] = (spot, vwap, vix, dvix_open, vw_slope15, mom15, em_pts)
    stats: dict[int, tuple[float, float, float, float, float, float, float]] = {}
    rth_mins = sorted(c_by_min.keys())
    for m in (575, 576, 780, 781):
        if m not in c_by_min:
            continue
        sp = c_by_min[m]
        vw = vw_by_min[m]
        vx = vx_by_min[m]
        prev_ms = [k for k in rth_mins if k <= m - 15]
        ref_m = prev_ms[-1] if prev_ms else rth_mins[0]
        vw_s15 = round(vw - vw_by_min[ref_m], 4)
        m15 = round(sp - c_by_min[ref_m], 4)
        dvx = round(vx - vix_0830, 4)
        em_p = round(_compute_em_pts(sp, vx), 4)
        stats[m] = (sp, vw, vx, dvx, vw_s15, m15, em_p)

    wanted_eps = [ep_by_min[m] for m in (575, 576, 780, 781) if m in ep_by_min]
    if not wanted_eps:
        return None
    try:
        ch = pl.scan_parquet(cp).filter(pl.col("bar_epoch").is_in(wanted_eps)).collect()
    except Exception:
        return None
    if ch.is_empty():
        return None

    q: dict[int, dict[tuple[str, float], tuple[float, float, float]]] = {}
    for m in (575, 576, 780, 781):
        if m in ep_by_min and m in stats:
            sub_m = ch.filter(pl.col("bar_epoch") == ep_by_min[m])
            if not sub_m.is_empty():
                q[m] = _pack_0dte_qmap(sub_m, d_str, stats[m][0])

    if not q.get(575) and not q.get(780):
        return None

    # Precompute honest causal +1m OPRA exit quotes for -8pt Deep-Breach Stop across (em, width, delta_tier)
    # Only scans extra epochs in chains.parquet on the ~10% of days where Spot actually breaches Short_Strike by 8 pts!
    pending_breaches: list[tuple[int, int, int, Literal["P", "C"], float, float, int]] = []
    fill_eps: set[int] = set()
    fill_strikes: set[float] = set()

    for tr_id, em in (("T1_0935", 575), ("T2_1300", 780)):
        if em not in stats or em not in q or not q[em]:
            continue
        sp_e, vw_e = stats[em][0], stats[em][1]
        if tr_id == "T2_1300" and sp_e < vw_e:
            continue
        right_e: Literal["P", "C"] = "P" if sp_e >= vw_e else "C"
        post_ms = [k for k in rth_mins if em < k < 900]
        if not post_ms:
            continue
        for dtier in (12, 15):
            for w_i in (10, 15, 20):
                min_cr = _min_credit_spx(w_i, tr_id)  # type: ignore[arg-type]
                found = _find_vert_credit(q[em], right_e, dtier / 100.0, float(w_i), min_cr)
                if found is None:
                    continue
                ks, kl, _, _, _ = found
                m_trig: Optional[int] = None
                for m_b in post_ms:
                    sp_b = c_by_min[m_b]
                    if (right_e == "P" and sp_b <= ks - DEEP_BREACH_STOP_PTS) or (
                        right_e == "C" and sp_b >= ks + DEEP_BREACH_STOP_PTS
                    ):
                        m_trig = m_b
                        break
                if m_trig is None:
                    continue
                next_ms = [k for k in post_ms if k >= m_trig + 1]
                if not next_ms:
                    # Triggered on 14:59 close -> next bar is 15:00 cash settlement
                    continue
                m_fill = next_ms[0]
                pending_breaches.append((em, w_i, dtier, right_e, ks, kl, m_fill))
                fill_eps.add(ep_by_min[m_fill])
                fill_strikes.add(ks)
                fill_strikes.add(kl)

    breach8: dict[tuple[int, int, int], tuple[int, float, float, float]] = {}
    if pending_breaches and fill_eps:
        try:
            ch_b = (
                pl.scan_parquet(cp)
                .filter(
                    (pl.col("expiration").cast(pl.Utf8) == d_str)
                    & (pl.col("bar_epoch").is_in(list(fill_eps)))
                    & (pl.col("strike").is_in(list(fill_strikes)))
                )
                .collect()
            )
            qb_map: dict[tuple[int, str, float], tuple[float, float]] = {}
            for ep_v, r_v, k_v, b_v, a_v in zip(
                ch_b["bar_epoch"].to_numpy(),
                ch_b["right"].to_list(),
                ch_b["strike"].to_numpy(),
                ch_b["bid"].to_numpy(),
                ch_b["ask"].to_numpy(),
            ):
                rc = "C" if str(r_v).upper().startswith("C") else "P"
                bf = float(b_v) if (b_v is not None and not math.isnan(float(b_v))) else 0.0
                af = float(a_v) if (a_v is not None and not math.isnan(float(a_v))) else 0.0
                qb_map[(int(ep_v), rc, float(k_v))] = (bf, af)

            for em, w_i, dtier, right_e, ks, kl, m_fill in pending_breaches:
                ep_f = ep_by_min[m_fill]
                qs = qb_map.get((ep_f, right_e, ks))
                ql = qb_map.get((ep_f, right_e, kl))
                sp_f = round(c_by_min[m_fill], 2)
                w_f = float(w_i)
                if qs and ql and qs[1] > 0.0:
                    bs, as_ = qs
                    bl, al = ql
                    deb_nat = round(max(0.0, min(w_f, as_ - bl)), 2)
                    deb_mid = 0.5 * (bs + as_) - 0.5 * (bl + al)
                    sp_s = max(0.0, as_ - bs) + max(0.0, al - bl)
                    deb_cob = round(max(0.0, min(deb_nat, deb_mid + min(0.10 * sp_s, 0.15))), 2)
                    breach8[(em, w_i, dtier)] = (m_fill, sp_f, deb_nat, deb_cob)
        except Exception:
            pass

    return {
        "date": d_str,
        "open_0830": round(float(open_0830), 2),
        "vix_0830": round(float(vix_0830), 2),
        "close_1500": round(float(closes[-1]), 2),
        "stats": stats,
        "q": q,
        "breach8": breach8,
    }


def _load_or_build_index(cache_dir: Path) -> dict[str, dict[str, Any]]:
    global _INDEX_MEM, _INDEX_CHECKED_AT
    with _INDEX_LOCK:
        now = time.monotonic()
        if _INDEX_MEM is not None and (now - _INDEX_CHECKED_AT) < _INDEX_TTL_SECS:
            return _INDEX_MEM
        dates = list_vwap_theta_dates(cache_dir, "SPX")
        if _INDEX_MEM is not None:
            missing_mem = [d for d in dates if d not in _INDEX_MEM and d not in _INDEX_SKIPPED_DATES]
            if not missing_mem:
                _INDEX_CHECKED_AT = now
                return _INDEX_MEM
        idx_p = _index_path(cache_dir)
        cached: dict[str, dict[str, Any]] = _INDEX_MEM if _INDEX_MEM is not None else {}
        if not cached and idx_p.exists():
            try:
                obj = pickle.loads(idx_p.read_bytes())
                if isinstance(obj, dict):
                    cached = obj
            except Exception:
                cached = {}
        missing = [d for d in dates if d not in cached and d not in _INDEX_SKIPPED_DATES]
        if missing:
            added = 0
            for d_str in missing:
                rec = _build_session_record(cache_dir / f"SPX_{d_str}_1m", d_str)
                if rec is not None:
                    cached[d_str] = rec
                    added += 1
                else:
                    _INDEX_SKIPPED_DATES.add(d_str)
            if added > 0:
                _BT_RESP_CACHE.clear()
                try:
                    idx_p.write_bytes(pickle.dumps(cached, protocol=pickle.HIGHEST_PROTOCOL))
                except Exception:
                    pass
        _INDEX_MEM = cached
        _INDEX_CHECKED_AT = now
        return cached


def _sub_stats(arr: list[VwapThetaTradeRecord]) -> VwapThetaSubStats:
    n = len(arr)
    if n == 0:
        return VwapThetaSubStats()
    w = sum(1 for x in arr if x.won)
    gp = sum(x.natural_pnl for x in arr if x.natural_pnl > 0)
    gl = sum(abs(x.natural_pnl) for x in arr if x.natural_pnl <= 0)
    return VwapThetaSubStats(
        trades=n,
        wins=w,
        win_rate_pct=round(w / n * 100.0, 1),
        net_nat_pnl=round(sum(x.natural_pnl for x in arr), 2),
        net_cob_pnl=round(sum(x.limit_pnl for x in arr), 2),
        profit_factor=round(gp / gl, 2) if gl > 1e-6 else (99.0 if gp > 0 else 0.0),
    )


def run_vwap_theta_backtest(
    req: VwapThetaBacktestRequest, cache_dir: Path
) -> VwapThetaBacktestResponse:
    index = _load_or_build_index(cache_dir)
    all_dates = sorted(index.keys())
    cache_key = (
        req.instrument,
        int(req.width_pts),
        int(req.delta_tier),
        req.guardrail_mode,
        req.exit_mode,
        req.tranche_filter,
        req.side_filter,
        req.start_date or "",
        req.end_date or "",
        all_dates[-1] if all_dates else "",
        len(all_dates),
    )
    hit = _BT_RESP_CACHE.get(cache_key)
    if hit is not None:
        return hit

    inst = req.instrument
    is_xsp = inst == "XSP"
    w_spx = float(req.width_pts)
    w_disp = round(w_spx / 10.0, 1) if is_xsp else w_spx
    fee_rt = XSP_FEE_RT if is_xsp else SPX_FEE_RT
    target_d = float(req.delta_tier) / 100.0
    tkr = "XSP" if is_xsp else "SPX"

    if not all_dates:
        return VwapThetaBacktestResponse(
            instrument=inst,
            width_pts=req.width_pts,
            delta_tier=req.delta_tier,
            guardrail_mode=req.guardrail_mode,
            exit_mode=req.exit_mode,
            tranche_filter=req.tranche_filter,
            side_filter=req.side_filter,
            start_date=req.start_date or "",
            end_date=req.end_date or "",
            fee_round_trip_usd=fee_rt,
            summary=VwapThetaBacktestSummary(instrument=inst, width_pts=w_disp, delta_tier=req.delta_tier),
        )

    trades: list[VwapThetaTradeRecord] = []

    for d in all_dates:
        if req.start_date and d < req.start_date:
            continue
        if req.end_date and d > req.end_date:
            continue
        rec = index[d]
        open_0830 = float(rec["open_0830"])
        settle = float(rec["close_1500"])
        stats = rec["stats"]
        q = rec["q"]
        breach8: dict[tuple[int, int, int], tuple[int, float, float, float]] = rec.get("breach8", {})

        tranche_specs: list[tuple[VwapThetaTrancheId, int, str, str]] = [
            ("T1_0935", 575, "09:35 CST", "09:35 Post-IB VWAP"),
            ("T2_1300", 780, "13:00 CST", "13:00 Afternoon Bull Put"),
        ]
        for tr_id, em, time_lbl, tr_lbl in tranche_specs:
            if req.tranche_filter != "ALL" and req.tranche_filter != tr_id:
                continue
            if em not in stats or em not in q or not q[em]:
                continue
            st_row = stats[em]
            sp, vw, vx = float(st_row[0]), float(st_row[1]), float(st_row[2])
            dvx = float(st_row[3]) if len(st_row) > 3 else 0.0
            vw_s15 = float(st_row[4]) if len(st_row) > 4 else 0.0
            m15 = float(st_row[5]) if len(st_row) > 5 else 0.0
            em_p = float(st_row[6]) if len(st_row) > 6 else _compute_em_pts(sp, vx)

            if tr_id == "T2_1300" and sp < vw:
                continue
            right: Literal["P", "C"] = "P" if sp >= vw else "C"
            side: Literal["BULL_PUT", "BEAR_CALL"] = "BULL_PUT" if right == "P" else "BEAR_CALL"
            if req.side_filter != "ALL" and req.side_filter != side:
                continue

            guard_ok, _ = check_vwap_theta_guardrails(
                tranche=tr_id,
                right=right,
                mode=req.guardrail_mode,
                spot=sp,
                vwap=vw,
                open_0830=open_0830,
                dvix_open=dvx,
                vw_slope15=vw_s15,
                mom15=m15,
                em_pts=em_p,
            )
            if not guard_ok:
                continue

            min_cr = _min_credit_spx(int(req.width_pts), tr_id)
            found = _find_vert_credit(q[em], right, target_d, w_spx, min_cr)
            if found is None:
                continue
            ks, kl, cr_nat, cr_cob, dls = found

            cr_d1 = cr_nat
            q_next = q.get(em + 1)
            if q_next and (right, ks) in q_next and (right, kl) in q_next:
                c1 = round(q_next[(right, ks)][0] - q_next[(right, kl)][1], 2)
                if c1 > 0.10:
                    cr_d1 = c1

            b_hit = breach8.get((em, int(req.width_pts), int(req.delta_tier))) if req.exit_mode == "DEEP_BREACH_8PT" else None
            if b_hit is not None:
                m_fill, spot_fill, exit_deb_nat_spx, exit_deb_cob_spx = b_hit
                exit_time_lbl = f"{m_fill // 60:02d}:{m_fill % 60:02d} CST"
                exit_reason_lbl = "-8pt Breach Stop"
                exit_spot_val = spot_fill
            else:
                intr_spx = max(0.0, min(w_spx, ks - settle)) if right == "P" else max(0.0, min(w_spx, settle - ks))
                exit_deb_nat_spx = intr_spx
                exit_deb_cob_spx = intr_spx
                exit_time_lbl = "15:00 CST"
                exit_reason_lbl = "15:00 Cash Settle"
                exit_spot_val = settle

            if is_xsp:
                d_ks = round(ks / 10.0, 1)
                d_kl = round(kl / 10.0, 1)
                d_nat = round(max(0.02, cr_nat / 10.0 - 0.01), 2)
                d_cob = round(max(d_nat, cr_cob / 10.0), 2)
                d_d1 = round(max(0.02, cr_d1 / 10.0 - 0.01), 2)
                if b_hit is not None:
                    deb_n_d = min(w_disp, exit_deb_nat_spx / 10.0 + 0.01)
                    deb_c_d = min(deb_n_d, exit_deb_cob_spx / 10.0)
                else:
                    deb_n_d = exit_deb_nat_spx / 10.0
                    deb_c_d = exit_deb_cob_spx / 10.0
                nat_pnl = round((d_nat - deb_n_d) * 100.0 - fee_rt, 2)
                cob_pnl = round((d_cob - deb_c_d) * 100.0 - fee_rt, 2)
                d1_pnl = round((d_d1 - deb_n_d) * 100.0 - fee_rt, 2)
                max_risk = round(max(20.0, (w_disp - d_nat) * 100.0), 2)
                w_lbl = f"${_fk(w_disp)}w"
            else:
                d_ks, d_kl = ks, kl
                d_nat, d_cob = cr_nat, cr_cob
                nat_pnl = round((cr_nat - exit_deb_nat_spx) * 100.0 - fee_rt, 2)
                cob_pnl = round((cr_cob - exit_deb_cob_spx) * 100.0 - fee_rt, 2)
                d1_pnl = round((cr_d1 - exit_deb_nat_spx) * 100.0 - fee_rt, 2)
                max_risk = round(max(50.0, (w_spx - cr_nat) * 100.0), 2)
                w_lbl = f"{int(w_spx)}w"

            prefix_c = "BP" if right == "P" else "BC"
            trades.append(
                VwapThetaTradeRecord(
                    date=d,
                    tranche=tr_id,
                    tranche_label=tr_lbl,
                    side=side,
                    right=right,
                    instrument=inst,
                    entry_time_cst=time_lbl,
                    exit_time_cst=exit_time_lbl,
                    exit_reason=exit_reason_lbl,
                    spot_entry=round(sp, 2),
                    vwap_entry=round(vw, 2),
                    spot_settle=round(exit_spot_val, 2),
                    vix=round(vx, 2),
                    dvix_open=round(dvx, 2),
                    vwap_slope_15m=round(vw_s15, 2),
                    short_strike=d_ks,
                    long_strike=d_kl,
                    width_pts=w_disp,
                    short_delta=dls,
                    credit_nat=d_nat,
                    credit_cob=d_cob,
                    max_risk_usd=max_risk,
                    natural_pnl=nat_pnl,
                    limit_pnl=cob_pnl,
                    delay1m_pnl=d1_pnl,
                    won=nat_pnl > 0.0,
                    contract=f"{prefix_c} {tkr} {_fk(d_ks)}{right} / Buy {_fk(d_kl)}{right} ({w_lbl})",
                )
            )

    # Aggregate daily equity curve (combining T1 + T2 on same date for true daily drawdown!)
    by_day: dict[str, list[VwapThetaTradeRecord]] = defaultdict(list)
    by_y: dict[str, list[VwapThetaTradeRecord]] = defaultdict(list)
    for t in trades:
        by_day[t.date].append(t)
        by_y[t.date[:4]].append(t)

    eq_curve: list[Last30mEquityPoint] = []
    cum_nat = cum_cob = peak = max_dd = 0.0
    daily_pnls: list[float] = []
    for d_k in sorted(by_day.keys()):
        arr = by_day[d_k]
        dn = sum(x.natural_pnl for x in arr)
        dc = sum(x.limit_pnl for x in arr)
        daily_pnls.append(dn)
        cum_nat += dn
        cum_cob += dc
        if cum_nat > peak:
            peak = cum_nat
        dd = cum_nat - peak
        if dd < max_dd:
            max_dd = dd
        eq_curve.append(
            Last30mEquityPoint(
                date=d_k,
                daily_limit_pnl=round(dc, 2),
                cumulative_limit_pnl=round(cum_cob, 2),
                cumulative_natural_pnl=round(cum_nat, 2),
                is_win=dn > 0.0,
            )
        )

    yearly: list[Last30mPeriodPnl] = []
    for yr in sorted(by_y.keys()):
        arr = by_y[yr]
        yearly.append(
            Last30mPeriodPnl(
                period=yr,
                trades=len(arr),
                wins=sum(1 for x in arr if x.won),
                limit_pnl=round(sum(x.limit_pnl for x in arr), 2),
                natural_pnl=round(sum(x.natural_pnl for x in arr), 2),
            )
        )

    n = len(trades)
    wins = sum(1 for x in trades if x.won)
    gp_n = sum(x.natural_pnl for x in trades if x.natural_pnl > 0)
    gl_n = sum(abs(x.natural_pnl) for x in trades if x.natural_pnl <= 0)
    gp_c = sum(x.limit_pnl for x in trades if x.limit_pnl > 0)
    gl_c = sum(abs(x.limit_pnl) for x in trades if x.limit_pnl <= 0)
    d_arr = np.array(daily_pnls, dtype=np.float64) if daily_pnls else np.array([])
    sd = float(d_arr.std(ddof=1)) if len(d_arr) > 1 else 0.0
    t_stat = float(d_arr.mean() / (sd / math.sqrt(len(d_arr)))) if (len(d_arr) > 1 and sd > 1e-6) else 0.0

    summary = VwapThetaBacktestSummary(
        instrument=inst,
        width_pts=w_disp,
        delta_tier=req.delta_tier,
        total_trades=n,
        wins=wins,
        losses=n - wins,
        win_rate_pct=round(wins / n * 100.0, 1) if n else 0.0,
        net_nat_pnl=round(cum_nat, 2),
        net_cob_pnl=round(cum_cob, 2),
        net_delay1m_pnl=round(sum(x.delay1m_pnl for x in trades), 2),
        profit_factor_nat=round(gp_n / gl_n, 2) if gl_n > 1e-6 else (99.0 if gp_n > 0 else 0.0),
        profit_factor_cob=round(gp_c / gl_c, 2) if gl_c > 1e-6 else (99.0 if gp_c > 0 else 0.0),
        max_dd_nat=round(max_dd, 2),
        calmar=round(cum_nat / max(1.0, abs(max_dd)), 2) if cum_nat > 0 else 0.0,
        avg_risk_usd=round(sum(x.max_risk_usd for x in trades) / n, 2) if n else 0.0,
        green_years=sum(1 for y in yearly if y.natural_pnl > 0),
        total_years=len(yearly),
        t_stat=round(t_stat, 2),
        t1_0935=_sub_stats([x for x in trades if x.tranche == "T1_0935"]),
        t2_1300=_sub_stats([x for x in trades if x.tranche == "T2_1300"]),
        bull_puts=_sub_stats([x for x in trades if x.side == "BULL_PUT"]),
        bear_calls=_sub_stats([x for x in trades if x.side == "BEAR_CALL"]),
    )

    resp = VwapThetaBacktestResponse(
        instrument=inst,
        width_pts=req.width_pts,
        delta_tier=req.delta_tier,
        guardrail_mode=req.guardrail_mode,
        exit_mode=req.exit_mode,
        tranche_filter=req.tranche_filter,
        side_filter=req.side_filter,
        start_date=req.start_date or all_dates[0],
        end_date=req.end_date or all_dates[-1],
        fee_round_trip_usd=fee_rt,
        summary=summary,
        equity_curve=eq_curve,
        yearly=yearly,
        trades=trades,
    )
    if len(_BT_RESP_CACHE) > 96:
        _BT_RESP_CACHE.clear()
    _BT_RESP_CACHE[cache_key] = resp
    return resp


def _parse_hm_mins(raw: str) -> int:
    s = (raw or "").replace("CST", "").strip()
    parts = s.split(":")
    if len(parts) >= 2:
        try:
            return int(parts[0]) * 60 + int(parts[1])
        except ValueError:
            pass
    return 900


def simulate_vwap_theta_day(
    req: VwapThetaSimRequest, cache_dir: Path
) -> VwapThetaSimResponse:
    dates = list_vwap_theta_dates(cache_dir, "SPX")
    d = req.date
    day_dir = cache_dir / f"SPX_{d}_1m"
    bp, cp = day_dir / "bars.parquet", day_dir / "chains.parquet"
    if not bp.exists() or not cp.exists():
        return VwapThetaSimResponse(
            date=d,
            instrument=req.instrument,
            width_pts=req.width_pts,
            delta_tier=req.delta_tier,
            guardrail_mode=req.guardrail_mode,
            exit_mode=req.exit_mode,
            available_dates=list(reversed(dates)),
        )

    bt = run_vwap_theta_backtest(
        VwapThetaBacktestRequest(
            instrument=req.instrument,
            width_pts=req.width_pts,
            delta_tier=req.delta_tier,
            guardrail_mode=req.guardrail_mode,
            exit_mode=req.exit_mode,
            start_date=d,
            end_date=d,
        ),
        cache_dir=cache_dir,
    )

    b = pl.read_parquet(bp).sort("bar_epoch")
    eps = b["bar_epoch"].to_numpy()
    highs = b["high"].to_numpy()
    lows = b["low"].to_numpy()
    closes = b["close"].to_numpy()
    opens = b["open"].to_numpy()
    vixs = b["vix"].to_numpy()

    is_xsp = req.instrument == "XSP"
    fee_rt = XSP_FEE_RT if is_xsp else SPX_FEE_RT
    t1 = next((t for t in bt.trades if t.tranche == "T1_0935"), None)
    t2 = next((t for t in bt.trades if t.tranche == "T2_1300"), None)
    t1_exit_m = _parse_hm_mins(t1.exit_time_cst) if t1 else 900
    t2_exit_m = _parse_hm_mins(t2.exit_time_cst) if t2 else 900
    extra_ms = {575, 780, 900, t1_exit_m, t2_exit_m}

    # Sample every 5 minutes + exact entry/stop/settle minutes
    tp_sum = 0.0
    tp_cnt = 0
    sample_rows: list[tuple[int, int, float, float, float]] = []
    for j in range(len(eps)):
        dt = datetime.fromtimestamp(int(eps[j]), tz=timezone.utc).astimezone(CENTRAL_TZ)
        m = dt.hour * 60 + dt.minute
        if m >= 510:
            tp_sum += (float(highs[j]) + float(lows[j]) + float(closes[j])) / 3.0
            tp_cnt += 1
        if 510 <= m <= 900 and (m % 5 == 0 or m in extra_ms):
            sample_rows.append((m, int(eps[j]), float(closes[j]), tp_sum / max(1, tp_cnt), float(vixs[j])))

    wanted_strikes: set[float] = set()
    for tr in (t1, t2):
        if tr is not None:
            ks_spx = round(tr.short_strike * 10.0) if is_xsp else tr.short_strike
            kl_spx = round(tr.long_strike * 10.0) if is_xsp else tr.long_strike
            wanted_strikes.add(float(ks_spx))
            wanted_strikes.add(float(kl_spx))

    q_by_ep: dict[int, dict[tuple[str, float], tuple[float, float]]] = defaultdict(dict)
    if wanted_strikes:
        sample_eps = [r[1] for r in sample_rows]
        try:
            ch = (
                pl.scan_parquet(cp)
                .filter(
                    (pl.col("expiration").cast(pl.Utf8) == d)
                    & (pl.col("bar_epoch").is_in(sample_eps))
                    & (pl.col("strike").is_in(list(wanted_strikes)))
                )
                .collect()
            )
            for ep, r_c, k_v, b_v, a_v in zip(
                ch["bar_epoch"].to_numpy(),
                ch["right"].to_list(),
                ch["strike"].to_numpy(),
                ch["bid"].to_numpy(),
                ch["ask"].to_numpy(),
            ):
                rc = "C" if str(r_c).upper().startswith("C") else "P"
                q_by_ep[int(ep)][(rc, float(k_v))] = (float(b_v or 0.0), float(a_v or 0.0))
        except Exception:
            pass

    def _mtm(tr: Optional[VwapThetaTradeRecord], m: int, ep: int, start_m: int, exit_m: int) -> float:
        if tr is None or m < start_m:
            return 0.0
        if m >= exit_m or m >= 900:
            return tr.natural_pnl
        ks_spx = float(round(tr.short_strike * 10.0) if is_xsp else tr.short_strike)
        kl_spx = float(round(tr.long_strike * 10.0) if is_xsp else tr.long_strike)
        qm = q_by_ep.get(ep, {})
        qs = qm.get((tr.right, ks_spx))
        ql = qm.get((tr.right, kl_spx))
        if qs and ql:
            deb_spx = max(0.0, qs[1] - ql[0])
            deb_d = deb_spx / 10.0 if is_xsp else deb_spx
            return round((tr.credit_nat - deb_d) * 100.0 - fee_rt, 2)
        return 0.0

    frames: list[VwapThetaSimFrame] = []
    for idx_f, (m, ep, sp, vw, vx) in enumerate(sample_rows):
        p1 = _mtm(t1, m, ep, 575, t1_exit_m)
        p2 = _mtm(t2, m, ep, 780, t2_exit_m)
        note: Optional[str] = None
        if m == 575 and t1 is not None:
            note = f"ENTRY 09:35 ({req.guardrail_mode}): {t1.contract} @ ${t1.credit_nat:.2f} Nat"
        elif t1 is not None and t1_exit_m < 900 and m == t1_exit_m:
            note = f"STOP -8pt BREACH ({t1.exit_time_cst}): Closed 09:35 {t1.contract} · ${p1:+,.0f}"
        elif m == 780 and t2 is not None:
            note = f"ENTRY 13:00 ({req.guardrail_mode}): {t2.contract} @ ${t2.credit_nat:.2f} Nat"
        elif t2 is not None and t2_exit_m < 900 and m == t2_exit_m:
            note = f"STOP -8pt BREACH ({t2.exit_time_cst}): Closed 13:00 {t2.contract} · ${p2:+,.0f}"
        elif m == 900 and (t1 is not None or t2 is not None):
            note = f"15:00 SESSION CLOSE @ {sp:,.2f} · Total ${(p1 + p2):+,.0f}"
        frames.append(
            VwapThetaSimFrame(
                bar_index=idx_f,
                time_cst=f"{m // 60:02d}:{m % 60:02d} CST",
                spot=round(sp, 2),
                vwap=round(vw, 2),
                vix=round(vx, 2),
                t1_mtm_pnl=p1,
                t2_mtm_pnl=p2,
                total_mtm_pnl=round(p1 + p2, 2),
                event_note=note,
            )
        )

    return VwapThetaSimResponse(
        date=d,
        instrument=req.instrument,
        width_pts=req.width_pts,
        delta_tier=req.delta_tier,
        guardrail_mode=req.guardrail_mode,
        exit_mode=req.exit_mode,
        available_dates=list(reversed(dates)),
        open_0830=round(float(opens[0]), 2),
        close_1500=round(float(closes[-1]), 2),
        trades=bt.trades,
        frames=frames,
    )
