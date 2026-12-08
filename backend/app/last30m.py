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

from app.models import (
    AlertEvent,
    Last30mBacktestRequest,
    Last30mBacktestResponse,
    Last30mBacktestSummary,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mLiveResponse,
    Last30mPeriodPnl,
    Last30mReadinessState,
    Last30mSideStats,
    Last30mSimFrame,
    Last30mSimPositionState,
    Last30mSimRequest,
    Last30mSimResponse,
    Last30mSpreadCandidate,
    Last30mSpreadStrategy,
    Last30mTradeRecord,
    Last30mTriggeredAlert,
    RawMarketSnapshot,
)
from app.quant_engine import compute_gex_metrics

CENTRAL_TZ = ZoneInfo("America/Chicago")
DEFAULT_FEE_PER_LEG = 1.30
DEFAULT_MIN_CREDIT = 0.30

# Strictly enforced Live Last 30 Mins & Auto-Alert Strategy H production criteria (CST / America/Chicago)
LAST30M_STRICT_WING_WIDTH = 10.0
LAST30M_STRICT_DELTA_MIN = 0.25
LAST30M_STRICT_DELTA_MAX = 0.35
LAST30M_STRICT_ENTRY_TIME_CST = "14:30"
LAST30M_PRIME_START_SECS = 14 * 3600 + 30 * 60   # 14:30:00 CST inclusive
LAST30M_PRIME_END_SECS = 14 * 3600 + 33 * 60     # 14:33:00 CST exclusive (exact 14:30:00–14:32:59 CST window)
LAST30M_HARD_CUTOFF_SECS = 14 * 3600 + 35 * 60   # 14:35:00 CST absolute hard cutoff (strictly blocked)
LAST30M_SETTLE_SECS = 15 * 3600                  # 15:00:00 CST European cash settlement

Last30mWindowPhase = Literal["PRE_WINDOW", "PRIME", "PAST_PRIME", "PAST_CUTOFF"]


def get_last30m_window_phase(dt_cst: datetime) -> Last30mWindowPhase:
    """Classify a CST timestamp into PRE_WINDOW, PRIME (14:30:00–14:32:59), PAST_PRIME (14:33–14:34:59), or PAST_CUTOFF (14:35:00+)."""
    cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second
    if cur_secs < LAST30M_PRIME_START_SECS:
        return "PRE_WINDOW"
    if cur_secs < LAST30M_PRIME_END_SECS:
        return "PRIME"
    if cur_secs < LAST30M_HARD_CUTOFF_SECS:
        return "PAST_PRIME"
    return "PAST_CUTOFF"


def evaluate_strategy_h_gates(
    *,
    net_gex: float,
    day_chg: float,
    spot: float,
    call_wall: float,
    put_wall: float,
    vix: float,
    vix1d: float,
    require_gex_alignment: bool = True,
    require_day_direction: bool = True,
    require_wall_intact: bool = True,
    require_contango: bool = False,
) -> dict[str, Any]:
    """Single-source-of-truth Strategy H structural gate evaluator shared by Live, Historical, and Simulated engines."""
    pos_gex = net_gex > 0.0
    flat_gex = net_gex == 0.0
    is_contango = vix1d < vix

    if require_gex_alignment:
        bias_right = "C" if pos_gex else "P"
    else:
        if day_chg > 0.0:
            bias_right = "C"
        elif day_chg < 0.0:
            bias_right = "P"
        else:
            bias_right = "C" if pos_gex else "P"

    bias_strategy: Last30mSpreadStrategy = "BEAR_CALL_SPREAD" if bias_right == "C" else "BULL_PUT_SPREAD"
    active_wall_name: Literal["CALL_WALL", "PUT_WALL"] = "CALL_WALL" if bias_right == "C" else "PUT_WALL"
    active_wall_level = call_wall if bias_right == "C" else put_wall
    active_wall_dist = round(call_wall - spot, 2) if bias_right == "C" else round(spot - put_wall, 2)
    active_wall_intact = (not flat_gex if require_gex_alignment else True) and (active_wall_dist >= 0.0)

    gex_ok = (not flat_gex) or (not require_gex_alignment)
    if require_day_direction:
        if require_gex_alignment:
            day_dir_ok = (not flat_gex) and ((day_chg > 0.0) if bias_right == "C" else (day_chg < 0.0))
        else:
            day_dir_ok = (day_chg > 0.0) if bias_right == "C" else (day_chg < 0.0)
    else:
        day_dir_ok = True

    wall_ok = active_wall_intact or (not require_wall_intact)
    contango_ok = is_contango or (not require_contango)
    structural_ok = gex_ok and day_dir_ok and wall_ok and contango_ok

    return {
        "pos_gex": pos_gex,
        "flat_gex": flat_gex,
        "is_contango": is_contango,
        "bias_right": bias_right,
        "bias_strategy": bias_strategy,
        "active_wall_name": active_wall_name,
        "active_wall_level": active_wall_level,
        "active_wall_dist": active_wall_dist,
        "active_wall_intact": active_wall_intact,
        "gex_ok": gex_ok,
        "day_dir_ok": day_dir_ok,
        "wall_ok": wall_ok,
        "contango_ok": contango_ok,
        "structural_ok": structural_ok,
    }

# Compact in-memory cache of per-day last-35m slices: (ticker, date_str) -> compact day dict
_DAY_CACHE: dict[tuple[str, str, float], dict[str, Any]] = {}
_DAY_CACHE_LOCK = threading.Lock()


def _parse_cst_mins(hhmm: str) -> int:
    parts = hhmm.strip().split(":")
    if len(parts) != 2:
        return 870
    try:
        h, m = int(parts[0]), int(parts[1])
        return max(510, min(899, h * 60 + m))
    except ValueError:
        return 870


def _fmt_gex(val: float) -> str:
    sign = "+" if val >= 0 else "-"
    av = abs(val)
    if av >= 1_000_000_000:
        return f"{sign}${av / 1_000_000_000:.2f}B"
    if av >= 1_000_000:
        return f"{sign}${av / 1_000_000:.1f}M"
    return f"{sign}${av / 1_000:.0f}K"


def read_recorded_day_open(ticker: str, session_date: str, live_ticks_dir: Path) -> Optional[float]:
    """Read the earliest recorded live tick spot for a session date as a mid-day restart fallback."""
    t_file = live_ticks_dir / f"{ticker.upper()}_{session_date}_ticks.jsonl"
    if not t_file.exists():
        return None
    try:
        with t_file.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                obj = json.loads(line)
                sp = float(obj.get("spot", 0.0))
                if math.isfinite(sp) and sp > 0.0:
                    return round(sp, 2)
    except Exception:
        return None
    return None


