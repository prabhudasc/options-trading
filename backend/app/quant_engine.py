from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import polars as pl

from app.models import GexHistoryPoint, GexHistoryResponse, GexMetrics, GexProfilePoint, RegimeType

_CENTRAL_TZ = ZoneInfo("America/Chicago")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
VIX1D_LAUNCH_DATE = "2023-04-24"


def evaluate_volatility_regime(net_gex: float, vix: float, vix1d: float) -> RegimeType:
    """Determine volatility regime strictly from Net GEX and VIX term structure.

    - MEAN_REVERSION (tradeable for credit spreads): Net GEX > 0 AND 0 < VIX1D < VIX (contango)
    - TREND_VOLATILE (no credit spreads / fail-closed): Net GEX <= 0 OR missing/zero VIX/VIX1D OR VIX1D >= VIX
    """
    if net_gex > 0.0 and vix > 0.0 and vix1d > 0.0 and vix1d < vix:
        return "MEAN_REVERSION"
    return "TREND_VOLATILE"


def synthesize_vix1d_from_chain(chain: pl.DataFrame, spot: float) -> float:
    """Synthesize a 1-day volatility proxy (in VIX points) from nearest-expiration 0DTE ATM IV."""
    if chain is None or chain.is_empty() or spot <= 0.0:
        return 0.0
    if "iv" not in chain.columns or "strike" not in chain.columns or "expiration" not in chain.columns:
        return 0.0
    nearest_exp = chain.select(pl.col("expiration").min()).item()
    valid = chain.filter(
        (pl.col("expiration") == nearest_exp)
        & pl.col("iv").is_not_null()
        & pl.col("iv").cast(pl.Float64).is_finite()
        & (pl.col("iv").cast(pl.Float64) > 0.0)
    )
    if valid.is_empty():
        return 0.0
    atm_raw = float(
        valid.with_columns((pl.col("strike").cast(pl.Float64) - spot).abs().alias("_dist"))
        .sort("_dist")
        .head(4)
        .select(pl.col("iv").cast(pl.Float64).mean())
        .item()
        or 0.0
    )
    if atm_raw <= 0.0:
        return 0.0
    # Convert decimal IV (e.g., 0.145) to VIX percentage points (14.50)
    iv_pts = atm_raw * 100.0 if atm_raw < 3.0 else atm_raw
    return round(iv_pts, 2)


def synthesize_vix1d_bars_if_proxy(
    bars: pl.DataFrame,
    chains: pl.DataFrame,
    date_str: str,
) -> pl.DataFrame:
    """Dynamically synthesize VIX1D from 0DTE ATM IV for pre-2023-04-24 proxy bars (vix1d == vix).

    Leaves raw Parquet files on disk untouched while eliminating the 2022–Q1 2023 contango blackout.
    """
    if bars is None or bars.is_empty() or "vix1d" not in bars.columns or "vix" not in bars.columns:
        return bars
    is_pre_launch = date_str.strip()[:10] < VIX1D_LAUNCH_DATE
    if not is_pre_launch:
        return bars
    if chains is None or chains.is_empty() or "bar_epoch" not in chains.columns or "iv" not in chains.columns:
        return bars

    nearest_exp = chains.select(pl.col("expiration").min()).item()
    spot_map = bars.select(["bar_epoch", pl.col("close").cast(pl.Float64).alias("_spot")])
    c0 = (
        chains.filter(
            (pl.col("expiration") == nearest_exp)
            & pl.col("iv").is_not_null()
            & pl.col("iv").cast(pl.Float64).is_finite()
            & (pl.col("iv").cast(pl.Float64) > 0.0)
        )
        .join(spot_map, on="bar_epoch", how="inner")
        .with_columns(
            (pl.col("strike").cast(pl.Float64) - pl.col("_spot")).abs().alias("_dist"),
            pl.col("iv").cast(pl.Float64).alias("_iv"),
        )
    )
    if c0.is_empty():
        return bars

    # Nearest-ATM IV per bar_epoch (average of closest 2 strikes around spot)
    atm_by_ep = (
        c0.sort(["bar_epoch", "_dist"])
        .group_by("bar_epoch", maintain_order=True)
        .agg(pl.col("_iv").head(4).mean().alias("_atm_iv_raw"))
        .with_columns(
            pl.when(pl.col("_atm_iv_raw") < 3.0)
            .then(pl.col("_atm_iv_raw") * 100.0)
            .otherwise(pl.col("_atm_iv_raw"))
            .round(2)
            .alias("_synth_vix1d")
        )
        .select(["bar_epoch", "_synth_vix1d"])
    )
    return (
        bars.join(atm_by_ep, on="bar_epoch", how="left")
        .with_columns(
            pl.when(pl.col("_synth_vix1d").is_not_null() & (pl.col("_synth_vix1d") > 0.0))
            .then(pl.col("_synth_vix1d"))
            .otherwise(pl.col("vix1d"))
            .alias("vix1d")
        )
        .drop("_synth_vix1d")
    )


