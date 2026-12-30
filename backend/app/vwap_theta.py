"""VWAP Theta Desk — Dual-Tranche High-Frequency 0DTE Credit Spread Desk.

Strictly excluded from 3K & 5K Challenge; routed to Consolidated Alerts + Email/Push:
  - Tranche 1 (09:35 CST Post-IB VWAP):
      * SPX >= Intraday VWAP -> Sell 0DTE 15Δ (or 12Δ) Bull Put Credit Spread (10w/15w/20w), cash settle 15:00 CST.
      * SPX <  Intraday VWAP -> Sell 0DTE 15Δ (or 12Δ) Bear Call Credit Spread (10w/15w/20w), cash settle 15:00 CST.
      * Displays advisory "Gap-Up Trap Bear Call active" badge when Gap-Up Trap already fired at 09:30 CST,
        while firing independently so Live & Historical remain 100% consistent.
  - Tranche 2 (13:00 CST Afternoon Theta-Cliff Bull Put):
      * SPX >= Intraday VWAP -> Sell 0DTE 15Δ (or 12Δ) Bull Put Credit Spread (10w/15w/20w), cash settle 15:00 CST.

Honest SPX vs XSP (1/10th Mini-SPX) Scaling:
  - SPX: $2.60 round-trip fees ($1.30/leg).
  - XSP Historical: exact 1/10th scaling (10w->$1w, 15w->$1.5w ref, 20w->$2w) + $0.01 entry spread cushion + $2.60 RT fees.
  - XSP Live Order Tickets: clean integer $1w / $2w / $2w strikes matching real $1 XSP strike increments.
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

    spx_ticket = (
        f"Sell 1 SPX {_fk(ks)}{right} / Buy 1 SPX {_fk(kl)}{right} ({int(width_pts)}w {side_lbl}) "
        f"@ ${cr_cob:.2f} COB Limit (Nat ${cr_nat:.2f}) · Hold to 15:00 CST Cash Settle"
    )
    xsp_ticket = (
        f"Sell 1 XSP {_fk(xsp_ks)}{right} / Buy 1 XSP {_fk(xsp_kl)}{right} (${int(xsp_w)}w {side_lbl}) "
        f"@ ${xsp_cr_cob:.2f} Limit (Nat ${xsp_cr_nat:.2f}) · Hold to 15:00 CST Cash Settle"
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
    side_lbl = "Bull Put" if ticket.side == "BULL_PUT" else "Bear Call"
    caution = " [KS ADVISORY]" if ks_active else ""
    overlap = " [Gap-Up Trap Bear Call Active]" if ticket.gap_up_trap_overlap else ""
    return AlertEvent(
        timestamp=ticket.triggered_at,
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy=strat,
        title=(
            f"VWAP Theta ({ticket.tranche_label}){caution}: {side_lbl} "
            f"{_fk(ticket.spx_short_strike)}/{_fk(ticket.spx_long_strike)}{ticket.right} "
            f"({int(ticket.width_pts)}w) @ ${ticket.spx_credit_cob:.2f} COB{overlap}"
        ),
        message=(
            f"{ticket.order_ticket_text} | XSP Ref: {ticket.xsp_order_ticket_text} | "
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
            "credit_nat": ticket.spx_credit_nat,
            "credit_cob": ticket.spx_credit_cob,
            "gap_up_trap_overlap": ticket.gap_up_trap_overlap,
            "ks_advisory": ks_active,
        },
    )


class VwapThetaLiveTracker:
    """Tracks causal intraday 1m VWAP, IB High/Low, and both 09:35 & 13:00 fired tickets."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # session_date -> minute_cst -> [open, high, low, close]
        self._bars_by_date: dict[str, dict[int, list[float]]] = {}
        # session_date -> tranche -> VwapThetaTriggeredTicket
        self._tickets_by_date: dict[str, dict[VwapThetaTrancheId, VwapThetaTriggeredTicket]] = {}

    def get_tickets(self, session_date: str) -> list[VwapThetaTriggeredTicket]:
        with self._lock:
            dmap = self._tickets_by_date.get(session_date, {})
            return [dmap[k].model_copy() for k in ("T1_0935", "T2_1300") if k in dmap]

    def _ingest_bar_unlocked(self, session_date: str, m: int, spot: float) -> dict[int, list[float]]:
        day_bars = self._bars_by_date.setdefault(session_date, {})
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
        return day_bars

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

        spot = float(snapshot.spot or 0.0)
        vix = float(snapshot.vix or 0.0)

        chain_0dte = (
            snapshot.chain.filter(pl.col("expiration").cast(pl.Utf8) == session_date)
            if not snapshot.chain.is_empty()
            else pl.DataFrame()
        )
        qmap: dict[tuple[str, float], tuple[float, float, float]] = {}
        if not chain_0dte.is_empty() and spot > 0.0:
            near = chain_0dte.filter(((pl.col("strike") - spot).abs() <= 220.0) & (pl.col("ask") > 0.02))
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
            day_bars = self._ingest_bar_unlocked(session_date, cur_mins, spot)
            ordered_m = sorted(m for m in day_bars.keys() if 510 <= m <= cur_mins)
            open_0830 = day_bars[ordered_m[0]][0] if ordered_m else (spot if spot > 0 else None)
            if ordered_m:
                vwap = float(np.mean([(day_bars[m][1] + day_bars[m][2] + day_bars[m][3]) / 3.0 for m in ordered_m]))
                ib_ms = [m for m in ordered_m if m <= 570]
                ib_hi = max(day_bars[m][1] for m in ib_ms) if ib_ms else max(day_bars[m][1] for m in ordered_m)
                ib_lo = min(day_bars[m][2] for m in ib_ms) if ib_ms else min(day_bars[m][2] for m in ordered_m)
            else:
                vwap = spot
                ib_hi = spot if spot > 0 else None
                ib_lo = spot if spot > 0 else None

            dmap = self._tickets_by_date.setdefault(session_date, {})

            # Settle open tickets at >= 15:00 CST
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
                        tk.spx_nat_pnl = round((tk.spx_credit_nat - intr) * 100.0 - SPX_FEE_RT, 2)
                        tk.spx_cob_pnl = round((tk.spx_credit_cob - intr) * 100.0 - SPX_FEE_RT, 2)
                        xsp_intr = round(intr / 10.0 * (tk.xsp_width_pts / (w_f / 10.0)), 3)
                        tk.xsp_nat_pnl = round((tk.xsp_credit_nat - xsp_intr) * 100.0 - XSP_FEE_RT, 2)
                        settled_ks.append((f"{session_date}:{tr_id}", tk.spx_nat_pnl))

            # --- Tranche 1: 09:35 CST Post-IB VWAP (Bull Put if Spot >= VWAP, Bear Call if Spot < VWAP) ---
            t1_right: Literal["P", "C"] = "P" if spot >= vwap else "C"
            t1_cand = _build_candidate("T1_0935", t1_right, qmap, session_date, inst, width, dtier)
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
                SimpleGateItem(
                    key="t1_credit",
                    label=f"0DTE {dtier}Δ/{int(width)}w Spread Liquidity",
                    passed=t1_cand is not None,
                    value=f"${t1_cand.credit_nat:.2f} Nat / ${t1_cand.credit_cob:.2f} COB" if t1_cand else "No qualifying spread",
                    requirement=f"SPX Nat Credit >= ${_min_credit_spx(int(width), 'T1_0935'):.2f}",
                ),
            ]

            if allow_auto_fire and cfg.enable_0935 and t1_in_win and t1_ticket is None and spot > 0.0:
                spx_c = _build_candidate("T1_0935", t1_right, qmap, session_date, "SPX", cfg.width_pts, cfg.delta_tier)
                xsp_c = _build_candidate("T1_0935", t1_right, qmap, session_date, "XSP", cfg.width_pts, cfg.delta_tier)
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
                t1_lbl = (
                    f"SETTLED (${t1_ticket.spx_nat_pnl:+,.0f})"
                    if t1_ticket.settled and t1_ticket.spx_nat_pnl is not None
                    else f"ACTIVE {t1_ticket.side.replace('_', ' ')} — Hold to 15:00"
                )
            elif not cfg.enable_0935:
                t1_state, t1_lbl = "SKIPPED", "Disabled in Live Config"
            elif cur_mins < T1_START_MINS:
                t1_state, t1_lbl = "WAITING_WINDOW", "Waiting for 09:35 CST"
            elif cur_mins > T1_END_MINS:
                t1_state, t1_lbl = ("CLOSED" if cur_mins >= SETTLE_MINS else "SKIPPED"), "09:35 Window Passed"
            elif t1_cand is not None:
                t1_state, t1_lbl = "ARMED", f"ARMED — {t1_cand.side.replace('_', ' ')}"
            else:
                t1_state, t1_lbl = "SCANNING", "Scanning 09:35 Liquidity"

            # --- Tranche 2: 13:00 CST Afternoon Bull Put (Only when Spot >= VWAP) ---
            t2_vwap_ok = spot > 0.0 and vwap > 0.0 and spot >= vwap
            t2_cand = _build_candidate("T2_1300", "P", qmap, session_date, inst, width, dtier) if t2_vwap_ok else None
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
                SimpleGateItem(
                    key="t2_credit",
                    label=f"0DTE {dtier}Δ/{int(width)}w Bull Put Liquidity",
                    passed=t2_cand is not None,
                    value=f"${t2_cand.credit_nat:.2f} Nat / ${t2_cand.credit_cob:.2f} COB" if t2_cand else "No qualifying spread",
                    requirement=f"SPX Nat Credit >= ${_min_credit_spx(int(width), 'T2_1300'):.2f}",
                ),
            ]

            if allow_auto_fire and cfg.enable_1300 and t2_in_win and t2_ticket is None and t2_vwap_ok:
                spx_c2 = _build_candidate("T2_1300", "P", qmap, session_date, "SPX", cfg.width_pts, cfg.delta_tier)
                xsp_c2 = _build_candidate("T2_1300", "P", qmap, session_date, "XSP", cfg.width_pts, cfg.delta_tier)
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
                t2_lbl = (
                    f"SETTLED (${t2_ticket.spx_nat_pnl:+,.0f})"
                    if t2_ticket.settled and t2_ticket.spx_nat_pnl is not None
                    else "ACTIVE BULL PUT — Hold to 15:00"
                )
            elif not cfg.enable_1300:
                t2_state, t2_lbl = "SKIPPED", "Disabled in Live Config"
            elif cur_mins < T2_START_MINS:
                t2_state, t2_lbl = "WAITING_WINDOW", "Waiting for 13:00 CST"
            elif cur_mins > T2_END_MINS:
                t2_state, t2_lbl = ("CLOSED" if cur_mins >= SETTLE_MINS else "SKIPPED"), "13:00 Window Passed"
            elif t2_cand is not None:
                t2_state, t2_lbl = "ARMED", "ARMED — BULL PUT READY"
            else:
                t2_state, t2_lbl = "SCANNING", "Spot < VWAP (Stand Down)"

            # Top-level desk state
            if t1_state == "TRIGGERED" or t2_state == "TRIGGERED":
                desk_state: DeskSimpleState = "TRIGGERED"
                desk_lbl = "ACTIVE POSITION — Hold to 15:00 Cash Settle"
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
                f"Spot {spot:,.1f} vs Intraday VWAP {vwap:,.1f} ({(spot - vwap):+.1f} pts) · "
                f"09:35: {t1_lbl} · 13:00: {t2_lbl}."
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
                config=cfg.model_copy(),
                spot=round(spot, 2),
                vwap=round(vwap, 2),
                spot_vs_vwap_pts=round(spot - vwap, 2),
                open_0830=round(open_0830, 2) if open_0830 else None,
                ib_high=round(ib_hi, 2) if ib_hi else None,
                ib_low=round(ib_lo, 2) if ib_lo else None,
                vix=round(vix, 2),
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
# Fast Cached 5-Year (2022–2026) OPRA Index, Backtester & Simulator
# ---------------------------------------------------------------------------


