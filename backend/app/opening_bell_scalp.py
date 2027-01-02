"""08:30 Opening Scalp Desk — 08:32–08:59 CST PDH/PDL Asymmetric Ignition Single-Leg Scalp.

Microscopic Forensic 5-Year (2022–2026) OPRA Strategy (strictly excluded from 3K & 5K Challenge;
routed to Consolidated Alerts + Email/Push with full NEW_TICKET + Mechanical EXIT lifecycle):

  1. Pre-Flight Gates (08:32–08:50 CST active entry window, max 1 trade/morning, 08:59 CST mandatory flat):
     - 2-Minute Opening Rotation Lockout (08:30–08:31 CST locked out)
     - Live VIX >= 15.0
     - Target Option Bid-Ask Spread <= 4.2% of Ask & SPX Ask <= 0.45% of Spot (scales cleanly with SPX level)

  2. Asymmetric Spot-Vol Entry Triggers:
     - LONG CALL (PDH Velocity Stop-Run):
         Close[m-2] <= PDH < Close[m-1], green impulse body >= 0.40 * ATR_1m,
         Spot > Open_0830 + 2.0, and Kaufman Efficiency Ratio KER >= 0.45.
     - LONG PUT (PDL Coiled Air-Pocket Breakdown):
         Close[m-2] >= PDL > Close[m-1], red impulse body >= 0.35 * ATR_1m,
         Coiled Open |Spot - Open_0830| <= 0.45 * Expected_Move,
         Room above 0DTE Put Wall >= 8.0 pts (or already below Put Wall),
         and live ATM Straddle ΔIV vs 08:31 >= -0.25%.

  3. Dual Exit Brackets (Mandatory 08:59 CST Pre-Macro-Spread-Cliff Hard Flat):
     - OPTION_A (Robinhood Set-and-Forget Fixed): +35% Limit TP · -25% Hard SL · 15m max hold · 08:59 CST Flat
     - OPTION_B (Pro Stepped-Trail — Default): +50% Hard TP · -28% Hard SL · Arm +28% locking +15% floor & 15% drop · 18m max hold · 08:59 CST Flat

  4. Honest SPX vs XSP (1/10th Mini-SPX) Scaling:
     - SPX: $2.60 round-trip fees ($1.30/leg)
     - XSP: 1/10th strike & option price (+ $0.01 entry spread cushion) + realistic $1.30 per-contract CBOE/ORF round-trip fee.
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

from app.safety_utils import resolve_live_exit_bid

from app.models import (
    AlertEvent,
    DeskSimpleState,
    OpeningBellScalpActiveTicket,
    OpeningBellScalpBacktestRequest,
    OpeningBellScalpBacktestResponse,
    OpeningBellScalpBacktestSummary,
    OpeningBellScalpBracketPrices,
    OpeningBellScalpCandidate,
    OpeningBellScalpConfig,
    OpeningBellScalpConfigUpdate,
    OpeningBellScalpEquityPoint,
    OpeningBellScalpLiveResponse,
    OpeningBellScalpSideStats,
    OpeningBellScalpSimFrame,
    OpeningBellScalpSimRequest,
    OpeningBellScalpSimResponse,
    OpeningBellScalpTradeRecord,
    OpeningBellScalpYearRow,
    OpeningScalpBracket,
    OpeningScalpDeltaTier,
    OpeningScalpInstrument,
    RawMarketSnapshot,
    SimpleGateItem,
    SimpleKillSwitchStatus,
)
from app.quant_engine import compute_gex_metrics

CENTRAL_TZ = ZoneInfo("America/Chicago")

ENTRY_START_MINS = 8 * 60 + 32   # 08:32 CST
ENTRY_END_MINS = 8 * 60 + 50     # 08:50 CST
HARD_FLAT_MINS = 8 * 60 + 59     # 08:59 CST (1 min before 09:00 ISM/JOLTS spread cliff!)

SPX_FEE_RT = 2.60
XSP_FEE_RT = 1.30  # Realistic per-contract CBOE/ORF round-trip fee on 1x XSP contract
MAX_ASK_SPOT_PCT = 0.0045  # Spot-normalized option price cap (0.45% of SPX spot; avoids choking 50Δ at SPX 7,000+)

KS_WINDOW_SIZE = 8
KS_MIN_TRADES = 4
KS_PNL_FLOOR_USD = -1200.0
KS_WR_FLOOR_PCT = 50.0

_INDEX_LOCK = threading.Lock()
_INDEX_MEM: Optional[dict[str, dict[str, Any]]] = None
_INDEX_CHECKED_AT: float = 0.0
_INDEX_SKIPPED_DATES: set[str] = set()
_BT_RESP_CACHE: dict[tuple[Any, ...], OpeningBellScalpBacktestResponse] = {}
_INDEX_TTL_SECS = 60.0


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def _fmt_mins(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d} CST"


def _atm_straddle_mid_from_qmap(
    qmap: dict[tuple[str, float], tuple[float, float, float, float]], spot: float
) -> float:
    k5 = round(spot / 5.0) * 5.0
    for dk in (0.0, -5.0, 5.0):
        k = k5 + dk
        c = qmap.get(("C", k))
        p = qmap.get(("P", k))
        if c and p and c[1] > 0.2 and p[1] > 0.2 and c[0] > 0 and p[0] > 0:
            return 0.5 * (c[0] + c[1] + p[0] + p[1])
    return 0.0


def _straddle_iv_pct(sm: float, spot: float, mins_cst: int) -> float:
    if sm <= 0.0 or spot <= 0.0:
        return 0.0
    t_yr = max(5.0, 900.0 - float(mins_cst)) / 98280.0
    return (sm / (0.79788456 * spot * math.sqrt(t_yr))) * 100.0


def _build_bracket_prices(
    bracket: OpeningScalpBracket,
    instrument: OpeningScalpInstrument,
    strike_disp: float,
    right_ch: str,
    spx_ask: float,
    entry_min_cst: int,
) -> OpeningBellScalpBracketPrices:
    is_xsp = instrument == "XSP"
    ask = round(spx_ask / 10.0 + 0.01, 2) if is_xsp else round(spx_ask, 2)
    outlay = round(ask * 100.0, 2)
    tkr = "XSP" if is_xsp else "SPX"

    if bracket == "OPTION_A":
        tp = round(ask * 1.35, 2)
        sl = round(ask * 0.75, 2)
        mh = 15
        flat_m = min(HARD_FLAT_MINS, entry_min_cst + mh)
        risk = round((ask - sl) * 100.0, 2)
        copy_txt = (
            f"Buy 1 {tkr} {_fk(strike_disp)}{right_ch} @ ${ask:.2f} | "
            f"Set Limit Sell TP @ ${tp:.2f} (+35%) | Stop @ ${sl:.2f} (-25%) | "
            f"Hard Exit by {_fmt_mins(flat_m)}"
        )
        return OpeningBellScalpBracketPrices(
            bracket="OPTION_A",
            label="Option A · Fixed +35% TP / -25% SL / 15m",
            entry_ask=ask,
            entry_outlay_usd=outlay,
            tp_price=tp,
            sl_price=sl,
            max_risk_usd=risk,
            max_hold_mins=mh,
            hard_flat_cst=_fmt_mins(flat_m),
            robinhood_copy_text=copy_txt,
        )

    tp = round(ask * 1.50, 2)
    sl = round(ask * 0.72, 2)
    arm = round(ask * 1.28, 2)
    flr = round(ask * 1.15, 2)
    mh = 18
    flat_m = min(HARD_FLAT_MINS, entry_min_cst + mh)
    risk = round((ask - sl) * 100.0, 2)
    copy_txt = (
        f"Buy 1 {tkr} {_fk(strike_disp)}{right_ch} @ ${ask:.2f} | "
        f"Hard TP ${tp:.2f} (+50%) · Hard SL ${sl:.2f} (-28%) · "
        f"At ${arm:.2f} (+28%) lock ${flr:.2f} (+15%) & trail 15% | Flat by {_fmt_mins(flat_m)}"
    )
    return OpeningBellScalpBracketPrices(
        bracket="OPTION_B",
        label="Option B · Pro Trail (+50% TP / -28% SL / Arm +28% → +15% Floor)",
        entry_ask=ask,
        entry_outlay_usd=outlay,
        tp_price=tp,
        sl_price=sl,
        max_risk_usd=risk,
        trail_arm_price=arm,
        trail_floor_price=flr,
        max_hold_mins=mh,
        hard_flat_cst=_fmt_mins(flat_m),
        robinhood_copy_text=copy_txt,
    )


# ---------------------------------------------------------------------------
# Config & Kill-Switch Managers
# ---------------------------------------------------------------------------


class OpeningBellScalpConfigManager:
    def __init__(self, config_path: Path) -> None:
        self._path = config_path
        self._lock = threading.Lock()
        self._cfg = OpeningBellScalpConfig()
        self._load()

    def _load(self) -> None:
        from app.safety_utils import safe_read_json

        raw = safe_read_json(self._path, context="OpeningBellScalpConfigManager")
        if isinstance(raw, dict):
            try:
                self._cfg = OpeningBellScalpConfig.model_validate(raw)
            except Exception:
                pass

    def _save(self) -> None:
        from app.safety_utils import atomic_write_json

        try:
            atomic_write_json(self._path, self._cfg.model_dump())
        except Exception:
            pass

    def get_config(self) -> OpeningBellScalpConfig:
        with self._lock:
            return self._cfg.model_copy()

    def update_config(self, upd: OpeningBellScalpConfigUpdate) -> OpeningBellScalpConfig:
        with self._lock:
            br = upd.active_bracket or self._cfg.active_bracket
            dt = upd.delta_tier or self._cfg.delta_tier
            ins = upd.instrument or self._cfg.instrument
            self._cfg = OpeningBellScalpConfig(
                active_bracket=br,
                delta_tier=dt,
                instrument=ins,
                updated_at=datetime.now(timezone.utc).isoformat(),
            )
            self._save()
            return self._cfg.model_copy()


class OpeningBellScalpKillSwitchManager:
    def __init__(self, state_path: Path) -> None:
        self._path = state_path
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []
        self._updated_at: Optional[str] = None
        self._load()

    def _load(self) -> None:
        from app.safety_utils import safe_read_json

        raw = safe_read_json(self._path, context="OpeningBellScalpKillSwitchManager")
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

    def record_trade(self, session_date: str, spx_net_pnl: float) -> SimpleKillSwitchStatus:
        with self._lock:
            self._records = [r for r in self._records if r.get("date") != session_date]
            self._records.append({"date": session_date, "pnl": round(float(spx_net_pnl), 2)})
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
# Live Intraday Bar & Mechanical Exit Tracker
# ---------------------------------------------------------------------------


def list_opening_bell_dates(cache_dir: Path, ticker: str = "SPX") -> list[str]:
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


_PRIOR_DAY_HL_LOCK = threading.Lock()
_PRIOR_DAY_HL_CACHE: dict[tuple[str, str, str], tuple[Optional[float], Optional[float]]] = {}


def get_prior_day_hl(cache_dir: Path, session_date: str, ticker: str = "SPX") -> tuple[Optional[float], Optional[float]]:
    t_up = ticker.strip().upper() or "SPX"
    cache_key = (str(cache_dir), t_up, session_date)
    with _PRIOR_DAY_HL_LOCK:
        hit = _PRIOR_DAY_HL_CACHE.get(cache_key)
    if hit is not None:
        return hit

    dates = [d for d in list_opening_bell_dates(cache_dir, t_up) if d < session_date]
    res: tuple[Optional[float], Optional[float]] = (None, None)
    if dates:
        bp = cache_dir / f"{t_up}_{dates[-1]}_1m" / "bars.parquet"
        try:
            b = pl.read_parquet(bp, columns=["high", "low"])
            if b.height > 0:
                res = (round(float(b["high"].max()), 2), round(float(b["low"].min()), 2))
        except Exception:
            res = (None, None)

    with _PRIOR_DAY_HL_LOCK:
        if len(_PRIOR_DAY_HL_CACHE) > 256:
            _PRIOR_DAY_HL_CACHE.clear()
        _PRIOR_DAY_HL_CACHE[cache_key] = res
    return res


class OpeningBellScalpLiveTracker:
    """Maintains causal 1-minute 08:30..09:05 bars, 08:31 IV baseline, and active mechanical exit state."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # session_date -> minute_cst -> [open, high, low, close]
        self._bars_by_date: dict[str, dict[int, list[float]]] = {}
        self._iv511_by_date: dict[str, float] = {}
        self._tickets_by_date: dict[str, OpeningBellScalpActiveTicket] = {}
        self._zero_bid_streaks: dict[str, int] = {}

    def get_ticket(self, session_date: str) -> Optional[OpeningBellScalpActiveTicket]:
        with self._lock:
            t = self._tickets_by_date.get(session_date)
            return t.model_copy() if t is not None else None

    def restore_ticket(self, ticket: OpeningBellScalpActiveTicket) -> None:
        with self._lock:
            self._tickets_by_date[ticket.session_date] = ticket.model_copy()

    def _prune_old_dates_unlocked(self, session_date: str) -> None:
        for d in [k for k in self._bars_by_date if k < session_date]:
            self._bars_by_date.pop(d, None)
        for d in [k for k in self._iv511_by_date if k < session_date]:
            self._iv511_by_date.pop(d, None)
        for d in [k for k in self._tickets_by_date if k < session_date]:
            self._tickets_by_date.pop(d, None)
        for d in [k for k in self._zero_bid_streaks if k < session_date]:
            self._zero_bid_streaks.pop(d, None)

    def _ingest_bar_unlocked(self, session_date: str, m: int, spot: float) -> dict[int, list[float]]:
        day_bars = self._bars_by_date.setdefault(session_date, {})
        if 510 <= m <= 545 and spot > 0.0:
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
        pdh: Optional[float],
        pdl: Optional[float],
        cfg: OpeningBellScalpConfig,
        ks_status: SimpleKillSwitchStatus,
        allow_auto_fire: bool = False,
        override_instrument: Optional[OpeningScalpInstrument] = None,
        override_bracket: Optional[OpeningScalpBracket] = None,
        override_delta: Optional[OpeningScalpDeltaTier] = None,
    ) -> tuple[OpeningBellScalpLiveResponse, list[AlertEvent]]:
        dt_utc = snapshot.timestamp
        if dt_utc.tzinfo is None:
            dt_utc = dt_utc.replace(tzinfo=timezone.utc)
        dt_cst = dt_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.date().isoformat()
        time_cst = dt_cst.strftime("%H:%M:%S CST")
        cur_mins = dt_cst.hour * 60 + dt_cst.minute

        inst = override_instrument or cfg.instrument
        bracket = override_bracket or cfg.active_bracket
        dtier = override_delta or cfg.delta_tier
        target_delta = float(dtier) / 100.0

        spot = float(snapshot.spot or 0.0)
        vix = float(snapshot.vix or 0.0)

        chain_0dte = (
            snapshot.chain.filter(pl.col("expiration").cast(pl.Utf8) == session_date)
            if not snapshot.chain.is_empty()
            else pl.DataFrame()
        )
        gex_m = compute_gex_metrics(chain_0dte, spot) if (not chain_0dte.is_empty() and spot > 0.0) else None
        em = max(10.0, float(gex_m.expected_move)) if (gex_m and gex_m.expected_move > 0) else 20.0
        put_wall = float(gex_m.put_wall) if gex_m else None

        qmap: dict[tuple[str, float], tuple[float, float, float, float]] = {}
        if not chain_0dte.is_empty() and spot > 0.0:
            near = chain_0dte.filter(((pl.col("strike") - spot).abs() <= 70.0) & (pl.col("ask") > 0.05))
            for row in near.iter_rows(named=True):
                rc = "C" if str(row["right"]).upper().startswith("C") else "P"
                qmap[(rc, float(row["strike"]))] = (
                    float(row["bid"] or 0.0),
                    float(row["ask"] or 0.0),
                    float(row["delta"] or 0.0),
                    float(row["gamma"] or 0.0),
                )

        emitted: list[AlertEvent] = []

        with self._lock:
            self._prune_old_dates_unlocked(session_date)
            day_bars = self._ingest_bar_unlocked(session_date, cur_mins, spot)
            sm_now = _atm_straddle_mid_from_qmap(qmap, spot)
            iv_now = _straddle_iv_pct(sm_now, spot, cur_mins)
            if cur_mins in (510, 511) and iv_now > 0.0 and session_date not in self._iv511_by_date:
                self._iv511_by_date[session_date] = iv_now
            iv_base = self._iv511_by_date.get(session_date, iv_now)
            d_iv = round(iv_now - iv_base, 3) if (iv_now > 0 and iv_base > 0) else 0.0

            open_0830 = day_bars[510][0] if 510 in day_bars else (spot if spot > 0 else None)
            comp_mins = sorted(m for m in day_bars.keys() if 510 <= m < cur_mins)
            comp = [day_bars[m] for m in comp_mins]
            atr_1m = float(np.mean([max(0.5, b[1] - b[2]) for b in comp])) if comp else 1.5
            path_len = sum(abs(b[3] - b[0]) for b in comp) if comp else 1.0
            ker = (abs(spot - open_0830) / max(0.5, path_len)) if (open_0830 and comp) else 0.0
            travel_em = (abs(spot - open_0830) / em) if (open_0830 and em > 0) else 0.0

            last_b = day_bars.get(cur_mins - 1)
            prev_b = day_bars.get(cur_mins - 2)
            lbody = (last_b[3] - last_b[0]) if last_b else 0.0

            # 1. Monitor active open ticket for mechanical exit first!
            ticket = self._tickets_by_date.get(session_date)
            if ticket is not None and ticket.status == "OPEN":
                rc = "C" if ticket.side == "CALL" else "P"
                q_leg = qmap.get((rc, ticket.spx_strike))
                eff_bid, new_streak = resolve_live_exit_bid(
                    q_leg[0] if q_leg else None,
                    q_leg[1] if q_leg else None,
                    self._zero_bid_streaks.get(session_date, 0),
                )
                self._zero_bid_streaks[session_date] = new_streak
                quote_valid_for_price_exit = eff_bid is not None
                if eff_bid is not None:
                    ticket.current_spx_bid = round(eff_bid, 2)
                    if eff_bid > ticket.peak_spx_bid:
                        ticket.peak_spx_bid = round(eff_bid, 2)
                    if ticket.active_bracket == "OPTION_B" and ticket.peak_spx_bid >= ticket.spx_entry_ask * 1.28:
                        ticket.trail_armed = True
                        ticket.active_stop_spx = round(
                            max(ticket.spx_entry_ask * 1.15, ticket.peak_spx_bid * 0.85), 2
                        )

                max_hold = 15 if ticket.active_bracket == "OPTION_A" else 18
                deadline_m = min(HARD_FLAT_MINS, ticket.entry_min_cst + max_hold)

                ex_reason: Optional[str] = None
                if quote_valid_for_price_exit and ticket.current_spx_bid <= ticket.active_stop_spx:
                    ex_reason = "TRAILING_STOP" if ticket.trail_armed else "STOP_LOSS"
                elif quote_valid_for_price_exit and ticket.current_spx_bid >= ticket.tp_target_spx:
                    ex_reason = "TAKE_PROFIT"
                elif cur_mins >= deadline_m:
                    ex_reason = "TIME_0859" if deadline_m == HARD_FLAT_MINS else f"TIME_{max_hold}M"

                if ex_reason is not None and allow_auto_fire:
                    ticket.status = "CLOSED"
                    ticket.exit_reason = ex_reason
                    ticket.exit_time_cst = time_cst
                    ticket.spx_exit_bid = ticket.current_spx_bid
                    ticket.spx_net_pnl = round((ticket.current_spx_bid - ticket.spx_entry_ask) * 100.0 - SPX_FEE_RT, 2)
                    xsp_ex = round(ticket.current_spx_bid / 10.0, 2)
                    ticket.xsp_net_pnl = round((xsp_ex - ticket.xsp_entry_ask) * 100.0 - XSP_FEE_RT, 2)
                    emitted.append(_format_exit_alert_event(ticket, dt_utc.isoformat()))

            # 2. Build Call & Put Candidates
            def _pick_cand(side_lbl: Literal["CALL", "PUT"]) -> Optional[OpeningBellScalpCandidate]:
                rc = "C" if side_lbl == "CALL" else "P"
                best_k = None
                best_err = 999.0
                for (r_k, k_v), (b_v, a_v, dl_v, _) in qmap.items():
                    if r_k != rc or a_v <= 0.35 or b_v <= 0.10 or a_v < b_v:
                        continue
                    if abs(abs(dl_v) - target_delta) <= 0.08:
                        err = abs(abs(dl_v) - target_delta)
                        if err < best_err:
                            best_err = err
                            best_k = k_v
                if best_k is None:
                    return None
                b_v, a_v, dl_v, gm_v = qmap[(rc, best_k)]
                sp_pct = (a_v - b_v) / a_v * 100.0 if a_v > 0 else 99.0
                disp_k = round(best_k / 10.0, 1) if inst == "XSP" else best_k
                disp_b = round(b_v / 10.0, 2) if inst == "XSP" else round(b_v, 2)
                disp_a = round(a_v / 10.0 + 0.01, 2) if inst == "XSP" else round(a_v, 2)
                ent_m = max(ENTRY_START_MINS, min(ENTRY_END_MINS, cur_mins))
                return OpeningBellScalpCandidate(
                    side=side_lbl,
                    instrument=inst,
                    expiration=session_date,
                    spx_strike=best_k,
                    display_strike=disp_k,
                    delta=round(dl_v, 3),
                    gamma=round(gm_v, 5),
                    bid=disp_b,
                    ask=disp_a,
                    spread_pct=round(sp_pct, 2),
                    option_a=_build_bracket_prices("OPTION_A", inst, disp_k, rc, a_v, ent_m),
                    option_b=_build_bracket_prices("OPTION_B", inst, disp_k, rc, a_v, ent_m),
                )

            call_cand = _pick_cand("CALL")
            put_cand = _pick_cand("PUT")

            # 3. Evaluate Pre-Flight + Call + Put Gates
            in_win = ENTRY_START_MINS <= cur_mins <= ENTRY_END_MINS
            g_vix = vix >= 15.0
            preflight = [
                SimpleGateItem(
                    key="window",
                    label="08:32–08:50 Entry Window",
                    passed=in_win,
                    value=time_cst,
                    requirement="08:32–08:50 CST (08:30–08:31 Lockout · 08:59 Hard Flat)",
                ),
                SimpleGateItem(
                    key="vix",
                    label="Active Volatility Floor",
                    passed=g_vix,
                    value=f"VIX {vix:.2f}",
                    requirement="VIX >= 15.0",
                ),
                SimpleGateItem(
                    key="one_shot",
                    label="Max 1 Scalp / Morning",
                    passed=ticket is None,
                    value="Available" if ticket is None else f"Used ({ticket.side} {_fk(ticket.spx_strike)})",
                    requirement="1 trade/day discipline",
                ),
            ]

            max_spx_ask = round(spot * MAX_ASK_SPOT_PCT, 2) if spot > 0 else 25.0
            max_disp_ask = round(max_spx_ask / 10.0 + 0.01, 2) if inst == "XSP" else max_spx_ask
            c_pdh_ok = bool(pdh and prev_b and last_b and prev_b[3] <= pdh < last_b[3])
            c_body_ok = bool(last_b and lbody >= 0.40 * atr_1m)
            c_open_ok = bool(open_0830 and spot > open_0830 + 2.0)
            c_ker_ok = ker >= 0.45
            c_liq_ok = bool(
                call_cand
                and call_cand.spread_pct <= 4.2
                and (call_cand.ask <= max_disp_ask)
            )
            call_gates = [
                SimpleGateItem(
                    key="c_pdh",
                    label="PDH Stop-Run Cross",
                    passed=c_pdh_ok,
                    value=f"Spot {spot:,.1f} vs PDH {pdh:,.1f}" if pdh else "Missing PDH",
                    requirement="1m Close crosses above Prior-Day High",
                ),
                SimpleGateItem(
                    key="c_body",
                    label="Green Impulse Body",
                    passed=c_body_ok,
                    value=f"{lbody:+.2f} pts (ATR {atr_1m:.2f})",
                    requirement="Body >= +0.40 x 1m ATR",
                ),
                SimpleGateItem(
                    key="c_ker",
                    label="Sweep Efficiency (KER)",
                    passed=c_ker_ok and c_open_ok,
                    value=f"KER {ker:.2f} · OpenΔ {(spot - (open_0830 or spot)):+.1f}p",
                    requirement="KER >= 0.45 & Spot > Open + 2 pts",
                ),
                SimpleGateItem(
                    key="c_liq",
                    label=f"Call Spread & Cost ({dtier}Δ)",
                    passed=c_liq_ok,
                    value=f"{call_cand.spread_pct:.1f}% (${call_cand.ask:.2f})" if call_cand else "n/a",
                    requirement=f"Spread <= 4.2% & Ask <= ${max_disp_ask:.2f} (0.45% Spot)",
                ),
            ]

            room_pw = (999.0 if (put_wall and spot < put_wall - 2.0) else ((spot - put_wall) if put_wall else 0.0))
            p_pdl_ok = bool(pdl and prev_b and last_b and prev_b[3] >= pdl > last_b[3])
            p_body_ok = bool(last_b and lbody <= -0.35 * atr_1m)
            p_coil_ok = travel_em <= 0.45
            p_air_ok = bool(put_wall is not None and room_pw >= 8.0 and d_iv >= -0.25)
            p_liq_ok = bool(
                put_cand
                and put_cand.spread_pct <= 4.2
                and (put_cand.ask <= max_disp_ask)
            )
            put_gates = [
                SimpleGateItem(
                    key="p_pdl",
                    label="PDL Breakdown Cross",
                    passed=p_pdl_ok,
                    value=f"Spot {spot:,.1f} vs PDL {pdl:,.1f}" if pdl else "Missing PDL",
                    requirement="1m Close crosses below Prior-Day Low",
                ),
                SimpleGateItem(
                    key="p_body",
                    label="Red Impulse Body",
                    passed=p_body_ok,
                    value=f"{lbody:+.2f} pts (ATR {atr_1m:.2f})",
                    requirement="Body <= -0.35 x 1m ATR",
                ),
                SimpleGateItem(
                    key="p_coil",
                    label="Coiled Fuel (Not Oversold)",
                    passed=p_coil_ok,
                    value=f"{travel_em:.2f}x EM (<= 0.45x)",
                    requirement="|Spot - Open| <= 0.45 x 0DTE EM",
                ),
                SimpleGateItem(
                    key="p_air",
                    label="Put-Wall Air Pocket & IV",
                    passed=p_air_ok,
                    value=(
                        f"Room {'CLEAR' if room_pw > 200 else f'{room_pw:.1f}p'} · ΔIV {d_iv:+.2f}%"
                        if put_wall
                        else "n/a"
                    ),
                    requirement=">= 8 pts above Put Wall & ΔIV >= -0.25%",
                ),
                SimpleGateItem(
                    key="p_liq",
                    label=f"Put Spread & Cost ({dtier}Δ)",
                    passed=p_liq_ok,
                    value=f"{put_cand.spread_pct:.1f}% (${put_cand.ask:.2f})" if put_cand else "n/a",
                    requirement=f"Spread <= 4.2% & Ask <= ${max_disp_ask:.2f} (0.45% Spot)",
                ),
            ]

            call_ready = in_win and g_vix and ticket is None and c_pdh_ok and c_body_ok and c_open_ok and c_ker_ok and c_liq_ok
            put_ready = in_win and g_vix and ticket is None and p_pdl_ok and p_body_ok and p_coil_ok and p_air_ok and p_liq_ok

            if allow_auto_fire and (call_ready or put_ready) and not ks_status.active:
                chosen = call_cand if call_ready else put_cand
                if chosen is not None:
                    rc = "C" if chosen.side == "CALL" else "P"
                    spx_b, spx_a = qmap[(rc, chosen.spx_strike)][0], qmap[(rc, chosen.spx_strike)][1]
                    xsp_a = round(spx_a / 10.0 + 0.01, 2)
                    sl_mult = 0.75 if cfg.active_bracket == "OPTION_A" else 0.72
                    tp_mult = 1.35 if cfg.active_bracket == "OPTION_A" else 1.50
                    mh = 15 if cfg.active_bracket == "OPTION_A" else 18
                    dl_m = min(HARD_FLAT_MINS, cur_mins + mh)
                    new_t = OpeningBellScalpActiveTicket(
                        session_date=session_date,
                        side=chosen.side,
                        active_bracket=cfg.active_bracket,
                        spx_strike=chosen.spx_strike,
                        xsp_strike=round(chosen.spx_strike / 10.0, 1),
                        delta_at_entry=chosen.delta,
                        triggered_at=dt_utc.isoformat(),
                        triggered_time_cst=time_cst,
                        entry_min_cst=cur_mins,
                        spot_at_entry=round(spot, 2),
                        spx_entry_ask=round(spx_a, 2),
                        xsp_entry_ask=xsp_a,
                        current_spx_bid=round(spx_b, 2),
                        peak_spx_bid=round(spx_b, 2),
                        active_stop_spx=round(spx_a * sl_mult, 2),
                        tp_target_spx=round(spx_a * tp_mult, 2),
                        deadline_cst=_fmt_mins(dl_m),
                    )
                    self._tickets_by_date[session_date] = new_t
                    ticket = new_t
                    emitted.append(_format_entry_alert_event(new_t, chosen))

            state: DeskSimpleState
            if ticket is not None:
                state = "TRIGGERED" if ticket.status == "OPEN" else "CLOSED"
                state_label = (
                    f"ACTIVE {ticket.side} — Flat by {ticket.deadline_cst}"
                    if ticket.status == "OPEN"
                    else f"CLOSED ({ticket.exit_reason})"
                )
                rationale = (
                    f"Tracking live {ticket.side} {_fk(ticket.spx_strike)} ({ticket.active_bracket}); "
                    f"SPX Bid ${ticket.current_spx_bid:.2f} vs TP ${ticket.tp_target_spx:.2f} / Stop ${ticket.active_stop_spx:.2f}."
                )
            elif cur_mins < ENTRY_START_MINS:
                state = "WAITING_WINDOW"
                state_label = "08:30–08:31 Rotation Lockout" if cur_mins >= 510 else "Waiting for 08:32 CST"
                rationale = "Waiting for 08:32 CST opening rotation to settle before arming PDH/PDL triggers."
            elif cur_mins > HARD_FLAT_MINS:
                state = "CLOSED"
                state_label = "08:30–08:59 Scalp Window Closed"
                rationale = "First-30-minutes scalp window completed at 08:59 CST (ahead of 09:00 macro spread spike)."
            elif cur_mins > ENTRY_END_MINS:
                state = "SKIPPED"
                state_label = "08:50 Entry Cutoff Passed — Stand Down"
                rationale = "No qualifying PDH/PDL asymmetric ignition fired between 08:32 and 08:50 CST."
            elif call_ready or put_ready:
                state = "ARMED"
                state_label = f"ARMED — {'LONG CALL' if call_ready else 'LONG PUT'} READY"
                rationale = "All causal pre-flight and directional Greek gates passed!"
            else:
                state = "SCANNING"
                state_label = "Scanning 08:32–08:50 PDH / PDL Gates"
                rationale = "Monitoring PDH Velocity Call & PDL Coiled Air-Pocket Put triggers."

            mins_left = max(0, HARD_FLAT_MINS - cur_mins)
            resp = OpeningBellScalpLiveResponse(
                session_date=session_date,
                timestamp=dt_utc.isoformat(),
                time_cst=time_cst,
                state=state,
                state_label=state_label,
                in_entry_window=in_win,
                mins_until_0859_flat=mins_left,
                config=cfg,
                instrument=inst,
                active_bracket=bracket,
                delta_tier=dtier,
                spot=round(spot, 2),
                open_0830=round(open_0830, 2) if open_0830 else None,
                prior_day_high=pdh,
                prior_day_low=pdl,
                expected_move=round(em, 2),
                put_wall=round(put_wall, 1) if put_wall else None,
                vix=round(vix, 2),
                ker=round(ker, 3),
                atr_1m=round(atr_1m, 2),
                travel_em_frac=round(travel_em, 3),
                straddle_iv_change_pct=d_iv,
                preflight_gates=preflight,
                call_gates=call_gates,
                put_gates=put_gates,
                call_candidate=call_cand,
                put_candidate=put_cand,
                active_ticket=ticket.model_copy() if ticket is not None else None,
                kill_switch=ks_status,
                rationale=rationale,
            )
            return resp, emitted