def compute_expected_move(chain: pl.DataFrame, spot: float) -> float:
    """Compute intraday Expected Move from the live ATM straddle midpoint price.

    Uses the nearest active expiration (0DTE prioritized) and the strike closest to spot
    that has valid call and put midpoints.
    """
    if chain.is_empty():
        return 0.0

    nearest_exp = chain.select(pl.col("expiration").min()).item()
    exp_df = (
        chain.filter(pl.col("expiration") == nearest_exp)
        .with_columns(
            pl.col("bid").cast(pl.Float64).alias("_bid"),
            pl.col("ask").cast(pl.Float64).alias("_ask"),
            pl.col("mid").cast(pl.Float64).alias("_mid"),
            pl.col("strike").cast(pl.Float64).alias("strike"),
            pl.col("right").str.to_uppercase().str.slice(0, 1).alias("norm_right"),
        )
        .filter(
            pl.col("strike").is_finite()
            & pl.col("_bid").is_finite()
            & pl.col("_ask").is_finite()
            & (pl.col("_bid") > 0.0)
            & (pl.col("_ask") >= pl.col("_bid"))
        )
        .with_columns(
            pl.when(pl.col("_mid").is_finite() & (pl.col("_mid") > 0.0))
            .then(pl.col("_mid"))
            .otherwise((pl.col("_bid") + pl.col("_ask")) / 2.0)
            .alias("calc_mid"),
        )
    )

    calls = (
        exp_df.filter((pl.col("norm_right") == "C") & (pl.col("calc_mid") > 0.0))
        .group_by("strike")
        .agg(pl.col("calc_mid").mean().alias("call_mid"))
    )
    puts = (
        exp_df.filter((pl.col("norm_right") == "P") & (pl.col("calc_mid") > 0.0))
        .group_by("strike")
        .agg(pl.col("calc_mid").mean().alias("put_mid"))
    )

    straddles = calls.join(puts, on="strike", how="inner").with_columns(
        (pl.col("strike") - spot).abs().alias("dist"),
        (pl.col("call_mid") + pl.col("put_mid")).alias("straddle_mid"),
    )

    if straddles.is_empty():
        return 0.0

    atm_row = straddles.sort("dist").row(0, named=True)
    return round(float(atm_row["straddle_mid"]), 2)