def compute_last30m_settled_pnl(
    cand: Last30mSpreadCandidate,
    settle_spot: float,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> float:
    """Compute exact 15:00 CST European cash-settled P&L (Limit Credit basis, 1 contract)."""
    if cand.right == "P":
        payout = max(0.0, cand.short_strike - settle_spot) - max(0.0, cand.long_strike - settle_spot)
    else:
        payout = max(0.0, settle_spot - cand.short_strike) - max(0.0, settle_spot - cand.long_strike)
    payout = round(max(0.0, payout), 2)
    return round((cand.credit_limit - payout) * 100.0 - 2.0 * fee_per_leg, 2)


def format_last30m_alert_event(live_res: Last30mLiveResponse) -> AlertEvent:
    """Build a strict 10-Wide Strategy H AlertEvent (Gmail/Discord/Telegram/SQLite) enforcing the 14:35:00 CST hard cutoff."""
    rec = live_res.recommendation
    if rec is None:
        raise ValueError("format_last30m_alert_event requires an actionable recommendation")
    if abs(rec.wing_width - LAST30M_STRICT_WING_WIDTH) > 1e-6:
        raise ValueError(f"Last 30 Mins alerts require strictly 10-Wide spreads (got {rec.wing_width}).")
    if not (LAST30M_STRICT_DELTA_MIN <= abs(rec.short_delta) <= LAST30M_STRICT_DELTA_MAX):
        raise ValueError(
            f"Last 30 Mins alerts require strictly 25–35Δ short strike (got {abs(rec.short_delta):.3f})."
        )
    if live_res.net_gex == 0.0 or not live_res.active_wall_intact:
        raise ValueError("Last 30 Mins alerts require non-zero GEX alignment and an intact active wall.")

    ts_utc = datetime.fromisoformat(live_res.timestamp.replace("Z", "+00:00"))
    if ts_utc.tzinfo is None:
        ts_utc = ts_utc.replace(tzinfo=timezone.utc)
    dt_cst = ts_utc.astimezone(CENTRAL_TZ)
    phase = get_last30m_window_phase(dt_cst)
    if phase != "PRIME":
        raise ValueError(
            f"Blocked Last 30 Mins alert at {dt_cst.strftime('%H:%M:%S CST')} (phase={phase}; prime 14:30–14:32 CST, hard cutoff 14:35:00 CST)."
        )

    strat_lbl = "BEAR CALL SPREAD" if rec.strategy == "BEAR_CALL_SPREAD" else "BULL PUT SPREAD"
    sk_lbl = f"{int(rec.short_strike)}" if float(rec.short_strike).is_integer() else f"{rec.short_strike:.1f}"
    lk_lbl = f"{int(rec.long_strike)}" if float(rec.long_strike).is_integer() else f"{rec.long_strike:.1f}"
    primary_label = f"{sk_lbl}/{lk_lbl}{rec.right} (10-Wide)"
    window_tag = "14:30–14:32 CST"
    window_detail = "PRIME (14:30–14:32 CST • Hard Cutoff 14:35)"
    title = f"LAST 30 MINS ({window_tag}) • {strat_lbl} {sk_lbl}/{lk_lbl}{rec.right} (10-Wide)"

    details: dict[str, str | float | int] = {
        "source_tag": "LAST_30_MINS",
        "session_date": live_res.session_date,
        "triggered_cst": live_res.time_cst,
        "entry_window": window_detail,
        "primary_10w": primary_label,
        "short_delta": f"{abs(rec.short_delta):.2f}Δ (25–35Δ)",
        "credit_10w": f"${rec.credit_limit:.2f} Lim / ${rec.credit_natural:.2f} Nat",
        "max_risk_10w": f"${rec.max_risk_contract:.0f}",
        "exit_rule": "Hold to 15:00 CST Cash Settlement",
        "spot_price": round(live_res.spot, 2),
        "day_move": f"{live_res.day_change_pts:+.1f} pts",
        "net_gex": _fmt_gex(live_res.net_gex),
        "wall_buffer": f"{rec.wall_level:.1f} (+{rec.wall_distance_pts:.1f} pts)",
    }

    message = (
        f"10-Wide Strategy H ({window_tag}): {rec.order_ticket_text}. "
        f"|Δ|={abs(rec.short_delta):.2f}, SPX {live_res.spot:.2f} ({live_res.day_change_pts:+.1f}p), "
        f"GEX {_fmt_gex(live_res.net_gex)}, Wall {rec.wall_level:.1f} intact (+{rec.wall_distance_pts:.1f}p)."
    )

    return AlertEvent(
        timestamp=live_res.timestamp,
        ticker=live_res.ticker,
        event_type="NEW_TICKET",
        strategy=rec.strategy,
        title=title,
        message=message,
        details=details,
    )


def _compute_gex_fast(
    raw_rows: list[tuple[float, str, float, float, float, float, float, float]],
    spot: float,
) -> tuple[float, float, float, float, float]:
    """Fast pure-Python exact equivalent of compute_gex_metrics -> (net_gex, call_wall, put_wall, gamma_flip, em)."""
    if not raw_rows or spot <= 0.0:
        return 0.0, spot, spot, spot, 0.0
    scale = 100.0 * (spot * spot) * 0.01
    call_mid: dict[float, list[float]] = {}
    put_mid: dict[float, list[float]] = {}
    strike_net: dict[float, float] = {}
    strike_call: dict[float, float] = {}
    strike_put: dict[float, float] = {}
    total_gex = 0.0

    for k, r, bid, ask, mid, _delta, gamma, oi in raw_rows:
        cmid = mid if mid > 0.0 else 0.5 * (bid + ask)
        g = gamma if math.isfinite(gamma) else 0.0
        o = oi if math.isfinite(oi) else 0.0
        if r == "C":
            cg = g * o * scale
            strike_call[k] = strike_call.get(k, 0.0) + cg
            strike_net[k] = strike_net.get(k, 0.0) + cg
            total_gex += cg
            if cmid > 0.0:
                call_mid.setdefault(k, []).append(cmid)
        else:
            pg = -g * o * scale
            strike_put[k] = strike_put.get(k, 0.0) + pg
            strike_net[k] = strike_net.get(k, 0.0) + pg
            total_gex += pg
            if cmid > 0.0:
                put_mid.setdefault(k, []).append(cmid)

    best_d = 1e18
    em = 0.0
    for k, cm in call_mid.items():
        pm = put_mid.get(k)
        if pm:
            d = abs(k - spot)
            if d < best_d:
                best_d = d
                em = round((sum(cm) / len(cm)) + (sum(pm) / len(pm)), 2)

    pos_items = [(k, v) for k, v in strike_net.items() if v > 0.0]
    neg_items = [(k, v) for k, v in strike_net.items() if v < 0.0]
    call_wall = (
        max(pos_items, key=lambda x: x[1])[0]
        if pos_items
        else (max(strike_call.items(), key=lambda x: x[1])[0] if strike_call else spot)
    )
    put_wall = (
        min(neg_items, key=lambda x: x[1])[0]
        if neg_items
        else (min(strike_put.items(), key=lambda x: x[1])[0] if strike_put else spot)
    )

    ks = sorted(strike_net.keys())
    crossings: list[float] = []
    for idx in range(len(ks) - 1):
        s0, s1 = ks[idx], ks[idx + 1]
        g0, g1 = strike_net[s0], strike_net[s1]
        if g0 == 0.0:
            crossings.append(s0)
        elif (g0 < 0.0 < g1) or (g0 > 0.0 > g1):
            crossings.append(s0 + (-g0 / (g1 - g0)) * (s1 - s0))
    if crossings:
        gamma_flip = min(crossings, key=lambda lv: abs(lv - spot))
    else:
        gamma_flip = min(ks, key=lambda k: (abs(strike_net[k]), abs(k - spot))) if ks else spot

    return round(total_gex, 2), round(call_wall, 2), round(put_wall, 2), round(gamma_flip, 2), em


def pick_last30m_credit_spread(
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    *,
    right: str,
    spot: float,
    expiration: str,
    ticker: str,
    wall_level: float,
    wing_width: float = 10.0,
    delta_min: float = 0.25,
    delta_max: float = 0.35,
    min_credit: float = DEFAULT_MIN_CREDIT,
    anchor_to_wall: bool = False,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> Optional[Last30mSpreadCandidate]:
    """Select an OTM Bear Call ('C') or Bull Put ('P') credit spread in the target delta band."""
    by_k = z_chain.get(right)
    if not by_k:
        return None
    target_d = 0.5 * (delta_min + delta_max)
    best: Optional[tuple[float, Last30mSpreadCandidate]] = None

    for sk, (sb, sa, sm, sd) in by_k.items():
        if sb < 0.10 or sa < sb or sm <= 0.0:
            continue
        if (right == "P" and sk >= spot) or (right == "C" and sk <= spot):
            continue
        if anchor_to_wall:
            if right == "P" and sk > wall_level:
                continue
            if right == "C" and sk < wall_level:
                continue
        ad = abs(sd)
        if not (delta_min <= ad <= delta_max):
            continue
        lk = round(sk - wing_width, 2) if right == "P" else round(sk + wing_width, 2)
        long_leg = by_k.get(lk)
        if long_leg is None:
            continue
        lb, la, lm, _ = long_leg
        if la < lb or lm < 0.0:
            continue
        credit_mid = round(sm - lm, 2)
        if credit_mid < min_credit or credit_mid >= wing_width * 0.80:
            continue

        sp_cost = max(0.05, sa - sb) + max(0.05, la - lb)
        credit_lim = round(max(0.05, credit_mid - 0.25 * sp_cost), 2)
        credit_nat = round(max(0.0, sb - la), 2)

        fees = round(2.0 * fee_per_leg, 2)
        net_credit_contract = round(credit_lim * 100.0 - fees, 2)
        max_risk_contract = round(max(1.0, (wing_width - credit_lim) * 100.0 + fees), 2)
        ror_pct = round((net_credit_contract / max_risk_contract) * 100.0, 1)
        breakeven = round(sk + credit_lim, 2) if right == "C" else round(sk - credit_lim, 2)
        dist_short = round(sk - spot, 2) if right == "C" else round(spot - sk, 2)
        wall_dist = round(wall_level - spot, 2) if right == "C" else round(spot - wall_level, 2)
        strategy: Last30mSpreadStrategy = "BEAR_CALL_SPREAD" if right == "C" else "BULL_PUT_SPREAD"
        sk_lbl = f"{int(sk)}" if float(sk).is_integer() else f"{sk:.1f}"
        lk_lbl = f"{int(lk)}" if float(lk).is_integer() else f"{lk:.1f}"
        order_text = (
            f"SELL TO OPEN 1x {ticker.upper()} {expiration} {sk_lbl}{right} / "
            f"BUY TO OPEN 1x {lk_lbl}{right} @ ${credit_lim:.2f} Limit Credit "
            f"(Nat ${credit_nat:.2f}) • Hold to 15:00 CST Cash Settle"
        )

        score = abs(sk - wall_level) if anchor_to_wall else abs(ad - target_d)
        cand = Last30mSpreadCandidate(
            strategy=strategy,
            right="C" if right == "C" else "P",
            expiration=expiration,
            short_strike=round(sk, 2),
            long_strike=round(lk, 2),
            wing_width=round(wing_width, 2),
            short_delta=round(sd, 3),
            short_bid=round(sb, 2),
            short_ask=round(sa, 2),
            short_mid=round(sm, 2),
            long_bid=round(lb, 2),
            long_ask=round(la, 2),
            long_mid=round(lm, 2),
            credit_mid=credit_mid,
            credit_limit=credit_lim,
            credit_natural=credit_nat,
            net_credit_contract=net_credit_contract,
            max_risk_contract=max_risk_contract,
            return_on_risk_pct=ror_pct,
            breakeven=breakeven,
            distance_to_short_pts=dist_short,
            wall_level=round(wall_level, 2),
            wall_distance_pts=wall_dist,
            order_ticket_text=order_text,
        )
        if best is None or score < best[0]:
            best = (score, cand)
    return best[1] if best is not None else None


def _extract_0dte_chain_dict(chain_df: pl.DataFrame) -> tuple[str, dict[str, dict[float, tuple[float, float, float, float]]]]:
    """Extract nearest-expiration (0DTE) option map {right: {strike: (bid, ask, mid, delta)}}."""
    if chain_df.is_empty():
        return "", {"C": {}, "P": {}}
    min_exp = str(chain_df.select(pl.col("expiration").min()).item())
    zero_df = chain_df.filter(pl.col("expiration") == min_exp)
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]] = {"C": {}, "P": {}}
    for row in zero_df.select(["strike", "right", "bid", "ask", "mid", "delta"]).iter_rows():
        k, r_raw, bid, ask, mid, delta = row
        r = str(r_raw).upper()[:1]
        if r not in ("C", "P"):
            continue
        kf = round(float(k), 2)
        bf = float(bid) if (bid is not None and math.isfinite(bid)) else 0.0
        af = float(ask) if (ask is not None and math.isfinite(ask)) else 0.0
        mf = float(mid) if (mid is not None and math.isfinite(mid) and mid > 0.0) else 0.5 * (bf + af)
        df_ = float(delta) if (delta is not None and math.isfinite(delta)) else 0.0
        z_chain[r][kf] = (bf, af, mf, df_)
    return min_exp, z_chain


