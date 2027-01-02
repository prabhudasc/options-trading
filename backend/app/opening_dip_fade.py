"""Opening GEX-Pin Dip Fade Desk (08:34–08:45 CST, 0DTE Bull Put Credit Spread -> 15:00 CST Cash Settle).

Institutional-grade standalone strategy desk implementing the proven Inverted Opening-30-Min thesis:
  - Entry Window: Strictly 08:34:00 – 08:45:59 CST (first qualifying minute, max 1 trade/day).
  - Causal Regime Gate: Dealer Net GEX > 0 (long-gamma pin absorbs opening air-pocket dips).
  - Causal Dip Trigger: SPX <= Open(08:30 CST) * (1 + dip_threshold_pct/100) [default -0.20% Core].
  - Structure (1 ct, 0DTE): Sell ~25Δ Put / Buy 10-pt Lower Put (Bull Put Credit Spread), min Natural credit >= $0.20.
  - Exit: Hold to 15:00 CST Cash Settlement ($0 exit spread & $0 exit fee), with optional 50% opening-hour TP.
  - Execution Parity: Strictly t:00-aligned (bars.open[m] paired with chains[m], zero intra-bar lookahead).
  - Edge-Decay Kill Switch: Rolling 8-trade window (min 4 trades), halt if Natural P&L < -$1,200 OR WR < 65%.
"""

from __future__ import annotations

import json
import math
import pickle
import threading
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from app.last30m import DEFAULT_FEE_PER_LEG, _fmt_gex
from app.models import (
    AlertEvent,
    Last30mEquityPoint,
    Last30mPeriodPnl,
    OpeningDipFadeBacktestRequest,
    OpeningDipFadeBacktestResponse,
    OpeningDipFadeBacktestSummary,
    OpeningDipFadeCandidate,
    OpeningDipFadeGateItem,
    OpeningDipFadeKillSwitchState,
    OpeningDipFadeLiveResponse,
    OpeningDipFadeSimFrame,
    OpeningDipFadeSimRequest,
    OpeningDipFadeSimResponse,
    OpeningDipFadeTradeRecord,
    OpeningDipFadeTriggeredAlert,
    RawMarketSnapshot,
)
from app.quant_engine import compute_gex_metrics

CENTRAL_TZ = ZoneInfo("America/Chicago")

OPENING_DIP_START_MINS = 8 * 60 + 34  # 08:34 CST
OPENING_DIP_END_MINS = 8 * 60 + 45    # 08:45 CST (inclusive up to 08:45:59)
OPENING_DIP_TP_END_MINS = 9 * 60 + 30 # 09:30 CST (optional opening-hour TP window)
OPENING_DIP_MIN_NAT_CREDIT = 0.20     # Minimum $0.20 ($20/ct) Strict Natural credit

DEFAULT_DIP_THRESHOLD_PCT = -0.20
DEFAULT_WIDTH_PTS = 10.0
DEFAULT_TARGET_DELTA = 0.25

KS_WINDOW_SIZE = 8
KS_MIN_TRADES = 4
KS_PNL_FLOOR_USD = -1200.0
KS_WR_FLOOR_PCT = 65.0

_INDEX_LOCK = threading.Lock()
_INDEX_MEM: dict[str, dict[str, Any]] = {}


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


# ---------------------------------------------------------------------------
# Persistent Rolling 8-Trade Edge-Decay Kill Switch
# ---------------------------------------------------------------------------


class OpeningDipFadeKillSwitchManager:
    """Rolling 8-trade kill switch (< -$1,200 Natural P&L OR < 65% WR, min 4 trades)."""

    def __init__(
        self,
        state_path: Path,
        window_size: int = KS_WINDOW_SIZE,
        min_trades: int = KS_MIN_TRADES,
        pnl_floor_usd: float = KS_PNL_FLOOR_USD,
        wr_floor_pct: float = KS_WR_FLOOR_PCT,
    ) -> None:
        self._path = state_path
        self._window_size = window_size
        self._min_trades = min_trades
        self._pnl_floor = pnl_floor_usd
        self._wr_floor = wr_floor_pct
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []
        self._updated_at: Optional[str] = None
        self._load()

    def _load(self) -> None:
        from app.safety_utils import safe_read_json

        raw = safe_read_json(self._path, context="OpeningDipFadeKillSwitchManager")
        if isinstance(raw, dict):
            self._records = list(raw.get("records", []))[-self._window_size :]
            self._updated_at = raw.get("updated_at")
        else:
            self._records = []

    def _save(self) -> None:
        from app.safety_utils import atomic_write_json

        try:
            payload = {
                "records": self._records[-self._window_size :],
                "updated_at": self._updated_at,
            }
            atomic_write_json(self._path, payload)
        except Exception:
            pass

    def record_trade(self, session_date: str, natural_pnl: float) -> OpeningDipFadeKillSwitchState:
        with self._lock:
            # Avoid duplicate recording for the same session date
            self._records = [r for r in self._records if r.get("date") != session_date]
            self._records.append({"date": session_date, "pnl": round(float(natural_pnl), 2)})
            self._records = self._records[-self._window_size :]
            self._updated_at = datetime.now(timezone.utc).isoformat()
            self._save()
            return self._build_state_unlocked()

    def reset(self) -> OpeningDipFadeKillSwitchState:
        with self._lock:
            self._records = []
            self._updated_at = datetime.now(timezone.utc).isoformat()
            self._save()
            return self._build_state_unlocked()

    def get_state(self) -> OpeningDipFadeKillSwitchState:
        with self._lock:
            return self._build_state_unlocked()

    def _build_state_unlocked(self) -> OpeningDipFadeKillSwitchState:
        pnls = [float(r["pnl"]) for r in self._records[-self._window_size :]]
        n = len(pnls)
        wins = sum(1 for p in pnls if p > 0.0)
        wr = (wins / n * 100.0) if n > 0 else 0.0
        tot = round(sum(pnls), 2)
        active = False
        reason: Optional[str] = None
        if n >= self._min_trades:
            if tot < self._pnl_floor:
                active = True
                reason = f"Rolling {n}-trade Natural P&L (${tot:,.0f}) breached floor (< ${self._pnl_floor:,.0f})"
            elif wr < self._wr_floor:
                active = True
                reason = f"Rolling {n}-trade Win Rate ({wr:.1f}%) breached floor (< {self._wr_floor:.0f}%)"
        return OpeningDipFadeKillSwitchState(
            active=active,
            reason=reason,
            window_size=self._window_size,
            min_trades=self._min_trades,
            pnl_floor_usd=self._pnl_floor,
            wr_floor_pct=self._wr_floor,
            rolling_trades=n,
            rolling_wins=wins,
            rolling_wr_pct=round(wr, 1),
            rolling_natural_pnl=tot,
            recent_pnls=pnls,
            updated_at=self._updated_at,
        )


