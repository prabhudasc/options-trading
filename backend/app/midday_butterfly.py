from __future__ import annotations

import json
import math
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import polars as pl

from app.last30m import (
    DEFAULT_FEE_PER_LEG,
    _compute_gex_fast,
    _extract_0dte_chain_dict,
    _fmt_gex,
    _parse_cst_mins,
)
from app.models import (
    AlertEvent,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    MiddayButterflyBacktestRequest,
    MiddayButterflyBacktestResponse,
    MiddayButterflyBacktestSummary,
    MiddayButterflyCandidate,
    MiddayButterflyLiveResponse,
    MiddayButterflyTradeRecord,
    RawMarketSnapshot,
)
from app.quant_engine import compute_gex_metrics

CENTRAL_TZ = ZoneInfo("America/Chicago")

# Compact in-memory cache of per-day 11:30..13:15 CST snapshots: (ticker, date_str, mtime) -> dict
_FLY_DAY_CACHE: dict[tuple[str, str, float], dict[str, Any]] = {}
_FLY_CACHE_LOCK = threading.Lock()


def pick_midday_iron_butterfly(
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    *,
    spot: float,
    expiration: str,
    ticker: str,
    wing_width: float = 20.0,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> Optional[MiddayButterflyCandidate]:
    """Select an ATM 0DTE 4-leg Iron Butterfly centered on the strike nearest spot."""
    cs = z_chain.get("C")
    ps = z_chain.get("P")
    if not cs or not ps or spot <= 0.0:
        return None
    common = [k for k in cs.keys() if k in ps]
    if not common:
        return None

    ck = min(common, key=lambda k: abs(k - spot))
    ck_up = round(ck + wing_width, 2)
    ck_dn = round(ck - wing_width, 2)
    if ck_up not in cs or ck_dn not in ps:
        return None

    sc_b, sc_a, sc_m, _ = cs[ck]
    sp_b, sp_a, sp_m, _ = ps[ck]
    lc_b, lc_a, lc_m, _ = cs[ck_up]
    lp_b, lp_a, lp_m, _ = ps[ck_dn]

    if (
        sc_b < 0.05
        or sp_b < 0.05
        or sc_a < sc_b
        or sp_a < sp_b
        or lc_a < lc_b
        or lp_a < lp_b
    ):
        return None

    cr_mid = round((sc_m + sp_m) - (lc_m + lp_m), 2)
    if cr_mid <= 1.0 or cr_mid >= wing_width * 0.98:
        return None

    sp_cost = (
        max(0.05, sc_a - sc_b)
        + max(0.05, sp_a - sp_b)
        + max(0.05, lc_a - lc_b)
        + max(0.05, lp_a - lp_b)
    )
    cr_lim = round(max(0.10, cr_mid - 0.25 * sp_cost), 2)
    cr_nat = round(max(0.0, (sc_b + sp_b) - (lc_a + lp_a)), 2)

    fees = round(4.0 * fee_per_leg, 2)  # 4 entry legs, $0 exit fee on 15:00 CST European cash settle
    net_cr_ct = round(cr_lim * 100.0 - fees, 2)
    max_risk_ct = round(max(1.0, (wing_width - cr_lim) * 100.0 + fees), 2)
    rtr = round(net_cr_ct / max_risk_ct, 2)
    lo_be = round(ck - cr_lim, 2)
    hi_be = round(ck + cr_lim, 2)
    zone_pts = round(hi_be - lo_be, 2)

    def _fk(v: float) -> str:
        return f"{int(v)}" if float(v).is_integer() else f"{v:.1f}"

    order_text = (
        f"IRON BUTTERFLY 1x {ticker.upper()} {expiration} • "
        f"BUY {_fk(ck_dn)}P / SELL {_fk(ck)}P + SELL {_fk(ck)}C / BUY {_fk(ck_up)}C "
        f"({int(wing_width)}-Wide) @ ${cr_lim:.2f} Limit Credit (Nat ${cr_nat:.2f}, Risk ${max_risk_ct:.0f}) • "
        f"Hold to 15:00 CST Cash Settle"
    )

    return MiddayButterflyCandidate(
        expiration=expiration,
        center_strike=round(ck, 2),
        long_call_strike=ck_up,
        long_put_strike=ck_dn,
        wing_width=round(wing_width, 2),
        short_call_bid=round(sc_b, 2),
        short_call_ask=round(sc_a, 2),
        short_call_mid=round(sc_m, 2),
        short_put_bid=round(sp_b, 2),
        short_put_ask=round(sp_a, 2),
        short_put_mid=round(sp_m, 2),
        long_call_bid=round(lc_b, 2),
        long_call_ask=round(lc_a, 2),
        long_call_mid=round(lc_m, 2),
        long_put_bid=round(lp_b, 2),
        long_put_ask=round(lp_a, 2),
        long_put_mid=round(lp_m, 2),
        credit_mid=cr_mid,
        credit_limit=cr_lim,
        credit_natural=cr_nat,
        net_credit_contract=net_cr_ct,
        max_risk_contract=max_risk_ct,
        reward_to_risk=rtr,
        lower_breakeven=lo_be,
        upper_breakeven=hi_be,
        profit_zone_pts=zone_pts,
        order_ticket_text=order_text,
    )


def compute_butterfly_settled_pnl(
    cand: MiddayButterflyCandidate,
    settle_spot: float,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> float:
    """Compute exact 15:00 CST European cash-settled P&L (Limit Credit basis, 1 contract)."""
    c_pay = max(0.0, settle_spot - cand.center_strike) - max(0.0, settle_spot - cand.long_call_strike)
    p_pay = max(0.0, cand.center_strike - settle_spot) - max(0.0, cand.long_put_strike - settle_spot)
    payout = round(max(0.0, c_pay + p_pay), 2)
    return round((cand.credit_limit - payout) * 100.0 - 4.0 * fee_per_leg, 2)


def format_midday_butterfly_alert_event(live_res: MiddayButterflyLiveResponse) -> AlertEvent:
    """Build a Discord/Telegram/Gmail/SQLite AlertEvent with 20-Wide primary + 15-Wide alternate."""
    rec = live_res.recommendation
    assert rec is not None, "format_midday_butterfly_alert_event requires an actionable candidate"
    alt = live_res.alt_width_recommendation

    def _fk(v: float) -> str:
        return f"{int(v)}" if float(v).is_integer() else f"{v:.1f}"

    center_lbl = _fk(rec.center_strike)
    title = f"MIDDAY BUTTERFLY (12:00 CST) • ATM {center_lbl} ({int(rec.wing_width)}-Wide)"

    details: dict[str, str | float | int] = {
        "source_tag": "MIDDAY_BUTTERFLY",
        "session_date": live_res.session_date,
        "triggered_cst": live_res.time_cst,
        "primary_20w": f"{_fk(rec.long_put_strike)}P / {center_lbl}P+C / {_fk(rec.long_call_strike)}C",
        "credit_20w": f"${rec.credit_limit:.2f} Lim / ${rec.credit_natural:.2f} Nat",
        "max_risk_20w": f"${rec.max_risk_contract:.0f} (Max Profit +${rec.net_credit_contract:.0f})",
        "breakevens": f"{rec.lower_breakeven:.1f} – {rec.upper_breakeven:.1f} (±{rec.credit_limit:.2f} pts)",
        "spot_price": round(live_res.spot, 2),
        "net_gex": _fmt_gex(live_res.net_gex),
        "vol_structure": f"VIX1D {live_res.vix1d:.2f} < VIX {live_res.vix:.2f}" if live_res.is_contango else f"VIX1D {live_res.vix1d:.2f} vs VIX {live_res.vix:.2f}",
    }

    alt_line = ""
    if alt is not None:
        details["alt_15w"] = f"{_fk(alt.long_put_strike)}P / {_fk(alt.center_strike)}P+C / {_fk(alt.long_call_strike)}C ({int(alt.wing_width)}-Wide)"
        details["credit_15w"] = f"${alt.credit_limit:.2f} Lim / ${alt.credit_natural:.2f} Nat (Risk ${alt.max_risk_contract:.0f})"
        alt_line = (
            f" | Alt {int(alt.wing_width)}-Wide: {_fk(alt.long_put_strike)}/{_fk(alt.center_strike)}/{_fk(alt.long_call_strike)} "
            f"@ ${alt.credit_limit:.2f} Lim (Nat ${alt.credit_natural:.2f}, Risk ${alt.max_risk_contract:.0f})"
        )

    message = (
        f"Primary {int(rec.wing_width)}-Wide: {rec.order_ticket_text}{alt_line}. "
        f"SPX {live_res.spot:.2f}, Net GEX {_fmt_gex(live_res.net_gex)}, "
        f"VIX1D {live_res.vix1d:.2f} vs VIX {live_res.vix:.2f}."
    )

    return AlertEvent(
        timestamp=live_res.timestamp,
        ticker=live_res.ticker,
        event_type="NEW_TICKET",
        strategy="IRON_BUTTERFLY",
        title=title,
        message=message,
        details=details,
    )


def _load_fallback_midday_snapshot(
    ticker: str,
    live_ticks_dir: Path,
    cache_dir: Path,
    entry_mins: int = 720,
) -> Optional[dict[str, Any]]:
    """Load the latest available session's ~12:00 CST snapshot when live feed is idle."""
    t_upper = ticker.upper()

    # 1. Recorded live ticks first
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
            day_data = _load_cached_day_midday(t_upper, d_str, cache_dir)
            if day_data is None or not day_data["snaps"]:
                continue
            snap = min(day_data["snaps"], key=lambda s: abs(s["mins"] - entry_mins))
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
                "z_chain": snap["z_chain"],
            }

    return None


def evaluate_midday_butterfly_live(
    *,
    ticker: str,
    latest_snapshot: Optional[RawMarketSnapshot],
    live_ticks_dir: Path,
    cache_dir: Path,
    wing_width: float = 20.0,
    entry_time_cst: str = "12:00",
    require_pos_gex: bool = True,
    require_contango: bool = True,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> MiddayButterflyLiveResponse:
    """Evaluate live 12:00 CST POS_GEX Iron Butterfly readiness and build 4-leg recommendation."""
    t_upper = ticker.strip().upper() or "SPX"
    entry_mins = _parse_cst_mins(entry_time_cst)

    source: Last30mDataSource = "EMPTY"
    session_date = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
    ts_utc = datetime.now(timezone.utc)
    spot = vix = vix1d = 0.0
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
        fb = _load_fallback_midday_snapshot(t_upper, live_ticks_dir, cache_dir, entry_mins=entry_mins)
        if fb is not None:
            source = fb["source"]
            session_date = fb["session_date"]
            ts_utc = fb["ts_utc"]
            spot = fb["spot"]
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
        return MiddayButterflyLiveResponse(
            ticker=t_upper,
            timestamp=ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            time_cst=ts_utc.astimezone(CENTRAL_TZ).strftime("%H:%M:%S CST"),
            session_date=session_date,
            source="EMPTY",
            readiness="NO_DATA",
            headline="Awaiting Market Chain Data",
            subheadline="Connect live feed or cache SPX 1m ThetaData sessions to evaluate Midday Butterfly setups.",
            entry_time_cst=entry_time_cst,
            spot=0.0,
            net_gex=0.0,
            call_wall=0.0,
            put_wall=0.0,
            gamma_flip=0.0,
            expected_move=0.0,
            vix=0.0,
            vix1d=0.0,
            is_pos_gex=False,
            is_contango=False,
        )

    dt_cst = ts_utc.astimezone(CENTRAL_TZ)
    cur_mins = dt_cst.hour * 60 + dt_cst.minute
    minutes_to_entry = entry_mins - cur_mins
    is_pos_gex = net_gex > 0.0
    is_contango = vix1d < vix

    end_mins = entry_mins + 5
    window_end_str = f"{end_mins // 60:02d}:{end_mins % 60:02d}"
    in_entry_window = entry_mins <= cur_mins <= end_mins

    if in_entry_window:
        g_clock = Last30mGateItem(
            key="clock",
            label="Midday Entry Window",
            status="PASS",
            value=dt_cst.strftime("%H:%M CST"),
            detail=f"Inside {entry_time_cst}–{window_end_str} CST prime butterfly window (hold to 15:00 CST).",
        )
    elif cur_mins < entry_mins:
        g_clock = Last30mGateItem(
            key="clock",
            label="Midday Entry Window",
            status="WAIT",
            value=f"T-{minutes_to_entry}m ({dt_cst.strftime('%H:%M CST')})",
            detail=f"Target entry opens at {entry_time_cst} CST (11:45–13:00 CST plateau).",
        )
    else:
        g_clock = Last30mGateItem(
            key="clock",
            label="Midday Entry Window",
            status="INFO",
            value=dt_cst.strftime("%H:%M CST"),
            detail=f"Past {window_end_str} CST entry window — edge decays sharply after 13:00 CST.",
        )

    gex_ok = is_pos_gex or (not require_pos_gex)
    g_gex = Last30mGateItem(
        key="gex",
        label="Positive Dealer Gamma",
        status="PASS" if gex_ok else "FAIL",
        value=f"{'POS GEX' if is_pos_gex else 'NEG GEX'} ({_fmt_gex(net_gex)})",
        detail=(
            "Long-gamma dealers dampen afternoon moves and pin SPX near midday price (59.4% WR)."
            if is_pos_gex
            else "NEGATIVE GAMMA: Dealers amplify afternoon swings — Iron Butterflies lose heavily in NEG_GEX."
        ),
    )

    contango_ok = is_contango or (not require_contango)
    g_vol = Last30mGateItem(
        key="volatility",
        label="Contango (VIX1D < VIX)",
        status="PASS" if contango_ok else "FAIL",
        value=f"VIX1D {vix1d:.2f} vs VIX {vix:.2f}",
        detail=(
            "Calm contango volatility term structure supports afternoon pinning."
            if is_contango
            else "Backwardation (VIX1D ≥ VIX) — elevated intraday tail risk; butterfly stands down."
        ),
    )

    alt_width = 15.0 if wing_width >= 20.0 else 20.0
    primary_cand = pick_midday_iron_butterfly(
        z_chain,
        spot=spot,
        expiration=expiration,
        ticker=t_upper,
        wing_width=wing_width,
        fee_per_leg=fee_per_leg,
    )
    alt_cand = pick_midday_iron_butterfly(
        z_chain,
        spot=spot,
        expiration=expiration,
        ticker=t_upper,
        wing_width=alt_width,
        fee_per_leg=fee_per_leg,
    )

    fly_ok = primary_cand is not None
    g_fly = Last30mGateItem(
        key="butterfly",
        label=f"{int(wing_width)}-Wide ATM Butterfly",
        status="PASS" if fly_ok else "FAIL",
        value=(
            f"${primary_cand.credit_limit:.2f} Lim / Risk ${primary_cand.max_risk_contract:.0f}"
            if primary_cand is not None
            else "No liquid 4-leg fly"
        ),
        detail=(
            f"ATM {primary_cand.center_strike:.0f} • BE {primary_cand.lower_breakeven:.1f}–{primary_cand.upper_breakeven:.1f} "
            f"(R:R {primary_cand.reward_to_risk:.2f}x)"
            if primary_cand is not None
            else f"Could not price symmetrical {int(wing_width)}-wide 0DTE ATM Iron Butterfly."
        ),
    )

    gates = [g_clock, g_gex, g_vol, g_fly]
    setup_valid = gex_ok and contango_ok and fly_ok

    readiness: Last30mReadinessState
    if not setup_valid:
        readiness = "STAND_DOWN"
        reasons = [g.label for g in (g_gex, g_vol, g_fly) if g.status == "FAIL"]
        headline = "STAND DOWN — No Qualified Butterfly"
        subheadline = f"Blocked by: {', '.join(reasons)}."
    elif in_entry_window:
        readiness = "ACTIONABLE"
        headline = f"ACTIONABLE — Sell {int(wing_width)}-Wide ATM Iron Butterfly"
        subheadline = f"POS_GEX + Contango aligned at {entry_time_cst} CST. Hold to 15:00 CST European cash settlement."
    elif cur_mins < entry_mins:
        readiness = "READY_BEFORE_WINDOW"
        headline = f"ARMED FOR {entry_time_cst} CST — {int(wing_width)}-Wide ATM Butterfly"
        subheadline = f"All structural gates currently PASS (T-{minutes_to_entry}m). Monitor Net GEX & VIX1D until {entry_time_cst} CST."
    else:
        readiness = "POST_WINDOW"
        headline = f"POST-WINDOW — {int(wing_width)}-Wide ATM Butterfly (Preview)"
        subheadline = f"Snapshot at {dt_cst.strftime('%H:%M CST')} is past the {entry_time_cst} CST window."

    return MiddayButterflyLiveResponse(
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
        net_gex=round(net_gex, 2),
        call_wall=round(call_wall, 2),
        put_wall=round(put_wall, 2),
        gamma_flip=round(gamma_flip, 2),
        expected_move=round(expected_move, 2),
        vix=round(vix, 2),
        vix1d=round(vix1d, 2),
        is_pos_gex=is_pos_gex,
        is_contango=is_contango,
        gates=gates,
        recommendation=primary_cand,
        alt_width_recommendation=alt_cand,
    )


def _load_cached_day_midday(
    ticker: str,
    date_str: str,
    cache_dir: Path,
) -> Optional[dict[str, Any]]:
    """Load & compactly cache a session's 11:40..13:05 CST bars, GEX, and 0DTE chains."""
    day_dir = cache_dir / f"{ticker}_{date_str}_1m"
    bars_path = day_dir / "bars.parquet"
    chains_path = day_dir / "chains.parquet"
    if not (bars_path.exists() and chains_path.exists()):
        return None

    mtime = chains_path.stat().st_mtime
    cache_key = (ticker, date_str, mtime)
    with _FLY_CACHE_LOCK:
        cached = _FLY_DAY_CACHE.get(cache_key)
        if cached is not None:
            return cached

    bars_df = pl.read_parquet(bars_path).sort("bar_epoch")
    if bars_df.is_empty() or bars_df.height < 180:
        return None

    raw_bars = list(bars_df.iter_rows(named=True))
    last_dt = datetime.fromtimestamp(int(raw_bars[-1]["bar_epoch"]), tz=timezone.utc).astimezone(CENTRAL_TZ)
    if (last_dt.hour * 60 + last_dt.minute) < 895:
        return None

    # Locate exact epoch bounds for 11:40..13:05 CST (mins 700..785) so scan_parquet reads only ~85 minutes!
    midday_eps: list[int] = []
    for r in raw_bars:
        ep = int(r["bar_epoch"])
        dt_cst = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        m = dt_cst.hour * 60 + dt_cst.minute
        if 698 <= m <= 790:
            midday_eps.append(ep)
    if not midday_eps:
        return None
    ep_lo = min(midday_eps) - 60
    ep_hi = max(midday_eps) + 120

    mid_chains = (
        pl.scan_parquet(chains_path)
        .filter((pl.col("bar_epoch") >= ep_lo) & (pl.col("bar_epoch") <= ep_hi))
        .select(["bar_epoch", "expiration", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "open_interest"])
        .collect()
    )
    if mid_chains.is_empty():
        return None

    min_exp = str(mid_chains.select(pl.col("expiration").min()).item())
    all_chain_by_ep: dict[int, list[tuple[float, str, float, float, float, float, float, float]]] = defaultdict(list)
    zero_dte_by_ep: dict[int, dict[str, dict[float, tuple[float, float, float, float]]]] = {}

    for row in mid_chains.iter_rows():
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

    vix_by_ep = {int(r["bar_epoch"]): (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)) for r in raw_bars}
    has_close_aligned = any((ep + 60) in all_chain_by_ep for ep in midday_eps[:20])

    # Keep only target midday checkpoint minutes (11:45, 12:00, 12:15, 12:30, 12:45, 13:00 + 2m grace)
    wanted_mins = {
        705, 706, 707,
        720, 721, 722,
        735, 736, 737,
        750, 751, 752,
        765, 766, 767,
        780, 781, 782,
    }
    snaps: list[dict[str, Any]] = []
    for r in raw_bars:
        ep = int(r["bar_epoch"])
        if ep < ep_lo or ep > ep_hi:
            continue
        if has_close_aligned:
            slice_ep = ep + 60
            c_ep = slice_ep
            vix_v, vix1d_v = vix_by_ep.get(slice_ep, (round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)))
        else:
            slice_ep = ep
            c_ep = ep
            vix_v, vix1d_v = round(float(r["vix"]), 2), round(float(r["vix1d"]), 2)

        dt_cst = datetime.fromtimestamp(slice_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        mins = dt_cst.hour * 60 + dt_cst.minute
        if mins not in wanted_mins or c_ep not in all_chain_by_ep or c_ep not in zero_dte_by_ep:
            continue
        spot = float(r["close"])
        net_gex, cw, pw, gf, em = _compute_gex_fast(all_chain_by_ep[c_ep], spot)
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
                "z_chain": zero_dte_by_ep[c_ep],
            }
        )

    if not snaps:
        return None

    result = {
        "date": date_str,
        "min_exp": min_exp,
        "settle_spot": round(float(raw_bars[-1]["close"]), 2),
        "snaps": snaps,
    }
    with _FLY_CACHE_LOCK:
        _FLY_DAY_CACHE[cache_key] = result
    return result