def _format_entry_alert_event(
    ticket: OpeningBellScalpActiveTicket, cand: OpeningBellScalpCandidate
) -> AlertEvent:
    rc = "C" if ticket.side == "CALL" else "P"
    strat: Literal["LONG_CALL", "LONG_PUT"] = "LONG_CALL" if ticket.side == "CALL" else "LONG_PUT"
    spx_a = _build_bracket_prices("OPTION_A", "SPX", ticket.spx_strike, rc, ticket.spx_entry_ask, ticket.entry_min_cst)
    spx_b = _build_bracket_prices("OPTION_B", "SPX", ticket.spx_strike, rc, ticket.spx_entry_ask, ticket.entry_min_cst)
    xsp_b = _build_bracket_prices("OPTION_B", "XSP", ticket.xsp_strike, rc, ticket.spx_entry_ask, ticket.entry_min_cst)
    return AlertEvent(
        timestamp=ticket.triggered_at,
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy=strat,
        title=(
            f"08:30 Opening Scalp ({ticket.active_bracket}): Buy {_fk(ticket.spx_strike)}{rc} "
            f"@ ${ticket.spx_entry_ask:.2f} (XSP {_fk(ticket.xsp_strike)}{rc} @ ${ticket.xsp_entry_ask:.2f})"
        ),
        message=(
            f"[{ticket.active_bracket} Active] "
            f"Opt B Trail: TP ${spx_b.tp_price:.2f} / SL ${spx_b.sl_price:.2f} / Arm ${spx_b.trail_arm_price:.2f}→${spx_b.trail_floor_price:.2f} | "
            f"Opt A Fixed: TP ${spx_a.tp_price:.2f} (+35%) / SL ${spx_a.sl_price:.2f} (-25%) | "
            f"XSP Ref: {xsp_b.robinhood_copy_text} | Hard Flat {ticket.deadline_cst}"
        ),
        details={
            "strategy_id": "OPENING_BELL_SCALP",
            "source_tag": "OPENING_BELL_SCALP",
            "session_date": ticket.session_date,
            "triggered_cst": ticket.triggered_time_cst,
            "side": ticket.side,
            "active_bracket": ticket.active_bracket,
            "spot": ticket.spot_at_entry,
            "strike": ticket.spx_strike,
            "xsp_strike": ticket.xsp_strike,
            "entry_ask": ticket.spx_entry_ask,
            "tp_price": ticket.tp_target_spx,
            "sl_price": ticket.active_stop_spx,
            "deadline_cst": ticket.deadline_cst,
        },
    )