def compute_gex_metrics(
    chain: pl.DataFrame,
    spot: float,
    profile_window: int = 24,
    *,
    nearest_exp_only: bool = True,
) -> GexMetrics:
    """Compute strike-level Dealer Gamma Exposure (GEX), Walls, Gamma Flip, and Expected Move.

    By default scopes to nearest active expiration (0DTE) so 1DTE open interest cannot
    contaminate intraday 0DTE walls, pinning regime, or Gamma Flip.

    Formula:
        Call GEX = +Gamma * Open Interest * 100 * Spot^2 * 0.01
        Put  GEX = -Gamma * Open Interest * 100 * Spot^2 * 0.01
    """
    expected_move = compute_expected_move(chain, spot)

    if chain.is_empty() or spot <= 0.0:
        return GexMetrics(
            net_gex=0.0,
            call_wall=round(spot, 2),
            put_wall=round(spot, 2),
            gamma_flip=round(spot, 2),
            expected_move=expected_move,
            profile=[],
        )

    work_chain = chain
    if nearest_exp_only and "expiration" in chain.columns:
        nearest_exp = chain.select(pl.col("expiration").min()).item()
        if nearest_exp is not None:
            work_chain = chain.filter(pl.col("expiration") == nearest_exp)

    scale = 100.0 * (spot ** 2) * 0.01
    enriched = (
        work_chain.with_columns(
            pl.col("strike").cast(pl.Float64).alias("strike"),
            pl.col("right").str.to_uppercase().str.slice(0, 1).alias("norm_right"),
            pl.col("gamma").cast(pl.Float64).alias("_raw_gamma"),
            pl.col("open_interest").cast(pl.Float64).alias("_raw_oi"),
        )
        .filter(pl.col("strike").is_finite())
        .with_columns(
            pl.when(pl.col("_raw_gamma").is_finite()).then(pl.col("_raw_gamma")).otherwise(0.0).alias("clean_gamma"),
            pl.when(pl.col("_raw_oi").is_finite() & (pl.col("_raw_oi") >= 0.0))
            .then(pl.col("_raw_oi"))
            .otherwise(0.0)
            .alias("clean_oi"),
        )
        .with_columns(
            pl.when(pl.col("norm_right") == "C")
            .then(pl.col("clean_gamma") * pl.col("clean_oi") * scale)
            .otherwise(-pl.col("clean_gamma") * pl.col("clean_oi") * scale)
            .alias("contract_gex")
        )
    )

    strike_df = (
        enriched.group_by("strike")
        .agg(
            pl.col("contract_gex").sum().alias("net_gex"),
            pl.col("clean_oi").sum().alias("total_oi"),
            pl.col("contract_gex")
            .filter(pl.col("norm_right") == "C")
            .sum()
            .fill_null(0.0)
            .alias("call_gex"),
            pl.col("contract_gex")
            .filter(pl.col("norm_right") == "P")
            .sum()
            .fill_null(0.0)
            .alias("put_gex"),
        )
        .sort("strike")
    )

    if strike_df.is_empty():
        return GexMetrics(
            net_gex=0.0,
            call_wall=round(spot, 2),
            put_wall=round(spot, 2),
            gamma_flip=round(spot, 2),
            expected_move=expected_move,
            profile=[],
        )

    total_net_gex = float(strike_df.select(pl.col("net_gex").sum()).item())

    # Call Wall: strike with maximum positive strike GEX (fallback to max call_gex)
    pos_strikes = strike_df.filter(pl.col("net_gex") > 0.0)
    if not pos_strikes.is_empty():
        call_wall = float(pos_strikes.sort("net_gex", descending=True).row(0, named=True)["strike"])
    else:
        call_wall = float(strike_df.sort("call_gex", descending=True).row(0, named=True)["strike"])

    # Put Wall: strike with maximum negative strike GEX (most negative net_gex; fallback to min put_gex)
    neg_strikes = strike_df.filter(pl.col("net_gex") < 0.0)
    if not neg_strikes.is_empty():
        put_wall = float(neg_strikes.sort("net_gex", descending=False).row(0, named=True)["strike"])
    else:
        put_wall = float(strike_df.sort("put_gex", descending=False).row(0, named=True)["strike"])

    # Gamma Flip: linear interpolation of the zero-crossing closest to spot.
    # Filter out OI==0 ghost strikes so illiquid empty strikes never hijack gamma_flip,
    # while preserving strikes with genuine balanced Call/Put OI (total_oi > 0 and net_gex == 0).
    active_df = strike_df.filter(pl.col("total_oi") > 0.0)
    flip_df = active_df if active_df.height >= 2 else strike_df
    strikes = flip_df.get_column("strike").to_list()
    gex_vals = flip_df.get_column("net_gex").to_list()

    crossings: list[float] = []
    for idx in range(len(strikes) - 1):
        g0 = float(gex_vals[idx])
        g1 = float(gex_vals[idx + 1])
        s0 = float(strikes[idx])
        s1 = float(strikes[idx + 1])
        if g0 == 0.0:
            crossings.append(s0)
        elif (g0 < 0.0 < g1) or (g0 > 0.0 > g1):
            frac = -g0 / (g1 - g0)
            crossings.append(s0 + frac * (s1 - s0))
    if gex_vals and float(gex_vals[-1]) == 0.0:
        crossings.append(float(strikes[-1]))

    if crossings:
        gamma_flip = min(crossings, key=lambda level: abs(level - spot))
    else:
        # Fallback: strike closest to zero net_gex among strikes near spot
        nearest = (
            strike_df.with_columns(
                pl.col("net_gex").abs().alias("abs_gex"),
                (pl.col("strike") - spot).abs().alias("dist"),
            )
            .sort(["abs_gex", "dist"])
            .row(0, named=True)
        )
        gamma_flip = float(nearest["strike"])

    # Build strike profile window centered around spot
    windowed = (
        strike_df.with_columns((pl.col("strike") - spot).abs().alias("dist"))
        .sort("dist")
        .head(profile_window)
        .sort("strike")
    )
    profile = [
        GexProfilePoint(
            strike=round(float(row["strike"]), 2),
            net_gex=round(float(row["net_gex"]), 2),
        )
        for row in windowed.iter_rows(named=True)
    ]

    return GexMetrics(
        net_gex=round(total_net_gex, 2),
        call_wall=round(call_wall, 2),
        put_wall=round(put_wall, 2),
        gamma_flip=round(gamma_flip, 2),
        expected_move=expected_move,
        profile=profile,
    )


