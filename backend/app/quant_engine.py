from __future__ import annotations

import polars as pl

from app.models import GexMetrics, GexProfilePoint, RegimeType


def evaluate_volatility_regime(net_gex: float, vix: float, vix1d: float) -> RegimeType:
    """Determine volatility regime strictly from Net GEX and VIX term structure.

    - MEAN_REVERSION (tradeable for credit spreads): Net GEX > 0 AND VIX1D < VIX (contango)
    - TREND_VOLATILE (no credit spreads): Net GEX <= 0 OR VIX1D >= VIX (backwardation)
    """
    if net_gex > 0.0 and vix1d < vix:
        return "MEAN_REVERSION"
    return "TREND_VOLATILE"


def compute_expected_move(chain: pl.DataFrame, spot: float) -> float:
    """Compute intraday Expected Move from the live ATM straddle midpoint price.

    Uses the nearest active expiration (0DTE prioritized) and the strike closest to spot
    that has valid call and put midpoints.
    """
    if chain.is_empty():
        return 0.0

    nearest_exp = chain.select(pl.col("expiration").min()).item()
    exp_df = chain.filter(pl.col("expiration") == nearest_exp).with_columns(
        pl.when(pl.col("mid") > 0.0)
        .then(pl.col("mid"))
        .otherwise((pl.col("bid") + pl.col("ask")) / 2.0)
        .alias("calc_mid"),
        pl.col("right").str.to_uppercase().str.slice(0, 1).alias("norm_right"),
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
) -> GexMetrics:
    """Compute strike-level Dealer Gamma Exposure (GEX), Walls, Gamma Flip, and Expected Move.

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

    scale = 100.0 * (spot ** 2) * 0.01
    enriched = chain.with_columns(
        pl.col("right").str.to_uppercase().str.slice(0, 1).alias("norm_right"),
        pl.col("gamma").cast(pl.Float64).fill_nan(0.0).fill_null(0.0).alias("clean_gamma"),
        pl.col("open_interest").cast(pl.Float64).fill_nan(0.0).fill_null(0.0).alias("clean_oi"),
    ).with_columns(
        pl.when(pl.col("norm_right") == "C")
        .then(pl.col("clean_gamma") * pl.col("clean_oi") * scale)
        .otherwise(-pl.col("clean_gamma") * pl.col("clean_oi") * scale)
        .alias("contract_gex")
    )

    strike_df = (
        enriched.group_by("strike")
        .agg(
            pl.col("contract_gex").sum().alias("net_gex"),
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

    # Gamma Flip: linear interpolation of the zero-crossing closest to spot
    strikes = strike_df.get_column("strike").to_list()
    gex_vals = strike_df.get_column("net_gex").to_list()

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