# ---------------------------------------------------------------------------
# Candidate Construction (0DTE Bull Put Credit Spread, Plain Sell / Buy)
# ---------------------------------------------------------------------------


def _build_bps_candidate_from_chain(
    chain_0dte: pl.DataFrame,
    session_date: str,
    width_pts: float = DEFAULT_WIDTH_PTS,
    target_delta: float = DEFAULT_TARGET_DELTA,
    min_nat_credit: float = OPENING_DIP_MIN_NAT_CREDIT,
) -> Optional[OpeningDipFadeCandidate]:
    """Select the 0DTE ~25Δ Put Credit Spread (Sell Ks Put / Buy Ks-width Put)."""
    if chain_0dte.is_empty():
        return None
    puts = chain_0dte.filter(
        (pl.col("right").str.to_uppercase().str.slice(0, 1) == "P")
        & pl.col("bid").cast(pl.Float64).is_finite()
        & pl.col("ask").cast(pl.Float64).is_finite()
        & pl.col("delta").cast(pl.Float64).is_finite()
        & (pl.col("ask") > 0.05)
        & (pl.col("bid") > 0.05)
        & (pl.col("ask") >= pl.col("bid"))
    )
    if puts.is_empty():
        return None

    by_strike: dict[float, dict[str, float]] = {}
    for row in puts.iter_rows(named=True):
        k = float(row["strike"])
        b = float(row["bid"])
        a = float(row["ask"])
        m = float(row["mid"]) if float(row.get("mid", 0.0) or 0.0) > 0.0 else 0.5 * (b + a)
        d = float(row["delta"])
        by_strike[k] = {"bid": b, "ask": a, "mid": m, "delta": d}

    lo_d = max(0.08, target_delta - 0.08)
    hi_d = min(0.45, target_delta + 0.08)
    best_k: Optional[float] = None
    best_err = 999.0
    for k, q in by_strike.items():
        ad = abs(q["delta"])
        if lo_d <= ad <= hi_d and (k - width_pts) in by_strike:
            err = abs(ad - target_delta)
            if err < best_err:
                best_err = err
                best_k = k

    if best_k is None:
        return None

    kl = best_k - width_pts
    qs = by_strike[best_k]
    ql = by_strike[kl]

    cr_mid = qs["mid"] - ql["mid"]
    cr_nat = qs["bid"] - ql["ask"]
    sp_ent = max(0.0, qs["ask"] - qs["bid"]) + max(0.0, ql["ask"] - ql["bid"])
    cr_cob = max(cr_nat, cr_mid - min(0.10 * sp_ent, 0.15))
    cr_harsh = max(cr_nat, cr_mid - 0.25 * sp_ent)

    if cr_nat < min_nat_credit or cr_cob <= 0.05:
        return None

    ticket = (
        f"Sell 1 {_fk(best_k)}P / Buy 1 {_fk(kl)}P @ "
        f"${cr_cob:.2f} CR COB (${cr_nat:.2f} Nat) — Hold to 15:00 CST Cash Settle"
    )
    return OpeningDipFadeCandidate(
        expiration=session_date,
        short_strike=best_k,
        long_strike=kl,
        width_pts=width_pts,
        short_delta=round(qs["delta"], 4),
        short_bid=round(qs["bid"], 2),
        short_ask=round(qs["ask"], 2),
        short_mid=round(qs["mid"], 2),
        long_bid=round(ql["bid"], 2),
        long_ask=round(ql["ask"], 2),
        long_mid=round(ql["mid"], 2),
        credit_mid=round(cr_mid, 2),
        credit_cob=round(cr_cob, 2),
        credit_harsh=round(cr_harsh, 2),
        credit_nat=round(cr_nat, 2),
        credit_cob_usd=round(cr_cob * 100.0, 2),
        credit_nat_usd=round(cr_nat * 100.0, 2),
        max_risk_cob_usd=round(max(50.0, (width_pts - cr_cob) * 100.0), 2),
        max_risk_nat_usd=round(max(50.0, (width_pts - cr_nat) * 100.0), 2),
        spread_pts=round(sp_ent, 2),
        order_ticket_text=ticket,
    )


# ---------------------------------------------------------------------------
# Live Evaluation & Alert Formatting
# ---------------------------------------------------------------------------