def _load_fallback_snapshot(
    ticker: str,
    live_ticks_dir: Path,
    cache_dir: Path,
    entry_mins: int = 870,
) -> Optional[dict[str, Any]]:
    """Load the latest available session's 14:30 CST (or latest) snapshot when live feed is idle."""
    t_upper = ticker.upper()

    # 1. Check recorded live ticks first (most recent date)
    if live_ticks_dir.exists():
        rec_dates = sorted(
            (
                p.name[len(t_upper) + 1 : -len("_chains.jsonl")]
                for p in live_ticks_dir.glob(f"{t_upper}_*_chains.jsonl")
                if len(p.name) > len(t_upper) + len("__chains.jsonl")
            ),
            reverse=True,
        )
        for d_str in rec_dates[:3]:
            t_file = live_ticks_dir / f"{t_upper}_{d_str}_ticks.jsonl"
            c_file = live_ticks_dir / f"{t_upper}_{d_str}_chains.jsonl"
            if not (t_file.exists() and c_file.exists()):
                continue
            tick_by_min: dict[int, tuple[float, float, float]] = {}
            day_open: Optional[float] = None
            with t_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        sp = float(obj["spot"])
                        if day_open is None and sp > 0:
                            day_open = sp
                        m_ep = (int(obj["epoch"]) // 60) * 60
                        tick_by_min[m_ep] = (sp, float(obj["vix"]), float(obj["vix1d"]))
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue
            if not tick_by_min or day_open is None:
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
                        # Prefer closest minute to entry_mins (14:30 CST), else latest minute of day
                        dist = abs(mins - entry_mins)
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
                    "day_open": day_open,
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

    # 2. Fallback to latest ThetaData 1m cache day
    if cache_dir.exists():
        cache_dates = sorted(
            (
                p.name.split("_")[1]
                for p in cache_dir.glob(f"{t_upper}_*_1m")
                if (p / "bars.parquet").exists() and (p / "chains.parquet").exists()
            ),
            reverse=True,
        )
        for d_str in cache_dates[:3]:
            day_data = _load_cached_day_last35m(t_upper, d_str, cache_dir)
            if day_data is None or not day_data["snaps"]:
                continue
            snap = min(day_data["snaps"], key=lambda s: abs(s["mins"] - entry_mins))
            return {
                "source": "THETADATA_CACHE",
                "session_date": d_str,
                "ts_utc": datetime.fromtimestamp(snap["ep"], tz=timezone.utc),
                "spot": snap["spot"],
                "day_open": day_data["day_open"],
                "vix": snap["vix"],
                "vix1d": snap["vix1d"],
                "net_gex": snap["net_gex"],
                "call_wall": snap["cw"],
                "put_wall": snap["pw"],
                "gamma_flip": snap["gf"],
                "expected_move": snap["em"],
                "expiration": day_data["min_exp"],
                "z_chain": snap["z_chain"],
            }

    return None


def evaluate_last30m_live(
    *,
    ticker: str,
    latest_snapshot: Optional[RawMarketSnapshot],
    day_open_override: Optional[float],
    live_ticks_dir: Path,
    cache_dir: Path,
    wing_width: float = LAST30M_STRICT_WING_WIDTH,
    delta_min: float = LAST30M_STRICT_DELTA_MIN,
    delta_max: float = LAST30M_STRICT_DELTA_MAX,
    entry_time_cst: str = LAST30M_STRICT_ENTRY_TIME_CST,
    require_gex_alignment: bool = True,
    require_day_direction: bool = True,
    require_wall_intact: bool = True,
    require_contango: bool = False,
    anchor_to_wall: bool = False,
    include_alt_width: bool = False,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> Last30mLiveResponse:
    """Evaluate live 14:30 CST GEX Wall-Intact readiness gates and build exact credit spread ticket."""
    t_upper = ticker.strip().upper() or "SPX"
    entry_mins = _parse_cst_mins(entry_time_cst)

    source: Last30mDataSource = "EMPTY"
    session_date = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
    ts_utc = datetime.now(timezone.utc)
    spot = day_open = vix = vix1d = 0.0
    net_gex = call_wall = put_wall = gamma_flip = expected_move = 0.0
    expiration = ""
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]] = {"C": {}, "P": {}}

    if latest_snapshot is not None and not latest_snapshot.chain.is_empty() and latest_snapshot.spot > 0:
        source = "LIVE_FEED"
        ts_utc = (
            latest_snapshot.timestamp.replace(tzinfo=timezone.utc)
            if latest_snapshot.timestamp.tzinfo is None
            else latest_snapshot.timestamp.astimezone(timezone.utc)
        )
        session_date = ts_utc.astimezone(CENTRAL_TZ).date().isoformat()
        spot = float(latest_snapshot.spot)
        day_open = float(day_open_override) if (day_open_override and day_open_override > 0) else spot
        vix = float(latest_snapshot.vix)
        vix1d = float(latest_snapshot.vix1d)
        gex = compute_gex_metrics(latest_snapshot.chain, spot, profile_window=1)
        net_gex = gex.net_gex
        call_wall = gex.call_wall
        put_wall = gex.put_wall
        gamma_flip = gex.gamma_flip
        expected_move = gex.expected_move
        expiration, z_chain = _extract_0dte_chain_dict(latest_snapshot.chain)
    else:
        fb = _load_fallback_snapshot(t_upper, live_ticks_dir, cache_dir, entry_mins=entry_mins)
        if fb is not None:
            source = fb["source"]
            session_date = fb["session_date"]
            ts_utc = fb["ts_utc"]
            spot = fb["spot"]
            day_open = fb["day_open"]
            vix = fb["vix"]
            vix1d = fb["vix1d"]
            net_gex = fb["net_gex"]
            call_wall = fb["call_wall"]
            put_wall = fb["put_wall"]
            gamma_flip = fb["gamma_flip"]
            expected_move = fb["expected_move"]
            expiration = fb["expiration"]
            z_chain = fb["z_chain"]

    if source == "EMPTY":
        return Last30mLiveResponse(
            ticker=t_upper,
            timestamp=ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            time_cst=ts_utc.astimezone(CENTRAL_TZ).strftime("%H:%M:%S CST"),
            session_date=session_date,
            source="EMPTY",
            readiness="NO_DATA",
            headline="Awaiting Market Chain Data",
            subheadline="Connect live feed or cache SPX 1m ThetaData sessions to evaluate Last 30 Mins setups.",
            entry_time_cst=entry_time_cst,
            spot=0.0,
            day_open=0.0,
            day_change_pts=0.0,
            day_change_pct=0.0,
            net_gex=0.0,
            call_wall=0.0,
            put_wall=0.0,
            gamma_flip=0.0,
            expected_move=0.0,
            vix=0.0,
            vix1d=0.0,
            is_contango=False,
        )

    dt_cst = ts_utc.astimezone(CENTRAL_TZ)
    cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second
    entry_start_secs = entry_mins * 60
    # Strictly align Live entry window with Historical 14:30:00–14:32:59 CST (and never allow >= 14:35:00 CST)
    window_end_secs = min(entry_start_secs + 180, LAST30M_HARD_CUTOFF_SECS)
    if cur_secs < entry_start_secs:
        minutes_to_entry = max(1, math.ceil((entry_start_secs - cur_secs) / 60))
    else:
        minutes_to_entry = -((cur_secs - entry_start_secs) // 60)

    day_chg = round(spot - day_open, 2)
    day_chg_pct = round((day_chg / day_open) * 100.0, 2) if day_open > 0 else 0.0

    sg = evaluate_strategy_h_gates(
        net_gex=net_gex,
        day_chg=day_chg,
        spot=spot,
        call_wall=call_wall,
        put_wall=put_wall,
        vix=vix,
        vix1d=vix1d,
        require_gex_alignment=require_gex_alignment,
        require_day_direction=require_day_direction,
        require_wall_intact=require_wall_intact,
        require_contango=require_contango,
    )
    pos_gex = sg["pos_gex"]
    flat_gex = sg["flat_gex"]
    is_contango = sg["is_contango"]
    bias_right = sg["bias_right"]
    bias_strategy = sg["bias_strategy"]
    active_wall_name = sg["active_wall_name"]
    active_wall_level = sg["active_wall_level"]
    active_wall_dist = sg["active_wall_dist"]
    active_wall_intact = sg["active_wall_intact"]

    # Gate 1: Clock Window (Strict Prime 14:30:00–14:32:59 CST; blocked at 14:33:00+ and hard-locked at 14:35:00+)
    in_entry_window = entry_start_secs <= cur_secs < window_end_secs
    if in_entry_window:
        g_clock = Last30mGateItem(
            key="clock",
            label="Entry Window",
            status="PASS",
            value=f"{dt_cst.strftime('%H:%M:%S CST')} • PRIME",
            detail="Inside strict 14:30–14:32 CST execution window (hard cutoff 14:35:00 CST).",
        )
    elif cur_secs < entry_start_secs:
        g_clock = Last30mGateItem(
            key="clock",
            label="Entry Window",
            status="WAIT",
            value=f"T-{minutes_to_entry}m ({dt_cst.strftime('%H:%M CST')})",
            detail="Entry window 14:30–14:32 CST • Hard cutoff 14:35:00 CST • Hold to 15:00 CST cash settlement.",
        )
    elif cur_secs < LAST30M_HARD_CUTOFF_SECS:
        g_clock = Last30mGateItem(
            key="clock",
            label="Entry Window",
            status="FAIL",
            value=f"{dt_cst.strftime('%H:%M:%S CST')} • CLOSED",
            detail="Past 14:30–14:32 CST prime window (hard cutoff 14:35:00 CST) — alerts locked for parity with Historical.",
        )
    else:
        g_clock = Last30mGateItem(
            key="clock",
            label="Entry Window",
            status="FAIL",
            value=f"{dt_cst.strftime('%H:%M:%S CST')} • LOCKED",
            detail="Hard cutoff 14:35:00 CST reached — zero alerts allowed after 14:35 CST.",
        )

    # Gate 2: Dealer GEX Regime (fail-closed if flat $0 GEX under Strategy H)
    gex_ok = sg["gex_ok"]
    g_gex = Last30mGateItem(
        key="gex",
        label="Dealer GEX Regime",
        status="PASS" if gex_ok else "FAIL",
        value="FLAT ($0)" if flat_gex else f"{'POS GEX' if pos_gex else 'NEG GEX'} ({_fmt_gex(net_gex)})",
        detail=(
            "Net GEX is flat ($0) — Strategy H requires non-zero POS or NEG GEX alignment."
            if flat_gex
            else (
                "Positive Gamma favors Bear Call Spread fade into close."
                if pos_gex
                else "Negative Gamma favors Bull Put Spread short-cover bounce into close."
            )
        ),
    )

    # Gate 3: Day Direction Confirmation
    day_dir_ok = sg["day_dir_ok"]
    g_day = Last30mGateItem(
        key="day_direction",
        label="EOD Mean-Reversion Confirm",
        status="PASS" if day_dir_ok else "FAIL",
        value=f"{day_chg:+.1f} pts ({day_chg_pct:+.2f}%)",
        detail=(
            "Net GEX is flat ($0) — cannot confirm directional alignment."
            if flat_gex and require_gex_alignment
            else "Up Day confirms POS_GEX Bear Call fade (historically 58.6% red close)."
            if (bias_right == "C" and day_dir_ok)
            else "Down Day confirms NEG_GEX Bull Put bounce (historically 59.1% green close)."
            if (bias_right == "P" and day_dir_ok)
            else f"GEX ({'POS' if pos_gex else 'NEG'}) disagrees with day move ({day_chg:+.1f} pts) — Strategy H stands down."
        ),
    )

    # Gate 4: Wall Intact Gate
    wall_ok = sg["wall_ok"]
    wall_lbl = "Call Wall" if bias_right == "C" else "Put Wall"
    g_wall = Last30mGateItem(
        key="wall_intact",
        label=f"{wall_lbl} Intact",
        status="PASS" if wall_ok else "FAIL",
        value=f"{active_wall_level:.1f} ({active_wall_dist:+.1f} pts)",
        detail=(
            f"Spot ({spot:.2f}) has NOT breached {wall_lbl} ({active_wall_level:.1f}) — {active_wall_dist:.1f} pts buffer."
            if active_wall_intact
            else f"BROKEN WALL: Spot ({spot:.2f}) already breached {wall_lbl} ({active_wall_level:.1f}) — high tail-acceleration risk."
        ),
    )

    # Gate 5: Optional Contango Filter
    contango_ok = sg["contango_ok"]
    g_vol = Last30mGateItem(
        key="volatility",
        label="Volatility Term Structure",
        status="PASS" if contango_ok else "FAIL",
        value=f"VIX1D {vix1d:.2f} vs VIX {vix:.2f}",
        detail=(
            "Contango (VIX1D < VIX) — optimal late-day credit regime (9/9 green quarters)."
            if is_contango
            else (
                "Backwardation (VIX1D ≥ VIX) — blocked by Contango filter."
                if require_contango
                else "Backwardation (VIX1D ≥ VIX) — advisory only (Contango filter off)."
            )
        ),
    )

    # Build primary spread candidate (strictly 10-Wide by default; optional alt width only if explicitly requested)
    primary_cand = pick_last30m_credit_spread(
        z_chain,
        right=bias_right,
        spot=spot,
        expiration=expiration,
        ticker=t_upper,
        wall_level=active_wall_level,
        wing_width=wing_width,
        delta_min=delta_min,
        delta_max=delta_max,
        anchor_to_wall=anchor_to_wall,
        fee_per_leg=fee_per_leg,
    )
    alt_cand: Optional[Last30mSpreadCandidate] = None
    if include_alt_width:
        alt_width = 5.0 if wing_width >= 10.0 else 10.0
        alt_cand = pick_last30m_credit_spread(
            z_chain,
            right=bias_right,
            spot=spot,
            expiration=expiration,
            ticker=t_upper,
            wall_level=active_wall_level,
            wing_width=alt_width,
            delta_min=delta_min,
            delta_max=delta_max,
            anchor_to_wall=anchor_to_wall,
            fee_per_leg=fee_per_leg,
        )

    spread_ok = primary_cand is not None
    g_spread = Last30mGateItem(
        key="spread",
        label=f"{int(wing_width)}-Wide {int(delta_min*100)}–{int(delta_max*100)}Δ Credit",
        status="PASS" if spread_ok else "FAIL",
        value=(
            f"${primary_cand.credit_limit:.2f} Lim / ${primary_cand.credit_natural:.2f} Nat"
            if primary_cand is not None
            else "No liquid spread"
        ),
        detail=(
            f"{primary_cand.short_strike:.0f}/{primary_cand.long_strike:.0f}{primary_cand.right} "
            f"(Δ {abs(primary_cand.short_delta):.2f}, RoR {primary_cand.return_on_risk_pct:.1f}%)"
            if primary_cand is not None
            else f"No liquid {int(wing_width)}-wide {bias_right} spread found in {int(delta_min*100)}–{int(delta_max*100)}Δ band."
        ),
    )

    gates = [g_clock, g_gex, g_day, g_wall, g_vol, g_spread]
    setup_valid = gex_ok and day_dir_ok and wall_ok and contango_ok and spread_ok

    readiness: Last30mReadinessState
    if not setup_valid:
        readiness = "STAND_DOWN"
        reasons = [g.label for g in (g_gex, g_day, g_wall, g_vol, g_spread) if g.status == "FAIL"]
        headline = "STAND DOWN — No Qualified Setup"
        subheadline = f"Blocked by: {', '.join(reasons)}."
    elif in_entry_window:
        readiness = "ACTIONABLE"
        strat_label = "BEAR CALL SPREAD" if bias_right == "C" else "BULL PUT SPREAD"
        headline = f"ACTIONABLE — Sell {strat_label}"
        subheadline = (
            "All Strategy H gates aligned in 14:30–14:32 CST entry window (hard cutoff 14:35:00 CST). Hold to 15:00 CST cash settlement."
        )
    elif cur_secs < entry_start_secs:
        readiness = "READY_BEFORE_WINDOW"
        strat_label = "Bear Call Spread" if bias_right == "C" else "Bull Put Spread"
        headline = f"ARMED FOR 14:30–14:32 CST — {strat_label}"
        subheadline = (
            f"All structural gates currently PASS (T-{minutes_to_entry}m). Monitor {wall_lbl} ({active_wall_level:.1f}) for 14:30–14:32 CST entry (hard cutoff 14:35:00 CST)."
        )
    else:
        readiness = "POST_WINDOW"
        headline = (
            "POST-CUTOFF (14:35 CST) — Alerts Locked"
            if cur_secs >= LAST30M_HARD_CUTOFF_SECS
            else "POST-WINDOW (14:30–14:32 CST Closed) — Alerts Locked"
        )
        subheadline = (
            f"Snapshot at {dt_cst.strftime('%H:%M:%S CST')} is at or past the 14:35:00 CST hard cutoff — no alerts will trigger."
            if cur_secs >= LAST30M_HARD_CUTOFF_SECS
            else f"Snapshot at {dt_cst.strftime('%H:%M:%S CST')} is past the 14:30–14:32 CST entry window (hard cutoff 14:35:00 CST) — no alerts will trigger."
        )

    return Last30mLiveResponse(
        ticker=t_upper,
        timestamp=ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        time_cst=dt_cst.strftime("%H:%M:%S CST"),
        session_date=session_date,
        source=source,
        readiness=readiness,
        headline=headline,
        subheadline=subheadline,
        entry_time_cst=entry_time_cst,
        minutes_to_entry=minutes_to_entry,
        spot=round(spot, 2),
        day_open=round(day_open, 2),
        day_change_pts=day_chg,
        day_change_pct=day_chg_pct,
        net_gex=round(net_gex, 2),
        call_wall=round(call_wall, 2),
        put_wall=round(put_wall, 2),
        gamma_flip=round(gamma_flip, 2),
        expected_move=round(expected_move, 2),
        vix=round(vix, 2),
        vix1d=round(vix1d, 2),
        is_contango=is_contango,
        active_wall_name=active_wall_name,
        active_wall_level=round(active_wall_level, 2),
        active_wall_distance_pts=active_wall_dist,
        active_wall_intact=active_wall_intact,
        bias_strategy=bias_strategy,
        gates=gates,
        recommendation=primary_cand,
        alt_width_recommendation=alt_cand,
    )


def _load_cached_day_last35m(
    ticker: str,
    date_str: str,
    cache_dir: Path,
) -> Optional[dict[str, Any]]:
    """Load & compactly cache a single cached 1m session's 14:25..15:00 CST bars, GEX, and 0DTE chains."""
    day_dir = cache_dir / f"{ticker}_{date_str}_1m"
    bars_path = day_dir / "bars.parquet"
    chains_path = day_dir / "chains.parquet"
    if not (bars_path.exists() and chains_path.exists()):
        return None

    mtime = chains_path.stat().st_mtime
    cache_key = (ticker, date_str, mtime)
    with _DAY_CACHE_LOCK:
        cached = _DAY_CACHE.get(cache_key)
        if cached is not None:
            return cached

    bars_df = pl.read_parquet(bars_path).sort("bar_epoch")
    if bars_df.is_empty() or bars_df.height < 60:
        return None

    raw_bars = list(bars_df.iter_rows(named=True))
    day_open = float(raw_bars[0]["open"])
    max_bar_ep = int(raw_bars[-1]["bar_epoch"])
    cutoff_ep = max_bar_ep - 55 * 60

    # Lazy scan with predicate pushdown reads ONLY the last 55m of chains (~10x faster)
    late_chains = (
        pl.scan_parquet(chains_path)
        .filter(pl.col("bar_epoch") >= cutoff_ep)
        .select(["bar_epoch", "expiration", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "open_interest"])
        .collect()
    )
    if late_chains.is_empty():
        return None

    min_exp = str(late_chains.select(pl.col("expiration").min()).item())
    all_chain_by_ep: dict[int, list[tuple[float, str, float, float, float, float, float, float]]] = defaultdict(list)
    zero_dte_by_ep: dict[int, dict[str, dict[float, tuple[float, float, float, float]]]] = {}

    for row in late_chains.iter_rows():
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
        all_chain_by_ep[ep].append((kf, r, bf, af, mf, df_, gf, oif))
        if str(exp) == min_exp:
            bucket = zero_dte_by_ep.get(ep)
            if bucket is None:
                bucket = {"P": {}, "C": {}}
                zero_dte_by_ep[ep] = bucket
            bucket[r][kf] = (bf, af, mf, df_)

    if not all_chain_by_ep:
        return None

    vix_by_ep = {
        int(r["bar_epoch"]): (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2))
        for r in raw_bars
    }
    max_chain_ep = max(all_chain_by_ep.keys())
    has_close_aligned = any((int(r["bar_epoch"]) + 60) in all_chain_by_ep for r in raw_bars[-40:])

    last_chain_ep = -1
    snaps: list[dict[str, Any]] = []
    for r in raw_bars:
        ep = int(r["bar_epoch"])
        if has_close_aligned:
            close_ep = ep + 60
            if close_ep > max_chain_ep:
                continue
            c_ep = close_ep if close_ep in all_chain_by_ep else last_chain_ep
            if close_ep in all_chain_by_ep:
                last_chain_ep = close_ep
            vix_v, vix1d_v = vix_by_ep.get(close_ep, (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)))
            slice_ep = close_ep
        else:
            c_ep = ep if ep in all_chain_by_ep else last_chain_ep
            if ep in all_chain_by_ep:
                last_chain_ep = ep
            vix_v, vix1d_v = round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)
            slice_ep = ep

        dt_cst = datetime.fromtimestamp(slice_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        mins = dt_cst.hour * 60 + dt_cst.minute
        if mins < 852 or c_ep not in all_chain_by_ep or c_ep not in zero_dte_by_ep:
            continue

        spot = float(r["close"])
        net_gex, cw, pw, gf, em = _compute_gex_fast(all_chain_by_ep[c_ep], spot)
        snaps.append(
            {
                "ep": slice_ep,
                "mins": mins,
                "time_cst": dt_cst.strftime("%H:%M CST"),
                "spot": spot,
                "day_chg": round(spot - day_open, 2),
                "vix": vix_v,
                "vix1d": vix1d_v,
                "net_gex": net_gex,
                "cw": cw,
                "pw": pw,
                "gf": gf,
                "em": em,
                "z_chain": zero_dte_by_ep[c_ep],
            }
        )

    if len(snaps) < 5:
        return None

    # Require full-session close (>= 14:58 CST) so half-days are cleanly excluded
    if snaps[-1]["mins"] < 898:
        return None

    result = {
        "date": date_str,
        "day_open": round(day_open, 2),
        "min_exp": min_exp,
        "settle_spot": round(float(raw_bars[-1]["close"]), 2),
        "snaps": snaps,
    }
    with _DAY_CACHE_LOCK:
        _DAY_CACHE[cache_key] = result
    return result


def _side_stats(trades: list[Last30mTradeRecord]) -> Last30mSideStats:
    n = len(trades)
    if n == 0:
        return Last30mSideStats()
    wins = sum(1 for t in trades if t.is_win)
    vals = [t.limit_pnl for t in trades]
    lim_sum = sum(vals)
    nat_sum = sum(t.natural_pnl for t in trades)
    avg_cr = sum(t.credit_limit for t in trades) / n
    gp = sum(x for x in vals if x > 0)
    gl = abs(sum(x for x in vals if x < 0))
    pf = round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0)
    mean = lim_sum / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in vals) / max(1, n - 1)) if n > 1 else 0.0
    tstat = round(mean / (sd / math.sqrt(n)), 2) if sd > 0 else 0.0
    return Last30mSideStats(
        trades=n,
        wins=wins,
        win_rate_pct=round(100.0 * wins / n, 1),
        avg_credit_limit=round(avg_cr, 2),
        limit_pnl=round(lim_sum, 2),
        natural_pnl=round(nat_sum, 2),
        profit_factor=pf,
        t_stat=tstat,
    )


