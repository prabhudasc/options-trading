"""
Dynamic NEG_GEX Wall-Break Debit Vertical Desk (Live + Simulated + Historical).

Empirical edge verified across 655 1-minute SPX sessions (2023-2026):
  - Triggers 1x/day on the FIRST qualifying minute inside 12:30-14:30 CST when:
      1. Negative Dealer Gamma (Net GEX < 0)
      2. Contango Term Structure (VIX1D < VIX)
      3. Clean Wall Break (SPX <= Put Wall -> Bear Put Debit; SPX >= Call Wall -> Bull Call Debit)
      4. Debit Risk & Liquidity Guard (2-leg spread <= $0.60 & Debit <= 45% of width)
      5. Optional Fresh Break cap (<= 20 pts past broken wall) & 2-bar confirmation
  - Holds defined-risk ATM debit vertical (15-Wide primary / 10-Wide alt) to 15:00 CST
    European cash settlement (zero closing commission/slippage).
  - Strictly Polars + Python (zero pandas).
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

import polars as pl

from app.last30m import (
    _compute_gex_fast,
    _extract_0dte_chain_dict,
    _fmt_gex,
    _parse_cst_mins,
)
from app.midday_butterfly import list_butterfly_simulation_dates
from app.models import (
    AlertEvent,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    RawMarketSnapshot,
    WallBreakBacktestRequest,
    WallBreakBacktestResponse,
    WallBreakBacktestSummary,
    WallBreakCandidate,
    WallBreakDirection,
    WallBreakLiveResponse,
    WallBreakSideMode,
    WallBreakSideStats,
    WallBreakSimFrame,
    WallBreakSimPositionState,
    WallBreakSimRequest,
    WallBreakSimResponse,
    WallBreakTradeRecord,
)
from app.quant_engine import compute_gex_metrics

CENTRAL_TZ = ZoneInfo("America/Chicago")

_WB_CACHE_LOCK = threading.Lock()
_WB_DAY_CACHE: dict[tuple[str, str, str], dict[str, Any]] = {}


def _fmt_strike(k: float) -> str:
    return f"{int(k)}" if float(k).is_integer() else f"{k:.1f}"


def pick_wall_break_debit_vertical(
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    *,
    right: Literal["P", "C"],
    spot: float,
    wall_level: float,
    expiration: str,
    ticker: str = "SPX",
    wing_width: float = 15.0,
    max_debit_pct: float = 0.45,
    max_spread_cost: float = 0.60,
    fee_per_leg: float = 1.30,
) -> Optional[WallBreakCandidate]:
    """Price an ATM 2-leg Debit Vertical (Bear Put on Put-Wall break; Bull Call on Call-Wall break)."""
    side = z_chain.get(right)
    if not side or spot <= 0.0:
        return None

    step = 5.0 if ticker.upper() in ("SPX", "NDX", "RUT") else 1.0
    atm = round(spot / step) * step

    # Try exact ATM first, then nearest strike within 1 step
    candidates_k = [atm, atm - step, atm + step] if right == "P" else [atm, atm + step, atm - step]
    chosen = None
    for lk in candidates_k:
        sk = round(lk - wing_width, 2) if right == "P" else round(lk + wing_width, 2)
        lq = side.get(round(lk, 2))
        sq = side.get(sk)
        if not lq or not sq:
            continue
        lb, la, lm, ld = lq
        sb, sa, sm, sd = sq
        if la <= 0.0 or la < lb or sa < sb:
            continue
        d_mid = lm - sm
        d_nat = la - sb
        if d_mid <= 0.15 or d_mid >= (wing_width - 0.10):
            continue
        sp_cost = max(0.05, la - lb) + max(0.05, sa - sb)
        d_lim = min(d_nat, d_mid + 0.25 * sp_cost)
        if d_lim <= 0.15 or d_lim >= (wing_width - 0.10):
            continue
        chosen = (round(lk, 2), sk, lb, la, lm, ld, sb, sa, sm, sd, d_mid, d_lim, d_nat, sp_cost)
        break

    if chosen is None:
        return None

    lk, sk, lb, la, lm, ld, sb, sa, sm, sd, d_mid, d_lim, d_nat, sp_cost = chosen
    fees = round(2.0 * fee_per_leg, 2)
    d_mid_r = round(d_mid, 2)
    d_lim_r = round(d_lim, 2)
    d_nat_r = round(d_nat, 2)
    sp_cost_r = round(sp_cost, 2)
    debit_pct = round(d_lim_r / wing_width, 4)

    max_risk = round(d_lim_r * 100.0 + fees, 2)
    max_prof = round(max(0.0, (wing_width - d_lim_r) * 100.0 - fees), 2)
    rr = round(max_prof / max_risk, 2) if max_risk > 0 else 0.0
    breakeven = round(lk - d_lim_r, 2) if right == "P" else round(lk + d_lim_r, 2)
    # Positive wall_distance_pts = how many pts SPX has moved PAST the broken wall
    wall_dist = round(wall_level - spot, 2) if right == "P" else round(spot - wall_level, 2)

    passes_liq = sp_cost_r <= max_spread_cost
    passes_cap = debit_pct <= max_debit_pct
    strategy: WallBreakDirection = "BEAR_PUT_DEBIT" if right == "P" else "BULL_CALL_DEBIT"
    label = "BEAR PUT DEBIT" if right == "P" else "BULL CALL DEBIT"
    ticket_text = (
        f"{label} 1x {ticker.upper()} {expiration} • "
        f"BUY {_fmt_strike(lk)}{right} / SELL {_fmt_strike(sk)}{right} ({int(wing_width)}-Wide) "
        f"@ ${d_lim_r:.2f} Limit Debit (Nat ${d_nat_r:.2f}, Risk ${max_risk:.0f}, Max +${max_prof:.0f}) "
        f"• Hold to 15:00 CST Cash Settle"
    )

    return WallBreakCandidate(
        strategy=strategy,
        right=right,
        expiration=expiration,
        long_strike=lk,
        short_strike=sk,
        wing_width=wing_width,
        long_bid=round(lb, 2),
        long_ask=round(la, 2),
        long_mid=round(lm, 2),
        long_delta=round(ld, 3),
        short_bid=round(sb, 2),
        short_ask=round(sa, 2),
        short_mid=round(sm, 2),
        short_delta=round(sd, 3),
        debit_mid=d_mid_r,
        debit_limit=d_lim_r,
        debit_natural=d_nat_r,
        spread_cost=sp_cost_r,
        debit_pct_of_width=debit_pct,
        max_risk_contract=max_risk,
        max_profit_contract=max_prof,
        reward_to_risk=rr,
        breakeven=breakeven,
        wall_level=round(wall_level, 2),
        wall_distance_pts=wall_dist,
        passes_liquidity_guard=passes_liq,
        passes_debit_cap=passes_cap,
        order_ticket_text=ticket_text,
    )


def _mark_debit_close_value(
    cand: WallBreakCandidate,
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    spot: float,
) -> float:
    """Estimate current 2-leg close value (limit credit received to exit early), falling back to intrinsic."""
    side = z_chain.get(cand.right)
    if side:
        lq = side.get(cand.long_strike)
        sq = side.get(cand.short_strike)
        if lq and sq:
            lb, la, lm, _ = lq
            sb, sa, sm, _ = sq
            if la >= lb and sa >= sb:
                c_mid = max(0.0, lm - sm)
                c_nat = max(0.0, lb - sa)
                sp = max(0.05, la - lb) + max(0.05, sa - sb)
                return round(min(cand.wing_width, max(c_nat, c_mid - 0.25 * sp)), 2)

    if cand.right == "P":
        intr = max(0.0, cand.long_strike - spot) - max(0.0, cand.short_strike - spot)
    else:
        intr = max(0.0, spot - cand.long_strike) - max(0.0, spot - cand.short_strike)
    return round(min(cand.wing_width, max(0.0, intr)), 2)


def settle_wall_break_payout(cand: WallBreakCandidate, settle_spot: float) -> float:
    if cand.right == "P":
        pay = max(0.0, cand.long_strike - settle_spot) - max(0.0, cand.short_strike - settle_spot)
    else:
        pay = max(0.0, settle_spot - cand.long_strike) - max(0.0, settle_spot - cand.short_strike)
    return round(min(cand.wing_width, max(0.0, pay)), 2)


def _evaluate_wall_break_gates(
    *,
    cur_mins: int,
    time_cst_str: str,
    window_start_cst: str,
    window_end_cst: str,
    start_mins: int,
    end_mins: int,
    spot: float,
    net_gex: float,
    put_wall: float,
    call_wall: float,
    vix: float,
    vix1d: float,
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    expiration: str,
    ticker: str,
    wing_width: float,
    side_mode: WallBreakSideMode,
    require_neg_gex: bool,
    require_contango: bool,
    require_liquidity_guard: bool,
    max_debit_pct: float,
    max_spread_cost: float,
    require_fresh_break: bool,
    max_wall_dist_past: float,
    fee_per_leg: float,
    locked_ticket: Optional[WallBreakCandidate] = None,
    locked_alt: Optional[WallBreakCandidate] = None,
    locked_entry_time: str = "",
) -> tuple[
    list[Last30mGateItem],
    Optional[Literal["PUT_WALL", "CALL_WALL"]],
    Optional[WallBreakCandidate],
    Optional[WallBreakCandidate],
    bool,
    bool,
]:
    """Shared 5-gate evaluator used by Live, Simulation, and Auto-Alerts."""
    is_neg = net_gex < 0.0
    is_cont = vix1d < vix
    in_window = start_mins <= cur_mins <= end_mins
    mins_to_win = start_mins - cur_mins

    # Gate 1: Afternoon Trigger Window (12:30-14:30 CST)
    if locked_ticket is not None:
        g_clock = Last30mGateItem(
            key="clock",
            label="Afternoon Trigger Window",
            status="PASS",
            value=time_cst_str,
            detail=f"Triggered & filled at {locked_entry_time} — holding to 15:00 CST European cash settlement.",
        )
    elif in_window:
        g_clock = Last30mGateItem(
            key="clock",
            label="Afternoon Trigger Window",
            status="PASS",
            value=time_cst_str,
            detail=f"Armed inside {window_start_cst}–{window_end_cst} CST window (1x/day on first qualifying wall break).",
        )
    elif cur_mins < start_mins:
        g_clock = Last30mGateItem(
            key="clock",
            label="Afternoon Trigger Window",
            status="WAIT",
            value=f"T-{mins_to_win}m ({time_cst_str})",
            detail=f"Trigger window opens at {window_start_cst} CST and closes at {window_end_cst} CST.",
        )
    else:
        g_clock = Last30mGateItem(
            key="clock",
            label="Afternoon Trigger Window",
            status="INFO",
            value=time_cst_str,
            detail=f"Past {window_end_cst} CST trigger cutoff — no new entries after cutoff.",
        )

    # Gate 2: Negative Dealer Gamma (Net GEX < 0)
    gex_ok = is_neg or (not require_neg_gex)
    g_gex = Last30mGateItem(
        key="gex",
        label="Negative Dealer Gamma",
        status="PASS" if gex_ok else "FAIL",
        value=f"{'NEG GEX' if is_neg else 'POS GEX'} ({_fmt_gex(net_gex)})",
        detail=(
            "Short-gamma dealers hedge WITH breakouts, amplifying afternoon directional drift."
            if is_neg
            else "POSITIVE GAMMA: Long-gamma dealers absorb wall breaks (POS_GEX wall breaks lost -$19.8K historically)."
        ),
    )

    # Gate 3: Contango Term Structure (VIX1D < VIX)
    cont_ok = is_cont or (not require_contango)
    g_vol = Last30mGateItem(
        key="volatility",
        label="Contango (VIX1D < VIX)",
        status="PASS" if cont_ok else "FAIL",
        value=f"VIX1D {vix1d:.2f} vs VIX {vix:.2f}",
        detail=(
            "0DTE debits are reasonably priced (<2:1 R:R unlocked) while dealer gamma remains short."
            if is_cont
            else "Backwardation panic (VIX1D ≥ VIX): 0DTE debits are overpriced with high snapback risk — stand down."
        ),
    )

    # Gate 4: Clean Wall Break (+ Optional Fresh Break Guard)
    broken_side: Optional[Literal["PUT_WALL", "CALL_WALL"]] = None
    broken_right: Optional[Literal["P", "C"]] = None
    broken_wall_level = put_wall
    fresh_ok = True
    past_pts = 0.0

    if put_wall > 0.0 and spot <= put_wall:
        broken_side = "PUT_WALL"
        broken_right = "P"
        broken_wall_level = put_wall
        past_pts = round(put_wall - spot, 2)
        if require_fresh_break and past_pts > max_wall_dist_past:
            fresh_ok = False
    elif side_mode == "BOTH" and call_wall > 0.0 and spot >= call_wall:
        broken_side = "CALL_WALL"
        broken_right = "C"
        broken_wall_level = call_wall
        past_pts = round(spot - call_wall, 2)
        if require_fresh_break and past_pts > max_wall_dist_past:
            fresh_ok = False

    wall_ok = (broken_side is not None) and fresh_ok
    if broken_side is not None and fresh_ok:
        wall_lbl = "Put Wall" if broken_side == "PUT_WALL" else "Call Wall"
        g_wall = Last30mGateItem(
            key="wall_break",
            label="GEX Wall Break Trigger",
            status="PASS",
            value=f"{wall_lbl} {broken_wall_level:.0f} Broken ({past_pts:+.1f}p)",
            detail=(
                f"SPX ({spot:.2f}) broke {'below Put Wall' if broken_side == 'PUT_WALL' else 'above Call Wall'} "
                f"({broken_wall_level:.0f}) — short-gamma acceleration zone active."
            ),
        )
    elif broken_side is not None and not fresh_ok:
        g_wall = Last30mGateItem(
            key="wall_break",
            label="GEX Wall Break Trigger",
            status="FAIL",
            value=f"Extended {past_pts:.1f}p past wall (> {max_wall_dist_past:.0f}p cap)",
            detail=f"Fresh Break guard blocked late chase > {max_wall_dist_past:.0f} pts past wall {broken_wall_level:.0f}.",
        )
    else:
        dist_pw = round(spot - put_wall, 1) if put_wall > 0 else 0.0
        dist_cw = round(call_wall - spot, 1) if call_wall > 0 else 0.0
        g_wall = Last30mGateItem(
            key="wall_break",
            label="GEX Wall Break Trigger",
            status="WAIT" if cur_mins <= end_mins else "FAIL",
            value=f"Inside Walls (PW -{dist_pw:.1f}p | CW +{dist_cw:.1f}p)",
            detail=(
                f"Awaiting clean break ≤ Put Wall {put_wall:.0f}"
                + (f" or ≥ Call Wall {call_wall:.0f}." if side_mode == "BOTH" else " (Put-Wall Only mode).")
            ),
        )

    # Price primary & alternate width candidates (preview Put spread if awaiting wall break)
    preview_right: Literal["P", "C"] = broken_right or (
        "C"
        if (side_mode == "BOTH" and call_wall > 0 and put_wall > 0 and (call_wall - spot) < (spot - put_wall))
        else "P"
    )
    preview_wall = call_wall if preview_right == "C" else put_wall
    alt_width = 10.0 if wing_width >= 15.0 else 15.0

    if locked_ticket is not None:
        cand = locked_ticket
        alt_cand = locked_alt
    else:
        cand = pick_wall_break_debit_vertical(
            z_chain,
            right=preview_right,
            spot=spot,
            wall_level=preview_wall,
            expiration=expiration,
            ticker=ticker,
            wing_width=wing_width,
            max_debit_pct=max_debit_pct,
            max_spread_cost=max_spread_cost,
            fee_per_leg=fee_per_leg,
        )
        alt_cand = pick_wall_break_debit_vertical(
            z_chain,
            right=preview_right,
            spot=spot,
            wall_level=preview_wall,
            expiration=expiration,
            ticker=ticker,
            wing_width=alt_width,
            max_debit_pct=max_debit_pct,
            max_spread_cost=max_spread_cost,
            fee_per_leg=fee_per_leg,
        )

    # Gate 5: Debit Risk & Liquidity Guard (2-leg spread <= $0.60 & debit <= 45% width)
    guard_ok = cand is not None and (
        (not require_liquidity_guard) or (cand.passes_liquidity_guard and cand.passes_debit_cap)
    )
    if cand is None:
        g_liq = Last30mGateItem(
            key="debit_liquidity",
            label="Debit Risk & Liquidity Guard",
            status="FAIL",
            value="No liquid 2-leg vertical",
            detail=f"Could not price ATM {int(wing_width)}-Wide debit vertical from 0DTE chain.",
        )
    elif guard_ok:
        g_liq = Last30mGateItem(
            key="debit_liquidity",
            label="Debit Risk & Liquidity Guard",
            status="PASS",
            value=f"${cand.debit_limit:.2f} ({cand.debit_pct_of_width * 100:.0f}% width) • Sp ${cand.spread_cost:.2f}",
            detail=f"Passes ≤ {max_debit_pct * 100:.0f}% debit cap & ≤ ${max_spread_cost:.2f} 2-leg spread (R:R {cand.reward_to_risk:.2f}x).",
        )
    else:
        fail_bits = []
        if not cand.passes_debit_cap:
            fail_bits.append(f"debit {cand.debit_pct_of_width * 100:.0f}% > {max_debit_pct * 100:.0f}% cap")
        if not cand.passes_liquidity_guard:
            fail_bits.append(f"2-leg spread ${cand.spread_cost:.2f} > ${max_spread_cost:.2f}")
        g_liq = Last30mGateItem(
            key="debit_liquidity",
            label="Debit Risk & Liquidity Guard",
            status="FAIL",
            value=f"Blocked ({'; '.join(fail_bits)})",
            detail="Protective fill guard blocks overpriced debits and wide bid/ask books.",
        )

    gates = [g_clock, g_gex, g_vol, g_wall, g_liq]
    regime_ready = gex_ok and cont_ok and guard_ok
    trigger_ready = regime_ready and wall_ok
    return gates, broken_side, cand, alt_cand, regime_ready, trigger_ready


def _load_latest_wall_break_fallback(
    ticker: str,
    live_ticks_dir: Path,
    cache_dir: Path,
    *,
    target_mins: int = 780,
) -> Optional[dict[str, Any]]:
    """Load latest recorded live session or cached 1m session near the afternoon trigger window."""
    t_upper = ticker.strip().upper() or "SPX"
    if live_ticks_dir.exists():
        prefix = f"{t_upper}_"
        suffix = "_chains.jsonl"
        rec_dates = sorted(
            (
                p.name[len(prefix) : -len(suffix)]
                for p in live_ticks_dir.glob(f"{t_upper}_*_chains.jsonl")
                if p.name.startswith(prefix)
                and p.name.endswith(suffix)
                and len(p.name[len(prefix) : -len(suffix)]) == 10
                and (live_ticks_dir / f"{t_upper}_{p.name[len(prefix) : -len(suffix)]}_ticks.jsonl").exists()
            ),
            reverse=True,
        )
        for d_str in rec_dates[:2]:
            t_file = live_ticks_dir / f"{t_upper}_{d_str}_ticks.jsonl"
            c_file = live_ticks_dir / f"{t_upper}_{d_str}_chains.jsonl"
            tick_by_min: dict[int, tuple[float, float, float]] = {}
            with t_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        m_ep = (int(obj["epoch"]) // 60) * 60
                        tick_by_min[m_ep] = (float(obj["spot"]), float(obj["vix"]), float(obj["vix1d"]))
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue
            if not tick_by_min:
                continue
            best_row: Optional[tuple[int, int, list[dict]]] = None
            with c_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        m_ep = int(obj["min_epoch"])
                        rows = obj.get("rows")
                        if m_ep not in tick_by_min or not isinstance(rows, list) or not rows:
                            continue
                        dt_cst = datetime.fromtimestamp(m_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                        mins = dt_cst.hour * 60 + dt_cst.minute
                        dist = abs(mins - target_mins)
                        if best_row is None or dist < best_row[0] or (dist == best_row[0] and m_ep > best_row[1]):
                            best_row = (dist, m_ep, rows)
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue
            if best_row is not None:
                _, m_ep, rows = best_row
                spot, vix, vix1d = tick_by_min[m_ep]
                chain_df = pl.DataFrame(rows)
                gex = compute_gex_metrics(chain_df, spot, profile_window=1)
                exp, z_chain = _extract_0dte_chain_dict(chain_df)
                return {
                    "source": "RECORDED_LIVE",
                    "session_date": d_str,
                    "ts_utc": datetime.fromtimestamp(m_ep, tz=timezone.utc),
                    "spot": spot,
                    "vix": vix,
                    "vix1d": vix1d,
                    "net_gex": gex.net_gex,
                    "call_wall": gex.call_wall,
                    "put_wall": gex.put_wall,
                    "gamma_flip": gex.gamma_flip,
                    "expected_move": gex.expected_move,
                    "expiration": exp,
                    "z_chain": z_chain,
                }

    if cache_dir.exists():
        cache_dates = sorted(
            (
                p.name.split("_")[1]
                for p in cache_dir.glob(f"{t_upper}_*_1m")
                if len(p.name.split("_")) == 3
                and (p / "bars.parquet").exists()
                and (p / "chains.parquet").exists()
            ),
            reverse=True,
        )
        for d_str in cache_dates[:3]:
            day_data = _load_cached_day_wall_break(t_upper, d_str, cache_dir)
            if day_data is None or not day_data["snaps"]:
                continue
            snap = min(day_data["snaps"], key=lambda s: abs(s["mins"] - target_mins))
            z_ch = snap["z_chain"]
            if not z_ch or (not z_ch.get("C") and not z_ch.get("P")):
                cp = cache_dir / f"{t_upper}_{d_str}_1m" / "chains.parquet"
                if cp.exists():
                    sub_df = pl.scan_parquet(cp).filter(pl.col("bar_epoch") == int(snap["ep"])).collect()
                    _, z_ch = _extract_0dte_chain_dict(sub_df)
            return {
                "source": "THETADATA_CACHE",
                "session_date": d_str,
                "ts_utc": datetime.fromtimestamp(snap["ep"], tz=timezone.utc),
                "spot": snap["spot"],
                "vix": snap["vix"],
                "vix1d": snap["vix1d"],
                "net_gex": snap["net_gex"],
                "call_wall": snap["cw"],
                "put_wall": snap["pw"],
                "gamma_flip": snap["gf"],
                "expected_move": snap["em"],
                "expiration": day_data["min_exp"],
                "z_chain": z_ch,
            }
    return None


def evaluate_wall_break_live(
    *,
    ticker: str,
    latest_snapshot: Optional[RawMarketSnapshot],
    live_ticks_dir: Path,
    cache_dir: Path,
    wing_width: float = 15.0,
    window_start_cst: str = "12:30",
    window_end_cst: str = "14:30",
    side_mode: WallBreakSideMode = "BOTH",
    require_neg_gex: bool = True,
    require_contango: bool = True,
    require_liquidity_guard: bool = True,
    max_debit_pct: float = 0.45,
    max_spread_cost: float = 0.60,
    require_fresh_break: bool = False,
    max_wall_dist_past: float = 20.0,
    fee_per_leg: float = 1.30,
) -> WallBreakLiveResponse:
    """Evaluate real-time Dynamic NEG_GEX Wall-Break readiness & 2-leg debit ticket."""
    t_upper = ticker.strip().upper() or "SPX"
    start_mins = _parse_cst_mins(window_start_cst)
    end_mins = _parse_cst_mins(window_end_cst)

    snap: Optional[RawMarketSnapshot] = None
    source: Last30mDataSource = "EMPTY"
    fallback_ctx: Optional[dict[str, Any]] = None
    if latest_snapshot is not None and not latest_snapshot.chain.is_empty() and latest_snapshot.spot > 0.0:
        snap = latest_snapshot
        source = "LIVE_FEED"
    else:
        fallback_ctx = _load_latest_wall_break_fallback(
            t_upper, live_ticks_dir, cache_dir, target_mins=start_mins + 30
        )
        if fallback_ctx is not None:
            source = fallback_ctx["source"]

    if snap is None and fallback_ctx is None:
        now_cst = datetime.now(timezone.utc).astimezone(CENTRAL_TZ)
        return WallBreakLiveResponse(
            ticker=t_upper,
            timestamp=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            time_cst=now_cst.strftime("%H:%M:%S CST"),
            session_date=now_cst.date().isoformat(),
            source="EMPTY",
            readiness="NO_DATA",
            headline="No Live or Cached SPX Option Chain",
            subheadline="Connect ThetaData live feed or cache 1m SPX sessions to evaluate Wall-Break readiness.",
            window_start_cst=window_start_cst,
            window_end_cst=window_end_cst,
            minutes_to_window=None,
            spot=0.0,
            net_gex=0.0,
            call_wall=0.0,
            put_wall=0.0,
            gamma_flip=0.0,
            expected_move=0.0,
            vix=0.0,
            vix1d=0.0,
            is_neg_gex=False,
            is_contango=False,
            wall_broken_side=None,
            gates=[],
            recommendation=None,
            alt_width_recommendation=None,
        )

    if snap is not None:
        ts_utc = (
            snap.timestamp.replace(tzinfo=timezone.utc)
            if snap.timestamp.tzinfo is None
            else snap.timestamp.astimezone(timezone.utc)
        )
        dt_cst = ts_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.date().isoformat()
        spot = snap.spot
        vix_val = snap.vix
        vix1d_val = snap.vix1d
        gex = compute_gex_metrics(snap.chain, snap.spot, profile_window=1)
        net_gex = gex.net_gex
        call_wall = gex.call_wall
        put_wall = gex.put_wall
        gamma_flip = gex.gamma_flip
        expected_move = gex.expected_move
        min_exp, z_chain = _extract_0dte_chain_dict(snap.chain)
        exp_str = min_exp or session_date
    else:
        assert fallback_ctx is not None
        ts_utc = fallback_ctx["ts_utc"]
        dt_cst = ts_utc.astimezone(CENTRAL_TZ)
        session_date = fallback_ctx["session_date"]
        spot = fallback_ctx["spot"]
        vix_val = fallback_ctx["vix"]
        vix1d_val = fallback_ctx["vix1d"]
        net_gex = fallback_ctx["net_gex"]
        call_wall = fallback_ctx["call_wall"]
        put_wall = fallback_ctx["put_wall"]
        gamma_flip = fallback_ctx["gamma_flip"]
        expected_move = fallback_ctx["expected_move"]
        z_chain = fallback_ctx["z_chain"]
        exp_str = fallback_ctx["expiration"] or session_date

    cur_mins = dt_cst.hour * 60 + dt_cst.minute
    mins_to_win = start_mins - cur_mins
    time_cst_str = dt_cst.strftime("%H:%M:%S CST")

    gates, broken_side, cand, alt_cand, regime_ready, trigger_ready = _evaluate_wall_break_gates(
        cur_mins=cur_mins,
        time_cst_str=time_cst_str,
        window_start_cst=window_start_cst,
        window_end_cst=window_end_cst,
        start_mins=start_mins,
        end_mins=end_mins,
        spot=spot,
        net_gex=net_gex,
        put_wall=put_wall,
        call_wall=call_wall,
        vix=vix_val,
        vix1d=vix1d_val,
        z_chain=z_chain,
        expiration=exp_str,
        ticker=t_upper,
        wing_width=wing_width,
        side_mode=side_mode,
        require_neg_gex=require_neg_gex,
        require_contango=require_contango,
        require_liquidity_guard=require_liquidity_guard,
        max_debit_pct=max_debit_pct,
        max_spread_cost=max_spread_cost,
        require_fresh_break=require_fresh_break,
        max_wall_dist_past=max_wall_dist_past,
        fee_per_leg=fee_per_leg,
    )

    in_window = start_mins <= cur_mins <= end_mins
    readiness: Last30mReadinessState
    if not regime_ready:
        readiness = "STAND_DOWN"
        failed = [g.label for g in gates if g.key in ("gex", "volatility", "debit_liquidity") and g.status == "FAIL"]
        headline = "STAND DOWN — Protective Regime Gate Blocked"
        subheadline = f"Blocked by: {', '.join(failed)}. Wait for NEG_GEX + Contango alignment."
    elif in_window and trigger_ready and cand is not None:
        readiness = "ACTIONABLE"
        side_lbl = "Bear Put" if cand.right == "P" else "Bull Call"
        headline = f"ACTIONABLE — Buy {int(wing_width)}-Wide {side_lbl} Debit Vertical"
        subheadline = (
            f"All 5 gates PASS inside {window_start_cst}–{window_end_cst} CST "
            f"(SPX {spot:.2f} vs Wall {cand.wall_level:.0f}). Hold to 15:00 CST cash settle."
        )
    elif cur_mins < start_mins:
        readiness = "READY_BEFORE_WINDOW"
        headline = f"ARMED FOR {window_start_cst} CST — Watching NEG_GEX Walls"
        subheadline = (
            f"NEG_GEX + Contango aligned (T-{mins_to_win}m). Will trigger 1x/day on first wall break inside "
            f"{window_start_cst}–{window_end_cst} CST."
        )
    elif in_window and not trigger_ready:
        readiness = "READY_BEFORE_WINDOW"
        if any(g.key == "wall_break" and g.status == "FAIL" for g in gates):
            readiness = "STAND_DOWN"
            headline = "STAND DOWN — Fresh Break Guard Blocked Late Chase"
            subheadline = f"SPX is > {max_wall_dist_past:.0f} pts past wall; avoiding exhausted entry."
        else:
            headline = f"WATCHING WALLS ({window_start_cst}–{window_end_cst} CST) — Inside Range"
            subheadline = (
                f"NEG_GEX + Contango PASS. Monitoring for clean break ≤ Put Wall {put_wall:.0f}"
                + (f" or ≥ Call Wall {call_wall:.0f}." if side_mode == "BOTH" else ".")
            )
    else:
        readiness = "POST_WINDOW"
        headline = f"POST-WINDOW — Trigger Cutoff ({window_end_cst} CST) Passed"
        subheadline = "No new Wall-Break entries after cutoff; existing fills hold to 15:00 CST cash settlement."

    return WallBreakLiveResponse(
        ticker=t_upper,
        timestamp=ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        time_cst=time_cst_str,
        session_date=session_date,
        source=source,
        readiness=readiness,
        headline=headline,
        subheadline=subheadline,
        window_start_cst=window_start_cst,
        window_end_cst=window_end_cst,
        minutes_to_window=mins_to_win,
        spot=round(spot, 2),
        net_gex=net_gex,
        call_wall=call_wall,
        put_wall=put_wall,
        gamma_flip=gamma_flip,
        expected_move=expected_move,
        vix=round(vix_val, 2),
        vix1d=round(vix1d_val, 2),
        is_neg_gex=net_gex < 0.0,
        is_contango=vix1d_val < vix_val,
        wall_broken_side=broken_side,
        gates=gates,
        recommendation=cand,
        alt_width_recommendation=alt_cand,
    )


def format_wall_break_alert_event(live: WallBreakLiveResponse) -> AlertEvent:
    """Build SQLite + Gmail/Discord/Telegram AlertEvent for 1x/day NEG_GEX Wall-Break alert."""
    primary = live.recommendation
    assert primary is not None
    alt = live.alt_width_recommendation
    side_lbl = "Bear Put" if primary.right == "P" else "Bull Call"
    wall_lbl = "Put Wall" if primary.right == "P" else "Call Wall"

    lines = [
        f"NEG_GEX WALL BREAK TRIGGERED ({live.time_cst}) — {side_lbl.upper()} DEBIT VERTICAL",
        f"SPX {live.spot:.2f} broke {wall_lbl} {primary.wall_level:.0f} | Net GEX {_fmt_gex(live.net_gex)} | VIX1D {live.vix1d:.2f} / VIX {live.vix:.2f}",
        f"PRIMARY ({int(primary.wing_width)}-Wide): {primary.order_ticket_text}",
    ]
    if alt is not None:
        lines.append(f"ALT ({int(alt.wing_width)}-Wide): {alt.order_ticket_text}")
    lines.append(
        f"Breakeven: {primary.breakeven:.2f} | R:R {primary.reward_to_risk:.2f}x | Hold to 15:00 CST European Cash Settlement."
    )

    details: dict[str, Any] = {
        "source_tag": "WALL_BREAK",
        "session_date": live.session_date,
        "time_cst": live.time_cst,
        "direction": primary.strategy,
        "spot": live.spot,
        "wall_level": primary.wall_level,
        "net_gex": live.net_gex,
        "vix": live.vix,
        "vix1d": live.vix1d,
        "primary_15w": primary.order_ticket_text,
        "debit_limit": primary.debit_limit,
        "debit_natural": primary.debit_natural,
        "max_risk": primary.max_risk_contract,
        "max_profit": primary.max_profit_contract,
        "breakeven": primary.breakeven,
    }
    if alt is not None:
        details["alt_10w"] = alt.order_ticket_text

    return AlertEvent(
        timestamp=live.timestamp,
        ticker=live.ticker,
        event_type="NEW_TICKET",
        strategy=primary.strategy,
        title=f"NEG_GEX Wall-Break {side_lbl} ({int(primary.wing_width)}w • {_fmt_strike(primary.long_strike)}{primary.right}/{_fmt_strike(primary.short_strike)}{primary.right})",
        message="\n".join(lines),
        details=details,
    )


def _load_cached_day_wall_break(
    ticker: str,
    date_str: str,
    cache_dir: Path,
) -> Optional[dict[str, Any]]:
    """Load and cache 1-minute afternoon slices (11:30..15:00 CST) with versioned on-disk index."""
    cache_key = (str(cache_dir.resolve()), ticker, date_str)
    with _WB_CACHE_LOCK:
        cached = _WB_DAY_CACHE.get(cache_key)
        if cached is not None:
            return cached

    day_dir = cache_dir / f"{ticker}_{date_str}_1m"
    bp = day_dir / "bars.parquet"
    cp = day_dir / "chains.parquet"
    if not (bp.exists() and cp.exists()):
        return None

    bp_mtime = bp.stat().st_mtime_ns
    cp_mtime = cp.stat().st_mtime_ns
    index_dir = cache_dir / ".wall_break_index_v1"
    index_path = index_dir / f"{ticker}_{date_str}.json"

    # 1. Fast path: load tiny versioned on-disk index (auto-invalidated if Parquet changes)
    if index_path.exists():
        try:
            raw_idx = json.loads(index_path.read_text(encoding="utf-8"))
            if (
                isinstance(raw_idx, dict)
                and raw_idx.get("v") == 1
                and raw_idx.get("bp_mtime") == bp_mtime
                and raw_idx.get("cp_mtime") == cp_mtime
            ):
                if raw_idx.get("empty"):
                    return None
                z_raw = raw_idx.get("z_chains") or {}
                z_by_ep: dict[int, dict[str, dict[float, tuple[float, float, float, float]]]] = {}
                for ep_s, sides in z_raw.items():
                    ep_i = int(ep_s)
                    c_map = {float(r[0]): (float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in sides.get("C", ())}
                    p_map = {float(r[0]): (float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in sides.get("P", ())}
                    z_by_ep[ep_i] = {"C": c_map, "P": p_map}
                empty_chain: dict[str, dict[float, tuple[float, float, float, float]]] = {"C": {}, "P": {}}
                snaps_re: list[dict[str, Any]] = []
                for row in raw_idx.get("snaps", ()):
                    ep_i = int(row[0])
                    snaps_re.append(
                        {
                            "ep": ep_i,
                            "mins": int(row[1]),
                            "time_cst": str(row[2]),
                            "spot": float(row[3]),
                            "vix": float(row[4]),
                            "vix1d": float(row[5]),
                            "net_gex": float(row[6]),
                            "cw": float(row[7]),
                            "pw": float(row[8]),
                            "gf": float(row[9]),
                            "em": float(row[10]),
                            "z_chain": z_by_ep.get(ep_i, empty_chain),
                        }
                    )
                res = {
                    "date": str(raw_idx["date"]),
                    "min_exp": str(raw_idx["min_exp"]),
                    "settle_spot": float(raw_idx["settle_spot"]),
                    "snaps": snaps_re,
                }
                with _WB_CACHE_LOCK:
                    _WB_DAY_CACHE[cache_key] = res
                return res
        except Exception:
            pass

    bars_df = pl.read_parquet(bp).sort("bar_epoch")
    if bars_df.is_empty():
        return None
    raw_bars = list(bars_df.iter_rows(named=True))
    settle_spot = round(float(raw_bars[-1]["close"]), 2)

    aft_bars = []
    for r in raw_bars:
        ep = int(r["bar_epoch"])
        dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        if (dt_c.hour * 60 + dt_c.minute) >= 685:  # >= 11:25 CST
            aft_bars.append((ep, r))
    if not aft_bars:
        return None
    ep_lo = aft_bars[0][0] - 60

    sub = (
        pl.scan_parquet(cp)
        .filter(pl.col("bar_epoch") >= ep_lo)
        .select(["bar_epoch", "expiration", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "open_interest"])
        .collect()
    )
    if sub.is_empty():
        return None

    min_exp = str(sub.select(pl.col("expiration").min()).item())
    all_by_ep: dict[int, list[tuple[float, str, float, float, float, float, float, float]]] = defaultdict(list)
    z0_by_ep: dict[int, dict[str, dict[float, tuple[float, float, float, float]]]] = {}

    for row in sub.iter_rows():
        cts_raw, exp, k, r_raw, bid, ask, mid, delta, gamma, oi = row
        ep = int(cts_raw)
        r = str(r_raw).upper()[:1]
        if r not in ("C", "P"):
            continue
        kf = round(float(k), 2)
        bf = float(bid) if (bid is not None and math.isfinite(bid)) else 0.0
        af = float(ask) if (ask is not None and math.isfinite(ask)) else 0.0
        mf = float(mid) if (mid is not None and math.isfinite(mid) and mid > 0.0) else 0.5 * (bf + af)
        df_ = float(delta) if (delta is not None and math.isfinite(delta)) else 0.0
        gf = float(gamma) if (gamma is not None and math.isfinite(gamma)) else 0.0
        oif = float(oi) if (oi is not None and math.isfinite(oi)) else 0.0
        all_by_ep[ep].append((kf, r, bf, af, mf, df_, gf, oif))
        if str(exp) == min_exp:
            bkt = z0_by_ep.setdefault(ep, {"C": {}, "P": {}})
            bkt[r][kf] = (bf, af, mf, df_)

    if not all_by_ep:
        return None

    probe = [ep for ep, _ in aft_bars[:20]]
    has_close_aligned = len(probe) >= 5 and sum(1 for ep in probe if (ep + 60) in all_by_ep) >= max(3, len(probe) // 2)
    vix_by_ep = {int(r["bar_epoch"]): (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)) for r in raw_bars}

    snaps: list[dict[str, Any]] = []
    seen_m: set[int] = set()
    for ep, r in aft_bars:
        slice_ep = (ep + 60) if has_close_aligned else ep
        if slice_ep not in all_by_ep or slice_ep not in z0_by_ep:
            continue
        dt_cst = datetime.fromtimestamp(slice_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        mins = dt_cst.hour * 60 + dt_cst.minute
        if mins < 690 or mins > 890 or mins in seen_m:
            continue
        seen_m.add(mins)
        spot = round(float(r["close"]), 2)
        vix_v, vix1d_v = vix_by_ep.get(slice_ep, (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)))
        net_gex, cw, pw, gf, em = _compute_gex_fast(all_by_ep[slice_ep], spot)
        snaps.append(
            {
                "ep": slice_ep,
                "mins": mins,
                "time_cst": dt_cst.strftime("%H:%M CST"),
                "spot": spot,
                "vix": vix_v,
                "vix1d": vix1d_v,
                "net_gex": net_gex,
                "cw": cw,
                "pw": pw,
                "gf": gf,
                "em": em,
                "z_chain": z0_by_ep[slice_ep],
            }
        )

    if not snaps:
        return None

    # 2. Persist compact on-disk index: all per-minute GEX/wall rows + sparse near-ATM chains ONLY on breach (+5m) bars
    try:
        need_chain_indices: set[int] = set()
        n_snaps = len(snaps)
        for idx, s in enumerate(snaps):
            pw_v, cw_v, sp_v = s["pw"], s["cw"], s["spot"]
            if (pw_v > 0.0 and sp_v <= pw_v) or (cw_v > 0.0 and sp_v >= cw_v):
                for j in range(idx, min(n_snaps, idx + 6)):  # covers fill_delay_minutes 0..5
                    need_chain_indices.add(j)

        z_serialized: dict[str, dict[str, list[list[float]]]] = {}
        for idx in sorted(need_chain_indices):
            s = snaps[idx]
            sp_v = s["spot"]
            zc = s["z_chain"]
            c_rows = [
                [k, vals[0], vals[1], vals[2], vals[3]]
                for k, vals in zc.get("C", {}).items()
                if abs(k - sp_v) <= 65.0
            ]
            p_rows = [
                [k, vals[0], vals[1], vals[2], vals[3]]
                for k, vals in zc.get("P", {}).items()
                if abs(k - sp_v) <= 65.0
            ]
            z_serialized[str(s["ep"])] = {"C": c_rows, "P": p_rows}

        disk_payload = {
            "v": 1,
            "bp_mtime": bp_mtime,
            "cp_mtime": cp_mtime,
            "date": date_str,
            "min_exp": min_exp,
            "settle_spot": settle_spot,
            "snaps": [
                [
                    s["ep"],
                    s["mins"],
                    s["time_cst"],
                    s["spot"],
                    s["vix"],
                    s["vix1d"],
                    s["net_gex"],
                    s["cw"],
                    s["pw"],
                    s["gf"],
                    s["em"],
                ]
                for s in snaps
            ],
            "z_chains": z_serialized,
        }
        index_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = index_dir / f".{ticker}_{date_str}.{threading.get_ident()}.tmp"
        tmp_path.write_text(json.dumps(disk_payload, separators=(",", ":")), encoding="utf-8")
        tmp_path.replace(index_path)
    except Exception:
        pass

    res = {
        "date": date_str,
        "min_exp": min_exp,
        "settle_spot": settle_spot,
        "snaps": snaps,
    }
    with _WB_CACHE_LOCK:
        _WB_DAY_CACHE[cache_key] = res
    return res


def _side_stats(trades: list[WallBreakTradeRecord]) -> WallBreakSideStats:
    n = len(trades)
    if n == 0:
        return WallBreakSideStats(
            trades=0,
            wins=0,
            win_rate_pct=0.0,
            avg_debit_limit=0.0,
            limit_pnl=0.0,
            natural_pnl=0.0,
            profit_factor=0.0,
            t_stat=0.0,
        )
    wins = sum(1 for t in trades if t.is_win)
    lv = [t.limit_pnl for t in trades]
    nv = [t.natural_pnl for t in trades]
    tot_l = sum(lv)
    gp = sum(x for x in lv if x > 0)
    gl = abs(sum(x for x in lv if x < 0))
    pf = round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0)
    mean = tot_l / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in lv) / max(1, n - 1)) if n > 1 else 0.0
    t_st = round(mean / (sd / math.sqrt(n)), 2) if sd > 0 else 0.0
    return WallBreakSideStats(
        trades=n,
        wins=wins,
        win_rate_pct=round(100.0 * wins / n, 1),
        avg_debit_limit=round(sum(t.debit_limit for t in trades) / n, 2),
        limit_pnl=round(tot_l, 2),
        natural_pnl=round(sum(nv), 2),
        profit_factor=pf,
        t_stat=t_st,
    )


def run_wall_break_backtest(
    req: WallBreakBacktestRequest,
    cache_dir: Path,
) -> WallBreakBacktestResponse:
    """Run multi-year historical backtest for Dynamic NEG_GEX Wall-Break Debit Verticals."""
    t_upper = req.ticker.strip().upper() or "SPX"
    start_mins = _parse_cst_mins(req.window_start_cst)
    end_mins = _parse_cst_mins(req.window_end_cst)
    if start_mins >= end_mins:
        raise ValueError("window_start_cst must be earlier than window_end_cst.")

    all_dates = sorted(
        p.name.split("_")[1]
        for p in cache_dir.glob(f"{t_upper}_*_1m")
        if len(p.name.split("_")) == 3
        and (p / "bars.parquet").exists()
        and (p / "chains.parquet").exists()
    )
    empty_side = _side_stats([])
    if not all_dates:
        today_s = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        return WallBreakBacktestResponse(
            ticker=t_upper,
            start_date=req.start_date or today_s,
            end_date=req.end_date or today_s,
            wing_width=req.wing_width,
            window_start_cst=req.window_start_cst,
            window_end_cst=req.window_end_cst,
            side_mode=req.side_mode,
            require_neg_gex=req.require_neg_gex,
            require_contango=req.require_contango,
            require_liquidity_guard=req.require_liquidity_guard,
            require_fresh_break=req.require_fresh_break,
            confirm_bars=req.confirm_bars,
            fill_delay_minutes=req.fill_delay_minutes,
            summary=WallBreakBacktestSummary(
                total_days_scanned=0,
                total_trades=0,
                skipped_days=0,
                wins=0,
                losses=0,
                win_rate_pct=0.0,
                avg_debit_limit=0.0,
                avg_debit_natural=0.0,
                avg_max_risk_contract=0.0,
                total_limit_pnl=0.0,
                total_natural_pnl=0.0,
                avg_trade_limit_pnl=0.0,
                profit_factor=0.0,
                max_drawdown=0.0,
                t_stat=0.0,
                sharpe_ratio=0.0,
                green_months=0,
                total_months=0,
                max_consecutive_losses=0,
                bear_put=empty_side,
                bull_call=empty_side,
            ),
        )

    avail_start, avail_end = all_dates[0], all_dates[-1]
    start_d = (req.start_date or "").strip() or avail_start
    end_d = (req.end_date or "").strip() or avail_end
    date.fromisoformat(start_d)
    date.fromisoformat(end_d)
    if start_d > end_d:
        raise ValueError("start_date must be on or before end_date.")

    target_dates = [d for d in all_dates if start_d <= d <= end_d]
    resolved_cache = str(cache_dir.resolve())
    index_dir = cache_dir / ".wall_break_index_v1"
    bundle_path = index_dir / f"_bundle_{t_upper}_v1.pkl"

    # Fast 1-file binary bundle hydration on cold RAM (loads ~1,200 days in ~1s after backend restart)
    bundle_dirty = False
    with _WB_CACHE_LOCK:
        missing_in_ram = [d for d in target_dates if (resolved_cache, t_upper, d) not in _WB_DAY_CACHE]

    if missing_in_ram and bundle_path.exists():
        try:
            b_data = pickle.loads(bundle_path.read_bytes())
            if isinstance(b_data, dict) and b_data.get("v") == 1:
                b_days: dict[str, tuple[int, int, dict[str, Any]]] = b_data.get("days") or {}
                hydrated: dict[tuple[str, str, str], dict[str, Any]] = {}
                for ds in missing_in_ram:
                    entry = b_days.get(ds)
                    if entry is None:
                        continue
                    b_bp_mt, b_cp_mt, payload = entry
                    day_dir = cache_dir / f"{t_upper}_{ds}_1m"
                    bp = day_dir / "bars.parquet"
                    cp = day_dir / "chains.parquet"
                    if bp.exists() and cp.exists():
                        if bp.stat().st_mtime_ns == b_bp_mt and cp.stat().st_mtime_ns == b_cp_mt:
                            hydrated[(resolved_cache, t_upper, ds)] = payload
                if hydrated:
                    with _WB_CACHE_LOCK:
                        _WB_DAY_CACHE.update(hydrated)
                    if len(hydrated) < len(missing_in_ram):
                        bundle_dirty = True
            else:
                bundle_dirty = True
        except Exception:
            bundle_dirty = True
    elif missing_in_ram and not bundle_path.exists():
        bundle_dirty = True

    with ThreadPoolExecutor(max_workers=6) as pool:
        loaded_days = [
            d for d in pool.map(lambda ds: _load_cached_day_wall_break(t_upper, ds, cache_dir), target_dates) if d is not None
        ]

    # Persist/refresh 1-file binary bundle when new days were built (atomic replace)
    if bundle_dirty and loaded_days:
        try:
            existing_days: dict[str, tuple[int, int, dict[str, Any]]] = {}
            if bundle_path.exists():
                try:
                    prev = pickle.loads(bundle_path.read_bytes())
                    if isinstance(prev, dict) and prev.get("v") == 1 and isinstance(prev.get("days"), dict):
                        existing_days.update(prev["days"])
                except Exception:
                    pass
            for d_obj in loaded_days:
                ds = d_obj["date"]
                day_dir = cache_dir / f"{t_upper}_{ds}_1m"
                bp = day_dir / "bars.parquet"
                cp = day_dir / "chains.parquet"
                if bp.exists() and cp.exists():
                    existing_days[ds] = (bp.stat().st_mtime_ns, cp.stat().st_mtime_ns, d_obj)
            index_dir.mkdir(parents=True, exist_ok=True)
            tmp_b = index_dir / f"._bundle_{t_upper}_{threading.get_ident()}.tmp"
            tmp_b.write_bytes(pickle.dumps({"v": 1, "days": existing_days}, protocol=pickle.HIGHEST_PROTOCOL))
            tmp_b.replace(bundle_path)
        except Exception:
            pass

    fees = round(2.0 * req.fee_per_leg, 2)
    trades: list[WallBreakTradeRecord] = []
    equity_curve: list[Last30mEquityPoint] = []
    daily_lim: list[float] = []
    monthly_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})
    quarterly_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})

    cum_lim = cum_nat = peak_eq = max_dd = 0.0
    cur_cl = max_cl = 0

    for d in loaded_days:
        dt_str = d["date"]
        settle = d["settle_spot"]
        snaps = d["snaps"]
        mo_key = dt_str[:7]
        q_key = f"{dt_str[:4]}Q{(int(dt_str[5:7]) - 1) // 3 + 1}"
        _ = monthly_map[mo_key]

        matched: Optional[tuple[dict[str, Any], dict[str, Any], WallBreakCandidate]] = None
        consec = 0
        last_dir: Optional[Literal["P", "C"]] = None

        for idx, s in enumerate(snaps):
            if not (start_mins <= s["mins"] <= end_mins):
                consec = 0
                last_dir = None
                continue
            if req.require_neg_gex and s["net_gex"] >= 0.0:
                consec = 0
                last_dir = None
                continue
            if req.require_contango and s["vix1d"] >= s["vix"]:
                consec = 0
                last_dir = None
                continue

            direction: Optional[Literal["P", "C"]] = None
            wall_lvl = s["pw"]
            if s["pw"] > 0.0 and s["spot"] <= s["pw"]:
                if not req.require_fresh_break or (s["pw"] - s["spot"]) <= req.max_wall_dist_past:
                    direction = "P"
                    wall_lvl = s["pw"]
            elif req.side_mode == "BOTH" and s["cw"] > 0.0 and s["spot"] >= s["cw"]:
                if not req.require_fresh_break or (s["spot"] - s["cw"]) <= req.max_wall_dist_past:
                    direction = "C"
                    wall_lvl = s["cw"]

            if direction is None:
                consec = 0
                last_dir = None
                continue

            consec = (consec + 1) if direction == last_dir else 1
            last_dir = direction
            if consec < req.confirm_bars:
                continue

            fill_idx = min(len(snaps) - 1, idx + req.fill_delay_minutes)
            f_snap = snaps[fill_idx]
            cand = pick_wall_break_debit_vertical(
                f_snap["z_chain"],
                right=direction,
                spot=f_snap["spot"],
                wall_level=wall_lvl,
                expiration=d["min_exp"],
                ticker=t_upper,
                wing_width=req.wing_width,
                max_debit_pct=req.max_debit_pct,
                max_spread_cost=req.max_spread_cost,
                fee_per_leg=req.fee_per_leg,
            )
            if cand is None:
                continue
            if req.require_liquidity_guard and (not cand.passes_liquidity_guard or not cand.passes_debit_cap):
                continue
            matched = (s, f_snap, cand)
            break

        if matched is None:
            daily_lim.append(0.0)
            equity_curve.append(
                Last30mEquityPoint(
                    date=dt_str,
                    daily_limit_pnl=0.0,
                    cumulative_limit_pnl=round(cum_lim, 2),
                    cumulative_natural_pnl=round(cum_nat, 2),
                )
            )
            continue

        trig_s, fill_s, cand = matched
        payout = settle_wall_break_payout(cand, settle)
        lim_pnl = round((payout - cand.debit_limit) * 100.0 - fees, 2)
        nat_pnl = round((payout - cand.debit_natural) * 100.0 - fees, 2)
        is_win = lim_pnl > 0.0
        is_max_prof = payout >= (cand.wing_width - 0.01)
        fav_move = round((fill_s["spot"] - settle) if cand.right == "P" else (settle - fill_s["spot"]), 2)

        cum_lim = round(cum_lim + lim_pnl, 2)
        cum_nat = round(cum_nat + nat_pnl, 2)
        peak_eq = max(peak_eq, cum_lim)
        max_dd = min(max_dd, cum_lim - peak_eq)

        if is_win:
            cur_cl = 0
        else:
            cur_cl += 1
            max_cl = max(max_cl, cur_cl)

        daily_lim.append(lim_pnl)
        monthly_map[mo_key]["trades"] += 1
        monthly_map[mo_key]["wins"] += 1 if is_win else 0
        monthly_map[mo_key]["lim"] += lim_pnl
        monthly_map[mo_key]["nat"] += nat_pnl

        quarterly_map[q_key]["trades"] += 1
        quarterly_map[q_key]["wins"] += 1 if is_win else 0
        quarterly_map[q_key]["lim"] += lim_pnl
        quarterly_map[q_key]["nat"] += nat_pnl

        trades.append(
            WallBreakTradeRecord(
                date=dt_str,
                trigger_time_cst=trig_s["time_cst"],
                fill_time_cst=fill_s["time_cst"],
                strategy=cand.strategy,
                right=cand.right,
                spot_entry=round(fill_s["spot"], 2),
                settle_spot=settle,
                wall_level=cand.wall_level,
                move_in_favor_pts=fav_move,
                net_gex=trig_s["net_gex"],
                vix=trig_s["vix"],
                vix1d=trig_s["vix1d"],
                long_strike=cand.long_strike,
                short_strike=cand.short_strike,
                wing_width=cand.wing_width,
                debit_mid=cand.debit_mid,
                debit_limit=cand.debit_limit,
                debit_natural=cand.debit_natural,
                spread_cost=cand.spread_cost,
                max_risk_contract=cand.max_risk_contract,
                payout=payout,
                limit_pnl=lim_pnl,
                natural_pnl=nat_pnl,
                cumulative_limit_pnl=cum_lim,
                is_win=is_win,
                is_max_profit=is_max_prof,
            )
        )
        equity_curve.append(
            Last30mEquityPoint(
                date=dt_str,
                daily_limit_pnl=lim_pnl,
                cumulative_limit_pnl=cum_lim,
                cumulative_natural_pnl=cum_nat,
                is_win=is_win,
            )
        )

    n = len(trades)
    wins = sum(1 for t in trades if t.is_win)
    lim_vals = [t.limit_pnl for t in trades]
    gp = sum(x for x in lim_vals if x > 0)
    gl = abs(sum(x for x in lim_vals if x < 0))
    pf = round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0)
    mean_tr = (cum_lim / n) if n > 0 else 0.0
    sd_tr = math.sqrt(sum((x - mean_tr) ** 2 for x in lim_vals) / max(1, n - 1)) if n > 1 else 0.0
    t_stat = round(mean_tr / (sd_tr / math.sqrt(n)), 2) if sd_tr > 0 else 0.0

    nd = len(daily_lim)
    md = (sum(daily_lim) / nd) if nd > 0 else 0.0
    sdd = math.sqrt(sum((x - md) ** 2 for x in daily_lim) / max(1, nd - 1)) if nd > 1 else 0.0
    sharpe = round((md / sdd) * math.sqrt(252.0), 2) if sdd > 0 else 0.0
    green_months = sum(1 for v in monthly_map.values() if v["lim"] > 0.0)

    summary = WallBreakBacktestSummary(
        total_days_scanned=len(loaded_days),
        total_trades=n,
        skipped_days=len(loaded_days) - n,
        wins=wins,
        losses=n - wins,
        win_rate_pct=round(100.0 * wins / n, 1) if n > 0 else 0.0,
        avg_debit_limit=round(sum(t.debit_limit for t in trades) / n, 2) if n > 0 else 0.0,
        avg_debit_natural=round(sum(t.debit_natural for t in trades) / n, 2) if n > 0 else 0.0,
        avg_max_risk_contract=round(sum(t.max_risk_contract for t in trades) / n, 2) if n > 0 else 0.0,
        total_limit_pnl=round(cum_lim, 2),
        total_natural_pnl=round(cum_nat, 2),
        avg_trade_limit_pnl=round(mean_tr, 2),
        profit_factor=pf,
        max_drawdown=round(max_dd, 2),
        t_stat=t_stat,
        sharpe_ratio=sharpe,
        green_months=green_months,
        total_months=len(monthly_map),
        max_consecutive_losses=max_cl,
        bear_put=_side_stats([t for t in trades if t.right == "P"]),
        bull_call=_side_stats([t for t in trades if t.right == "C"]),
    )

    quarterly = [
        Last30mPeriodPnl(
            period=k,
            trades=v["trades"],
            wins=v["wins"],
            limit_pnl=round(v["lim"], 2),
            natural_pnl=round(v["nat"], 2),
        )
        for k, v in sorted(quarterly_map.items())
    ]
    monthly = [
        Last30mPeriodPnl(
            period=k,
            trades=v["trades"],
            wins=v["wins"],
            limit_pnl=round(v["lim"], 2),
            natural_pnl=round(v["nat"], 2),
        )
        for k, v in sorted(monthly_map.items())
    ]

    return WallBreakBacktestResponse(
        ticker=t_upper,
        start_date=loaded_days[0]["date"] if loaded_days else start_d,
        end_date=loaded_days[-1]["date"] if loaded_days else end_d,
        available_start_date=avail_start,
        available_end_date=avail_end,
        wing_width=req.wing_width,
        window_start_cst=req.window_start_cst,
        window_end_cst=req.window_end_cst,
        side_mode=req.side_mode,
        require_neg_gex=req.require_neg_gex,
        require_contango=req.require_contango,
        require_liquidity_guard=req.require_liquidity_guard,
        require_fresh_break=req.require_fresh_break,
        confirm_bars=req.confirm_bars,
        fill_delay_minutes=req.fill_delay_minutes,
        summary=summary,
        quarterly=quarterly,
        monthly=monthly,
        equity_curve=equity_curve,
        trades=list(reversed(trades)),
    )


def list_wall_break_simulation_dates(
    ticker: str,
    live_ticks_dir: Path,
    cache_dir: Path,
) -> list[str]:
    return list_butterfly_simulation_dates(ticker, live_ticks_dir, cache_dir)


def simulate_wall_break_day(
    req: WallBreakSimRequest,
    *,
    live_ticks_dir: Path,
    cache_dir: Path,
) -> WallBreakSimResponse:
    """Build minute-by-minute Dynamic NEG_GEX Wall-Break replay frames for a historical or recorded day."""
    t_upper = req.ticker.strip().upper() or "SPX"
    target_date = req.date.strip()
    date.fromisoformat(target_date)

    start_mins = _parse_cst_mins(req.start_time_cst)
    win_start_mins = _parse_cst_mins(req.window_start_cst)
    win_end_mins = _parse_cst_mins(req.window_end_cst)
    if win_start_mins >= win_end_mins:
        raise ValueError("window_start_cst must be earlier than window_end_cst.")

    available = list_wall_break_simulation_dates(t_upper, live_ticks_dir, cache_dir)
    fees = round(2.0 * req.fee_per_leg, 2)
    alt_width = 10.0 if req.wing_width >= 15.0 else 15.0

    source: Last30mDataSource = "EMPTY"
    min_exp = target_date
    settle_spot = 0.0
    minute_records: list[dict[str, Any]] = []

    # 1. Prefer ThetaData 1m Parquet cache
    day_dir = cache_dir / f"{t_upper}_{target_date}_1m"
    bp = day_dir / "bars.parquet"
    cp = day_dir / "chains.parquet"
    if bp.exists() and cp.exists():
        bars_df = pl.read_parquet(bp).sort("bar_epoch")
        if not bars_df.is_empty():
            raw_bars = list(bars_df.iter_rows(named=True))
            settle_spot = round(float(raw_bars[-1]["close"]), 2)
            target_eps = [
                int(r["bar_epoch"])
                for r in raw_bars
                if (
                    datetime.fromtimestamp(int(r["bar_epoch"]), tz=timezone.utc).astimezone(CENTRAL_TZ).hour * 60
                    + datetime.fromtimestamp(int(r["bar_epoch"]), tz=timezone.utc).astimezone(CENTRAL_TZ).minute
                )
                >= max(505, start_mins - 2)
            ]
            ep_lo = (min(target_eps) - 60) if target_eps else int(raw_bars[0]["bar_epoch"])
            sub = (
                pl.scan_parquet(cp)
                .filter(pl.col("bar_epoch") >= ep_lo)
                .select(["bar_epoch", "expiration", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "open_interest"])
                .collect()
            )
            if not sub.is_empty():
                min_exp = str(sub.select(pl.col("expiration").min()).item())
                all_by_ep: dict[int, list[tuple[float, str, float, float, float, float, float, float]]] = defaultdict(list)
                z0_by_ep: dict[int, dict[str, dict[float, tuple[float, float, float, float]]]] = {}
                for row in sub.iter_rows():
                    cts_raw, exp, k, r_raw, bid, ask, mid, delta, gamma, oi = row
                    ep = int(cts_raw)
                    r = str(r_raw).upper()[:1]
                    if r not in ("C", "P"):
                        continue
                    kf = round(float(k), 2)
                    bf = float(bid) if (bid is not None and math.isfinite(bid)) else 0.0
                    af = float(ask) if (ask is not None and math.isfinite(ask)) else 0.0
                    mf = float(mid) if (mid is not None and math.isfinite(mid) and mid > 0.0) else 0.5 * (bf + af)
                    df_ = float(delta) if (delta is not None and math.isfinite(delta)) else 0.0
                    gf = float(gamma) if (gamma is not None and math.isfinite(gamma)) else 0.0
                    oif = float(oi) if (oi is not None and math.isfinite(oi)) else 0.0
                    all_by_ep[ep].append((kf, r, bf, af, mf, df_, gf, oif))
                    if str(exp) == min_exp:
                        bkt = z0_by_ep.setdefault(ep, {"C": {}, "P": {}})
                        bkt[r][kf] = (bf, af, mf, df_)
                if all_by_ep:
                    source = "THETADATA_CACHE"
                    vix_by_ep = {
                        int(r["bar_epoch"]): (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2))
                        for r in raw_bars
                    }
                    max_c_ep = max(all_by_ep.keys())
                    probe = raw_bars[-40:]
                    has_close_aligned = (
                        len(probe) >= 5
                        and sum(1 for r in probe if (int(r["bar_epoch"]) + 60) in all_by_ep) >= max(3, len(probe) // 2)
                    )
                    last_c_ep = -1
                    for r in raw_bars:
                        ep = int(r["bar_epoch"])
                        if has_close_aligned:
                            slice_ep = ep + 60
                            if slice_ep > max_c_ep:
                                continue
                            c_ep = slice_ep if slice_ep in all_by_ep else last_c_ep
                            if slice_ep in all_by_ep:
                                last_c_ep = slice_ep
                            vix_v, vix1d_v = vix_by_ep.get(slice_ep, (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)))
                        else:
                            slice_ep = ep
                            c_ep = ep if ep in all_by_ep else last_c_ep
                            if ep in all_by_ep:
                                last_c_ep = ep
                            vix_v, vix1d_v = round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)
                        dt_cst = datetime.fromtimestamp(slice_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                        mins = dt_cst.hour * 60 + dt_cst.minute
                        if mins < start_mins or c_ep not in all_by_ep or c_ep not in z0_by_ep:
                            continue
                        spot = round(float(r["close"]), 2)
                        net_gex, cw, pw, gf, em = _compute_gex_fast(all_by_ep[c_ep], spot)
                        minute_records.append(
                            {
                                "ep": slice_ep,
                                "mins": mins,
                                "time_cst": dt_cst.strftime("%H:%M CST"),
                                "spot": spot,
                                "vix": vix_v,
                                "vix1d": vix1d_v,
                                "net_gex": net_gex,
                                "cw": cw,
                                "pw": pw,
                                "gf": gf,
                                "em": em,
                                "z_chain": z0_by_ep[c_ep],
                            }
                        )

    # 2. Fallback to Recorded Live Ticks
    if not minute_records:
        t_file = live_ticks_dir / f"{t_upper}_{target_date}_ticks.jsonl"
        c_file = live_ticks_dir / f"{t_upper}_{target_date}_chains.jsonl"
        if t_file.exists() and c_file.exists():
            tick_by_min: dict[int, tuple[float, float, float]] = {}
            last_spot = 0.0
            with t_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        sp = float(obj["spot"])
                        last_spot = sp
                        m_ep = (int(obj["epoch"]) // 60) * 60
                        tick_by_min[m_ep] = (sp, float(obj["vix"]), float(obj["vix1d"]))
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue
            settle_spot = round(last_spot, 2)
            seen_ep: set[int] = set()
            raw_mins: list[tuple[int, list[dict]]] = []
            with c_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        m_ep = int(obj["min_epoch"])
                        rows = obj.get("rows")
                        if m_ep in tick_by_min and isinstance(rows, list) and rows:
                            raw_mins.append((m_ep, rows))
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue
            raw_mins.sort(key=lambda x: x[0])
            for m_ep, rows in raw_mins:
                if m_ep in seen_ep:
                    continue
                seen_ep.add(m_ep)
                dt_cst = datetime.fromtimestamp(m_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                mins = dt_cst.hour * 60 + dt_cst.minute
                if mins < start_mins:
                    continue
                spot, vix_v, vix1d_v = tick_by_min[m_ep]
                cdf = pl.DataFrame(rows)
                gex = compute_gex_metrics(cdf, spot, profile_window=1)
                exp_s, z_ch = _extract_0dte_chain_dict(cdf)
                if exp_s:
                    min_exp = exp_s
                minute_records.append(
                    {
                        "ep": m_ep,
                        "mins": mins,
                        "time_cst": dt_cst.strftime("%H:%M CST"),
                        "spot": round(spot, 2),
                        "vix": round(vix_v, 2),
                        "vix1d": round(vix1d_v, 2),
                        "net_gex": gex.net_gex,
                        "cw": gex.call_wall,
                        "pw": gex.put_wall,
                        "gf": gex.gamma_flip,
                        "em": gex.expected_move,
                        "z_chain": z_ch,
                    }
                )
            if minute_records:
                source = "RECORDED_LIVE"

    if not minute_records:
        raise LookupError(
            f"No cached 1m or recorded live data found for {t_upper} on {target_date}. "
            f"Choose one of the {len(available)} available trading dates."
        )

    if settle_spot <= 0.0:
        settle_spot = minute_records[-1]["spot"]

    # Walk chronologically, locking fill on first qualifying wall break (+ fill_delay_minutes)
    frames: list[WallBreakSimFrame] = []
    entry_frame_idx: Optional[int] = None
    active_ticket: Optional[WallBreakCandidate] = None
    active_alt: Optional[WallBreakCandidate] = None
    trigger_time_actual = ""
    entry_time_actual = ""
    entry_spot_actual = 0.0
    pending_fill: Optional[tuple[int, str, Literal["P", "C"], float]] = None  # (target_idx, trig_time, right, wall)
    consec = 0
    last_dir: Optional[Literal["P", "C"]] = None
    peak_pnl = -1e18
    trough_pnl = 1e18
    final_lim_pnl: Optional[float] = None
    final_nat_pnl: Optional[float] = None

    total_bars = len(minute_records)
    for idx, rec in enumerate(minute_records):
        cur_mins = rec["mins"]
        spot = rec["spot"]
        in_window = win_start_mins <= cur_mins <= win_end_mins

        # If a delayed fill (+1m) lands on this bar, execute the locked fill now
        if active_ticket is None and pending_fill is not None and idx >= pending_fill[0]:
            _, trig_t, f_right, f_wall = pending_fill
            filled_cand = pick_wall_break_debit_vertical(
                rec["z_chain"],
                right=f_right,
                spot=spot,
                wall_level=f_wall,
                expiration=min_exp,
                ticker=t_upper,
                wing_width=req.wing_width,
                max_debit_pct=req.max_debit_pct,
                max_spread_cost=req.max_spread_cost,
                fee_per_leg=req.fee_per_leg,
            )
            filled_alt = pick_wall_break_debit_vertical(
                rec["z_chain"],
                right=f_right,
                spot=spot,
                wall_level=f_wall,
                expiration=min_exp,
                ticker=t_upper,
                wing_width=alt_width,
                max_debit_pct=req.max_debit_pct,
                max_spread_cost=req.max_spread_cost,
                fee_per_leg=req.fee_per_leg,
            )
            pending_fill = None
            if filled_cand is not None and (
                (not req.require_liquidity_guard)
                or (filled_cand.passes_liquidity_guard and filled_cand.passes_debit_cap)
            ):
                active_ticket = filled_cand
                active_alt = filled_alt
                entry_frame_idx = idx
                trigger_time_actual = trig_t
                entry_time_actual = rec["time_cst"]
                entry_spot_actual = spot

        gates, broken_side, shown_cand, shown_alt, regime_ready, trigger_ready = _evaluate_wall_break_gates(
            cur_mins=cur_mins,
            time_cst_str=rec["time_cst"],
            window_start_cst=req.window_start_cst,
            window_end_cst=req.window_end_cst,
            start_mins=win_start_mins,
            end_mins=win_end_mins,
            spot=spot,
            net_gex=rec["net_gex"],
            put_wall=rec["pw"],
            call_wall=rec["cw"],
            vix=rec["vix"],
            vix1d=rec["vix1d"],
            z_chain=rec["z_chain"],
            expiration=min_exp,
            ticker=t_upper,
            wing_width=req.wing_width,
            side_mode=req.side_mode,
            require_neg_gex=req.require_neg_gex,
            require_contango=req.require_contango,
            require_liquidity_guard=req.require_liquidity_guard,
            max_debit_pct=req.max_debit_pct,
            max_spread_cost=req.max_spread_cost,
            require_fresh_break=req.require_fresh_break,
            max_wall_dist_past=req.max_wall_dist_past,
            fee_per_leg=req.fee_per_leg,
            locked_ticket=active_ticket,
            locked_alt=active_alt,
            locked_entry_time=entry_time_actual,
        )

        # Check trigger condition when not yet entered
        if active_ticket is None and pending_fill is None:
            if in_window and trigger_ready and broken_side is not None:
                trig_right: Literal["P", "C"] = "P" if broken_side == "PUT_WALL" else "C"
                trig_wall = rec["pw"] if trig_right == "P" else rec["cw"]
                consec = (consec + 1) if trig_right == last_dir else 1
                last_dir = trig_right
                if consec >= req.confirm_bars:
                    if req.fill_delay_minutes == 0 or idx == total_bars - 1:
                        if shown_cand is not None:
                            active_ticket = shown_cand
                            active_alt = shown_alt
                            entry_frame_idx = idx
                            trigger_time_actual = rec["time_cst"]
                            entry_time_actual = rec["time_cst"]
                            entry_spot_actual = spot
                    else:
                        pending_fill = (min(total_bars - 1, idx + req.fill_delay_minutes), rec["time_cst"], trig_right, trig_wall)
            else:
                consec = 0
                last_dir = None

        # Readiness copy
        is_last_bar = idx == (total_bars - 1) or cur_mins >= 900
        readiness: Last30mReadinessState
        if active_ticket is not None:
            side_lbl = "Bear Put" if active_ticket.right == "P" else "Bull Call"
            if idx == entry_frame_idx:
                readiness = "ACTIONABLE"
                headline = f"ACTIONABLE — Filled {int(req.wing_width)}-Wide {side_lbl} Debit"
                subheadline = (
                    f"Triggered {trigger_time_actual} → Filled {entry_time_actual} (SPX {entry_spot_actual:.2f}) "
                    f"@ ${active_ticket.debit_limit:.2f} Lim. Holding to 15:00 CST cash settle."
                )
            elif is_last_bar:
                readiness = "POST_WINDOW"
                headline = f"15:00 CST CASH SETTLED — SPX {settle_spot:.2f}"
                subheadline = f"Entered {entry_time_actual} @ ${active_ticket.debit_limit:.2f} Lim • Settled at SPX {settle_spot:.2f}."
            else:
                readiness = "ACTIONABLE"
                headline = f"POSITION OPEN — Holding {int(req.wing_width)}-Wide {side_lbl} Debit to 15:00 CST"
                subheadline = f"Entered {entry_time_actual} @ ${active_ticket.debit_limit:.2f} Lim • Breakeven {active_ticket.breakeven:.2f}."
        elif not regime_ready:
            readiness = "STAND_DOWN"
            reasons = [g.label for g in gates if g.key in ("gex", "volatility", "debit_liquidity") and g.status == "FAIL"]
            headline = "STAND DOWN — Protective Gate Blocked"
            subheadline = f"Blocked by: {', '.join(reasons)}."
        elif cur_mins < win_start_mins:
            readiness = "READY_BEFORE_WINDOW"
            headline = f"ARMED FOR {req.window_start_cst} CST — Watching NEG_GEX Walls"
            subheadline = f"NEG_GEX + Contango aligned (T-{win_start_mins - cur_mins}m). Monitoring Put Wall {rec['pw']:.0f} & Call Wall {rec['cw']:.0f}."
        elif in_window:
            if pending_fill is not None:
                readiness = "ACTIONABLE"
                headline = "WALL BREAK TRIGGERED — Executing +1m Realistic Fill..."
                subheadline = f"Wall break confirmed at {pending_fill[1]}; filling on next 1-minute bar."
            elif any(g.key == "wall_break" and g.status == "FAIL" for g in gates):
                readiness = "STAND_DOWN"
                headline = "STAND DOWN — Fresh Break Guard Blocked Late Chase"
                subheadline = f"SPX extended > {req.max_wall_dist_past:.0f} pts past wall."
            else:
                readiness = "READY_BEFORE_WINDOW"
                headline = f"WATCHING WALLS ({req.window_start_cst}–{req.window_end_cst} CST) — Inside Range"
                subheadline = f"NEG_GEX + Contango PASS. Watching for break ≤ Put Wall {rec['pw']:.0f}."
        else:
            readiness = "POST_WINDOW"
            headline = f"POST-WINDOW — No Wall Break Triggered ({req.window_start_cst}–{req.window_end_cst} CST)"
            subheadline = "Session closed without all 5 protective gates aligning."

        # Position mark-to-market / 15:00 settlement
        pos_state: Optional[WallBreakSimPositionState] = None
        if active_ticket is not None:
            if is_last_bar:
                payout = settle_wall_break_payout(active_ticket, settle_spot)
                s_lim = round((payout - active_ticket.debit_limit) * 100.0 - fees, 2)
                s_nat = round((payout - active_ticket.debit_natural) * 100.0 - fees, 2)
                final_lim_pnl = s_lim
                final_nat_pnl = s_nat
                cur_val = payout
                unrl = s_lim
            else:
                cur_val = _mark_debit_close_value(active_ticket, rec["z_chain"], spot)
                unrl = round((cur_val - active_ticket.debit_limit) * 100.0 - fees, 2)
                payout = None
                s_lim = None
                s_nat = None

            peak_pnl = max(peak_pnl, unrl)
            trough_pnl = min(trough_pnl, unrl)
            if active_ticket.right == "P":
                in_zone = spot <= active_ticket.breakeven
                dist_be = round(active_ticket.breakeven - spot, 2)  # + means in profit zone
            else:
                in_zone = spot >= active_ticket.breakeven
                dist_be = round(spot - active_ticket.breakeven, 2)
            max_prof = max(1.0, active_ticket.max_profit_contract)
            pos_state = WallBreakSimPositionState(
                status="SETTLED" if is_last_bar else "OPEN",
                trigger_time_cst=trigger_time_actual,
                entry_time_cst=entry_time_actual,
                entry_spot=round(entry_spot_actual, 2),
                ticket=active_ticket,
                current_mark_value=cur_val,
                unrealized_pnl=unrl,
                unrealized_pnl_pct_of_max=round((unrl / max_prof) * 100.0, 1),
                peak_unrealized_pnl=round(peak_pnl, 2),
                trough_unrealized_pnl=round(trough_pnl, 2),
                in_profit_zone=in_zone,
                dist_to_be_pts=dist_be,
                settled_spot=settle_spot if is_last_bar else None,
                settled_payout=payout,
                settled_limit_pnl=s_lim,
                settled_natural_pnl=s_nat,
            )

        frames.append(
            WallBreakSimFrame(
                bar_index=idx,
                time_epoch=rec["ep"],
                time_cst=rec["time_cst"],
                readiness=readiness,
                headline=headline,
                subheadline=subheadline,
                minutes_to_window=win_start_mins - cur_mins,
                spot=spot,
                net_gex=rec["net_gex"],
                call_wall=rec["cw"],
                put_wall=rec["pw"],
                gamma_flip=rec["gf"],
                expected_move=rec["em"],
                vix=rec["vix"],
                vix1d=rec["vix1d"],
                is_neg_gex=rec["net_gex"] < 0.0,
                is_contango=rec["vix1d"] < rec["vix"],
                wall_broken_side=broken_side,
                gates=gates,
                recommendation=active_ticket if active_ticket is not None else shown_cand,
                alt_width_recommendation=active_alt if active_ticket is not None else shown_alt,
                position=pos_state,
            )
        )

    return WallBreakSimResponse(
        ticker=t_upper,
        date=target_date,
        source=source,
        available_dates=available,
        wing_width=req.wing_width,
        window_start_cst=req.window_start_cst,
        window_end_cst=req.window_end_cst,
        start_time_cst=req.start_time_cst,
        side_mode=req.side_mode,
        require_neg_gex=req.require_neg_gex,
        require_contango=req.require_contango,
        require_liquidity_guard=req.require_liquidity_guard,
        require_fresh_break=req.require_fresh_break,
        confirm_bars=req.confirm_bars,
        fill_delay_minutes=req.fill_delay_minutes,
        total_frames=len(frames),
        entry_frame_index=entry_frame_idx,
        triggered=active_ticket is not None,
        settle_spot=settle_spot,
        final_limit_pnl=final_lim_pnl,
        final_natural_pnl=final_nat_pnl,
        frames=frames,
    )