def evaluate_opening_dip_fade_live(
    snapshot: RawMarketSnapshot,
    open_spot: float,
    kill_switch_state: OpeningDipFadeKillSwitchState,
    triggered_today: Optional[OpeningDipFadeTriggeredAlert] = None,
    dip_threshold_pct: float = DEFAULT_DIP_THRESHOLD_PCT,
    width_pts: float = DEFAULT_WIDTH_PTS,
    target_delta: float = DEFAULT_TARGET_DELTA,
    tp_frac: Optional[float] = None,
) -> OpeningDipFadeLiveResponse:
    """Strictly causal live evaluation of Opening GEX-Pin Dip Fade."""
    dt_utc = snapshot.timestamp
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    dt_cst = dt_utc.astimezone(CENTRAL_TZ)
    session_date = dt_cst.date().isoformat()
    time_cst = dt_cst.strftime("%H:%M:%S CST")
    cur_mins = dt_cst.hour * 60 + dt_cst.minute

    spot = float(snapshot.spot or 0.0)
    ref_open = open_spot if open_spot > 0.0 else spot
    ret_open_pct = ((spot - ref_open) / ref_open * 100.0) if ref_open > 0.0 else 0.0
    vix = float(snapshot.vix or 0.0)

    gex_m = compute_gex_metrics(snapshot.chain, spot) if (not snapshot.chain.is_empty() and spot > 0.0) else None
    net_gex = float(gex_m.net_gex) if gex_m is not None else 0.0

    in_window = OPENING_DIP_START_MINS <= cur_mins <= OPENING_DIP_END_MINS
    before_window = cur_mins < OPENING_DIP_START_MINS
    after_window = cur_mins > OPENING_DIP_END_MINS

    chain_0dte = (
        snapshot.chain.filter(pl.col("expiration").cast(pl.Utf8) == session_date)
        if not snapshot.chain.is_empty()
        else pl.DataFrame()
    )
    cand = _build_bps_candidate_from_chain(
        chain_0dte=chain_0dte,
        session_date=session_date,
        width_pts=width_pts,
        target_delta=target_delta,
    )

    pos_gex_ok = net_gex > 0.0
    dip_ok = ret_open_pct <= dip_threshold_pct
    ks_ok = not kill_switch_state.active
    cand_ok = cand is not None

    gates = [
        OpeningDipFadeGateItem(
            key="window",
            label="Entry Window",
            passed=in_window,
            value=time_cst,
            requirement="08:34–08:45 CST",
        ),
        OpeningDipFadeGateItem(
            key="net_gex",
            label="Dealer Gamma Pin (Net GEX)",
            passed=pos_gex_ok,
            value=_fmt_gex(net_gex),
            requirement="Net GEX > 0",
        ),
        OpeningDipFadeGateItem(
            key="opening_dip",
            label="Opening Dip Trigger",
            passed=dip_ok,
            value=f"{ret_open_pct:+.2f}%",
            requirement=f"<= {dip_threshold_pct:+.2f}% vs 08:30 Open",
        ),
        OpeningDipFadeGateItem(
            key="candidate",
            label="0DTE 25Δ Put Spread Quote",
            passed=cand_ok,
            value=(f"${cand.credit_nat:.2f} Nat / ${cand.credit_cob:.2f} COB" if cand else "No valid quote"),
            requirement=f"Nat >= ${OPENING_DIP_MIN_NAT_CREDIT:.2f}",
        ),
        OpeningDipFadeGateItem(
            key="kill_switch",
            label="Rolling 8-Trade Kill Switch",
            passed=ks_ok,
            value=("HALTED" if not ks_ok else f"OK ({kill_switch_state.rolling_trades}/{kill_switch_state.window_size})"),
            requirement=">= -$1,200 Nat & >= 65% WR",
        ),
    ]

    if triggered_today is not None:
        state = "TRIGGERED"
        state_label = f"Triggered at {triggered_today.triggered_time_cst}"
        rationale = (
            f"Bull Put Credit Spread fired ({triggered_today.candidate.order_ticket_text}) on "
            f"{triggered_today.ret_open_pct:+.2f}% opening dip with Net GEX {_fmt_gex(triggered_today.net_gex)}."
        )
    elif not ks_ok:
        state = "LOCKED_KILL_SWITCH"
        state_label = "Kill Switch Active — Halted"
        rationale = kill_switch_state.reason or "Rolling 8-trade edge-decay kill switch is active."
    elif before_window:
        state = "WAITING_WINDOW"
        state_label = "Waiting for 08:34 CST Window"
        rationale = (
            f"Session open recorded at {ref_open:,.2f}. Monitoring for a {dip_threshold_pct:+.2f}% dip "
            "under Positive Net GEX starting at 08:34 CST."
        )
    elif after_window:
        state = "CLOSED" if cur_mins >= 15 * 60 else "SKIPPED"
        state_label = "Session Closed" if state == "CLOSED" else "Window Passed — No Trigger"
        rationale = (
            "08:34–08:45 CST entry window closed without meeting all causal gates. "
            "No new entries after 08:45 CST (post-08:45 lows carry trend-breakdown risk)."
        )
    elif pos_gex_ok and dip_ok and cand_ok:
        state = "ARMED"
        state_label = "SIGNAL READY — Triggering Bull Put Fade"
        rationale = (
            f"All gates green: Net GEX {_fmt_gex(net_gex)} > 0 and SPX dipped {ret_open_pct:+.2f}% "
            f"(<= {dip_threshold_pct:+.2f}%). Ready to {cand.order_ticket_text}."
        )
    else:
        state = "SCANNING"
        missing = [g.label for g in gates if g.key in ("net_gex", "opening_dip", "candidate") and not g.passed]
        state_label = "Scanning 08:34–08:45 CST"
        rationale = f"In live opening window; waiting on: {', '.join(missing) or 'quote confirmation'}."

    return OpeningDipFadeLiveResponse(
        ticker=snapshot.ticker,
        timestamp=dt_utc.isoformat(),
        time_cst=time_cst,
        session_date=session_date,
        state=state,
        state_label=state_label,
        in_entry_window=in_window,
        open_spot=round(ref_open, 2),
        spot=round(spot, 2),
        ret_open_pct=round(ret_open_pct, 3),
        dip_threshold_pct=dip_threshold_pct,
        width_pts=width_pts,
        target_delta=target_delta,
        tp_frac=tp_frac,
        net_gex=round(net_gex, 2),
        vix=round(vix, 2),
        gates=gates,
        candidate=cand,
        triggered_today=triggered_today,
        kill_switch=kill_switch_state,
        rationale=rationale,
    )