def run_midday_butterfly_backtest(
    req: MiddayButterflyBacktestRequest,
    cache_dir: Path,
) -> MiddayButterflyBacktestResponse:
    """Run cached multi-year 12:00 CST Midday Iron Butterfly backtest across 1m Parquet sessions."""
    t_upper = req.ticker.strip().upper() or "SPX"
    all_dates = sorted(
        p.name.split("_")[1]
        for p in cache_dir.glob(f"{t_upper}_*_1m")
        if len(p.name.split("_")) == 3
        and (p / "bars.parquet").exists()
        and (p / "chains.parquet").exists()
    )
    if not all_dates:
        empty_summary = MiddayButterflyBacktestSummary(
            total_days_scanned=0,
            total_trades=0,
            skipped_days=0,
            wins=0,
            losses=0,
            win_rate_pct=0.0,
            avg_credit_limit=0.0,
            avg_credit_natural=0.0,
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
        )
        today_s = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        return MiddayButterflyBacktestResponse(
            ticker=t_upper,
            start_date=req.start_date or today_s,
            end_date=req.end_date or today_s,
            wing_width=req.wing_width,
            entry_time_cst=req.entry_time_cst,
            require_pos_gex=req.require_pos_gex,
            require_contango=req.require_contango,
            summary=empty_summary,
        )

    avail_start, avail_end = all_dates[0], all_dates[-1]
    start_d = (req.start_date or "").strip() or avail_start
    end_d = (req.end_date or "").strip() or avail_end
    date.fromisoformat(start_d)
    date.fromisoformat(end_d)
    if start_d > end_d:
        raise ValueError("start_date must be on or before end_date.")

    target_dates = [d for d in all_dates if start_d <= d <= end_d]

    def _load_one(d_str: str) -> Optional[dict[str, Any]]:
        return _load_cached_day_midday(t_upper, d_str, cache_dir)

    with ThreadPoolExecutor(max_workers=6) as pool:
        loaded_days = [d for d in pool.map(_load_one, target_dates) if d is not None]

    entry_mins = _parse_cst_mins(req.entry_time_cst)
    fees = round(4.0 * req.fee_per_leg, 2)

    trades: list[MiddayButterflyTradeRecord] = []
    equity_curve: list[Last30mEquityPoint] = []
    daily_lim: list[float] = []
    monthly_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})
    quarterly_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})

    cum_lim = cum_nat = peak_eq = max_dd = 0.0
    cur_cl = max_cl = 0

    for d in loaded_days:
        dt_str = d["date"]
        settle = d["settle_spot"]
        mo_key = dt_str[:7]
        q_key = f"{dt_str[:4]}Q{(int(dt_str[5:7]) - 1) // 3 + 1}"
        _ = monthly_map[mo_key]

        matched: Optional[tuple[dict[str, Any], MiddayButterflyCandidate]] = None
        for s in d["snaps"]:
            if not (entry_mins <= s["mins"] <= entry_mins + 2):
                continue
            if req.require_pos_gex and s["net_gex"] <= 0.0:
                continue
            if req.require_contango and s["vix1d"] >= s["vix"]:
                continue
            cand = pick_midday_iron_butterfly(
                s["z_chain"],
                spot=s["spot"],
                expiration=d["min_exp"],
                ticker=t_upper,
                wing_width=req.wing_width,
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
        c_pay = max(0.0, settle - cand.center_strike) - max(0.0, settle - cand.long_call_strike)
        p_pay = max(0.0, cand.center_strike - settle) - max(0.0, cand.long_put_strike - settle)
        payout = round(max(0.0, c_pay + p_pay), 2)

        lim_pnl = round((cand.credit_limit - payout) * 100.0 - fees, 2)
        nat_pnl = round((cand.credit_natural - payout) * 100.0 - fees, 2)
        is_win = lim_pnl > 0.0
        is_max_loss = payout >= (cand.wing_width - 0.01)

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
            MiddayButterflyTradeRecord(
                date=dt_str,
                entry_time_cst=s["time_cst"],
                spot_entry=round(s["spot"], 2),
                settle_spot=settle,
                move_pts=round(settle - s["spot"], 2),
                net_gex=s["net_gex"],
                vix=s["vix"],
                vix1d=s["vix1d"],
                center_strike=cand.center_strike,
                long_put_strike=cand.long_put_strike,
                long_call_strike=cand.long_call_strike,
                wing_width=cand.wing_width,
                credit_mid=cand.credit_mid,
                credit_limit=cand.credit_limit,
                credit_natural=cand.credit_natural,
                max_risk_contract=cand.max_risk_contract,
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

    summary = MiddayButterflyBacktestSummary(
        total_days_scanned=len(loaded_days),
        total_trades=n,
        skipped_days=len(loaded_days) - n,
        wins=wins,
        losses=losses,
        win_rate_pct=round(100.0 * wins / n, 1) if n > 0 else 0.0,
        avg_credit_limit=round(sum(t.credit_limit for t in trades) / n, 2) if n > 0 else 0.0,
        avg_credit_natural=round(sum(t.credit_natural for t in trades) / n, 2) if n > 0 else 0.0,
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

    return MiddayButterflyBacktestResponse(
        ticker=t_upper,
        start_date=loaded_days[0]["date"] if loaded_days else start_d,
        end_date=loaded_days[-1]["date"] if loaded_days else end_d,
        available_start_date=avail_start,
        available_end_date=avail_end,
        wing_width=req.wing_width,
        entry_time_cst=req.entry_time_cst,
        require_pos_gex=req.require_pos_gex,
        require_contango=req.require_contango,
        summary=summary,
        quarterly=quarterly,
        monthly=monthly,
        equity_curve=equity_curve,
        trades=list(reversed(trades)),
    )
