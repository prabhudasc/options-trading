from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from app.alerts import (
    FIVE_K_GMAIL_SOURCE_TAGS,
    LIVE_GMAIL_SOURCE_TAGS,
    THREE_K_GMAIL_SOURCE_TAGS,
)
from app.consolidated_replay import ALL_CONSOLIDATED_STRATEGIES
from app.gap_up_trap import (
    GapUpTrapKillSwitchManager,
    evaluate_gap_up_trap_live,
)
from app.models import RawMarketSnapshot
from app.overnight_fear_dip import (
    OvernightFearDipKillSwitchManager,
    evaluate_overnight_fear_dip_live,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")


def test_consolidated_routing_and_strict_3k_5k_exclusion():
    for tag in ("GAP_UP_TRAP", "OVERNIGHT_FEAR_DIP"):
        assert tag in LIVE_GMAIL_SOURCE_TAGS
        assert tag in ALL_CONSOLIDATED_STRATEGIES
        assert tag not in THREE_K_GMAIL_SOURCE_TAGS
        assert tag not in FIVE_K_GMAIL_SOURCE_TAGS


def test_gap_up_trap_live_arms_on_all_gates(tmp_path: Path):
    dt = datetime(2026, 5, 12, 9, 30, 15, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    chain = pl.DataFrame(
        {
            "expiration": ["2026-05-12"] * 4,
            "strike": [6020.0, 6030.0, 6040.0, 5980.0],
            "right": ["C", "C", "C", "P"],
            "bid": [2.20, 1.00, 0.40, 1.50],
            "ask": [2.40, 1.15, 0.55, 1.70],
            "mid": [2.30, 1.08, 0.48, 1.60],
            "delta": [0.21, 0.11, 0.05, -0.22],
            "gamma": [0.02, 0.015, 0.05, 0.01],
            "open_interest": [500.0, 400.0, 5000.0, 1000.0],
            "iv": [0.15, 0.15, 0.16, 0.18],
        }
    )
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt,
        spot=6000.0,
        vix=16.5,
        vix1d=14.2,
        chain=chain,
        source="THETADATA",
    )
    ks = GapUpTrapKillSwitchManager(tmp_path / "gut_ks.json")
    resp = evaluate_gap_up_trap_live(
        snapshot=snap,
        prior_close=5980.0,  # +0.50% gap to 6010 open
        open_0830=6010.0,
        ib_vwap=6006.0,
        kill_switch_status=ks.get_status(),
    )
    assert resp.state == "ARMED"
    assert resp.candidate is not None
    assert resp.candidate.short_strike == 6020.0
    assert resp.candidate.long_strike == 6030.0
    assert resp.candidate.credit_nat >= 0.75


def test_overnight_fear_dip_live_arms_and_blocks_below_sma200(tmp_path: Path):
    dt = datetime(2026, 5, 12, 14, 50, 10, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    chain = pl.DataFrame(
        {
            "expiration": ["2026-05-13"] * 2,
            "strike": [5950.0, 5940.0],
            "right": ["P", "P"],
            "bid": [2.80, 1.40],
            "ask": [3.00, 1.55],
            "mid": [2.90, 1.48],
            "delta": [-0.18, -0.12],
            "gamma": [0.01, 0.008],
            "open_interest": [1000.0, 800.0],
            "iv": [0.18, 0.19],
        }
    )
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt,
        spot=6000.0,
        vix=17.2,
        vix1d=18.5,
        chain=chain,
        source="THETADATA",
    )
    ks = OvernightFearDipKillSwitchManager(tmp_path / "ofd_ks.json")

    # Above 200-DMA + -1.0% dip + VIX >= 14 -> ARMED
    resp_ok = evaluate_overnight_fear_dip_live(
        snapshot=snap,
        prior_close=6060.0,
        sma200=5800.0,
        kill_switch_status=ks.get_status(),
    )
    assert resp_ok.state == "ARMED"
    assert resp_ok.candidate is not None
    assert resp_ok.candidate.expiration == "2026-05-13"

    # Below 200-DMA -> SCANNING (fail-closed)
    resp_bear = evaluate_overnight_fear_dip_live(
        snapshot=snap,
        prior_close=6060.0,
        sma200=6200.0,
        kill_switch_status=ks.get_status(),
    )
    assert resp_bear.state == "SCANNING"