def format_opening_dip_fade_alert_event(
    triggered: OpeningDipFadeTriggeredAlert,
    alert_id: int = 0,
) -> AlertEvent:
    c = triggered.candidate
    return AlertEvent(
        id=alert_id or None,
        timestamp=triggered.triggered_at,
        ticker=triggered.ticker,
        event_type="NEW_TICKET",
        strategy="BULL_PUT_SPREAD",
        title=f"Opening Dip Fade: Sell {_fk(c.short_strike)}P / Buy {_fk(c.long_strike)}P",
        message=(
            f"{c.order_ticket_text} | Dip {triggered.ret_open_pct:+.2f}% vs 08:30 Open "
            f"({triggered.open_spot:,.2f} -> {triggered.spot_at_trigger:,.2f}) | "
            f"Net GEX {_fmt_gex(triggered.net_gex)} | Max Risk ${c.max_risk_nat_usd:,.0f}"
        ),
        details={
            "strategy_id": "OPENING_DIP_FADE",
            "source_tag": "OPENING_DIP_FADE",
            "session_date": triggered.session_date,
            "triggered_cst": triggered.triggered_time_cst,
            "spot": triggered.spot_at_trigger,
            "open_spot": triggered.open_spot,
            "short_strike": c.short_strike,
            "long_strike": c.long_strike,
            "width_pts": c.width_pts,
            "credit_cob": c.credit_cob,
            "credit_nat": c.credit_nat,
            "max_risk_nat_usd": c.max_risk_nat_usd,
            "ret_open_pct": triggered.ret_open_pct,
            "net_gex": triggered.net_gex,
        },
    )


# ---------------------------------------------------------------------------
# Fast Cached Per-Day Historical Index (100% Causal t:00 Alignment)
# ---------------------------------------------------------------------------


def list_opening_dip_fade_dates(ticker: str, cache_dir: Path) -> list[str]:
    prefix = f"{ticker.upper()}_"
    if not cache_dir.exists():
        return []
    dates: list[str] = []
    for d in cache_dir.iterdir():
        if d.is_dir() and d.name.startswith(prefix) and d.name.endswith("_1m"):
            parts = d.name.split("_")
            if len(parts) >= 3:
                dates.append(parts[1])
    return sorted(dates)


def _index_path(cache_dir: Path, ticker: str) -> Path:
    return cache_dir / f".opening_dip_fade_index_v1_{ticker.upper()}.pkl"


def _build_session_record(day_dir: Path, d_str: str) -> Optional[dict[str, Any]]:
    """Extract compact 08:30–09:30 CST opening-hour put chain + causal GEX + EOD settle close."""
    bars_p = day_dir / "bars.parquet"
    chains_p = day_dir / "chains.parquet"
    if not bars_p.exists() or not chains_p.exists():
        return None
    try:
        bars = pl.read_parquet(bars_p).sort("bar_epoch")
        chains = pl.read_parquet(chains_p)
    except Exception:
        return None
    if bars.height < 65 or chains.is_empty():
        return None

    eod_spot = float(bars["close"][-1])
    b62 = bars.head(62)
    epochs = b62["bar_epoch"].to_numpy()
    dt0 = datetime.fromtimestamp(int(epochs[0]), tz=CENTRAL_TZ)
    if dt0.hour != 8 or dt0.minute != 30:
        return None

    opens = b62["open"].to_numpy().astype(np.float64)
    vixs = b62["vix"].to_numpy().astype(np.float64)
    open_spot = float(opens[0])
    max_ep = int(epochs[-1])

    ch = chains.filter((pl.col("bar_epoch") >= int(epochs[1])) & (pl.col("bar_epoch") <= max_ep))
    if ch.is_empty():
        return None

    by_ep: dict[int, pl.DataFrame] = {}
    for ep_k, grp in ch.partition_by("bar_epoch", as_dict=True).items():
        ep_v = int(ep_k[0]) if isinstance(ep_k, tuple) else int(ep_k)
        by_ep[ep_v] = grp

    # Compute causal t:00 surface for entry minutes 4..15 (08:34..08:45 CST)
    # and store 0DTE put quotes across m=4..60 (08:34..09:30 CST) for fast strike/TP/delay evaluation
    entry_bars: list[dict[str, Any]] = []
    put_quotes_by_m: dict[int, dict[float, tuple[float, float, float, float]]] = {}

    for m_idx in range(4, min(61, len(epochs))):
        ep = int(epochs[m_idx])
        grp = by_ep.get(ep)
        if grp is None or grp.is_empty():
            continue
        spot = float(opens[m_idx])  # Strictly causal t:00 spot!
        vix = float(vixs[m_idx - 1])  # Completed prior bar VIX!

        # Store 0DTE puts for m_idx
        p0 = grp.filter(
            (pl.col("expiration").cast(pl.Utf8) == d_str)
            & (pl.col("right").str.to_uppercase().str.slice(0, 1) == "P")
            & (pl.col("ask") > 0.0)
        )
        if not p0.is_empty():
            qmap_m: dict[float, tuple[float, float, float, float]] = {}
            for k, b, a, md, dl in zip(
                p0["strike"].to_numpy(),
                p0["bid"].to_numpy(),
                p0["ask"].to_numpy(),
                p0["mid"].to_numpy(),
                p0["delta"].to_numpy(),
            ):
                bf, af = float(b), float(a)
                mdf = float(md) if float(md) > 0.0 else 0.5 * (bf + af)
                qmap_m[float(k)] = (bf, af, mdf, float(dl))
            put_quotes_by_m[m_idx] = qmap_m

        if 4 <= m_idx <= 15:
            # Compute causal 0DTE Net GEX at t:00 (matching live compute_gex_metrics nearest_exp_only=True)
            valid = grp.filter(
                (pl.col("expiration").cast(pl.Utf8) == d_str)
                & (pl.col("gamma") > 0.0)
                & (pl.col("open_interest") > 0.0)
            )
            if valid.is_empty():
                net_gex = 0.0
            else:
                gs = valid["gamma"].to_numpy().astype(np.float64)
                ois = valid["open_interest"].to_numpy().astype(np.float64)
                rs = np.array([1.0 if str(x).upper().startswith("C") else -1.0 for x in valid["right"].to_list()])
                net_gex = float(np.sum(rs * gs * ois * 100.0 * spot * spot * 0.01))
            ret_open = (spot - open_spot) / open_spot * 100.0 if open_spot > 0.0 else 0.0
            entry_bars.append(
                {
                    "m_idx": m_idx,
                    "ep": ep,
                    "spot": spot,
                    "vix": vix,
                    "net_gex": net_gex,
                    "ret_open_pct": ret_open,
                }
            )

    if not entry_bars:
        return None
    return {
        "date": d_str,
        "open_spot": open_spot,
        "eod_spot": eod_spot,
        "entry_bars": entry_bars,
        "put_quotes_by_m": put_quotes_by_m,
    }