def _index_path(cache_dir: Path) -> Path:
    return cache_dir / ".vwap_theta_index_v1_SPX.pkl"


def _pack_0dte_qmap(df: pl.DataFrame, d_str: str, spot: float) -> dict[tuple[str, float], tuple[float, float, float]]:
    sub = df.filter(
        (pl.col("expiration").cast(pl.Utf8) == d_str)
        & (pl.col("ask") > 0.02)
        & ((pl.col("strike") - spot).abs() <= 220.0)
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
    stats: dict[int, tuple[float, float, float]] = {}
    tp_sum = 0.0
    tp_cnt = 0
    for j in range(len(eps)):
        dt = datetime.fromtimestamp(int(eps[j]), tz=timezone.utc).astimezone(CENTRAL_TZ)
        m = dt.hour * 60 + dt.minute
        if m >= 510:
            tp_sum += (float(highs[j]) + float(lows[j]) + float(closes[j])) / 3.0
            tp_cnt += 1
        ep_by_min[m] = int(eps[j])
        if m in (575, 576, 780, 781):
            stats[m] = (float(closes[j]), tp_sum / max(1, tp_cnt), float(vixs[j]))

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

    return {
        "date": d_str,
        "open_0830": round(float(opens[0]), 2),
        "close_1500": round(float(closes[-1]), 2),
        "stats": stats,
        "q": q,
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
        settle = float(rec["close_1500"])
        stats = rec["stats"]
        q = rec["q"]

        tranche_specs: list[tuple[VwapThetaTrancheId, int, str, str]] = [
            ("T1_0935", 575, "09:35 CST", "09:35 Post-IB VWAP"),
            ("T2_1300", 780, "13:00 CST", "13:00 Afternoon Bull Put"),
        ]
        for tr_id, em, time_lbl, tr_lbl in tranche_specs:
            if req.tranche_filter != "ALL" and req.tranche_filter != tr_id:
                continue
            if em not in stats or em not in q or not q[em]:
                continue
            sp, vw, vx = stats[em]
            if tr_id == "T2_1300" and sp < vw:
                continue
            right: Literal["P", "C"] = "P" if sp >= vw else "C"
            side: Literal["BULL_PUT", "BEAR_CALL"] = "BULL_PUT" if right == "P" else "BEAR_CALL"
            if req.side_filter != "ALL" and req.side_filter != side:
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

            intr_spx = max(0.0, min(w_spx, ks - settle)) if right == "P" else max(0.0, min(w_spx, settle - ks))

            if is_xsp:
                d_ks = round(ks / 10.0, 1)
                d_kl = round(kl / 10.0, 1)
                d_nat = round(max(0.02, cr_nat / 10.0 - 0.01), 2)
                d_cob = round(max(d_nat, cr_cob / 10.0), 2)
                d_d1 = round(max(0.02, cr_d1 / 10.0 - 0.01), 2)
                intr_d = intr_spx / 10.0
                nat_pnl = round((d_nat - intr_d) * 100.0 - fee_rt, 2)
                cob_pnl = round((d_cob - intr_d) * 100.0 - fee_rt, 2)
                d1_pnl = round((d_d1 - intr_d) * 100.0 - fee_rt, 2)
                max_risk = round(max(20.0, (w_disp - d_nat) * 100.0), 2)
                w_lbl = f"${_fk(w_disp)}w"
            else:
                d_ks, d_kl = ks, kl
                d_nat, d_cob = cr_nat, cr_cob
                nat_pnl = round((cr_nat - intr_spx) * 100.0 - fee_rt, 2)
                cob_pnl = round((cr_cob - intr_spx) * 100.0 - fee_rt, 2)
                d1_pnl = round((cr_d1 - intr_spx) * 100.0 - fee_rt, 2)
                max_risk = round(max(50.0, (w_spx - cr_nat) * 100.0), 2)
                w_lbl = f"{int(w_spx)}w"

            trades.append(
                VwapThetaTradeRecord(
                    date=d,
                    tranche=tr_id,
                    tranche_label=tr_lbl,
                    side=side,
                    right=right,
                    instrument=inst,
                    entry_time_cst=time_lbl,
                    exit_time_cst="15:00 CST",
                    spot_entry=round(sp, 2),
                    vwap_entry=round(vw, 2),
                    spot_settle=round(settle, 2),
                    vix=round(vx, 2),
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
                    contract=f"Sell {tkr} {_fk(d_ks)}{right} / Buy {_fk(d_kl)}{right} ({w_lbl})",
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
    if len(_BT_RESP_CACHE) > 64:
        _BT_RESP_CACHE.clear()
    _BT_RESP_CACHE[cache_key] = resp
    return resp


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
            available_dates=list(reversed(dates)),
        )

    bt = run_vwap_theta_backtest(
        VwapThetaBacktestRequest(
            instrument=req.instrument,
            width_pts=req.width_pts,
            delta_tier=req.delta_tier,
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

    # Sample every 5 minutes + exact 575, 780, 900
    tp_sum = 0.0
    tp_cnt = 0
    sample_rows: list[tuple[int, int, float, float, float]] = []
    for j in range(len(eps)):
        dt = datetime.fromtimestamp(int(eps[j]), tz=timezone.utc).astimezone(CENTRAL_TZ)
        m = dt.hour * 60 + dt.minute
        if m >= 510:
            tp_sum += (float(highs[j]) + float(lows[j]) + float(closes[j])) / 3.0
            tp_cnt += 1
        if 510 <= m <= 900 and (m % 5 == 0 or m in (575, 780, 900)):
            sample_rows.append((m, int(eps[j]), float(closes[j]), tp_sum / max(1, tp_cnt), float(vixs[j])))

    # Read 0DTE option marks for triggered strikes at sampled epochs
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

    def _mtm(tr: Optional[VwapThetaTradeRecord], m: int, ep: int, sp: float, start_m: int) -> float:
        if tr is None or m < start_m:
            return 0.0
        if m >= 900:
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
        p1 = _mtm(t1, m, ep, sp, 575)
        p2 = _mtm(t2, m, ep, sp, 780)
        note: Optional[str] = None
        if m == 575 and t1 is not None:
            note = f"ENTRY 09:35: {t1.contract} @ ${t1.credit_nat:.2f} Nat"
        elif m == 780 and t2 is not None:
            note = f"ENTRY 13:00: {t2.contract} @ ${t2.credit_nat:.2f} Nat"
        elif m == 900 and (t1 is not None or t2 is not None):
            note = f"15:00 CASH SETTLE @ {sp:,.2f} · Total ${(p1 + p2):+,.0f}"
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
        available_dates=list(reversed(dates)),
        open_0830=round(float(opens[0]), 2),
        close_1500=round(float(closes[-1]), 2),
        trades=bt.trades,
        frames=frames,
    )