def run_last30m_backtest(
    req: Last30mBacktestRequest,
    cache_dir: Path,
) -> Last30mBacktestResponse:
    """Run vectorized/cached multi-year Last 30 Mins credit spread backtest across cached 1m sessions."""
    t_upper = req.ticker.strip().upper() or "SPX"
    if req.delta_min >= req.delta_max:
        raise ValueError("delta_min must be strictly less than delta_max.")

    all_dates = sorted(
        p.name.split("_")[1]
        for p in cache_dir.glob(f"{t_upper}_*_1m")
        if len(p.name.split("_")) == 3
        and (p / "bars.parquet").exists()
        and (p / "chains.parquet").exists()
    )
    if not all_dates:
        empty_summary = Last30mBacktestSummary(
            total_days_scanned=0,
            total_trades=0,
            skipped_days=0,
            wins=0,
            losses=0,
            win_rate_pct=0.0,
            avg_credit_limit=0.0,
            avg_credit_natural=0.0,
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
            bear_call=Last30mSideStats(),
            bull_put=Last30mSideStats(),
        )
        today_s = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        return Last30mBacktestResponse(
            ticker=t_upper,
            start_date=req.start_date or today_s,
            end_date=req.end_date or today_s,
            wing_width=req.wing_width,
            delta_min=req.delta_min,
            delta_max=req.delta_max,
            entry_time_cst=req.entry_time_cst,
            require_gex_alignment=req.require_gex_alignment,
            require_day_direction=req.require_day_direction,
            require_wall_intact=req.require_wall_intact,
            require_contango=req.require_contango,
            anchor_to_wall=req.anchor_to_wall,
            summary=empty_summary,
        )

    avail_start, avail_end = all_dates[0], all_dates[-1]
    start_d = (req.start_date or "").strip() or avail_start
    end_d = (req.end_date or "").strip() or avail_end
    # Validate ISO dates
    date.fromisoformat(start_d)
    date.fromisoformat(end_d)
    if start_d > end_d:
        raise ValueError("start_date must be on or before end_date.")

    target_dates = [d for d in all_dates if start_d <= d <= end_d]
    index_dir = cache_dir / ".last30m_index_v1"
    bundle_path = index_dir / f"_bundle_{t_upper}_v1.pkl"

    # Fast 1-file binary bundle hydration on cold RAM (loads ~1,200 days in ~1s after restart)
    bundle_dirty = False
    missing_dates: list[str] = []
    mtimes_by_date: dict[str, tuple[float, int, int]] = {}
    for d_str in target_dates:
        day_dir = cache_dir / f"{t_upper}_{d_str}_1m"
        bp = day_dir / "bars.parquet"
        cp = day_dir / "chains.parquet"
        if bp.exists() and cp.exists():
            cp_st = cp.stat()
            bp_mt_ns = bp.stat().st_mtime_ns
            mtimes_by_date[d_str] = (cp_st.st_mtime, bp_mt_ns, cp_st.st_mtime_ns)
            with _DAY_CACHE_LOCK:
                if (t_upper, d_str, cp_st.st_mtime) not in _DAY_CACHE:
                    missing_dates.append(d_str)

    if missing_dates and bundle_path.exists():
        try:
            b_data = pickle.loads(bundle_path.read_bytes())
            if isinstance(b_data, dict) and b_data.get("v") == 1:
                b_days: dict[str, tuple[int, int, dict[str, Any]]] = b_data.get("days") or {}
                hydrated: dict[tuple[str, str, float], dict[str, Any]] = {}
                for ds in missing_dates:
                    entry = b_days.get(ds)
                    if entry is None:
                        continue
                    b_bp_ns, b_cp_ns, payload = entry
                    cp_mt, bp_ns, cp_ns = mtimes_by_date[ds]
                    if b_bp_ns == bp_ns and b_cp_ns == cp_ns:
                        hydrated[(t_upper, ds, cp_mt)] = payload
                if hydrated:
                    with _DAY_CACHE_LOCK:
                        _DAY_CACHE.update(hydrated)
                if len(hydrated) < len(missing_dates):
                    bundle_dirty = True
            else:
                bundle_dirty = True
        except Exception:
            bundle_dirty = True
    elif missing_dates and not bundle_path.exists():
        bundle_dirty = True

    def _load_one(d_str: str) -> Optional[dict[str, Any]]:
        return _load_cached_day_last35m(t_upper, d_str, cache_dir)

    with ThreadPoolExecutor(max_workers=6) as pool:
        loaded_days = [d for d in pool.map(_load_one, target_dates) if d is not None]

    # Atomically persist/refresh 1-file binary bundle when new or modified days were built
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
                ds = str(d_obj.get("date") or "")
                if ds in mtimes_by_date:
                    _, bp_ns, cp_ns = mtimes_by_date[ds]
                    existing_days[ds] = (bp_ns, cp_ns, d_obj)
            index_dir.mkdir(parents=True, exist_ok=True)
            tmp_b = index_dir / f"._bundle_{t_upper}_{threading.get_ident()}.tmp"
            tmp_b.write_bytes(pickle.dumps({"v": 1, "days": existing_days}, protocol=pickle.HIGHEST_PROTOCOL))
            tmp_b.replace(bundle_path)
        except Exception:
            pass

    entry_mins = _parse_cst_mins(req.entry_time_cst)
    fees = round(2.0 * req.fee_per_leg, 2)

    trades: list[Last30mTradeRecord] = []
    equity_curve: list[Last30mEquityPoint] = []
    daily_lim: list[float] = []
    monthly_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})
    quarterly_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})

    cum_lim = 0.0
    cum_nat = 0.0
    peak_eq = 0.0
    max_dd = 0.0
    cur_consec_loss = 0
    max_consec_loss = 0

    for d in loaded_days:
        dt_str = d["date"]
        settle = d["settle_spot"]
        mo_key = dt_str[:7]
        yr = dt_str[:4]
        q_key = f"{yr}Q{(int(dt_str[5:7]) - 1) // 3 + 1}"
        # Touch monthly/quarterly keys so zero-trade months are tracked cleanly
        _ = monthly_map[mo_key]

        matched: Optional[tuple[dict[str, Any], Last30mSpreadCandidate]] = None
        # Hard cutoff 14:35:00 CST (875m): entries strictly inside [entry_mins, min(entry_mins+2, 874)] -> 14:30–14:32 for 14:30
        hard_cutoff_mins = LAST30M_HARD_CUTOFF_SECS // 60
        max_entry_min = min(entry_mins + 2, hard_cutoff_mins - 1)
        for s in d["snaps"]:
            if entry_mins >= hard_cutoff_mins or not (entry_mins <= s["mins"] <= max_entry_min):
                continue

            sg = evaluate_strategy_h_gates(
                net_gex=s["net_gex"],
                day_chg=s["day_chg"],
                spot=s["spot"],
                call_wall=s["cw"],
                put_wall=s["pw"],
                vix=s["vix"],
                vix1d=s["vix1d"],
                require_gex_alignment=req.require_gex_alignment,
                require_day_direction=req.require_day_direction,
                require_wall_intact=req.require_wall_intact,
                require_contango=req.require_contango,
            )
            if not sg["structural_ok"]:
                continue

            cand = pick_last30m_credit_spread(
                s["z_chain"],
                right=sg["bias_right"],
                spot=s["spot"],
                expiration=d["min_exp"],
                ticker=t_upper,
                wall_level=sg["active_wall_level"],
                wing_width=req.wing_width,
                delta_min=req.delta_min,
                delta_max=req.delta_max,
                anchor_to_wall=req.anchor_to_wall,
                fee_per_leg=req.fee_per_leg,
            )
            if cand is not None:
                matched = (s, cand)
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

        s, cand = matched
        if cand.right == "P":
            payout = max(0.0, cand.short_strike - settle) - max(0.0, cand.long_strike - settle)
        else:
            payout = max(0.0, settle - cand.short_strike) - max(0.0, settle - cand.long_strike)
        payout = round(max(0.0, payout), 2)

        lim_pnl = round((cand.credit_limit - payout) * 100.0 - fees, 2)
        nat_pnl = round((cand.credit_natural - payout) * 100.0 - fees, 2)
        is_win = lim_pnl > 0.0
        is_max_loss = payout >= (cand.wing_width - 0.01)

        cum_lim = round(cum_lim + lim_pnl, 2)
        cum_nat = round(cum_nat + nat_pnl, 2)
        peak_eq = max(peak_eq, cum_lim)
        max_dd = min(max_dd, cum_lim - peak_eq)

        if is_win:
            cur_consec_loss = 0
        else:
            cur_consec_loss += 1
            max_consec_loss = max(max_consec_loss, cur_consec_loss)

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
            Last30mTradeRecord(
                date=dt_str,
                entry_time_cst=s["time_cst"],
                strategy=cand.strategy,
                right=cand.right,
                spot_entry=round(s["spot"], 2),
                settle_spot=settle,
                day_change_pts=s["day_chg"],
                net_gex=s["net_gex"],
                wall_level=cand.wall_level,
                wall_distance_pts=cand.wall_distance_pts,
                vix=s["vix"],
                vix1d=s["vix1d"],
                short_strike=cand.short_strike,
                long_strike=cand.long_strike,
                wing_width=cand.wing_width,
                short_delta=cand.short_delta,
                credit_mid=cand.credit_mid,
                credit_limit=cand.credit_limit,
                credit_natural=cand.credit_natural,
                payout=payout,
                limit_pnl=lim_pnl,
                natural_pnl=nat_pnl,
                cumulative_limit_pnl=cum_lim,
                is_win=is_win,
                max_loss=is_max_loss,
            )
        )
        equity_curve.append(
            Last30mEquityPoint(
                date=dt_str,
                daily_limit_pnl=lim_pnl,
                cumulative_limit_pnl=cum_lim,
                cumulative_natural_pnl=cum_nat,
                strategy=cand.strategy,
                is_win=is_win,
            )
        )

    n = len(trades)
    wins = sum(1 for t in trades if t.is_win)
    losses = n - wins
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
    bc_stats = _side_stats([t for t in trades if t.right == "C"])
    bp_stats = _side_stats([t for t in trades if t.right == "P"])

    summary = Last30mBacktestSummary(
        total_days_scanned=len(loaded_days),
        total_trades=n,
        skipped_days=len(loaded_days) - n,
        wins=wins,
        losses=losses,
        win_rate_pct=round(100.0 * wins / n, 1) if n > 0 else 0.0,
        avg_credit_limit=round(sum(t.credit_limit for t in trades) / n, 2) if n > 0 else 0.0,
        avg_credit_natural=round(sum(t.credit_natural for t in trades) / n, 2) if n > 0 else 0.0,
        total_limit_pnl=round(cum_lim, 2),
        total_natural_pnl=round(cum_nat, 2),
        avg_trade_limit_pnl=round(mean_tr, 2),
        profit_factor=pf,
        max_drawdown=round(max_dd, 2),
        t_stat=t_stat,
        sharpe_ratio=sharpe,
        green_months=green_months,
        total_months=len(monthly_map),
        max_consecutive_losses=max_consec_loss,
        bear_call=bc_stats,
        bull_put=bp_stats,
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

    return Last30mBacktestResponse(
        ticker=t_upper,
        start_date=loaded_days[0]["date"] if loaded_days else start_d,
        end_date=loaded_days[-1]["date"] if loaded_days else end_d,
        available_start_date=avail_start,
        available_end_date=avail_end,
        wing_width=req.wing_width,
        delta_min=req.delta_min,
        delta_max=req.delta_max,
        entry_time_cst=req.entry_time_cst,
        require_gex_alignment=req.require_gex_alignment,
        require_day_direction=req.require_day_direction,
        require_wall_intact=req.require_wall_intact,
        require_contango=req.require_contango,
        anchor_to_wall=req.anchor_to_wall,
        summary=summary,
        quarterly=quarterly,
        monthly=monthly,
        equity_curve=equity_curve,
        trades=list(reversed(trades)),
    )


def list_last30m_simulation_dates(
    ticker: str,
    live_ticks_dir: Path,
    cache_dir: Path,
) -> list[str]:
    """Return sorted descending list of dates available for 1-minute Last 30 Mins simulation."""
    t_upper = ticker.strip().upper() or "SPX"
    dates: set[str] = set()
    if live_ticks_dir.exists():
        prefix = f"{t_upper}_"
        suffix = "_chains.jsonl"
        for p in live_ticks_dir.glob(f"{t_upper}_*_chains.jsonl"):
            if p.name.startswith(prefix) and p.name.endswith(suffix):
                d_str = p.name[len(prefix) : -len(suffix)]
                if len(d_str) == 10 and (live_ticks_dir / f"{t_upper}_{d_str}_ticks.jsonl").exists():
                    dates.add(d_str)
    if cache_dir.exists():
        for p in cache_dir.glob(f"{t_upper}_*_1m"):
            parts = p.name.split("_")
            if len(parts) == 3 and len(parts[1]) == 10 and (p / "bars.parquet").exists() and (p / "chains.parquet").exists():
                dates.add(parts[1])
    return sorted(dates, reverse=True)


def _mark_last30m_spread_debit(
    cand: Last30mSpreadCandidate,
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    spot: float,
) -> float:
    """Estimate current 2-leg debit-to-close (limit mark) for an open credit spread."""
    side = z_chain.get(cand.right)
    if side:
        sq = side.get(cand.short_strike)
        lq = side.get(cand.long_strike)
        if sq and lq:
            sb, sa, sm, _ = sq
            lb, la, lm, _ = lq
            if sa >= sb and la >= lb:
                deb_mid = max(0.0, sm - lm)
                sp_cost = max(0.05, sa - sb) + max(0.05, la - lb)
                return round(min(cand.wing_width, max(0.0, deb_mid + 0.25 * sp_cost)), 2)

    if cand.right == "P":
        intr = max(0.0, cand.short_strike - spot) - max(0.0, cand.long_strike - spot)
    else:
        intr = max(0.0, spot - cand.short_strike) - max(0.0, spot - cand.long_strike)
    return round(min(cand.wing_width, max(0.0, intr)), 2)


def simulate_last30m_day(
    req: Last30mSimRequest,
    *,
    live_ticks_dir: Path,
    cache_dir: Path,
) -> Last30mSimResponse:
    """Build full minute-by-minute Last 30 Mins Strategy H replay frames for a single trading day."""
    if req.delta_min >= req.delta_max:
        raise ValueError("delta_min must be less than delta_max.")

    t_upper = req.ticker.strip().upper() or "SPX"
    target_date = req.date.strip()
    date.fromisoformat(target_date)

    available = list_last30m_simulation_dates(t_upper, live_ticks_dir, cache_dir)
    start_mins = _parse_cst_mins(req.start_time_cst)
    entry_mins = _parse_cst_mins(req.entry_time_cst)
    hard_cutoff_mins = LAST30M_HARD_CUTOFF_SECS // 60  # 14:35 CST hard cutoff
    end_entry_mins = min(entry_mins + 2, hard_cutoff_mins - 1)
    window_end_str = f"{end_entry_mins // 60:02d}:{end_entry_mins % 60:02d}"
    fees = round(2.0 * req.fee_per_leg, 2)
    alt_width = 5.0 if req.wing_width >= 10.0 else 10.0

    source: Last30mDataSource = "EMPTY"
    min_exp = target_date
    day_open = 0.0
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
            day_open = round(float(raw_bars[0]["open"]), 2)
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
            first_spot = 0.0
            last_spot = 0.0
            with t_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        sp = float(obj["spot"])
                        if first_spot <= 0.0 and sp > 0.0:
                            first_spot = sp
                        last_spot = sp
                        m_ep = (int(obj["epoch"]) // 60) * 60
                        tick_by_min[m_ep] = (sp, float(obj["vix"]), float(obj["vix1d"]))
                    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                        continue
            day_open = round(first_spot, 2)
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

    if day_open <= 0.0:
        day_open = minute_records[0]["spot"]
    if settle_spot <= 0.0:
        settle_spot = minute_records[-1]["spot"]

    # Walk chronologically minute-by-minute, locking Strategy H credit spread & tracking live MTM P&L
    frames: list[Last30mSimFrame] = []
    entry_frame_idx: Optional[int] = None
    active_ticket: Optional[Last30mSpreadCandidate] = None
    active_alt: Optional[Last30mSpreadCandidate] = None
    entry_time_actual = ""
    entry_spot_actual = 0.0
    peak_pnl = -1e18
    trough_pnl = 1e18
    final_lim_pnl: Optional[float] = None
    final_nat_pnl: Optional[float] = None

    total_bars = len(minute_records)
    for idx, rec in enumerate(minute_records):
        cur_mins = rec["mins"]
        minutes_to_entry = entry_mins - cur_mins
        spot = rec["spot"]
        net_gex = rec["net_gex"]
        cw = rec["cw"]
        pw = rec["pw"]
        vix_v = rec["vix"]
        vix1d_v = rec["vix1d"]
        day_chg = round(spot - day_open, 2)
        day_chg_pct = round((day_chg / day_open) * 100.0, 2) if day_open > 0 else 0.0
        sg = evaluate_strategy_h_gates(
            net_gex=net_gex,
            day_chg=day_chg,
            spot=spot,
            call_wall=cw,
            put_wall=pw,
            vix=vix_v,
            vix1d=vix1d_v,
            require_gex_alignment=req.require_gex_alignment,
            require_day_direction=req.require_day_direction,
            require_wall_intact=req.require_wall_intact,
            require_contango=req.require_contango,
        )
        pos_gex = sg["pos_gex"]
        flat_gex = sg["flat_gex"]
        is_cont = sg["is_contango"]
        in_window = (entry_mins < hard_cutoff_mins) and (entry_mins <= cur_mins <= end_entry_mins)
        bias_right = sg["bias_right"]
        bias_strategy = sg["bias_strategy"]
        active_wall_name = sg["active_wall_name"]
        active_wall_level = sg["active_wall_level"]
        active_wall_dist = sg["active_wall_dist"]
        active_wall_intact = sg["active_wall_intact"]

        # Gate 1: Clock
        if in_window:
            g_clock = Last30mGateItem(
                key="clock",
                label="Entry Window",
                status="PASS",
                value=rec["time_cst"],
                detail=f"Inside {req.entry_time_cst}–{window_end_str} CST execution window (hard cutoff 14:35 CST).",
            )
        elif cur_mins < entry_mins:
            g_clock = Last30mGateItem(
                key="clock",
                label="Entry Window",
                status="WAIT",
                value=f"T-{minutes_to_entry}m ({rec['time_cst']})",
                detail=f"Target entry opens at {req.entry_time_cst} CST (hard cutoff 14:35 CST; hold to 15:00 CST settlement).",
            )
        else:
            g_clock = Last30mGateItem(
                key="clock",
                label="Entry Window",
                status="INFO",
                value=rec["time_cst"],
                detail=(
                    f"Entered at {entry_time_actual} — monitoring position into 15:00 CST settlement."
                    if active_ticket is not None
                    else f"Past {window_end_str} CST prime entry window (hard cutoff 14:35 CST) — no entry taken today."
                ),
            )

        # Gate 2: Dealer GEX Regime
        gex_ok = sg["gex_ok"]
        g_gex = Last30mGateItem(
            key="gex",
            label="Dealer GEX Regime",
            status="PASS" if gex_ok else "FAIL",
            value="FLAT ($0)" if flat_gex else f"{'POS GEX' if pos_gex else 'NEG GEX'} ({_fmt_gex(net_gex)})",
            detail=(
                "Net GEX is flat ($0) — Strategy H requires non-zero POS or NEG GEX alignment."
                if flat_gex
                else (
                    "Positive Gamma favors Bear Call Spread fade into close."
                    if pos_gex
                    else "Negative Gamma favors Bull Put Spread short-cover bounce into close."
                )
            ),
        )

        # Gate 3: Day Direction Confirmation
        day_dir_ok = sg["day_dir_ok"]
        g_day = Last30mGateItem(
            key="day_direction",
            label="EOD Mean-Reversion Confirm",
            status="PASS" if day_dir_ok else "FAIL",
            value=f"{day_chg:+.1f} pts ({day_chg_pct:+.2f}%)",
            detail=(
                "Net GEX is flat ($0) — cannot confirm directional alignment."
                if flat_gex and req.require_gex_alignment
                else "Up Day confirms POS_GEX Bear Call fade (historically 58.6% red close)."
                if (bias_right == "C" and day_dir_ok)
                else "Down Day confirms NEG_GEX Bull Put bounce (historically 59.1% green close)."
                if (bias_right == "P" and day_dir_ok)
                else f"GEX ({'POS' if pos_gex else 'NEG'}) disagrees with day move ({day_chg:+.1f} pts) — Strategy H stands down."
            ),
        )

        # Gate 4: Wall Intact
        wall_ok = sg["wall_ok"]
        wall_lbl = "Call Wall" if bias_right == "C" else "Put Wall"
        g_wall = Last30mGateItem(
            key="wall_intact",
            label=f"{wall_lbl} Intact",
            status="PASS" if wall_ok else "FAIL",
            value=f"{active_wall_level:.1f} ({active_wall_dist:+.1f} pts)",
            detail=(
                f"Spot ({spot:.2f}) has NOT breached {wall_lbl} ({active_wall_level:.1f}) — {active_wall_dist:.1f} pts buffer."
                if active_wall_intact
                else f"BROKEN WALL: Spot ({spot:.2f}) already breached {wall_lbl} ({active_wall_level:.1f}) — high tail-acceleration risk."
            ),
        )

        # Gate 5: Contango
        contango_ok = sg["contango_ok"]
        g_vol = Last30mGateItem(
            key="volatility",
            label="Volatility Term Structure",
            status="PASS" if contango_ok else "FAIL",
            value=f"VIX1D {vix1d_v:.2f} vs VIX {vix_v:.2f}",
            detail=(
                "Contango (VIX1D < VIX) — optimal late-day credit regime."
                if is_cont
                else (
                    "Backwardation (VIX1D ≥ VIX) — blocked by Contango filter."
                    if req.require_contango
                    else "Backwardation (VIX1D ≥ VIX) — advisory only (Contango filter off)."
                )
            ),
        )

        live_cand = pick_last30m_credit_spread(
            rec["z_chain"],
            right=bias_right,
            spot=spot,
            expiration=min_exp,
            ticker=t_upper,
            wall_level=active_wall_level,
            wing_width=req.wing_width,
            delta_min=req.delta_min,
            delta_max=req.delta_max,
            anchor_to_wall=req.anchor_to_wall,
            fee_per_leg=req.fee_per_leg,
        )
        live_alt = pick_last30m_credit_spread(
            rec["z_chain"],
            right=bias_right,
            spot=spot,
            expiration=min_exp,
            ticker=t_upper,
            wall_level=active_wall_level,
            wing_width=alt_width,
            delta_min=req.delta_min,
            delta_max=req.delta_max,
            anchor_to_wall=req.anchor_to_wall,
            fee_per_leg=req.fee_per_leg,
        )

        shown_cand = active_ticket if active_ticket is not None else live_cand
        shown_alt = active_alt if active_ticket is not None else live_alt
        spread_ok = shown_cand is not None

        g_spread = Last30mGateItem(
            key="spread",
            label=f"{int(req.wing_width)}-Wide {int(req.delta_min*100)}–{int(req.delta_max*100)}Δ Credit",
            status="PASS" if spread_ok else "FAIL",
            value=(
                f"${shown_cand.credit_limit:.2f} Lim / ${shown_cand.credit_natural:.2f} Nat"
                if shown_cand is not None
                else "No liquid spread"
            ),
            detail=(
                f"{shown_cand.short_strike:.0f}/{shown_cand.long_strike:.0f}{shown_cand.right} "
                f"(Δ {abs(shown_cand.short_delta):.2f}, RoR {shown_cand.return_on_risk_pct:.1f}%)"
                if shown_cand is not None
                else f"No liquid {int(req.wing_width)}-wide {bias_right} spread found in {int(req.delta_min*100)}–{int(req.delta_max*100)}Δ band."
            ),
        )

        gates = [g_clock, g_gex, g_day, g_wall, g_vol, g_spread]
        setup_valid = sg["structural_ok"] and (live_cand is not None)

        # Trigger simulated fill on the FIRST qualifying bar inside the entry window
        if active_ticket is None and in_window and setup_valid and live_cand is not None:
            active_ticket = live_cand
            active_alt = live_alt
            entry_frame_idx = idx
            entry_time_actual = rec["time_cst"]
            entry_spot_actual = spot
            shown_cand = active_ticket
            shown_alt = active_alt

        # Readiness copy
        is_last_bar = idx == (total_bars - 1) or cur_mins >= 900
        readiness: Last30mReadinessState
        if active_ticket is not None:
            strat_lbl = "BEAR CALL SPREAD" if active_ticket.right == "C" else "BULL PUT SPREAD"
            if idx == entry_frame_idx or in_window:
                readiness = "ACTIONABLE"
                headline = f"ACTIONABLE — Filled {strat_lbl}"
                subheadline = (
                    f"Filled at {entry_time_actual} (SPX {entry_spot_actual:.2f}) @ ${active_ticket.credit_limit:.2f} Lim. "
                    "Holding to 15:00 CST European cash settlement."
                )
            elif is_last_bar:
                readiness = "POST_WINDOW"
                headline = f"15:00 CST CASH SETTLED — SPX {settle_spot:.2f}"
                subheadline = f"Entered {entry_time_actual} @ ${active_ticket.credit_limit:.2f} Lim • Settled at SPX {settle_spot:.2f}."
            else:
                readiness = "ACTIONABLE"
                headline = f"POSITION OPEN — Holding {strat_lbl} to 15:00 CST"
                subheadline = f"Entered {entry_time_actual} @ ${active_ticket.credit_limit:.2f} Lim • Short Strike {active_ticket.short_strike:.0f}{active_ticket.right}."
        elif not setup_valid:
            readiness = "STAND_DOWN"
            reasons = [g.label for g in (g_day, g_wall, g_vol, g_spread) if g.status == "FAIL"]
            headline = "STAND DOWN — No Qualified Setup"
            subheadline = f"Blocked by: {', '.join(reasons)}."
        elif cur_mins < entry_mins:
            readiness = "READY_BEFORE_WINDOW"
            strat_lbl = "Bear Call Spread" if bias_right == "C" else "Bull Put Spread"
            headline = f"ARMED FOR {req.entry_time_cst} CST — {strat_lbl}"
            subheadline = f"All structural gates currently PASS (T-{minutes_to_entry}m). Monitor {wall_lbl} ({active_wall_level:.1f}) until {req.entry_time_cst} CST."
        else:
            readiness = "POST_WINDOW"
            headline = f"POST-WINDOW — No Entry Triggered ({req.entry_time_cst} CST)"
            subheadline = "Entry window closed without all Strategy H gates aligning."

        # Position mark-to-market / 15:00 settlement
        pos_state: Optional[Last30mSimPositionState] = None
        if active_ticket is not None:
            if is_last_bar:
                if active_ticket.right == "C":
                    payout = max(0.0, settle_spot - active_ticket.short_strike) - max(0.0, settle_spot - active_ticket.long_strike)
                else:
                    payout = max(0.0, active_ticket.short_strike - settle_spot) - max(0.0, active_ticket.long_strike - settle_spot)
                payout = round(max(0.0, payout), 2)
                s_lim = round((active_ticket.credit_limit - payout) * 100.0 - fees, 2)
                s_nat = round((active_ticket.credit_natural - payout) * 100.0 - fees, 2)
                final_lim_pnl = s_lim
                final_nat_pnl = s_nat
                cur_deb = payout
                unrl = s_lim
            else:
                cur_deb = _mark_last30m_spread_debit(active_ticket, rec["z_chain"], spot)
                unrl = round((active_ticket.credit_limit - cur_deb) * 100.0 - fees, 2)
                payout = None
                s_lim = None
                s_nat = None

            peak_pnl = max(peak_pnl, unrl)
            trough_pnl = min(trough_pnl, unrl)
            if active_ticket.right == "C":
                cushion = round(active_ticket.short_strike - spot, 2)
                dist_be = round(active_ticket.breakeven - spot, 2)
                wall_ok_now = spot <= cw if cw > 0 else True
            else:
                cushion = round(spot - active_ticket.short_strike, 2)
                dist_be = round(spot - active_ticket.breakeven, 2)
                wall_ok_now = spot >= pw if pw > 0 else True
            in_zone = dist_be >= 0.0
            max_prof = max(1.0, active_ticket.net_credit_contract)
            pos_state = Last30mSimPositionState(
                status="SETTLED" if is_last_bar else "OPEN",
                entry_time_cst=entry_time_actual,
                entry_spot=round(entry_spot_actual, 2),
                ticket=active_ticket,
                current_mark_debit=cur_deb,
                unrealized_pnl=unrl,
                unrealized_pnl_pct_of_max=round((unrl / max_prof) * 100.0, 1),
                peak_unrealized_pnl=round(peak_pnl, 2),
                trough_unrealized_pnl=round(trough_pnl, 2),
                short_strike_cushion_pts=cushion,
                in_profit_zone=in_zone,
                dist_to_be_pts=dist_be,
                wall_intact_now=wall_ok_now,
                settled_spot=settle_spot if is_last_bar else None,
                settled_payout=payout,
                settled_limit_pnl=s_lim,
                settled_natural_pnl=s_nat,
            )

        frames.append(
            Last30mSimFrame(
                bar_index=idx,
                time_epoch=rec["ep"],
                time_cst=rec["time_cst"],
                readiness=readiness,
                headline=headline,
                subheadline=subheadline,
                minutes_to_entry=minutes_to_entry,
                spot=spot,
                day_open=day_open,
                day_change_pts=day_chg,
                day_change_pct=day_chg_pct,
                net_gex=net_gex,
                call_wall=cw,
                put_wall=pw,
                gamma_flip=rec["gf"],
                expected_move=rec["em"],
                vix=vix_v,
                vix1d=vix1d_v,
                is_contango=is_cont,
                active_wall_name=active_wall_name,
                active_wall_level=active_wall_level,
                active_wall_distance_pts=active_wall_dist,
                active_wall_intact=active_wall_intact,
                bias_strategy=bias_strategy,
                gates=gates,
                recommendation=shown_cand,
                alt_width_recommendation=shown_alt,
                position=pos_state,
            )
        )

    return Last30mSimResponse(
        ticker=t_upper,
        date=target_date,
        source=source,
        available_dates=available,
        wing_width=req.wing_width,
        delta_min=req.delta_min,
        delta_max=req.delta_max,
        entry_time_cst=req.entry_time_cst,
        start_time_cst=req.start_time_cst,
        require_gex_alignment=req.require_gex_alignment,
        require_day_direction=req.require_day_direction,
        require_wall_intact=req.require_wall_intact,
        require_contango=req.require_contango,
        anchor_to_wall=req.anchor_to_wall,
        day_open=day_open,
        total_frames=len(frames),
        entry_frame_index=entry_frame_idx,
        triggered=active_ticket is not None,
        settle_spot=settle_spot,
        final_limit_pnl=final_lim_pnl,
        final_natural_pnl=final_nat_pnl,
        frames=frames,
    )