def _load_or_build_index(cache_dir: Path, ticker: str = "SPX") -> dict[str, dict[str, Any]]:
    tkr = ticker.upper()
    with _INDEX_LOCK:
        dates = list_opening_dip_fade_dates(tkr, cache_dir)
        mem = _INDEX_MEM.get(tkr)
        if mem is not None and len(mem) >= len(dates) and (not dates or dates[-1] in mem):
            return mem

        idx_file = _index_path(cache_dir, tkr)
        cached: dict[str, dict[str, Any]] = {}
        if idx_file.exists():
            try:
                with idx_file.open("rb") as f:
                    obj = pickle.load(f)
                if isinstance(obj, dict):
                    cached = obj
            except Exception:
                cached = {}

        missing = [d for d in dates if d not in cached]
        if missing:
            for d_str in missing:
                day_dir = cache_dir / f"{tkr}_{d_str}_1m"
                rec = _build_session_record(day_dir, d_str)
                if rec is not None:
                    cached[d_str] = rec
            try:
                with idx_file.open("wb") as f:
                    pickle.dump(cached, f, protocol=pickle.HIGHEST_PROTOCOL)
            except Exception:
                pass

        _INDEX_MEM[tkr] = cached
        return cached


def _eval_session_trade(
    rec: dict[str, Any],
    dip_threshold_pct: float,
    width_pts: float,
    target_delta: float,
    tp_frac: Optional[float],
    fee_per_leg: float,
) -> Optional[OpeningDipFadeTradeRecord]:
    """Evaluate a single session strictly causally; returns trade if triggered in 08:34–08:45 CST."""
    put_quotes = rec["put_quotes_by_m"]
    eod_spot = float(rec["eod_spot"])
    open_spot = float(rec["open_spot"])

    for bar in rec["entry_bars"]:
        if bar["net_gex"] <= 0.0 or bar["ret_open_pct"] > dip_threshold_pct:
            continue
        m_idx = int(bar["m_idx"])
        qmap = put_quotes.get(m_idx)
        if not qmap:
            continue

        lo_d = max(0.08, target_delta - 0.08)
        hi_d = min(0.45, target_delta + 0.08)
        best_k: Optional[float] = None
        best_err = 999.0
        for k, (b, a, md, dl) in qmap.items():
            ad = abs(dl)
            if lo_d <= ad <= hi_d and b > 0.05 and (k - width_pts) in qmap:
                err = abs(ad - target_delta)
                if err < best_err:
                    best_err = err
                    best_k = k
        if best_k is None:
            continue

        kl = best_k - width_pts
        bs, as_, ms, ds = qmap[best_k]
        bl, al, ml, _ = qmap[kl]
        cr_mid = ms - ml
        cr_nat = bs - al
        sp_ent = max(0.0, as_ - bs) + max(0.0, al - bl)
        cr_cob = max(cr_nat, cr_mid - min(0.10 * sp_ent, 0.15))
        cr_harsh = max(cr_nat, cr_mid - 0.25 * sp_ent)
        if cr_nat < OPENING_DIP_MIN_NAT_CREDIT or cr_cob <= 0.05:
            continue

        settle_db = max(0.0, best_k - eod_spot) - max(0.0, kl - eod_spot)
        ent_fee = 2.0 * fee_per_leg
        rt_fee = 4.0 * fee_per_leg

        def _sim(cr0: float, mode: str, start_m: int) -> tuple[float, str, str]:
            if tp_frac is not None:
                tp_t = cr0 * (1.0 - tp_frac)
                for mm in range(start_m + 1, 61):
                    qm = put_quotes.get(mm)
                    if not qm or best_k not in qm or kl not in qm:
                        continue
                    bsm, asm, msm, _ = qm[best_k]
                    blm, alm, mlm, _ = qm[kl]
                    db_mid = msm - mlm
                    db_nat = asm - blm
                    spm = max(0.0, asm - bsm) + max(0.0, alm - blm)
                    if mode == "NAT":
                        db = db_nat
                    elif mode == "HAR":
                        db = min(db_nat, db_mid + 0.25 * spm)
                    else:
                        db = min(db_nat, db_mid + min(0.10 * spm, 0.15))
                    if db <= tp_t:
                        ex_t = f"08:{30 + mm:02d} CST" if mm < 30 else f"09:{mm - 30:02d} CST"
                        return (cr0 - db) * 100.0 - rt_fee, ex_t, "TAKE_PROFIT_50"
            return (cr0 - settle_db) * 100.0 - ent_fee, "15:00 CST", "CASH_SETTLE"

        cob_pnl, ex_time, ex_reason = _sim(cr_cob, "COB", m_idx)
        har_pnl, _, _ = _sim(cr_harsh, "HAR", m_idx)
        nat_pnl, _, _ = _sim(cr_nat, "NAT", m_idx)

        # +1m delayed Natural fill check
        d1_nat: Optional[float] = None
        qm1 = put_quotes.get(m_idx + 1)
        if qm1 and best_k in qm1 and kl in qm1:
            bs1, as1, _, _ = qm1[best_k]
            bl1, al1, _, _ = qm1[kl]
            cr_nat1 = bs1 - al1
            if cr_nat1 >= OPENING_DIP_MIN_NAT_CREDIT:
                p1, _, _ = _sim(cr_nat1, "NAT", m_idx + 1)
                d1_nat = round(p1, 2)

        ent_time = f"08:{30 + m_idx:02d} CST"
        return OpeningDipFadeTradeRecord(
            date=rec["date"],
            entry_time_cst=ent_time,
            exit_time_cst=ex_time,
            exit_reason=ex_reason,  # type: ignore[arg-type]
            open_spot=round(open_spot, 2),
            entry_spot=round(float(bar["spot"]), 2),
            eod_spot=round(eod_spot, 2),
            ret_open_pct=round(float(bar["ret_open_pct"]), 3),
            net_gex=round(float(bar["net_gex"]), 2),
            vix=round(float(bar["vix"]), 2),
            short_strike=best_k,
            long_strike=kl,
            width_pts=width_pts,
            short_delta=round(ds, 4),
            credit_cob_usd=round(cr_cob * 100.0, 2),
            credit_nat_usd=round(cr_nat * 100.0, 2),
            max_risk_nat_usd=round(max(50.0, (width_pts - cr_nat) * 100.0), 2),
            cob_pnl=round(cob_pnl, 2),
            harsh_pnl=round(har_pnl, 2),
            natural_pnl=round(nat_pnl, 2),
            delay1m_natural_pnl=d1_nat,
        )
    return None


