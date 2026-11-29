from __future__ import annotations

import polars as pl
import pytest

from app.quant_engine import (
    compute_expected_move,
    compute_gex_metrics,
    evaluate_volatility_regime,
)


def _sample_chain() -> pl.DataFrame:
    """Deterministic option chain with clear Put Wall (5950), Call Wall (6025), and Gamma Flip."""
    return pl.DataFrame(
        {
            "expiration": ["2026-11-28"] * 8,
            "strike": [5950.0, 5950.0, 5965.0, 5965.0, 5985.0, 5985.0, 6025.0, 6025.0],
            "right": ["C", "P", "C", "P", "C", "P", "C", "P"],
            "bid": [40.0, 4.0, 26.0, 6.0, 14.0, 14.0, 3.0, 42.0],
            "ask": [40.5, 4.2, 26.4, 6.2, 14.5, 14.5, 3.2, 42.5],
            "mid": [40.25, 4.10, 26.20, 6.10, 14.25, 14.25, 3.10, 42.25],
            "delta": [0.85, -0.15, 0.70, -0.30, 0.50, -0.50, 0.14, -0.86],
            "gamma": [0.002, 0.008, 0.005, 0.005, 0.010, 0.004, 0.012, 0.001],
            "iv": [0.14] * 8,
            "open_interest": [500.0, 5000.0, 2000.0, 2000.0, 4000.0, 1500.0, 6000.0, 400.0],
        }
    )


def test_gex_formula_and_wall_identification() -> None:
    spot = 5985.0
    chain = _sample_chain()
    metrics = compute_gex_metrics(chain, spot)

    # Exact formula check: Gamma * OI * 100 * Spot^2 * 0.01 == Gamma * OI * Spot^2
    scale = 100.0 * (spot ** 2) * 0.01
    expected_5950 = (0.002 * 500.0 - 0.008 * 5000.0) * scale
    expected_5965 = (0.005 * 2000.0 - 0.005 * 2000.0) * scale  # 0.0 exact flip!
    expected_5985 = (0.010 * 4000.0 - 0.004 * 1500.0) * scale
    expected_6025 = (0.012 * 6000.0 - 0.001 * 400.0) * scale
    expected_net = round(expected_5950 + expected_5965 + expected_5985 + expected_6025, 2)

    assert metrics.net_gex == pytest.approx(expected_net, rel=1e-6)
    assert metrics.call_wall == 6025.0
    assert metrics.put_wall == 5950.0
    assert metrics.gamma_flip == 5965.0
    assert metrics.expected_move == 28.50  # ATM 5985 straddle: 14.25 + 14.25

    profile_map = {pt.strike: pt.net_gex for pt in metrics.profile}
    assert profile_map[5950.0] == pytest.approx(round(expected_5950, 2), rel=1e-6)
    assert profile_map[6025.0] == pytest.approx(round(expected_6025, 2), rel=1e-6)


def test_gamma_flip_linear_interpolation() -> None:
    spot = 6000.0
    # Strike 5980 has net_gex = -100 * scale; Strike 6000 has net_gex = +300 * scale
    # Zero crossing should occur at 5980 + (100 / 400) * 20 = 5985.0
    chain = pl.DataFrame(
        {
            "expiration": ["2026-11-28"] * 4,
            "strike": [5980.0, 5980.0, 6000.0, 6000.0],
            "right": ["C", "P", "C", "P"],
            "bid": [25.0, 5.0, 12.0, 12.0],
            "ask": [25.2, 5.2, 12.2, 12.2],
            "mid": [25.1, 5.1, 12.1, 12.1],
            "delta": [0.75, -0.25, 0.50, -0.50],
            "gamma": [0.0, 0.01, 0.03, 0.0],
            "iv": [0.13] * 4,
            "open_interest": [0.0, 10000.0, 10000.0, 0.0],
        }
    )
    metrics = compute_gex_metrics(chain, spot)
    assert metrics.gamma_flip == 5985.0
    assert metrics.expected_move == 24.2


def test_expected_move_uses_nearest_expiration() -> None:
    chain = pl.DataFrame(
        {
            "expiration": ["2026-11-28", "2026-11-28", "2026-11-30", "2026-11-30"],
            "strike": [6000.0, 6000.0, 6000.0, 6000.0],
            "right": ["C", "P", "C", "P"],
            "bid": [10.0, 11.0, 22.0, 23.0],
            "ask": [10.4, 11.4, 22.6, 23.6],
            "mid": [10.2, 11.2, 22.3, 23.3],
            "delta": [0.5, -0.5, 0.5, -0.5],
            "gamma": [0.01, 0.01, 0.008, 0.008],
            "iv": [0.14] * 4,
            "open_interest": [1000.0] * 4,
        }
    )
    assert compute_expected_move(chain, spot=6001.0) == 21.4


@pytest.mark.parametrize(
    ("net_gex", "vix", "vix1d", "expected"),
    [
        (2_450_000_000.0, 14.20, 12.85, "MEAN_REVERSION"),
        (1.0, 15.00, 14.99, "MEAN_REVERSION"),
        (2_450_000_000.0, 14.20, 14.20, "TREND_VOLATILE"),  # VIX1D == VIX
        (2_450_000_000.0, 14.20, 16.50, "TREND_VOLATILE"),  # VIX1D > VIX backwardation
        (0.0, 14.20, 12.85, "TREND_VOLATILE"),              # Net GEX == 0
        (-500_000_000.0, 14.20, 12.85, "TREND_VOLATILE"),   # Negative GEX
    ],
)
def test_volatility_regime_switching(
    net_gex: float, vix: float, vix1d: float, expected: str
) -> None:
    assert evaluate_volatility_regime(net_gex=net_gex, vix=vix, vix1d=vix1d) == expected