def _format_exit_alert_event(ticket: OpeningBellScalpActiveTicket, ts_iso: str) -> AlertEvent:
    rc = "C" if ticket.side == "CALL" else "P"
    strat: Literal["LONG_CALL", "LONG_PUT"] = "LONG_CALL" if ticket.side == "CALL" else "LONG_PUT"
    ex_r = (ticket.exit_reason or "").upper()
    ev_type: Literal["EXIT_TAKE_PROFIT", "EXIT_STOP_LOSS", "EXIT_TIME_STOP", "EXIT_TRAILING_STOP", "MANUAL_CLOSE"] = (
        "EXIT_STOP_LOSS"
        if ex_r == "STOP_LOSS"
        else (
            "EXIT_TRAILING_STOP"
            if ex_r == "TRAILING_STOP"
            else (
                "EXIT_TAKE_PROFIT"
                if ex_r == "TAKE_PROFIT"
                else ("EXIT_TIME_STOP" if ex_r.startswith("TIME_") else "MANUAL_CLOSE")
            )
        )
    )
    pnl_s = f"${ticket.spx_net_pnl:+,.0f}" if ticket.spx_net_pnl is not None else "n/a"
    xpnl_s = f"${ticket.xsp_net_pnl:+,.0f}" if ticket.xsp_net_pnl is not None else "n/a"
    return AlertEvent(
        timestamp=ts_iso,
        ticker="SPX",
        event_type=ev_type,
        strategy=strat,
        title=(
            f"08:30 Opening Scalp EXIT ({ticket.exit_reason}): Sell {_fk(ticket.spx_strike)}{rc} "
            f"@ ${(ticket.spx_exit_bid or 0.0):.2f} ({pnl_s} SPX / {xpnl_s} XSP)"
        ),
        message=(
            f"Closed {ticket.side} {_fk(ticket.spx_strike)}{rc} at {ticket.exit_time_cst} via {ticket.exit_reason} | "
            f"Entry ${ticket.spx_entry_ask:.2f} -> Exit ${(ticket.spx_exit_bid or 0.0):.2f} | "
            f"SPX Net {pnl_s} · XSP Net {xpnl_s}"
        ),
        details={
            "strategy_id": "OPENING_BELL_SCALP",
            "source_tag": "OPENING_BELL_SCALP",
            "session_date": ticket.session_date,
            "exit_reason": ticket.exit_reason,
            "exit_time_cst": ticket.exit_time_cst,
            "strike": ticket.spx_strike,
            "spx_net_pnl": ticket.spx_net_pnl,
            "xsp_net_pnl": ticket.xsp_net_pnl,
        },
    )


