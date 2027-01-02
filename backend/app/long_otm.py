"""Standalone Long OTM Desk — Pack L-Balanced 25–35Δ Level-Conquest Engine (09:00–11:00 CST).

Extracted from Live Alerts into a first-class standalone desk with full parity across:
  - Live Desk (`/long-otm`): Real-time Setup Proximity Radar (PDH/PDL, Call/Put Walls, ORB30),
    VIX1D < VIX contango & KER15 readiness checklist, SPX/XSP candidate ticket, active 2-stage
    trailing stop (+30% / +75%) & -48% SL monitoring, and Consolidated Alerts + Email/Push delivery.
  - Intraday Simulator (`/simulated-long-otm`): 1-minute replay with Spot, PDH/PDL, ORB30, Walls,
    entry marker, +30%/+75% trailing-stop ratchet milestones, and real OPRA option MTM curve.
  - 5-Year Real OPRA Historical Backtest (`/historical-long-otm`): Instant cached 2022–2026 OPRA
    backtest with Setup-Type (PDH/PDL vs Wall-Break vs Coiled-ORB30) & Exit-Reason attribution,
    SPX/XSP scaling, and Guardrail Presets (Pack L-Balanced, Strict Sniper, Unfiltered).

Strictly excluded from 3K & 5K Challenge Gmail/Push routing; routed to Consolidated Alerts + Email/Push.
"""

from __future__ import annotations