# ---------------------------------------------------------------------------
# Historical Backtest Engine
# ---------------------------------------------------------------------------


def run_opening_dip_fade_backtest(
    req: OpeningDipFadeBacktestRequest,
    cache_dir: Path,
) -> OpeningDipFadeBacktestResponse:
    idx = _load_or_build_index(cache_dir, req.ticker)
    dates = sorted(d for d in idx.keys() if req.start_date <= d <= req.end_date)

    trades: list[OpeningDipFadeTradeRecord] = []
    pos_gex_sessions = 0
    ks_halts = 0
    rolling_pnls: list[float] = []

    for d_str in dates:
        rec = idx[d_str]
        if any(b["net_gex"] > 0.0 for b in rec["entry_bars"]):
            pos_gex_sessions += 1

        # Check causal rolling 8-trade kill switch before taking trade
        halted = False
        if req.enable_kill_switch and len(rolling_pnls) >= KS_MIN_TRADES:
            win = rolling_pnls[-KS_WINDOW_SIZE:]
            wr = sum(1 for p in win if p > 0.0) / len(win) * 100.0
            if sum(win) < KS_PNL_FLOOR_USD or wr < KS_WR_FLOOR_PCT:
                halted = True

        tr = _eval_session_trade(
            rec=rec,
            dip_threshold_pct=req.dip_threshold_pct,
            width_pts=req.width_pts,
            target_delta=req.target_delta,
            tp_frac=req.tp_frac,
            fee_per_leg=req.fee_per_leg,
        )
        if tr is None:
            continue
        if halted:
            ks_halts += 1
            tr.kill_switch_halted = True
            # Still observe shadow outcome to allow natural un-halting if edge recovers
            rolling_pnls.append(tr.natural_pnl)
            continue

        rolling_pnls.append(tr.natural_pnl)
        trades.append(tr)

    n = len(trades)
    nat_pnls = [t.natural_pnl for t in trades]
    cob_pnls = [t.cob_pnl for t in trades]
    har_pnls = [t.harsh_pnl for t in trades]
    d1_pnls = [t.delay1m_natural_pnl for t in trades if t.delay1m_natural_pnl is not None]

    wins_nat = sum(1 for p in nat_pnls if p > 0.0)
    losses_nat = n - wins_nat
    wins_cob = sum(1 for p in cob_pnls if p > 0.0)

    def _pf(vals: list[float]) -> float:
        gp = sum(v for v in vals if v > 0.0)
        gl = sum(-v for v in vals if v < 0.0)
        return round(gp / gl, 2) if gl > 0.0 else (99.0 if gp > 0.0 else 0.0)

    eq_curve: list[Last30mEquityPoint] = []
    cum_nat = 0.0
    cum_cob = 0.0
    peak_nat = 0.0
    max_dd = 0.0
    by_year: dict[str, list[OpeningDipFadeTradeRecord]] = defaultdict(list)
    by_month: dict[str, list[OpeningDipFadeTradeRecord]] = defaultdict(list)

    for tr in trades:
        cum_nat += tr.natural_pnl
        cum_cob += tr.cob_pnl
        peak_nat = max(peak_nat, cum_nat)
        dd = cum_nat - peak_nat
        max_dd = min(max_dd, dd)
        eq_curve.append(
            Last30mEquityPoint(
                date=tr.date,
                daily_limit_pnl=round(tr.cob_pnl, 2),
                cumulative_limit_pnl=round(cum_cob, 2),
                cumulative_natural_pnl=round(cum_nat, 2),
                is_win=tr.natural_pnl > 0.0,
            )
        )
        by_year[tr.date[:4]].append(tr)
        by_month[tr.date[:7]].append(tr)

    def _build_periods(grouped: dict[str, list[OpeningDipFadeTradeRecord]]) -> list[Last30mPeriodPnl]:
        out: list[Last30mPeriodPnl] = []
        for p_key in sorted(grouped.keys()):
            g = grouped[p_key]
            w = sum(1 for t in g if t.natural_pnl > 0.0)
            out.append(
                Last30mPeriodPnl(
                    period=p_key,
                    trades=len(g),
                    wins=w,
                    limit_pnl=round(sum(t.cob_pnl for t in g), 2),
                    natural_pnl=round(sum(t.natural_pnl for t in g), 2),
                )
            )
        return out

    summary = OpeningDipFadeBacktestSummary(
        total_sessions=len(dates),
        pos_gex_sessions=pos_gex_sessions,
        total_trades=n,
        wins_nat=wins_nat,
        losses_nat=losses_nat,
        win_rate_nat=round(wins_nat / n * 100.0, 1) if n else 0.0,
        win_rate_cob=round(wins_cob / n * 100.0, 1) if n else 0.0,
        total_cob_pnl=round(sum(cob_pnls), 2),
        total_harsh_pnl=round(sum(har_pnls), 2),
        total_natural_pnl=round(sum(nat_pnls), 2),
        avg_cob_pnl=round(sum(cob_pnls) / n, 2) if n else 0.0,
        avg_natural_pnl=round(sum(nat_pnls) / n, 2) if n else 0.0,
        avg_delay1m_natural_pnl=round(sum(d1_pnls) / len(d1_pnls), 2) if d1_pnls else 0.0,
        profit_factor_cob=_pf(cob_pnls),
        profit_factor_nat=_pf(nat_pnls),
        max_drawdown_nat=round(max_dd, 2),
        worst_day_nat=round(min(nat_pnls), 2) if nat_pnls else 0.0,
        avg_credit_nat_usd=round(sum(t.credit_nat_usd for t in trades) / n, 2) if n else 0.0,
        avg_max_risk_nat_usd=round(sum(t.max_risk_nat_usd for t in trades) / n, 2) if n else 0.0,
        kill_switch_halts=ks_halts,
    )

    return OpeningDipFadeBacktestResponse(
        ticker=req.ticker.upper(),
        start_date=req.start_date,
        end_date=req.end_date,
        dip_threshold_pct=req.dip_threshold_pct,
        width_pts=req.width_pts,
        target_delta=req.target_delta,
        tp_frac=req.tp_frac,
        enable_kill_switch=req.enable_kill_switch,
        summary=summary,
        equity_curve=eq_curve,
        yearly=_build_periods(by_year),
        monthly=_build_periods(by_month),
        trades=trades,
    )