# ---------------------------------------------------------------------------
# Fast Cached 5-Year (2022–2026) OPRA Index, Backtester & Simulator
# ---------------------------------------------------------------------------


def _index_path(cache_dir: Path) -> Path:
    return cache_dir / ".opening_bell_scalp_index_v1_SPX.pkl"


def _build_day_record(day_dir: Path, d_str: str) -> Optional[dict[str, Any]]:
    bp, cp = day_dir / "bars.parquet", day_dir / "chains.parquet"
    if not bp.exists() or not cp.exists():
        return None
    try:
        bars = pl.read_parquet(bp).sort("bar_epoch")
    except Exception:
        return None
    if bars.height < 40:
        return None

    eps = bars["bar_epoch"].to_list()
    opens = bars["open"].to_numpy().astype(np.float64)
    highs = bars["high"].to_numpy().astype(np.float64)
    lows = bars["low"].to_numpy().astype(np.float64)
    closes = bars["close"].to_numpy().astype(np.float64)
    vixs = np.nan_to_num(bars["vix"].to_numpy().astype(np.float64), nan=0.0)

    day_high = float(np.max(highs))
    day_low = float(np.min(lows))

    ep_to_min: dict[int, int] = {}
    min_bars: dict[int, tuple[float, float, float, float, float]] = {}
    for idx, ep in enumerate(eps):
        dt = datetime.fromtimestamp(int(ep), tz=CENTRAL_TZ)
        m = dt.hour * 60 + dt.minute
        if 510 <= m <= 542:
            ep_to_min[int(ep)] = m
            min_bars[m] = (
                round(float(opens[idx]), 2),
                round(float(highs[idx]), 2),
                round(float(lows[idx]), 2),
                round(float(closes[idx]), 2),
                round(float(vixs[idx]), 2),
            )
    if 510 not in min_bars or len(ep_to_min) < 20:
        return None

    open_0830 = min_bars[510][0]
    try:
        chains_0dte = (
            pl.scan_parquet(cp)
            .filter(
                (pl.col("bar_epoch").is_in(list(ep_to_min.keys())))
                & (pl.col("expiration").cast(pl.Utf8) == d_str)
            )
            .collect()
        )
    except Exception:
        return None
    if chains_0dte.is_empty():
        return None

    # Compute causal 08:30/08:33 GEX Put Wall & Expected Move
    em, put_wall = 20.0, open_0830
    for gm in (510, 511, 512, 513):
        gep = next((ep for ep, m in ep_to_min.items() if m == gm), None)
        if gep is not None:
            sub_g = chains_0dte.filter(pl.col("bar_epoch") == gep)
            if not sub_g.is_empty():
                gm_obj = compute_gex_metrics(sub_g, min_bars[gm][0])
                em = max(10.0, float(gm_obj.expected_move or 20.0))
                put_wall = float(gm_obj.put_wall)
                break

    near = chains_0dte.filter(((pl.col("strike") - open_0830).abs() <= 65.0) & (pl.col("ask") > 0.05))
    if near.is_empty():
        return None

    q_by_min: dict[int, dict[tuple[str, float], tuple[float, float, float, float]]] = defaultdict(dict)
    for ep, k, r, b, a, dl, gm_v in zip(
        near["bar_epoch"].to_list(),
        near["strike"].to_numpy(),
        near["right"].to_list(),
        near["bid"].to_numpy(),
        near["ask"].to_numpy(),
        near["delta"].to_numpy(),
        near["gamma"].to_numpy(),
    ):
        m = ep_to_min[int(ep)]
        rc = "C" if str(r).upper().startswith("C") else "P"
        q_by_min[m][(rc, float(k))] = (
            round(float(b or 0.0), 2),
            round(float(a or 0.0), 2),
            round(float(dl) if (dl is not None and not math.isnan(float(dl))) else 0.0, 4),
            round(float(gm_v) if (gm_v is not None and not math.isnan(float(gm_v))) else 0.0, 5),
        )

    return {
        "date": d_str,
        "day_high": round(day_high, 2),
        "day_low": round(day_low, 2),
        "open_0830": open_0830,
        "em": round(em, 2),
        "put_wall": round(put_wall, 1),
        "bars": min_bars,
        "q": dict(q_by_min),
    }