def list_gex_history_dates(
    ticker: str,
    live_ticks_dir: Path,
    cache_dir: Path,
    limit: int = 120,
) -> list[str]:
    """Return sorted (newest first) YYYY-MM-DD dates with recorded live ticks or 1m Parquet cache."""
    t_upper = ticker.strip().upper()
    dates: set[str] = set()

    if live_ticks_dir.exists():
        prefix = f"{t_upper}_"
        suffix = "_chains.jsonl"
        for p in live_ticks_dir.glob(f"{prefix}*{suffix}"):
            d = p.name[len(prefix) : -len(suffix)]
            if _DATE_RE.fullmatch(d) and (live_ticks_dir / f"{t_upper}_{d}_ticks.jsonl").exists():
                dates.add(d)

    if cache_dir.exists():
        prefix = f"{t_upper}_"
        suffix = "_1m"
        for p in cache_dir.glob(f"{prefix}*{suffix}"):
            d = p.name[len(prefix) : -len(suffix)]
            if _DATE_RE.fullmatch(d) and (p / "bars.parquet").exists() and (p / "chains.parquet").exists():
                dates.add(d)

    return sorted(dates, reverse=True)[:limit]


def load_intraday_gex_history(
    ticker: str,
    date_str: Optional[str],
    live_ticks_dir: Path,
    cache_dir: Path,
) -> GexHistoryResponse:
    """Compute minute-by-minute intraday GEX timeline from recorded live ticks or local Parquet cache."""
    t_upper = ticker.strip().upper()
    available = list_gex_history_dates(t_upper, live_ticks_dir, cache_dir)
    today_cst = datetime.now(timezone.utc).astimezone(_CENTRAL_TZ).date().isoformat()
    target_date = (date_str or "").strip()
    if not target_date:
        target_date = today_cst if today_cst in available else (available[0] if available else today_cst)

    points: list[GexHistoryPoint] = []

    # 1. Prefer recorded live ticks + chains JSONL (captures exact live session ticks)
    t_file = live_ticks_dir / f"{t_upper}_{target_date}_ticks.jsonl"
    c_file = live_ticks_dir / f"{t_upper}_{target_date}_chains.jsonl"
    if t_file.exists() and c_file.exists():
        tick_by_min: dict[int, tuple[float, float, float]] = {}
        with t_file.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                    m_ep = (int(obj["epoch"]) // 60) * 60
                    tick_by_min[m_ep] = (
                        float(obj["spot"]),
                        float(obj["vix"]),
                        float(obj["vix1d"]),
                    )
                except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                    continue

        raw_minutes: list[tuple[int, list[dict]]] = []
        with c_file.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                    m_ep = int(obj["min_epoch"])
                    rows = obj.get("rows")
                    if m_ep in tick_by_min and isinstance(rows, list) and rows:
                        raw_minutes.append((m_ep, rows))
                except (KeyError, ValueError, TypeError, json.JSONDecodeError):
                    continue

        raw_minutes.sort(key=lambda item: item[0])
        seen_ep: set[int] = set()
        for m_ep, rows in raw_minutes:
            if m_ep in seen_ep:
                continue
            seen_ep.add(m_ep)
            spot, vix, vix1d = tick_by_min[m_ep]
            gex = compute_gex_metrics(pl.DataFrame(rows), spot, profile_window=1)
            reg = evaluate_volatility_regime(gex.net_gex, vix, vix1d)
            dt_cst = datetime.fromtimestamp(m_ep, tz=timezone.utc).astimezone(_CENTRAL_TZ)
            points.append(
                GexHistoryPoint(
                    time=m_ep,
                    time_cst=dt_cst.strftime("%H:%M CST"),
                    spot=round(spot, 2),
                    net_gex=gex.net_gex,
                    call_wall=gex.call_wall,
                    put_wall=gex.put_wall,
                    gamma_flip=gex.gamma_flip,
                    expected_move=gex.expected_move,
                    vix=round(vix, 2),
                    vix1d=round(vix1d, 2),
                    regime=reg,
                )
            )
        if points:
            return GexHistoryResponse(
                ticker=t_upper,
                date=target_date,
                source="RECORDED_LIVE",
                available_dates=available,
                points=points,
            )

    # 2. Fallback to local ThetaData 1m Parquet cache
    day_dir = cache_dir / f"{t_upper}_{target_date}_1m"
    bars_path = day_dir / "bars.parquet"
    chains_path = day_dir / "chains.parquet"
    if bars_path.exists() and chains_path.exists():
        bars_df = pl.read_parquet(bars_path).sort("bar_epoch")
        chains_df = pl.read_parquet(chains_path)
        if not bars_df.is_empty() and not chains_df.is_empty():
            chains_by_ep = {
                int(ep_key[0]): sub_df
                for ep_key, sub_df in chains_df.partition_by("bar_epoch", as_dict=True).items()
            }
            for row in bars_df.iter_rows(named=True):
                ep = int(row["bar_epoch"])
                chain_slice = chains_by_ep.get(ep + 60)
                if chain_slice is None or chain_slice.is_empty():
                    chain_slice = chains_by_ep.get(ep)
                if chain_slice is None or chain_slice.is_empty():
                    continue
                spot = float(row["close"])
                vix = float(row["vix"])
                vix1d = float(row["vix1d"])
                gex = compute_gex_metrics(chain_slice, spot, profile_window=1)
                reg = evaluate_volatility_regime(gex.net_gex, vix, vix1d)
                dt_cst = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(_CENTRAL_TZ)
                points.append(
                    GexHistoryPoint(
                        time=ep,
                        time_cst=dt_cst.strftime("%H:%M CST"),
                        spot=round(spot, 2),
                        net_gex=gex.net_gex,
                        call_wall=gex.call_wall,
                        put_wall=gex.put_wall,
                        gamma_flip=gex.gamma_flip,
                        expected_move=gex.expected_move,
                        vix=round(vix, 2),
                        vix1d=round(vix1d, 2),
                        regime=reg,
                    )
                )
        if points:
            return GexHistoryResponse(
                ticker=t_upper,
                date=target_date,
                source="THETADATA_CACHE",
                available_dates=available,
                points=points,
            )

    return GexHistoryResponse(
        ticker=t_upper,
        date=target_date,
        source="EMPTY",
        available_dates=available,
        points=[],
    )