import json
import math
import pickle
import re
import threading
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from app.config import Settings
from app.long_strangle import is_fomc_month_end_date
from app.market_calendar import is_us_half_day, market_close_cst_minutes
from app.safety_utils import resolve_live_exit_bid
from app.models import (
    AlertEvent,
    DeskSimpleState,
    Last30mEquityPoint,
    Last30mPeriodPnl,
    LongOtmDeskBacktestRequest,
    LongOtmDeskBacktestResponse,
    LongOtmDeskBacktestSummary,
    LongOtmCandidate,
    LongOtmConfig,
    LongOtmConfigUpdate,
    LongOtmGuardrailMode,
    LongOtmInstrument,
    LongOtmLiveResponse,
    LongOtmProximityLevel,
    LongOtmSimFrame,
    LongOtmSimRequest,
    LongOtmSimResponse,
    LongOtmSubStats,
    LongOtmTradeRecord,
    LongOtmTriggeredTicket,
    RawMarketSnapshot,
    SimpleGateItem,
    SimpleKillSwitchStatus,
    TrackedPosition,
)
from app.quant_engine import compute_gex_metrics
from app.strategy import (
    IntradayContextTracker,
    IntradaySignalSnapshot,
    evaluate_mechanical_exit,
    is_month_end_trading_date,
    load_prior_day_high_low,
    select_long_otm_option,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")

ENTRY_START_MINS = 9 * 60          # 09:00 CST (10:00 ET)
ENTRY_END_MINS = 11 * 60           # 11:00 CST (12:00 ET)
SETTLE_MINS = 15 * 60              # 15:00 CST (16:00 ET)

SPX_SINGLE_FEE_RT = 1.30           # $0.65/contract x 2 (open + close)
XSP_SINGLE_FEE_RT = 1.30

# Pack L-Balanced mechanical exit parameters (matching Settings defaults)
SL_MULT = 0.52                     # -48% hard stop loss
TRAIL_STAGE1_ARM = 1.30            # +30% arms Stage 1 trail
TRAIL_STAGE1_FLOOR = 1.10          # +10% locked floor once Stage 1 arms
TRAIL_STAGE1_PB = 0.24             # 24% pullback from peak in Stage 1
TRAIL_STAGE2_ARM = 1.75            # +75% arms Stage 2 tight trail
TRAIL_STAGE2_PB = 0.20             # 20% pullback from peak in Stage 2

# Strict Sniper preset thresholds
STRICT_MIN_CONVICTION = 75
STRICT_MAX_VIX1D_RATIO = 0.90

# Rolling 20-trade Advisory Kill Switch
KS_WINDOW_SIZE = 20
KS_MIN_TRADES = 10
KS_PNL_FLOOR_USD = -2000.0
KS_WR_FLOOR_PCT = 35.0

_CONTRACT_STRIKE_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*([CP])\b", re.IGNORECASE)
_BT_RESP_CACHE: dict[tuple[Any, ...], LongOtmDeskBacktestResponse] = {}


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def _classify_setup(signal_reasons: list[str]) -> tuple[Literal["PDH_PDL", "WALL_BREAK", "ORB30"], str]:
    joined = " ".join(signal_reasons or []).upper()
    if "WALL" in joined:
        return "WALL_BREAK", "Wall-Break"
    if "PDH" in joined or "PDL" in joined:
        return "PDH_PDL", "PDH / PDL Conquest"
    return "ORB30", "Coiled ORB30"


def _parse_strike_from_contract(contract: str, fallback: float = 0.0) -> float:
    m = _CONTRACT_STRIKE_RE.search(contract or "")
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    return fallback


def list_long_otm_dates(cache_dir: Path, ticker: str = "SPX") -> list[str]:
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


# ---------------------------------------------------------------------------
# Config & Advisory Kill-Switch Managers
# ---------------------------------------------------------------------------


def load_saved_long_otm_config(data_dir: Path) -> LongOtmConfig:
    cfg_p = data_dir / "long_otm_config.json"
    if not cfg_p.exists():
        return LongOtmConfig()
    try:
        raw = json.loads(cfg_p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return LongOtmConfig.model_validate(raw)
    except Exception:
        pass
    return LongOtmConfig()


class LongOtmConfigManager:
    def __init__(self, config_path: Path) -> None:
        self._path = config_path
        self._lock = threading.Lock()
        self._cfg = LongOtmConfig()
        self._load()

    def _load(self) -> None:
        from app.safety_utils import safe_read_json

        raw = safe_read_json(self._path, context="LongOtmConfigManager")
        if isinstance(raw, dict):
            try:
                self._cfg = LongOtmConfig.model_validate(raw)
            except Exception:
                pass

    def _save(self) -> None:
        from app.safety_utils import atomic_write_json

        try:
            atomic_write_json(self._path, self._cfg.model_dump())
        except Exception:
            pass

    def get_config(self) -> LongOtmConfig:
        with self._lock:
            return self._cfg.model_copy()

    def update_config(self, upd: LongOtmConfigUpdate) -> LongOtmConfig:
        with self._lock:
            self._cfg = LongOtmConfig(
                instrument=upd.instrument if upd.instrument is not None else self._cfg.instrument,
                guardrail_mode=upd.guardrail_mode if upd.guardrail_mode is not None else self._cfg.guardrail_mode,
                enable_calls=upd.enable_calls if upd.enable_calls is not None else self._cfg.enable_calls,
                enable_puts=upd.enable_puts if upd.enable_puts is not None else self._cfg.enable_puts,
                enable_pdh_pdl=upd.enable_pdh_pdl if upd.enable_pdh_pdl is not None else self._cfg.enable_pdh_pdl,
                enable_wall_break=upd.enable_wall_break if upd.enable_wall_break is not None else self._cfg.enable_wall_break,
                enable_orb30=upd.enable_orb30 if upd.enable_orb30 is not None else self._cfg.enable_orb30,
                updated_at=datetime.now(timezone.utc).isoformat(),
            )
            self._save()
            return self._cfg.model_copy()


class LongOtmKillSwitchManager:
    """Rolling 20-trade Advisory Kill Switch (SPX P&L < -$2,000 or WR < 35% after >= 10 trades)."""

    def __init__(self, state_path: Path) -> None:
        self._path = state_path
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []
        self._updated_at: Optional[str] = None
        self._load()

    def _load(self) -> None:
        from app.safety_utils import safe_read_json

        raw = safe_read_json(self._path, context="LongOtmKillSwitchManager")
        if isinstance(raw, dict):
            self._records = list(raw.get("records", []))[-KS_WINDOW_SIZE:]
            self._updated_at = raw.get("updated_at")

    def _save(self) -> None:
        from app.safety_utils import atomic_write_json

        try:
            atomic_write_json(
                self._path,
                {"records": self._records[-KS_WINDOW_SIZE:], "updated_at": self._updated_at},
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
# Alert Formatting
# ---------------------------------------------------------------------------


def format_long_otm_entry_alert(ticket: LongOtmTriggeredTicket, ks_active: bool = False) -> AlertEvent:
    caution = " [KS ADVISORY]" if ks_active else ""
    side_lbl = "LONG CALL" if ticket.direction == "LONG_CALL" else "LONG PUT"
    return AlertEvent(
        timestamp=ticket.triggered_at,
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy=ticket.direction,
        title=(
            f"Long OTM ({ticket.setup_label}){caution}: {side_lbl} SPX "
            f"{_fk(ticket.spx_strike)}{ticket.right} @ ${ticket.spx_entry_ask:.2f} Ask"
        ),
        message=(
            f"{ticket.order_ticket_text} | XSP Ref: {ticket.xsp_order_ticket_text} | "
            f"Mode: {ticket.guardrail_mode} · Spot {ticket.spot_at_trigger:,.1f} · "
            f"VIX1D {ticket.vix1d_at_trigger:.2f} / VIX {ticket.vix_at_trigger:.2f} · "
            f"SL ${ticket.stop_loss_px:.2f} (-48%) · Trail +30%/+75%"
        ),
        details={
            "strategy_id": "LONG_OTM",
            "source_tag": "LONG_OTM",
            "session_date": ticket.session_date,
            "setup_type": ticket.setup_type,
            "setup_label": ticket.setup_label,
            "direction": ticket.direction,
            "triggered_cst": ticket.triggered_time_cst,
            "spot": ticket.spot_at_trigger,
            "strike": ticket.spx_strike,
            "delta": ticket.delta,
            "entry_ask": ticket.spx_entry_ask,
            "entry_mid": ticket.spx_entry_mid,
            "stop_loss_px": ticket.stop_loss_px,
            "conviction_score": ticket.conviction_score,
            "ks_advisory": ks_active,
        },
    )


def format_long_otm_exit_alert(ticket: LongOtmTriggeredTicket, ts_iso: str) -> AlertEvent:
    pnl_spx = ticket.spx_nat_pnl if ticket.spx_nat_pnl is not None else 0.0
    ex_px = ticket.exit_bid_spx if ticket.exit_bid_spx is not None else 0.0
    ev_type: Literal["EXIT_TAKE_PROFIT", "EXIT_STOP_LOSS"] = (
        "EXIT_TAKE_PROFIT" if pnl_spx >= 0.0 else "EXIT_STOP_LOSS"
    )
    return AlertEvent(
        timestamp=ts_iso,
        ticker="SPX",
        event_type=ev_type,
        strategy=ticket.direction,
        title=(
            f"Long OTM EXIT ({ticket.exit_reason or 'EXIT'}): Sell-to-Close SPX "
            f"{_fk(ticket.spx_strike)}{ticket.right} @ ${ex_px:.2f} (${pnl_spx:+,.0f})"
        ),
        message=(
            f"Closed 1 SPX {_fk(ticket.spx_strike)}{ticket.right} (XSP {_fk(ticket.xsp_strike)}{ticket.right}) "
            f"@ ${ex_px:.2f} Bid (Entry ${ticket.spx_entry_ask:.2f}) · "
            f"Reason: {ticket.exit_reason} · Spot {ticket.settled_spot or 0.0:,.1f} · P&L ${pnl_spx:+,.0f}"
        ),
        details={
            "strategy_id": "LONG_OTM",
            "source_tag": "LONG_OTM",
            "session_date": ticket.session_date,
            "setup_type": ticket.setup_type,
            "exit_reason": ticket.exit_reason,
            "exit_time_cst": ticket.exit_time_cst,
            "exit_spot": ticket.settled_spot,
            "exit_bid": ex_px,
            "spx_nat_pnl": pnl_spx,
        },
    )


# ---------------------------------------------------------------------------
# Live Intraday Long OTM Tracker & Setup Proximity Radar
# ---------------------------------------------------------------------------


class LongOtmLiveTracker:
    """Standalone real-time Long OTM Pack L-Balanced engine with Proximity Radar & 2-Stage Trail."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._ctx_by_date: dict[str, IntradayContextTracker] = {}
        self._last_ctx_by_date: dict[str, IntradaySignalSnapshot] = {}
        self._last_bar_min_by_date: dict[str, int] = {}
        self._cur_bar_by_date: dict[str, dict[str, Any]] = {}
        self._pdh_pdl_by_date: dict[str, tuple[Optional[float], Optional[float]]] = {}
        self._tickets_by_date: dict[str, LongOtmTriggeredTicket] = {}
        self._zero_bid_streaks: dict[str, int] = {}

    def get_ticket(self, session_date: str) -> Optional[LongOtmTriggeredTicket]:
        with self._lock:
            tk = self._tickets_by_date.get(session_date)
            return tk.model_copy() if tk is not None else None

    def restore_ticket(self, ticket: LongOtmTriggeredTicket) -> None:
        with self._lock:
            self._tickets_by_date[ticket.session_date] = ticket.model_copy()

    def _prune_old_dates_unlocked(self, session_date: str) -> None:
        for d in [k for k in self._ctx_by_date if k < session_date]:
            self._ctx_by_date.pop(d, None)
        for d in [k for k in self._last_ctx_by_date if k < session_date]:
            self._last_ctx_by_date.pop(d, None)
        for d in [k for k in self._last_bar_min_by_date if k < session_date]:
            self._last_bar_min_by_date.pop(d, None)
        for d in [k for k in self._cur_bar_by_date if k < session_date]:
            self._cur_bar_by_date.pop(d, None)
        for d in [k for k in self._pdh_pdl_by_date if k < session_date]:
            self._pdh_pdl_by_date.pop(d, None)
        for d in [k for k in self._tickets_by_date if k < session_date]:
            self._tickets_by_date.pop(d, None)
        for d in [k for k in self._zero_bid_streaks if k < session_date]:
            self._zero_bid_streaks.pop(d, None)

    def _get_pdh_pdl_unlocked(self, session_date: str) -> tuple[Optional[float], Optional[float]]:
        if session_date not in self._pdh_pdl_by_date:
            try:
                pdh, pdl = load_prior_day_high_low(self._settings.resolved_cache_dir, "SPX", session_date)
            except Exception:
                pdh, pdl = None, None
            self._pdh_pdl_by_date[session_date] = (pdh, pdl)
        return self._pdh_pdl_by_date[session_date]

    def evaluate_and_step(
        self,
        snapshot: RawMarketSnapshot,
        cfg: LongOtmConfig,
        ks_status: SimpleKillSwitchStatus,
        allow_auto_fire: bool = False,
        override_instrument: Optional[LongOtmInstrument] = None,
        override_guardrail_mode: Optional[LongOtmGuardrailMode] = None,
    ) -> tuple[LongOtmLiveResponse, list[AlertEvent], list[tuple[str, float]]]:
        dt_utc = snapshot.timestamp
        if dt_utc.tzinfo is None:
            dt_utc = dt_utc.replace(tzinfo=timezone.utc)
        dt_cst = dt_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.date().isoformat()
        time_cst = dt_cst.strftime("%H:%M:%S CST")
        cur_mins = dt_cst.hour * 60 + dt_cst.minute

        inst = override_instrument or cfg.instrument
        gmode = override_guardrail_mode or cfg.guardrail_mode
        spot = float(snapshot.spot or 0.0)
        vix = float(snapshot.vix or 0.0)
        vix1d = float(snapshot.vix1d or 0.0)

        chain_0dte = (
            snapshot.chain.filter(pl.col("expiration").cast(pl.Utf8) == session_date)
            if not snapshot.chain.is_empty()
            else pl.DataFrame()
        )
        gex = compute_gex_metrics(chain_0dte, spot) if (not chain_0dte.is_empty() and spot > 0.0) else None
        net_gex = float(gex.net_gex) if gex is not None else 0.0
        call_wall = float(gex.call_wall) if gex is not None else None
        put_wall = float(gex.put_wall) if gex is not None else None
        gamma_flip = float(gex.gamma_flip) if gex is not None else None
        expected_move = float(gex.expected_move) if gex is not None else 0.0

        emitted: list[AlertEvent] = []
        settled_ks: list[tuple[str, float]] = []

        with self._lock:
            self._prune_old_dates_unlocked(session_date)
            close_mins = market_close_cst_minutes(dt_cst.date())
            close_lbl = "12:00 CST" if close_mins == 12 * 60 else "15:00 CST"
            pdh, pdl = self._get_pdh_pdl_unlocked(session_date)
            ctx_tracker = self._ctx_by_date.setdefault(session_date, IntradayContextTracker())
            ctx_snap: Optional[IntradaySignalSnapshot] = self._last_ctx_by_date.get(session_date)
            bar_closed = False
            completed_bar_spot = spot
            if spot > 0.0 and 510 <= cur_mins <= 905:
                cur_bar = self._cur_bar_by_date.get(session_date)
                if cur_bar is None:
                    self._cur_bar_by_date[session_date] = {
                        "bar_min": cur_mins,
                        "ts_utc": dt_utc,
                        "open": spot,
                        "high": spot,
                        "low": spot,
                        "close": spot,
                        "vix1d": vix1d,
                    }
                    if ctx_snap is None:
                        ctx_snap = ctx_tracker.update(
                            timestamp_utc=dt_utc,
                            open_px=spot,
                            high_px=spot,
                            low_px=spot,
                            close_px=spot,
                            vix1d=vix1d,
                            chain=chain_0dte,
                            prev_day_high=pdh,
                            prev_day_low=pdl,
                        )
                        self._last_bar_min_by_date[session_date] = cur_mins
                        self._last_ctx_by_date[session_date] = ctx_snap
                elif cur_bar["bar_min"] == cur_mins:
                    # Accumulate true intrabar high/low/close within the active 1-minute candle
                    if spot > cur_bar["high"]:
                        cur_bar["high"] = spot
                    if spot < cur_bar["low"]:
                        cur_bar["low"] = spot
                    cur_bar["close"] = spot
                    cur_bar["ts_utc"] = dt_utc
                    cur_bar["vix1d"] = vix1d
                else:
                    # Minute rolled over: commit the completed 1m OHLC candle so close_strength is accurate
                    bar_closed = True
                    completed_bar_spot = float(cur_bar["close"])
                    ctx_snap = ctx_tracker.update(
                        timestamp_utc=cur_bar["ts_utc"],
                        open_px=float(cur_bar["open"]),
                        high_px=float(cur_bar["high"]),
                        low_px=float(cur_bar["low"]),
                        close_px=completed_bar_spot,
                        vix1d=float(cur_bar["vix1d"]),
                        chain=chain_0dte,
                        prev_day_high=pdh,
                        prev_day_low=pdl,
                    )
                    self._last_bar_min_by_date[session_date] = int(cur_bar["bar_min"])
                    self._last_ctx_by_date[session_date] = ctx_snap
                    self._cur_bar_by_date[session_date] = {
                        "bar_min": cur_mins,
                        "ts_utc": dt_utc,
                        "open": spot,
                        "high": spot,
                        "low": spot,
                        "close": spot,
                        "vix1d": vix1d,
                    }

            orb30_hi = ctx_snap.or30_high if ctx_snap is not None else None
            orb30_lo = ctx_snap.or30_low if ctx_snap is not None else None
            ker15 = round(float(ctx_snap.ker15 or 0.0), 2) if ctx_snap is not None else 0.0
            contango_ok = bool(vix > 0.0 and vix1d > 0.0 and vix1d < vix and vix1d < self._settings.long_otm_max_vix1d)
            vix1d_ratio = (vix1d / vix) if (vix > 0.0 and vix1d > 0.0) else 1.0
            in_window = ENTRY_START_MINS <= cur_mins < ENTRY_END_MINS

            # 1. Monitor open Long OTM position for 2-Stage Trail (+30%/+75%), -48% SL, or session close
            tk = self._tickets_by_date.get(session_date)
            if tk is not None and not tk.settled and spot > 0.0:
                q_row = None
                if not chain_0dte.is_empty():
                    sub_q = chain_0dte.filter(
                        (pl.col("right").str.to_uppercase().str.starts_with(tk.right))
                        & ((pl.col("strike") - tk.spx_strike).abs() < 0.01)
                    )
                    if not sub_q.is_empty():
                        q_row = sub_q.row(0, named=True)
                raw_bid = float(q_row["bid"] or 0.0) if q_row is not None else None
                raw_ask = float(q_row["ask"] or 0.0) if q_row is not None else None
                eff_bid, new_streak = resolve_live_exit_bid(
                    raw_bid, raw_ask, self._zero_bid_streaks.get(session_date, 0)
                )
                self._zero_bid_streaks[session_date] = new_streak
                quote_valid_for_exit = eff_bid is not None

                if eff_bid is not None and q_row is not None:
                    cur_bid = eff_bid
                    cur_ask = float(q_row["ask"] or 0.0)
                    raw_m = float(q_row.get("mid") or 0.0)
                    cur_mid = raw_m if (math.isfinite(raw_m) and raw_m > 0.0 and cur_bid > 0.0) else 0.5 * (cur_bid + cur_ask)
                    tk.current_mid_px = round(cur_mid, 2)
                    tk.current_mtm_spx_usd = round((cur_bid - tk.spx_entry_ask) * 100.0 - SPX_SINGLE_FEE_RT, 2)
                    if cur_mid > tk.peak_mid_px:
                        tk.peak_mid_px = round(cur_mid, 2)
                    if tk.peak_mid_px >= tk.trail_stage1_px:
                        tk.stage1_armed = True
                    if tk.peak_mid_px >= tk.trail_stage2_px:
                        tk.stage2_armed = True
                else:
                    cur_bid = max(0.0, spot - tk.spx_strike) if tk.right == "C" else max(0.0, tk.spx_strike - spot)
                    cur_mid = tk.current_mid_px

                exit_trig = None
                if quote_valid_for_exit:
                    temp_pos = TrackedPosition(
                        id=1,
                        ticker="SPX",
                        strategy=tk.direction,
                        expiration=session_date,
                        short_strike=tk.spx_strike,
                        long_strike=tk.spx_strike,
                        short_delta=tk.delta,
                        entry_credit=tk.spx_entry_mid,
                        max_risk=tk.spx_entry_mid,
                        take_profit=0.0,
                        stop_loss=tk.stop_loss_px,
                        current_mark=cur_mid,
                        unrealized_pnl=0.0,
                        pnl_pct_of_max=0.0,
                        status="OPEN",
                        opened_at=tk.triggered_at,
                    )
                    _, exit_trig = evaluate_mechanical_exit(
                        temp_pos,
                        chain_0dte,
                        peak_mark=tk.peak_mid_px,
                        trailing_arm_multiplier=TRAIL_STAGE1_ARM,
                        trailing_floor_multiplier=TRAIL_STAGE1_FLOOR,
                        trailing_pullback_pct=TRAIL_STAGE1_PB,
                        trailing_stage2_arm_multiplier=TRAIL_STAGE2_ARM,
                        trailing_stage2_pullback_pct=TRAIL_STAGE2_PB,
                        time_stop_minutes=0,
                    )
                # Update live active stop level for UI display
                if tk.stage2_armed:
                    tk.active_stop_px = round(max(tk.spx_entry_mid * TRAIL_STAGE1_FLOOR, tk.peak_mid_px * (1.0 - TRAIL_STAGE2_PB)), 2)
                elif tk.stage1_armed:
                    tk.active_stop_px = round(max(tk.spx_entry_mid * TRAIL_STAGE1_FLOOR, tk.peak_mid_px * (1.0 - TRAIL_STAGE1_PB)), 2)
                else:
                    tk.active_stop_px = tk.stop_loss_px

                exit_reason: Optional[str] = None
                if cur_mins >= close_mins:
                    exit_reason = "EOD_CLOSE"
                elif allow_auto_fire and exit_trig is not None:
                    exit_reason = exit_trig.replace("EXIT_", "")

                if exit_reason is not None:
                    exit_px = round(max(0.0, cur_bid), 2)
                    tk.settled = True
                    tk.settled_spot = round(spot, 2)
                    tk.exit_reason = exit_reason
                    tk.exit_time_cst = close_lbl if cur_mins >= close_mins else time_cst
                    tk.exit_bid_spx = exit_px
                    tk.spx_nat_pnl = round((exit_px - tk.spx_entry_ask) * 100.0 - SPX_SINGLE_FEE_RT, 2)
                    tk.spx_mid_pnl = round((cur_mid - tk.spx_entry_mid) * 100.0 - SPX_SINGLE_FEE_RT, 2)
                    xsp_exit = round(max(0.0, exit_px / 10.0 - 0.01), 2) if exit_px > 0 else 0.0
                    tk.xsp_nat_pnl = round((xsp_exit - tk.xsp_entry_ask) * 100.0 - XSP_SINGLE_FEE_RT, 2)
                    settled_ks.append((f"{session_date}:LONG_OTM", tk.spx_nat_pnl))
                    if exit_reason != "EOD_CLOSE":
                        emitted.append(format_long_otm_exit_alert(tk, dt_utc.isoformat()))

            # 2. Evaluate Live Candidate & Guardrail Preset (use completed bar close for Pack L level-conquest)
            is_fomc = bool(is_fomc_month_end_date(session_date))
            is_me = bool(is_month_end_trading_date(session_date))
            is_hd = bool(is_us_half_day(session_date))
            strict_cal_ok = not (is_fomc or is_me or is_hd)
            strict_vol_ok = vix1d_ratio <= STRICT_MAX_VIX1D_RATIO

            raw_ticket = None
            eval_spot = completed_bar_spot if (bar_closed and gmode != "UNFILTERED") else spot
            if gex is not None and ctx_snap is not None and not chain_0dte.is_empty() and eval_spot > 0.0:
                try:
                    raw_ticket = select_long_otm_option(
                        chain=chain_0dte,
                        spot=eval_spot,
                        gex=gex,
                        momentum=ctx_snap.momentum,
                        context=ctx_snap,
                        timestamp_utc=dt_utc,
                        ticker="SPX",
                        vix=vix,
                        vix1d=vix1d,
                        require_level_conquest=(gmode != "UNFILTERED"),
                        prev_day_high=pdh,
                        prev_day_low=pdl,
                        delta_min=self._settings.long_otm_delta_min,
                        delta_max=self._settings.long_otm_delta_max,
                        max_spread_ratio=self._settings.long_otm_max_spread_ratio,
                        take_profit_multiplier=self._settings.long_otm_take_profit_multiplier,
                        stop_loss_multiplier=SL_MULT,
                        max_twap_em_ratio=self._settings.long_otm_max_twap_em_ratio,
                        min_close_strength=self._settings.long_otm_min_close_strength,
                        min_ker15=self._settings.long_otm_min_ker15,
                        max_vix1d=self._settings.long_otm_max_vix1d if gmode != "UNFILTERED" else 60.0,
                        min_norm_gamma_per_dollar=self._settings.long_otm_min_norm_gamma_per_dollar,
                        entry_start_et=self._settings.long_otm_entry_start_et,
                        entry_cutoff_et=self._settings.long_otm_entry_cutoff_et,
                        min_warmup_bars=self._settings.long_otm_min_warmup_bars,
                    )
                except Exception as exc:
                    logger.warning("LongOtmLiveTracker select_long_otm_option error: %s", exc)
                    raw_ticket = None

            cand: Optional[LongOtmCandidate] = None
            if raw_ticket is not None:
                c_dir: Literal["LONG_CALL", "LONG_PUT"] = (
                    "LONG_CALL" if raw_ticket.strategy == "LONG_CALL" else "LONG_PUT"
                )
                c_right: Literal["C", "P"] = "C" if c_dir == "LONG_CALL" else "P"
                setup_type, setup_lbl = _classify_setup(raw_ticket.signal_reasons)
                side_enabled = (cfg.enable_calls if c_dir == "LONG_CALL" else cfg.enable_puts)
                setup_enabled = (
                    (setup_type == "PDH_PDL" and cfg.enable_pdh_pdl)
                    or (setup_type == "WALL_BREAK" and cfg.enable_wall_break)
                    or (setup_type == "ORB30" and cfg.enable_orb30)
                )
                conv_ok = (gmode != "STRICT_SNIPER") or (int(raw_ticket.conviction_score or 0) >= STRICT_MIN_CONVICTION)
                strict_ok = (gmode != "STRICT_SNIPER") or (strict_cal_ok and strict_vol_ok and conv_ok)

                if side_enabled and setup_enabled and strict_ok:
                    spx_k = float(raw_ticket.short_strike)
                    xsp_k = float(round(spx_k / 10.0))
                    # Look up live OPRA ask for honest natural fill (Long OTM stores debit in max_risk, credit=0.0)
                    ent_mid = round(float(raw_ticket.max_risk), 2)
                    ent_ask = ent_mid
                    sub_c = chain_0dte.filter(
                        (pl.col("right").str.to_uppercase().str.starts_with(c_right))
                        & ((pl.col("strike") - spx_k).abs() < 0.01)
                    )
                    if not sub_c.is_empty():
                        row_c = sub_c.row(0, named=True)
                        if float(row_c["ask"] or 0.0) > 0.0:
                            ent_ask = round(float(row_c["ask"]), 2)
                    xsp_ask = round(max(0.05, ent_ask / 10.0 + 0.01), 2)
                    xsp_mid = round(max(0.05, ent_mid / 10.0), 2)
                    sl_px = round(ent_mid * SL_MULT, 2)
                    t1_px = round(ent_mid * TRAIL_STAGE1_ARM, 2)
                    t2_px = round(ent_mid * TRAIL_STAGE2_ARM, 2)
                    is_xsp = inst == "XSP"
                    disp_k = xsp_k if is_xsp else spx_k
                    disp_ask = xsp_ask if is_xsp else ent_ask
                    disp_mid = xsp_mid if is_xsp else ent_mid
                    spx_tkt = (
                        f"BUY 1 SPX {_fk(spx_k)}{c_right} @ ${ent_ask:.2f} Ask (Mid ${ent_mid:.2f}) · "
                        f"SL ${sl_px:.2f} (-48%) · Trail +30% (${t1_px:.2f}) / +75% (${t2_px:.2f})"
                    )
                    xsp_tkt = (
                        f"BUY 1 XSP {_fk(xsp_k)}{c_right} @ ${xsp_ask:.2f} Ask (Mid ${xsp_mid:.2f}) · "
                        f"SL ${round(xsp_mid * SL_MULT, 2):.2f} (-48%) · Trail +30%/+75%"
                    )
                    cand = LongOtmCandidate(
                        direction=c_dir,
                        right=c_right,
                        setup_type=setup_type,
                        setup_label=setup_lbl,
                        instrument=inst,
                        expiration=session_date,
                        spx_strike=spx_k,
                        display_strike=disp_k,
                        delta=round(float(raw_ticket.short_delta), 3),
                        entry_mid=disp_mid,
                        entry_ask=disp_ask,
                        stop_loss_px=round(disp_mid * SL_MULT, 2),
                        trail_stage1_px=round(disp_mid * TRAIL_STAGE1_ARM, 2),
                        trail_stage2_px=round(disp_mid * TRAIL_STAGE2_ARM, 2),
                        max_risk_usd=round(disp_ask * 100.0, 2),
                        conviction_score=int(raw_ticket.conviction_score or 0),
                        signal_reasons=list(raw_ticket.signal_reasons or []),
                        order_ticket_text=xsp_tkt if is_xsp else spx_tkt,
                        xsp_order_ticket_text=xsp_tkt,
                    )

                    if allow_auto_fire and in_window and tk is None and (bar_closed or gmode == "UNFILTERED"):
                        new_tk = LongOtmTriggeredTicket(
                            session_date=session_date,
                            direction=c_dir,
                            right=c_right,
                            setup_type=setup_type,
                            setup_label=setup_lbl,
                            triggered_at=dt_utc.isoformat(),
                            triggered_time_cst=time_cst,
                            spot_at_trigger=round(spot, 2),
                            vix_at_trigger=round(vix, 2),
                            vix1d_at_trigger=round(vix1d, 2),
                            guardrail_mode=cfg.guardrail_mode,
                            spx_strike=spx_k,
                            xsp_strike=xsp_k,
                            delta=round(float(raw_ticket.short_delta), 3),
                            spx_entry_ask=ent_ask,
                            spx_entry_mid=ent_mid,
                            xsp_entry_ask=xsp_ask,
                            stop_loss_px=sl_px,
                            trail_stage1_px=t1_px,
                            trail_stage2_px=t2_px,
                            peak_mid_px=ent_mid,
                            active_stop_px=sl_px,
                            current_mid_px=ent_mid,
                            current_mtm_spx_usd=round((ent_mid - ent_ask) * 100.0 - SPX_SINGLE_FEE_RT, 2),
                            conviction_score=int(raw_ticket.conviction_score or 0),
                            signal_reasons=list(raw_ticket.signal_reasons or []),
                            order_ticket_text=spx_tkt,
                            xsp_order_ticket_text=xsp_tkt,
                        )
                        self._tickets_by_date[session_date] = new_tk
                        tk = new_tk
                        emitted.append(format_long_otm_entry_alert(new_tk, ks_status.active))

            # 3. Build Setup Proximity Radar levels
            proximity: list[LongOtmProximityLevel] = []
            for key_l, lbl_l, lvl_val, dir_l in [
                ("pdh", "Prior Day High (PDH)", pdh, "BULLISH"),
                ("call_wall", "Dealer Call Wall", call_wall, "BULLISH"),
                ("orb30_high", "ORB30 High", orb30_hi, "BULLISH"),
                ("orb30_low", "ORB30 Low", orb30_lo, "BEARISH"),
                ("put_wall", "Dealer Put Wall", put_wall, "BEARISH"),
                ("pdl", "Prior Day Low (PDL)", pdl, "BEARISH"),
            ]:
                if lvl_val is not None and spot > 0.0:
                    dist = round(spot - lvl_val, 2) if dir_l == "BULLISH" else round(lvl_val - spot, 2)
                    conq = (spot > lvl_val) if dir_l == "BULLISH" else (spot < lvl_val)
                else:
                    dist = None
                    conq = False
                proximity.append(
                    LongOtmProximityLevel(
                        key=key_l,
                        label=lbl_l,
                        level=round(lvl_val, 2) if lvl_val is not None else None,
                        distance_pts=dist,
                        conquered=conq,
                        direction=dir_l,  # type: ignore[arg-type]
                    )
                )

            # 4. Readiness Checklist Gates
            gates = [
                SimpleGateItem(
                    key="window",
                    label="09:00–11:00 CST Conquest Window",
                    passed=in_window,
                    value=time_cst,
                    requirement="09:00–11:00 CST (Post-Open Lockout)",
                ),
                SimpleGateItem(
                    key="contango",
                    label="Calm Contango (VIX1D < VIX)",
                    passed=(contango_ok if gmode != "UNFILTERED" else True),
                    value=f"VIX1D {vix1d:.2f} / VIX {vix:.2f} ({vix1d_ratio:.2f}x)",
                    requirement=f"VIX1D < VIX & VIX1D < {self._settings.long_otm_max_vix1d:.0f}",
                ),
                SimpleGateItem(
                    key="ker15",
                    label="15m Trend Efficiency (KER15)",
                    passed=ker15 >= self._settings.long_otm_min_ker15,
                    value=f"KER15 {ker15:.2f}",
                    requirement=f"KER15 >= {self._settings.long_otm_min_ker15:.2f} (Clean directional drive)",
                ),
            ]
            if gmode == "STRICT_SNIPER":
                gates.append(
                    SimpleGateItem(
                        key="strict_sniper",
                        label="Strict Sniper Deep-Contango & Calendar",
                        passed=(strict_cal_ok and strict_vol_ok),
                        value=f"1D/V {vix1d_ratio:.2f} · {'Clear' if strict_cal_ok else 'FOMC/ME/Half-Day'}",
                        requirement=f"VIX1D/VIX <= {STRICT_MAX_VIX1D_RATIO:.2f} & Non-FOMC/ME & Conv >= {STRICT_MIN_CONVICTION}",
                    )
                )
            gates.append(
                SimpleGateItem(
                    key="level_conquest",
                    label="Level Conquest & 25–35Δ Contract",
                    passed=(cand is not None),
                    value=f"{cand.setup_label} · {cand.direction.replace('_', ' ')} {_fk(cand.display_strike)}{cand.right}" if cand else "Awaiting fresh level break",
                    requirement="PDH/PDL, Wall-Break, or Coiled ORB30 + liquid 25–35Δ 0DTE option",
                )
            )

            if tk is not None:
                desk_state: DeskSimpleState = "CLOSED" if tk.settled else "TRIGGERED"
                if tk.settled and tk.spx_nat_pnl is not None:
                    desk_lbl = f"CLOSED ({tk.exit_reason}) · ${tk.spx_nat_pnl:+,.0f}"
                else:
                    st_tag = "STAGE 2 TRAIL (+75%)" if tk.stage2_armed else ("STAGE 1 TRAIL (+30%)" if tk.stage1_armed else "ACTIVE (-48% SL)")
                    desk_lbl = f"{tk.direction.replace('_', ' ')} {_fk(tk.spx_strike)}{tk.right} — {st_tag}"
            elif cur_mins >= SETTLE_MINS:
                desk_state, desk_lbl = "CLOSED", "Session Settled (15:00 CST)"
            elif cur_mins < ENTRY_START_MINS:
                desk_state, desk_lbl = "WAITING_WINDOW", "Opening Lockout — Arms at 09:00 CST"
            elif cur_mins >= ENTRY_END_MINS:
                desk_state, desk_lbl = "SKIPPED", "11:00 CST Entry Cutoff Passed"
            elif cand is not None:
                desk_state, desk_lbl = "ARMED", f"ARMED — {cand.setup_label} ({cand.direction.replace('_', ' ')})"
            else:
                desk_state, desk_lbl = "SCANNING", "Scanning PDH/PDL, Walls & Coiled ORB30"

            rationale = (
                f"Spot {spot:,.1f} · VIX1D {vix1d:.2f} / VIX {vix:.2f} ({'Contango' if contango_ok else 'Backwardation'}) · "
                f"KER15 {ker15:.2f} · Mode {gmode} · {desk_lbl}."
            )

            return (
                LongOtmLiveResponse(
                    session_date=session_date,
                    timestamp=dt_utc.isoformat(),
                    time_cst=time_cst,
                    state=desk_state,
                    state_label=desk_lbl,
                    instrument=inst,
                    guardrail_mode=gmode,
                    config=cfg.model_copy(),
                    spot=round(spot, 2),
                    vix=round(vix, 2),
                    vix1d=round(vix1d, 2),
                    net_gex=round(net_gex, 2),
                    call_wall=round(call_wall, 2) if call_wall is not None else None,
                    put_wall=round(put_wall, 2) if put_wall is not None else None,
                    gamma_flip=round(gamma_flip, 2) if gamma_flip is not None else None,
                    expected_move=round(expected_move, 2),
                    pdh=round(pdh, 2) if pdh is not None else None,
                    pdl=round(pdl, 2) if pdl is not None else None,
                    orb30_high=round(orb30_hi, 2) if orb30_hi is not None else None,
                    orb30_low=round(orb30_lo, 2) if orb30_lo is not None else None,
                    ker15=ker15,
                    contango_ok=contango_ok,
                    proximity_levels=proximity,
                    gates=gates,
                    candidate=cand,
                    triggered=tk.model_copy() if tk is not None else None,
                    kill_switch=ks_status,
                    rationale=rationale,
                ),
                emitted,
                settled_ks,
            )


# ---------------------------------------------------------------------------
# Fast 5-Year Real OPRA Historical Backtest (Powered by Cached v2 OPRA Index)
# ---------------------------------------------------------------------------


def _load_cached_long_otm_rows(cache_dir: Path) -> list[dict[str, Any]]:
    idx_p = cache_dir / ".consolidated_long_otm_index_v2" / "_long_otm_SPX_v2.pkl"
    if not idx_p.exists():
        return []
    try:
        obj = pickle.loads(idx_p.read_bytes())
        days = obj.get("days", {}) if isinstance(obj, dict) else {}
        out: list[dict[str, Any]] = []
        for d_str in sorted(days.keys()):
            entry = days[d_str]
            rows = entry[2] if (isinstance(entry, (list, tuple)) and len(entry) >= 3) else []
            for r in rows:
                if isinstance(r, dict):
                    out.append(r)
        return out
    except Exception:
        return []


def _sub_stats(label: str, arr: list[LongOtmTradeRecord]) -> LongOtmSubStats:
    n = len(arr)
    if n == 0:
        return LongOtmSubStats(label=label)
    w = sum(1 for x in arr if x.won)
    gp = sum(x.natural_pnl for x in arr if x.natural_pnl > 0)
    gl = sum(abs(x.natural_pnl) for x in arr if x.natural_pnl <= 0)
    return LongOtmSubStats(
        label=label,
        trades=n,
        wins=w,
        win_rate_pct=round(w / n * 100.0, 1),
        net_nat_pnl=round(sum(x.natural_pnl for x in arr), 2),
        net_cob_pnl=round(sum(x.limit_pnl for x in arr), 2),
        profit_factor=round(gp / gl, 2) if gl > 1e-6 else (99.0 if gp > 0 else 0.0),
    )


def run_long_otm_backtest(
    req: LongOtmDeskBacktestRequest, cache_dir: Path
) -> LongOtmDeskBacktestResponse:
    raw_rows = _load_cached_long_otm_rows(cache_dir)
    cache_key = (
        req.instrument,
        req.guardrail_mode,
        req.setup_filter,
        req.side_filter,
        req.start_date or "",
        req.end_date or "",
        len(raw_rows),
        raw_rows[-1]["date"] if raw_rows else "",
    )
    hit = _BT_RESP_CACHE.get(cache_key)
    if hit is not None:
        return hit

    inst = req.instrument
    is_xsp = inst == "XSP"
    fee_rt = XSP_SINGLE_FEE_RT if is_xsp else SPX_SINGLE_FEE_RT
    tkr = "XSP" if is_xsp else "SPX"

    trades: list[LongOtmTradeRecord] = []
    for r in raw_rows:
        d_str = str(r.get("date", ""))
        if not d_str:
            continue
        if req.start_date and d_str < req.start_date:
            continue
        if req.end_date and d_str > req.end_date:
            continue

        strat = str(r.get("strategy", "LONG_CALL")).upper()
        direction: Literal["LONG_CALL", "LONG_PUT"] = "LONG_PUT" if "PUT" in strat else "LONG_CALL"
        right: Literal["C", "P"] = "P" if direction == "LONG_PUT" else "C"
        if req.side_filter != "ALL" and req.side_filter != direction:
            continue

        reasons = list(r.get("signal_reasons") or [])
        setup_type, setup_lbl = _classify_setup(reasons)
        if req.setup_filter != "ALL" and req.setup_filter != setup_type:
            continue

        conv = int(r.get("conviction_score") or 0)
        if req.guardrail_mode == "STRICT_SNIPER":
            if is_fomc_month_end_date(d_str) or is_month_end_trading_date(d_str) or is_us_half_day(d_str):
                continue
            if conv < STRICT_MIN_CONVICTION:
                continue

        spx_k = _parse_strike_from_contract(str(r.get("contract", "")), round(float(r.get("spot_entry") or 0.0)))
        ent_px = float(r.get("entry_price") or 0.0)
        ext_px = float(r.get("exit_value") or 0.0)
        nat_spx = float(r.get("natural_pnl") or 0.0)
        lim_spx = float(r.get("limit_pnl") or 0.0)
        risk_spx = float(r.get("max_risk_contract") or (ent_px * 100.0))

        if is_xsp:
            d_k = round(spx_k / 10.0, 1)
            d_ent = round(max(0.05, ent_px / 10.0), 2)
            d_ext = round(max(0.0, ext_px / 10.0), 2)
            # Scale SPX P&L to 1/10th XSP and apply real $1.30 RT contract fee
            gross_nat = (nat_spx + SPX_SINGLE_FEE_RT) / 10.0
            gross_lim = (lim_spx + SPX_SINGLE_FEE_RT) / 10.0
            nat_pnl = round(gross_nat - fee_rt, 2)
            lim_pnl = round(gross_lim - fee_rt, 2)
            max_risk = round(max(10.0, risk_spx / 10.0), 2)
        else:
            d_k = spx_k
            d_ent = round(ent_px, 2)
            d_ext = round(ext_px, 2)
            nat_pnl = round(nat_spx, 2)
            lim_pnl = round(lim_spx, 2)
            max_risk = round(max(50.0, risk_spx), 2)

        trades.append(
            LongOtmTradeRecord(
                date=d_str,
                direction=direction,
                right=right,
                setup_type=setup_type,
                setup_label=setup_lbl,
                instrument=inst,
                entry_time_cst=str(r.get("entry_time_cst", "09:30 CST")),
                exit_time_cst=str(r.get("exit_time_cst", "15:00 CST")),
                exit_reason=str(r.get("exit_reason", "TRAILING_STOP")),
                spot_entry=round(float(r.get("spot_entry") or 0.0), 2),
                spot_exit=round(float(r.get("spot_exit") or 0.0), 2),
                strike=d_k,
                entry_price=d_ent,
                exit_value=d_ext,
                max_risk_usd=max_risk,
                natural_pnl=nat_pnl,
                limit_pnl=lim_pnl,
                conviction_score=conv,
                signal_reasons=reasons,
                won=nat_pnl > 0.0,
                contract=f"{tkr} {_fk(d_k)} {right}",
            )
        )

    by_day: dict[str, list[LongOtmTradeRecord]] = defaultdict(list)
    by_y: dict[str, list[LongOtmTradeRecord]] = defaultdict(list)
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
        peak = max(peak, cum_nat)
        max_dd = min(max_dd, cum_nat - peak)
        eq_curve.append(
            Last30mEquityPoint(
                date=d_k,
                daily_limit_pnl=round(dc, 2),
                cumulative_limit_pnl=round(cum_cob, 2),
                cumulative_natural_pnl=round(cum_nat, 2),
                is_win=dn > 0.0,
            )
        )

    yearly = [
        Last30mPeriodPnl(
            period=yr,
            trades=len(arr),
            wins=sum(1 for x in arr if x.won),
            limit_pnl=round(sum(x.limit_pnl for x in arr), 2),
            natural_pnl=round(sum(x.natural_pnl for x in arr), 2),
        )
        for yr, arr in sorted(by_y.items())
    ]

    n = len(trades)
    wins = sum(1 for x in trades if x.won)
    gp_n = sum(x.natural_pnl for x in trades if x.natural_pnl > 0)
    gl_n = sum(abs(x.natural_pnl) for x in trades if x.natural_pnl <= 0)
    gp_c = sum(x.limit_pnl for x in trades if x.limit_pnl > 0)
    gl_c = sum(abs(x.limit_pnl) for x in trades if x.limit_pnl <= 0)
    d_arr = np.array(daily_pnls, dtype=np.float64) if daily_pnls else np.array([])
    sd = float(d_arr.std(ddof=1)) if len(d_arr) > 1 else 0.0
    t_stat = float(d_arr.mean() / (sd / math.sqrt(len(d_arr)))) if (len(d_arr) > 1 and sd > 1e-6) else 0.0

    by_setup = [
        _sub_stats("PDH / PDL Conquest", [x for x in trades if x.setup_type == "PDH_PDL"]),
        _sub_stats("Wall-Break", [x for x in trades if x.setup_type == "WALL_BREAK"]),
        _sub_stats("Coiled ORB30", [x for x in trades if x.setup_type == "ORB30"]),
    ]
    exit_keys = sorted(set(x.exit_reason for x in trades))
    by_exit = [_sub_stats(ek, [x for x in trades if x.exit_reason == ek]) for ek in exit_keys]

    summary = LongOtmDeskBacktestSummary(
        instrument=inst,
        guardrail_mode=req.guardrail_mode,
        total_trades=n,
        wins=wins,
        losses=n - wins,
        win_rate_pct=round(wins / n * 100.0, 1) if n else 0.0,
        net_nat_pnl=round(cum_nat, 2),
        net_cob_pnl=round(cum_cob, 2),
        profit_factor_nat=round(gp_n / gl_n, 2) if gl_n > 1e-6 else (99.0 if gp_n > 0 else 0.0),
        profit_factor_cob=round(gp_c / gl_c, 2) if gl_c > 1e-6 else (99.0 if gp_c > 0 else 0.0),
        max_dd_nat=round(max_dd, 2),
        calmar=round(cum_nat / max(1.0, abs(max_dd)), 2) if cum_nat > 0 else 0.0,
        avg_risk_usd=round(sum(x.max_risk_usd for x in trades) / n, 2) if n else 0.0,
        green_years=sum(1 for y in yearly if y.natural_pnl > 0),
        total_years=len(yearly),
        t_stat=round(t_stat, 2),
        calls=_sub_stats("Long Calls", [x for x in trades if x.direction == "LONG_CALL"]),
        puts=_sub_stats("Long Puts", [x for x in trades if x.direction == "LONG_PUT"]),
        by_setup=by_setup,
        by_exit=by_exit,
    )

    resp = LongOtmDeskBacktestResponse(
        instrument=inst,
        guardrail_mode=req.guardrail_mode,
        setup_filter=req.setup_filter,
        side_filter=req.side_filter,
        start_date=req.start_date or (trades[0].date if trades else ""),
        end_date=req.end_date or (trades[-1].date if trades else ""),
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


# ---------------------------------------------------------------------------
# Intraday 1-Minute Simulator (/simulated-long-otm)
# ---------------------------------------------------------------------------


def _parse_hm_mins(raw: str, fallback: int = 900) -> int:
    s = (raw or "").replace("CST", "").strip()
    parts = s.split(":")
    if len(parts) >= 2:
        try:
            return int(parts[0]) * 60 + int(parts[1])
        except ValueError:
            pass
    return fallback


def simulate_long_otm_day(req: LongOtmSimRequest, cache_dir: Path) -> LongOtmSimResponse:
    dates = list_long_otm_dates(cache_dir, "SPX")
    d = req.date
    day_dir = cache_dir / f"SPX_{d}_1m"
    bp, cp = day_dir / "bars.parquet", day_dir / "chains.parquet"
    if not bp.exists() or not cp.exists():
        return LongOtmSimResponse(
            date=d,
            instrument=req.instrument,
            guardrail_mode=req.guardrail_mode,
            available_dates=list(reversed(dates)),
        )

    bt = run_long_otm_backtest(
        LongOtmDeskBacktestRequest(
            instrument=req.instrument,
            guardrail_mode=req.guardrail_mode,
            start_date=d,
            end_date=d,
        ),
        cache_dir=cache_dir,
    )
    pdh, pdl = load_prior_day_high_low(cache_dir, "SPX", d)

    b = pl.read_parquet(bp).sort("bar_epoch")
    eps = b["bar_epoch"].to_numpy()
    highs = b["high"].to_numpy()
    lows = b["low"].to_numpy()
    closes = b["close"].to_numpy()
    vixs = b["vix"].to_numpy()
    vix1ds = b["vix1d"].to_numpy() if "vix1d" in b.columns else vixs

    is_xsp = req.instrument == "XSP"
    fee_rt = XSP_SINGLE_FEE_RT if is_xsp else SPX_SINGLE_FEE_RT
    tr = bt.trades[0] if bt.trades else None
    ent_m = _parse_hm_mins(tr.entry_time_cst, 570) if tr else -1
    ext_m = _parse_hm_mins(tr.exit_time_cst, 900) if tr else 900

    orb_hi: Optional[float] = None
    orb_lo: Optional[float] = None
    rows_rth: list[tuple[int, int, float, float, float]] = []
    for j in range(len(eps)):
        dt = datetime.fromtimestamp(int(eps[j]), tz=timezone.utc).astimezone(CENTRAL_TZ)
        m = dt.hour * 60 + dt.minute
        if 510 <= m <= 900:
            if m <= 540:
                h_v, l_v = float(highs[j]), float(lows[j])
                orb_hi = h_v if orb_hi is None else max(orb_hi, h_v)
                orb_lo = l_v if orb_lo is None else min(orb_lo, l_v)
            rows_rth.append((m, int(eps[j]), float(closes[j]), float(vixs[j]), float(vix1ds[j])))

    # Compute 09:00 CST Dealer Walls for chart overlay
    call_wall: Optional[float] = None
    put_wall: Optional[float] = None
    ref_ep = next((r[1] for r in rows_rth if r[0] >= 540), rows_rth[0][1] if rows_rth else None)
    ref_sp = next((r[2] for r in rows_rth if r[0] >= 540), rows_rth[0][2] if rows_rth else 0.0)
    if ref_ep is not None and ref_sp > 0.0:
        try:
            ch_w = (
                pl.scan_parquet(cp)
                .filter((pl.col("expiration").cast(pl.Utf8) == d) & (pl.col("bar_epoch") == ref_ep))
                .collect()
            )
            if not ch_w.is_empty():
                gex_w = compute_gex_metrics(ch_w, ref_sp)
                call_wall = round(float(gex_w.call_wall), 2)
                put_wall = round(float(gex_w.put_wall), 2)
        except Exception:
            pass

    # Load 1-minute option trajectory if a trade fired on this session
    opt_by_ep: dict[int, tuple[float, float]] = {}
    if tr is not None:
        spx_k = float(round(tr.strike * 10.0) if is_xsp else tr.strike)
        try:
            ch_t = (
                pl.scan_parquet(cp)
                .filter(
                    (pl.col("expiration").cast(pl.Utf8) == d)
                    & (pl.col("right").str.to_uppercase().str.starts_with(tr.right))
                    & ((pl.col("strike") - spx_k).abs() < 0.01)
                )
                .collect()
            )
            for ep_v, b_v, a_v, m_v in zip(
                ch_t["bar_epoch"].to_numpy(),
                ch_t["bid"].to_numpy(),
                ch_t["ask"].to_numpy(),
                ch_t["mid"].to_numpy(),
            ):
                bv = float(b_v or 0.0)
                av = float(a_v or 0.0)
                mv = float(m_v or 0.0) if (m_v is not None and float(m_v or 0.0) > 0) else 0.5 * (bv + av)
                opt_by_ep[int(ep_v)] = (bv, mv)
        except Exception:
            pass

    frames: list[LongOtmSimFrame] = []
    peak_mid = tr.entry_price if tr else 0.0
    s1_armed = False
    s2_armed = False
    s1_noted = False
    s2_noted = False

    for idx_f, (m, ep, sp, vx, vx1) in enumerate(rows_rth):
        # Sample every 2 minutes outside active trade, every 1 minute during active trade + key milestones
        in_trade = tr is not None and ent_m <= m <= ext_m
        if (not in_trade) and (m % 5 != 0) and m not in (510, 540, 660, 900, ent_m, ext_m):
            continue

        opt_mid_disp: Optional[float] = None
        mtm_val = 0.0
        note: Optional[str] = None

        if tr is not None and m >= ent_m:
            if m >= ext_m:
                mtm_val = tr.natural_pnl
                opt_mid_disp = tr.exit_value
                if m == ext_m:
                    note = f"EXIT {tr.exit_reason} ({tr.exit_time_cst}): {tr.contract} @ ${tr.exit_value:.2f} · ${tr.natural_pnl:+,.0f}"
            else:
                bm_q = opt_by_ep.get(ep)
                if bm_q is not None:
                    cur_bid_spx, cur_mid_spx = bm_q
                    cur_mid_d = round(cur_mid_spx / 10.0, 2) if is_xsp else round(cur_mid_spx, 2)
                    cur_bid_d = round(cur_bid_spx / 10.0, 2) if is_xsp else round(cur_bid_spx, 2)
                    opt_mid_disp = cur_mid_d
                    mtm_val = round((cur_bid_d - tr.entry_price) * 100.0 - fee_rt, 2)
                    if cur_mid_d > peak_mid:
                        peak_mid = cur_mid_d
                    if not s1_armed and tr.entry_price > 0 and peak_mid >= tr.entry_price * TRAIL_STAGE1_ARM:
                        s1_armed = True
                    if not s2_armed and tr.entry_price > 0 and peak_mid >= tr.entry_price * TRAIL_STAGE2_ARM:
                        s2_armed = True
                if m == ent_m:
                    note = f"ENTRY ({tr.setup_label}): {tr.direction.replace('_', ' ')} {tr.contract} @ ${tr.entry_price:.2f}"
                elif s2_armed and not s2_noted:
                    s2_noted = True
                    note = f"STAGE 2 TRAIL ARMED (+75%): Peak ${peak_mid:.2f} (20% tight pullback lock)"
                elif s1_armed and not s1_noted:
                    s1_noted = True
                    note = f"STAGE 1 TRAIL ARMED (+30%): Peak ${peak_mid:.2f} (+10% breakeven+ floor locked)"

        frames.append(
            LongOtmSimFrame(
                bar_index=len(frames),
                time_cst=f"{m // 60:02d}:{m % 60:02d} CST",
                spot=round(sp, 2),
                vix=round(vx, 2),
                vix1d=round(vx1, 2),
                option_mid=opt_mid_disp,
                mtm_pnl=mtm_val,
                stage1_armed=s1_armed,
                stage2_armed=s2_armed,
                event_note=note,
            )
        )

    return LongOtmSimResponse(
        date=d,
        instrument=req.instrument,
        guardrail_mode=req.guardrail_mode,
        available_dates=list(reversed(dates)),
        pdh=round(pdh, 2) if pdh is not None else None,
        pdl=round(pdl, 2) if pdl is not None else None,
        orb30_high=round(orb_hi, 2) if orb_hi is not None else None,
        orb30_low=round(orb_lo, 2) if orb_lo is not None else None,
        call_wall=call_wall,
        put_wall=put_wall,
        trades=bt.trades,
        frames=frames,
    )