def _load_or_build_index(cache_dir: Path) -> dict[str, dict[str, Any]]:
    global _INDEX_MEM, _INDEX_CHECKED_AT
    with _INDEX_LOCK:
        now = time.monotonic()
        if _INDEX_MEM is not None and (now - _INDEX_CHECKED_AT) < _INDEX_TTL_SECS:
            return _INDEX_MEM
        dates = list_opening_bell_dates(cache_dir, "SPX")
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
                rec = _build_day_record(cache_dir / f"SPX_{d_str}_1m", d_str)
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


def _sim_bracket_on_index(
    rec: dict[str, Any],
    entry_m: int,
    rc: str,
    spx_strike: float,
    bracket: OpeningScalpBracket,
    instrument: OpeningScalpInstrument,
) -> Optional[tuple[float, float, int, str]]:
    """Return (net_pnl_usd, exit_bid_display, exit_min, exit_reason)."""
    q0 = rec["q"].get(entry_m)
    if not q0 or (rc, spx_strike) not in q0:
        return None
    b0, a0, _, _ = q0[(rc, spx_strike)]
    if a0 <= 0.35 or b0 <= 0.10:
        return None

    is_xsp = instrument == "XSP"
    fee_rt = XSP_FEE_RT if is_xsp else SPX_FEE_RT
    ent_ask = (a0 / 10.0 + 0.01) if is_xsp else a0

    if bracket == "OPTION_A":
        sl_px, tp_px, mh, t_arm = ent_ask * 0.75, ent_ask * 1.35, 15, None
    else:
        sl_px, tp_px, mh, t_arm = ent_ask * 0.72, ent_ask * 1.50, 18, ent_ask * 1.28

    end_m = min(HARD_FLAT_MINS, entry_m + mh)
    peak_bid = (b0 / 10.0) if is_xsp else b0
    last_bid = peak_bid
    last_m = entry_m

    for t in range(entry_m + 1, end_m + 1):
        qt = rec["q"].get(t)
        if not qt or (rc, spx_strike) not in qt:
            continue
        raw_b = qt[(rc, spx_strike)][0]
        if raw_b <= 0.01:
            continue
        bt = (raw_b / 10.0) if is_xsp else raw_b
        last_bid = bt
        last_m = t

        if bt <= sl_px:
            return round((bt - ent_ask) * 100.0 - fee_rt, 2), round(bt, 2), t, "STOP_LOSS"
        if bt > peak_bid:
            peak_bid = bt
        if bt >= tp_px:
            return round((bt - ent_ask) * 100.0 - fee_rt, 2), round(bt, 2), t, "TAKE_PROFIT"
        if t_arm is not None and peak_bid >= t_arm:
            st = max(ent_ask * 1.15, peak_bid * 0.85)
            if bt <= st:
                return round((bt - ent_ask) * 100.0 - fee_rt, 2), round(bt, 2), t, "TRAILING_STOP"
        if t == end_m:
            rsn = "TIME_0859" if end_m == HARD_FLAT_MINS else f"TIME_{mh}M"
            return round((bt - ent_ask) * 100.0 - fee_rt, 2), round(bt, 2), t, rsn

    if last_m > entry_m:
        return round((last_bid - ent_ask) * 100.0 - fee_rt, 2), round(last_bid, 2), last_m, "TIME_0859"
    return None