# ---------------------------------------------------------------------------
# Single-Day Minute-by-Minute Simulation (08:30–15:00 CST)
# ---------------------------------------------------------------------------


def simulate_opening_dip_fade_day(
    req: OpeningDipFadeSimRequest,
    cache_dir: Path,
) -> OpeningDipFadeSimResponse:
    tkr = req.ticker.upper()
    avail = list_opening_dip_fade_dates(tkr, cache_dir)
    day_dir = cache_dir / f"{tkr}_{req.date}_1m"
    if not day_dir.exists():
        return OpeningDipFadeSimResponse(
            ticker=tkr,
            date=req.date,
            source="THETADATA_CACHE",
            available_dates=avail,
            dip_threshold_pct=req.dip_threshold_pct,
            width_pts=req.width_pts,
            target_delta=req.target_delta,
            tp_frac=req.tp_frac,
        )

    bars = pl.read_parquet(day_dir / "bars.parquet").sort("bar_epoch")
    chains = pl.read_parquet(day_dir / "chains.parquet")
    if bars.is_empty():
        return OpeningDipFadeSimResponse(
            ticker=tkr,
            date=req.date,
            source="THETADATA_CACHE",
            available_dates=avail,
            dip_threshold_pct=req.dip_threshold_pct,
            width_pts=req.width_pts,
            target_delta=req.target_delta,
            tp_frac=req.tp_frac,
        )

    idx = _load_or_build_index(cache_dir, tkr)
    rec = idx.get(req.date) or _build_session_record(day_dir, req.date)
    trade = (
        _eval_session_trade(
            rec=rec,
            dip_threshold_pct=req.dip_threshold_pct,
            width_pts=req.width_pts,
            target_delta=req.target_delta,
            tp_frac=req.tp_frac,
            fee_per_leg=req.fee_per_leg,
        )
        if rec is not None
        else None
    )

    open_spot = float(bars["open"][0])
    eod_spot = float(bars["close"][-1])

    # Pre-index 0DTE quotes for the trade's strikes across the whole day (if triggered)
    strike_q: dict[int, tuple[float, float]] = {}  # bar_epoch -> (db_cob_usd, db_nat_usd)
    if trade is not None and not chains.is_empty():
        p_legs = chains.filter(
            (pl.col("expiration").cast(pl.Utf8) == req.date)
            & (pl.col("right").str.to_uppercase().str.slice(0, 1) == "P")
            & (pl.col("strike").is_in([trade.short_strike, trade.long_strike]))
        )
        by_ep: dict[int, dict[float, tuple[float, float, float]]] = defaultdict(dict)
        for row in p_legs.iter_rows(named=True):
            b, a = float(row["bid"]), float(row["ask"])
            m = float(row["mid"]) if float(row["mid"]) > 0.0 else 0.5 * (b + a)
            by_ep[int(row["bar_epoch"])][float(row["strike"])] = (b, a, m)
        for ep, smap in by_ep.items():
            if trade.short_strike in smap and trade.long_strike in smap:
                bs, as_, ms = smap[trade.short_strike]
                bl, al, ml = smap[trade.long_strike]
                db_mid = ms - ml
                db_nat = as_ - bl
                sp = max(0.0, as_ - bs) + max(0.0, al - bl)
                db_cob = min(db_nat, db_mid + min(0.10 * sp, 0.15))
                strike_q[ep] = (round(db_cob * 100.0, 2), round(db_nat * 100.0, 2))

    gex_by_m = {int(b["m_idx"]): float(b["net_gex"]) for b in (rec["entry_bars"] if rec else [])}
    last_gex = gex_by_m.get(4, 0.0)
    frames: list[OpeningDipFadeSimFrame] = []
    ent_mins = (
        int(trade.entry_time_cst[:2]) * 60 + int(trade.entry_time_cst[3:5])
        if trade is not None
        else 9999
    )
    ex_mins = (
        int(trade.exit_time_cst[:2]) * 60 + int(trade.exit_time_cst[3:5])
        if trade is not None
        else 9999
    )

    last_db_cob = trade.credit_cob_usd if trade is not None else 0.0
    total_bars = bars.height
    for i, row in enumerate(bars.iter_rows(named=True)):
        ep = int(row["bar_epoch"])
        dt_cst = datetime.fromtimestamp(ep, tz=CENTRAL_TZ)
        cur_mins = dt_cst.hour * 60 + dt_cst.minute
        m_from_open = cur_mins - (8 * 60 + 30)
        if m_from_open in gex_by_m:
            last_gex = gex_by_m[m_from_open]

        spot = float(row["open"]) if i < total_bars - 1 else float(row["close"])
        ret_open = (spot - open_spot) / open_spot * 100.0 if open_spot > 0.0 else 0.0
        in_win = OPENING_DIP_START_MINS <= cur_mins <= OPENING_DIP_END_MINS

        pos_status: str = "NONE"
        unrl = 0.0
        s_cob: Optional[float] = None
        s_nat: Optional[float] = None
        note: Optional[str] = None
        cur_db = 0.0

        if trade is not None:
            if cur_mins == ent_mins:
                pos_status = "OPEN"
                cur_db = trade.credit_cob_usd
                last_db_cob = cur_db
                note = f"ENTRY: Sell {_fk(trade.short_strike)}P / Buy {_fk(trade.long_strike)}P @ ${trade.credit_cob_usd / 100:.2f} COB (${trade.credit_nat_usd / 100:.2f} Nat)"
            elif ent_mins < cur_mins < ex_mins and i < total_bars - 1:
                pos_status = "OPEN"
                if ep in strike_q:
                    last_db_cob = strike_q[ep][0]
                cur_db = last_db_cob
                unrl = round(trade.credit_cob_usd - cur_db - 2.0 * req.fee_per_leg, 2)
            elif cur_mins >= ex_mins or i == total_bars - 1:
                pos_status = "CLOSED"
                s_cob = trade.cob_pnl
                s_nat = trade.natural_pnl
                unrl = trade.cob_pnl
                if cur_mins == ex_mins or i == total_bars - 1:
                    note = f"EXIT ({trade.exit_reason}): COB ${trade.cob_pnl:+,.0f} | Nat ${trade.natural_pnl:+,.0f}"

        frames.append(
            OpeningDipFadeSimFrame(
                bar_index=i,
                timestamp=dt_cst.astimezone(timezone.utc).isoformat(),
                time_cst=dt_cst.strftime("%H:%M CST"),
                spot=round(spot, 2),
                open_spot=round(open_spot, 2),
                ret_open_pct=round(ret_open, 3),
                net_gex=round(last_gex, 2),
                vix=round(float(row["vix"]), 2),
                in_entry_window=in_win,
                position_status=pos_status,  # type: ignore[arg-type]
                entry_time_cst=trade.entry_time_cst if (trade and pos_status != "NONE") else None,
                exit_time_cst=trade.exit_time_cst if (trade and pos_status == "CLOSED") else None,
                exit_reason=trade.exit_reason if (trade and pos_status == "CLOSED") else None,
                short_strike=trade.short_strike if (trade and pos_status != "NONE") else None,
                long_strike=trade.long_strike if (trade and pos_status != "NONE") else None,
                entry_cob_usd=trade.credit_cob_usd if (trade and pos_status != "NONE") else 0.0,
                entry_nat_usd=trade.credit_nat_usd if (trade and pos_status != "NONE") else 0.0,
                current_debit_cob_usd=cur_db,
                unrealized_cob_pnl=unrl,
                settled_cob_pnl=s_cob,
                settled_nat_pnl=s_nat,
                event_note=note,
            )
        )

    return OpeningDipFadeSimResponse(
        ticker=tkr,
        date=req.date,
        source="THETADATA_CACHE",
        available_dates=avail,
        dip_threshold_pct=req.dip_threshold_pct,
        width_pts=req.width_pts,
        target_delta=req.target_delta,
        tp_frac=req.tp_frac,
        open_spot=round(open_spot, 2),
        eod_spot=round(eod_spot, 2),
        total_bars=len(frames),
        triggered=trade is not None,
        trade=trade,
        frames=frames,
    )
