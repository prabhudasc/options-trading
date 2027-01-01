"""Unit tests for Leak #2 remediation:
- 0DTE-scoped compute_gex_metrics (1DTE OI cannot contaminate 0DTE net_gex / walls)
- Ghost-strike (OI == 0) Gamma-Flip immunity
- RTH trading-minute bs_theta_per_min (98,280 mins/yr) & recalibrated 0.18 max_theta_15m_pct
- Causal t+60s bar-to-chain pairing in iron_condor._index_single_day
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from app.bs_math import TRADING_MINS_PER_YEAR, bs_theta_per_min, time_to_expiry_years
from app.config import Settings
from app.iron_condor import _index_single_day
from app.quant_engine import compute_gex_metrics

CENTRAL_TZ = ZoneInfo("America/Chicago")


def test_compute_gex_metrics_scopes_to_0dte_by_default() -> None:
    # 0DTE has positive Call GEX (+$500M scale); 1DTE has huge negative Put GEX (-$5B scale).
    # Default nearest_exp_only=True must report POSITIVE 0DTE net_gex, ignoring 1DTE contamination!
    chain = pl.DataFrame(
        {
            "expiration": ["2026-06-15", "2026-06-15", "2026-06-16"],
            "strike": [6020.0, 5980.0, 5950.0],
            "right": ["C", "P", "P"],
            "bid": [4.0, 3.0, 12.0],
            "ask": [4.2, 3.2, 12.4],
            "mid": [4.1, 3.1, 12.2],
            "delta": [0.30, -0.25, -0.35],
            "gamma": [0.02, 0.01, 0.02],
            "iv": [0.15, 0.16, 0.17],
            "open_interest": [10_000.0, 2_000.0, 100_000.0],
        }
    )
    gex_0dte = compute_gex_metrics(chain, spot=6000.0)
    assert gex_0dte.net_gex > 0.0
    assert gex_0dte.call_wall == 6020.0
    assert gex_0dte.put_wall == 5980.0

    # Opting out (nearest_exp_only=False) includes 1DTE negative put GEX
    gex_all = compute_gex_metrics(chain, spot=6000.0, nearest_exp_only=False)
    assert gex_all.net_gex < 0.0
    assert gex_all.put_wall == 5950.0


def test_gamma_flip_ignores_zero_oi_ghost_strikes() -> None:
    # Real sign-change is midway between 5980 (-100) and 6020 (+100) -> 6000.0.
    # Insert an illiquid OI==0 ghost strike at 6005.0 (right next to spot=6006.0) —
    # ghost strike must NOT hijack gamma_flip!
    chain = pl.DataFrame(
        {
            "expiration": ["2026-06-15"] * 3,
            "strike": [5980.0, 6005.0, 6020.0],
            "right": ["P", "C", "C"],
            "bid": [2.0, 0.0, 2.0],
            "ask": [2.2, 0.1, 2.2],
            "mid": [2.1, 0.05, 2.1],
            "delta": [-0.30, 0.50, 0.30],
            "gamma": [0.01, 0.02, 0.01],
            "iv": [0.15, 0.15, 0.15],
            "open_interest": [1000.0, 0.0, 1000.0],
        }
    )
    gex = compute_gex_metrics(chain, spot=6006.0)
    assert abs(gex.gamma_flip - 6000.0) < 0.01


def test_bs_theta_per_min_uses_rth_trading_minutes_and_recalibrated_cap() -> None:
    assert TRADING_MINS_PER_YEAR == 252.0 * 390.0
    assert Settings(_env_file=None).long_otm_max_theta_15m_pct == 0.18

    # At 11:00 ET on expiry day (5h remaining), RTH theta per minute must be ~5.35x larger than calendar-min
    ts = int(datetime(2026, 6, 15, 15, 0, 0, tzinfo=timezone.utc).timestamp())
    t_yr = time_to_expiry_years(ts, date(2026, 6, 15))
    theta_min = bs_theta_per_min(spot=6000.0, strike=6010.0, t_years=t_yr, sigma=0.16, right="C")
    # Sanity check: 15-minute RTH theta burn on an ATM/near-OTM 0DTE SPX call is meaningful (~$0.30–$2.50/15m)
    assert theta_min * 15.0 > 0.25


def test_iron_condor_index_uses_causal_t_plus_60s_chain(tmp_path: Path) -> None:
    d_str = "2026-06-15"
    day_dir = tmp_path / f"SPX_{d_str}_1m"
    day_dir.mkdir(parents=True)

    ep_0945 = int(datetime(2026, 6, 15, 9, 45, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc).timestamp())
    ep_0946 = ep_0945 + 60
    ep_1500 = int(datetime(2026, 6, 15, 15, 0, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc).timestamp())

    bars = pl.DataFrame(
        {
            "bar_epoch": [ep_0945, ep_0946, ep_1500],
            "open": [6000.0, 6002.0, 6005.0],
            "high": [6003.0, 6004.0, 6006.0],
            "low": [5999.0, 6001.0, 6004.0],
            "close": [6002.0, 6003.0, 6005.0],
            "vix": [16.0, 16.0, 15.5],
            "vix1d": [13.0, 13.0, 12.5],
        }
    )
    # Give ep_0945 bid=1.00 and ep_0946 bid=1.50 so we can verify causal ep_0946 chain was selected!
    rows = []
    for ep, px in ((ep_0945, 1.00), (ep_0946, 1.50)):
        rows.extend(
            [
                {"bar_epoch": ep, "expiration": d_str, "strike": 5970.0, "right": "P", "bid": px, "ask": px + 0.1, "mid": px + 0.05, "delta": -0.12, "gamma": 0.01, "iv": 0.16, "open_interest": 1000.0},
                {"bar_epoch": ep, "expiration": d_str, "strike": 5960.0, "right": "P", "bid": 0.3, "ask": 0.4, "mid": 0.35, "delta": -0.05, "gamma": 0.005, "iv": 0.17, "open_interest": 1000.0},
                {"bar_epoch": ep, "expiration": d_str, "strike": 6030.0, "right": "C", "bid": px, "ask": px + 0.1, "mid": px + 0.05, "delta": 0.12, "gamma": 0.01, "iv": 0.15, "open_interest": 1000.0},
                {"bar_epoch": ep, "expiration": d_str, "strike": 6040.0, "right": "C", "bid": 0.3, "ask": 0.4, "mid": 0.35, "delta": 0.05, "gamma": 0.005, "iv": 0.16, "open_interest": 1000.0},
            ]
        )
    bars.write_parquet(day_dir / "bars.parquet")
    pl.DataFrame(rows).write_parquet(day_dir / "chains.parquet")

    rec = _index_single_day(tmp_path, "SPX", d_str)
    assert rec is not None
    m_snap = rec["snapshots"]["MORNING"]
    # Short put 5970P bid in z_chain must reflect causal ep_0946 (1.50), NOT lookahead ep_0945 (1.00)!
    assert m_snap["chain_0dte"]["P"][5970.0][0] == 1.50