def _build_summary(
    bracket: OpeningScalpBracket,
    instrument: OpeningScalpInstrument,
    trades: list[OpeningBellScalpTradeRecord],
    use_opt_a: bool,
) -> OpeningBellScalpBacktestSummary:
    if not trades:
        return OpeningBellScalpBacktestSummary(bracket=bracket, instrument=instrument)

    pnls = [t.option_a_pnl if use_opt_a else t.option_b_pnl for t in trades]
    holds = [t.option_a_hold_mins if use_opt_a else t.option_b_hold_mins for t in trades]
    arr = np.array(pnls, dtype=np.float64)
    n = len(trades)
    wins = int(np.sum(arr > 0))
    gp = float(arr[arr > 0].sum())
    gl = float(abs(arr[arr <= 0].sum()))
    pf = round(gp / gl, 2) if gl > 1e-6 else (99.0 if gp > 0 else 0.0)

    cum = pk = dd = 0.0
    by_y: dict[str, float] = defaultdict(float)
    for t, p in zip(trades, pnls):
        cum += p
        if cum > pk:
            pk = cum
        if cum - pk < dd:
            dd = cum - pk
        by_y[t.date[:4]] += p

    sd = float(arr.std(ddof=1)) if n > 1 else 0.0
    t_stat = float(arr.mean() / (sd / math.sqrt(n))) if (n > 1 and sd > 1e-6) else 0.0

    def _side_stats(side_lbl: str) -> OpeningBellScalpSideStats:
        sp = [p for t, p in zip(trades, pnls) if t.side == side_lbl]
        if not sp:
            return OpeningBellScalpSideStats()
        sa = np.array(sp, dtype=np.float64)
        sw = int(np.sum(sa > 0))
        sgp, sgl = float(sa[sa > 0].sum()), float(abs(sa[sa <= 0].sum()))
        return OpeningBellScalpSideStats(
            trades=len(sp),
            wins=sw,
            win_rate_pct=round(sw / len(sp) * 100.0, 1),
            net_pnl=round(float(sa.sum()), 2),
            profit_factor=round(sgp / sgl, 2) if sgl > 1e-6 else (99.0 if sgp > 0 else 0.0),
        )

    sl_frac = 0.25 if use_opt_a else 0.28
    avg_outlay = float(np.mean([t.entry_outlay_usd for t in trades]))
    return OpeningBellScalpBacktestSummary(
        bracket=bracket,
        instrument=instrument,
        total_trades=n,
        wins=wins,
        losses=n - wins,
        win_rate_pct=round(wins / n * 100.0, 1),
        net_pnl=round(float(arr.sum()), 2),
        delay1m_net_pnl=round(float(sum(t.delay1m_pnl for t in trades)), 2),
        profit_factor=pf,
        max_dd=round(dd, 2),
        avg_outlay_usd=round(avg_outlay, 2),
        avg_max_stop_risk_usd=round(avg_outlay * sl_frac, 2),
        median_hold_mins=round(float(np.median(holds)), 1),
        green_years=sum(1 for v in by_y.values() if v > 0),
        total_years=len(by_y),
        t_stat=round(t_stat, 2),
        calls=_side_stats("CALL"),
        puts=_side_stats("PUT"),
    )


def run_opening_bell_scalp_backtest(
    req: OpeningBellScalpBacktestRequest, cache_dir: Path
) -> OpeningBellScalpBacktestResponse:
    index = _load_or_build_index(cache_dir)
    all_dates = sorted(index.keys())
    cache_key = (
        req.instrument,
        req.bracket_view,
        int(req.delta_tier),
        req.side_filter,
        req.start_date or "",
        req.end_date or "",
        all_dates[-1] if all_dates else "",
        len(all_dates),
    )
    cached_resp = _BT_RESP_CACHE.get(cache_key)
    if cached_resp is not None:
        return cached_resp
    inst = req.instrument
    is_xsp = inst == "XSP"
    fee_rt = XSP_FEE_RT if is_xsp else SPX_FEE_RT
    primary_br: OpeningScalpBracket = "OPTION_A" if req.bracket_view == "OPTION_A" else "OPTION_B"
    target_delta = float(req.delta_tier) / 100.0

    if len(all_dates) < 2:
        empty = OpeningBellScalpBacktestSummary(bracket=primary_br, instrument=inst)
        return OpeningBellScalpBacktestResponse(
            instrument=inst,
            bracket_view=req.bracket_view,
            delta_tier=req.delta_tier,
            side_filter=req.side_filter,
            start_date=req.start_date or "",
            end_date=req.end_date or "",
            fee_round_trip_usd=fee_rt,
            summary_selected=empty,
            summary_option_a=OpeningBellScalpBacktestSummary(bracket="OPTION_A", instrument=inst),
            summary_option_b=OpeningBellScalpBacktestSummary(bracket="OPTION_B", instrument=inst),
        )

    trades: list[OpeningBellScalpTradeRecord] = []

    for i in range(1, len(all_dates)):
        d = all_dates[i]
        if req.start_date and d < req.start_date:
            continue
        if req.end_date and d > req.end_date:
            continue

        prev_rec = index[all_dates[i - 1]]
        rec = index[d]
        pdh = float(prev_rec["day_high"])
        pdl = float(prev_rec["day_low"])
        bars = rec["bars"]
        q_all = rec["q"]
        if 510 not in bars or 511 not in bars:
            continue

        vix = float(bars[511][4])
        if vix < 15.0:
            continue

        o830 = float(rec["open_0830"])
        em = max(10.0, float(rec["em"]))
        pw = float(rec["put_wall"])
        sm511 = _atm_straddle_mid_from_qmap(q_all.get(511, {}), bars[511][0])
        iv511 = _straddle_iv_pct(sm511, bars[511][0], 511)

        for m in range(ENTRY_START_MINS, ENTRY_END_MINS + 1):
            if m not in bars or (m - 1) not in bars or (m - 2) not in bars or m not in q_all:
                continue
            comp = [bars[k] for k in range(510, m) if k in bars]
            atr = float(np.mean([max(0.5, b[1] - b[2]) for b in comp]))
            lb, pb = bars[m - 1], bars[m - 2]
            lbody = lb[3] - lb[0]
            sp = bars[m][0]
            ker = abs(sp - o830) / max(0.5, sum(abs(b[3] - b[0]) for b in comp))

            side: Optional[Literal["CALL", "PUT"]] = None
            if pb[3] <= pdh < lb[3] and lbody >= 0.40 * atr and ker >= 0.45 and sp > o830 + 2.0:
                side = "CALL"
            elif pb[3] >= pdl > lb[3] and lbody <= -0.35 * atr:
                travel_em = abs(sp - o830) / em
                room_pw = 999.0 if sp < pw - 2.0 else (sp - pw)
                sm_m = _atm_straddle_mid_from_qmap(q_all[m], sp)
                iv_m = _straddle_iv_pct(sm_m, sp, m)
                d_iv = (iv_m - iv511) if (iv_m > 0 and iv511 > 0) else 0.0
                if travel_em <= 0.45 and room_pw >= 8.0 and d_iv >= -0.25:
                    side = "PUT"

            if side is None:
                continue

            rc = "C" if side == "CALL" else "P"
            qm = q_all[m]
            best_k: Optional[float] = None
            best_err = 999.0
            for (r_k, k_v), (b_v, a_v, dl_v, _) in qm.items():
                if r_k != rc or a_v <= 0.35 or b_v <= 0.10 or a_v < b_v:
                    continue
                if abs(abs(dl_v) - target_delta) <= 0.08:
                    err = abs(abs(dl_v) - target_delta)
                    if err < best_err:
                        best_err = err
                        best_k = k_v
            if best_k is None:
                break

            b_v, a_v, dl_v, _ = qm[(rc, best_k)]
            if (a_v - b_v) / a_v * 100.0 > 4.2 or a_v > sp * MAX_ASK_SPOT_PCT:
                break

            res_a = _sim_bracket_on_index(rec, m, rc, best_k, "OPTION_A", inst)
            res_b = _sim_bracket_on_index(rec, m, rc, best_k, "OPTION_B", inst)
            if res_a is None or res_b is None:
                break

            res_sel = res_a if primary_br == "OPTION_A" else res_b
            res_d1 = _sim_bracket_on_index(rec, m + 1, rc, best_k, primary_br, inst)
            d1_pnl = res_d1[0] if res_d1 is not None else res_sel[0]

            if req.side_filter == "ALL" or req.side_filter == side:
                disp_k = round(best_k / 10.0, 1) if is_xsp else best_k
                disp_ask = round(a_v / 10.0 + 0.01, 2) if is_xsp else round(a_v, 2)
                tkr_lbl = "XSP" if is_xsp else "SPX"
                trades.append(
                    OpeningBellScalpTradeRecord(
                        date=d,
                        side=side,
                        instrument=inst,
                        strike=disp_k,
                        spx_strike=best_k,
                        delta=round(dl_v, 3),
                        entry_time_cst=_fmt_mins(m),
                        spot_entry=round(sp, 2),
                        pdh=pdh,
                        pdl=pdl,
                        vix=round(vix, 2),
                        ker=round(ker, 2),
                        entry_ask=disp_ask,
                        entry_outlay_usd=round(disp_ask * 100.0, 2),
                        exit_time_cst=_fmt_mins(res_sel[2]),
                        hold_mins=res_sel[2] - m,
                        exit_bid=res_sel[1],
                        exit_reason=res_sel[3],
                        net_pnl=res_sel[0],
                        delay1m_pnl=d1_pnl,
                        won=res_sel[0] > 0.0,
                        option_a_pnl=res_a[0],
                        option_a_exit_reason=res_a[3],
                        option_a_hold_mins=res_a[2] - m,
                        option_b_pnl=res_b[0],
                        option_b_exit_reason=res_b[3],
                        option_b_hold_mins=res_b[2] - m,
                        contract=f"Buy {tkr_lbl} {_fk(disp_k)}{rc} ({int(round(abs(dl_v)*100))}Δ)",
                    )
                )
            break  # Max 1 trade per morning

    sum_a = _build_summary("OPTION_A", inst, trades, use_opt_a=True)
    sum_b = _build_summary("OPTION_B", inst, trades, use_opt_a=False)
    sum_sel = sum_a if primary_br == "OPTION_A" else sum_b

    eq: list[OpeningBellScalpEquityPoint] = []
    cum_a = cum_b = 0.0
    by_y: dict[str, list[OpeningBellScalpTradeRecord]] = defaultdict(list)
    for t in trades:
        cum_a += t.option_a_pnl
        cum_b += t.option_b_pnl
        eq.append(
            OpeningBellScalpEquityPoint(
                date=t.date,
                option_a_cum_pnl=round(cum_a, 2),
                option_b_cum_pnl=round(cum_b, 2),
                selected_cum_pnl=round(cum_a if primary_br == "OPTION_A" else cum_b, 2),
            )
        )
        by_y[t.date[:4]].append(t)

    yearly: list[OpeningBellScalpYearRow] = []
    for y in sorted(by_y.keys()):
        arr_y = by_y[y]
        n_y = len(arr_y)
        wa = sum(1 for x in arr_y if x.option_a_pnl > 0)
        wb = sum(1 for x in arr_y if x.option_b_pnl > 0)
        yearly.append(
            OpeningBellScalpYearRow(
                year=y,
                trades=n_y,
                calls=sum(1 for x in arr_y if x.side == "CALL"),
                puts=sum(1 for x in arr_y if x.side == "PUT"),
                option_a_wr_pct=round(wa / n_y * 100.0, 1) if n_y else 0.0,
                option_a_pnl=round(sum(x.option_a_pnl for x in arr_y), 2),
                option_b_wr_pct=round(wb / n_y * 100.0, 1) if n_y else 0.0,
                option_b_pnl=round(sum(x.option_b_pnl for x in arr_y), 2),
            )
        )

    resp = OpeningBellScalpBacktestResponse(
        instrument=inst,
        bracket_view=req.bracket_view,
        delta_tier=req.delta_tier,
        side_filter=req.side_filter,
        start_date=req.start_date or all_dates[0],
        end_date=req.end_date or all_dates[-1],
        fee_round_trip_usd=fee_rt,
        summary_selected=sum_sel,
        summary_option_a=sum_a,
        summary_option_b=sum_b,
        equity_curve=eq,
        yearly=yearly,
        trades=trades,
    )
    if len(_BT_RESP_CACHE) > 64:
        _BT_RESP_CACHE.clear()
    _BT_RESP_CACHE[cache_key] = resp
    return resp


def simulate_opening_bell_scalp_day(
    req: OpeningBellScalpSimRequest, cache_dir: Path
) -> OpeningBellScalpSimResponse:
    index = _load_or_build_index(cache_dir)
    dates = sorted(index.keys())
    d = req.date
    if d not in index:
        return OpeningBellScalpSimResponse(
            date=d,
            instrument=req.instrument,
            bracket=req.bracket,
            delta_tier=req.delta_tier,
            available_dates=list(reversed(dates)),
        )

    bt = run_opening_bell_scalp_backtest(
        OpeningBellScalpBacktestRequest(
            instrument=req.instrument,
            bracket_view=req.bracket,
            delta_tier=req.delta_tier,
            start_date=d,
            end_date=d,
        ),
        cache_dir=cache_dir,
    )
    trade = bt.trades[0] if bt.trades else None
    rec = index[d]
    di = dates.index(d)
    pdh = float(index[dates[di - 1]]["day_high"]) if di > 0 else None
    pdl = float(index[dates[di - 1]]["day_low"]) if di > 0 else None

    is_xsp = req.instrument == "XSP"
    fee_rt = XSP_FEE_RT if is_xsp else SPX_FEE_RT
    frames: list[OpeningBellScalpSimFrame] = []

    ent_m = 999
    ex_m = 999
    rc = "C"
    peak_b = 0.0
    if trade is not None:
        hh, mm = trade.entry_time_cst.split(" ")[0].split(":")
        ent_m = int(hh) * 60 + int(mm)
        eh, em_i = trade.exit_time_cst.split(" ")[0].split(":")
        ex_m = int(eh) * 60 + int(em_i)
        rc = "C" if trade.side == "CALL" else "P"

    for idx, m in enumerate(sorted(rec["bars"].keys())):
        b_tup = rec["bars"][m]
        opt_bid: Optional[float] = None
        tp_line: Optional[float] = None
        st_line: Optional[float] = None
        upnl = 0.0
        note: Optional[str] = None

        if trade is not None:
            qm = rec["q"].get(m, {})
            if (rc, trade.spx_strike) in qm:
                raw_b = qm[(rc, trade.spx_strike)][0]
                opt_bid = round(raw_b / 10.0, 2) if is_xsp else round(raw_b, 2)

            if req.bracket == "OPTION_A":
                tp_line = round(trade.entry_ask * 1.35, 2)
                st_line = round(trade.entry_ask * 0.75, 2)
            else:
                tp_line = round(trade.entry_ask * 1.50, 2)
                if m >= ent_m and opt_bid is not None and opt_bid > peak_b:
                    peak_b = opt_bid
                if peak_b >= trade.entry_ask * 1.28:
                    st_line = round(max(trade.entry_ask * 1.15, peak_b * 0.85), 2)
                else:
                    st_line = round(trade.entry_ask * 0.72, 2)

            if m == ent_m:
                note = f"ENTRY: {trade.contract} @ ${trade.entry_ask:.2f}"
            if ent_m <= m < ex_m and opt_bid is not None:
                upnl = round((opt_bid - trade.entry_ask) * 100.0 - fee_rt, 2)
            elif m >= ex_m:
                upnl = trade.net_pnl
                if m == ex_m:
                    note = f"EXIT ({trade.exit_reason}): ${trade.net_pnl:+,.2f}"

        frames.append(
            OpeningBellScalpSimFrame(
                bar_index=idx,
                time_cst=_fmt_mins(m),
                spot=b_tup[0],
                vix=b_tup[4],
                option_bid=opt_bid,
                tp_line=tp_line if (trade and m >= ent_m) else None,
                stop_line=st_line if (trade and m >= ent_m) else None,
                unrealized_pnl=upnl,
                event_note=note,
            )
        )

    return OpeningBellScalpSimResponse(
        date=d,
        instrument=req.instrument,
        bracket=req.bracket,
        delta_tier=req.delta_tier,
        available_dates=list(reversed(dates)),
        pdh=pdh,
        pdl=pdl,
        open_0830=float(rec["open_0830"]),
        trade=trade,
        frames=frames,
    )
