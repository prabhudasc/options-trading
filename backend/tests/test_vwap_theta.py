from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from app.alerts import (
    FIVE_K_GMAIL_SOURCE_TAGS,
    LIVE_GMAIL_SOURCE_TAGS,
    THREE_K_GMAIL_SOURCE_TAGS,
)
from app.consolidated_alerts import normalize_vwap_theta_alert
from app.consolidated_replay import ALL_CONSOLIDATED_STRATEGIES, STRATEGY_DISPLAY_META
from app.models import RawMarketSnapshot, VwapThetaConfig
from app.vwap_theta import (
    VwapThetaKillSwitchManager,
    VwapThetaLiveTracker,
    _live_xsp_width,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")


def _make_chain(exp: str, spot: float) -> pl.DataFrame:
    # 15Δ Put around spot-30, 15Δ Call around spot+30, with 10w/15w/20w protective wings
    kp = round((spot - 30.0) / 5.0) * 5.0
    kc = round((spot + 30.0) / 5.0) * 5.0
    return pl.DataFrame(
        {
            "expiration": [exp] * 8,
            "strike": [kp, kp - 10.0, kp - 15.0, kp - 20.0, kc, kc + 10.0, kc + 15.0, kc + 20.0],
            "right": ["P", "P", "P", "P", "C", "C", "C", "C"],
            "bid": [2.20, 1.30, 0.95, 0.70, 2.10, 1.20, 0.85, 0.60],
            "ask": [2.35, 1.45, 1.10, 0.85, 2.25, 1.35, 1.00, 0.75],
            "mid": [2.28, 1.38, 1.03, 0.78, 2.18, 1.28, 0.93, 0.68],
            "delta": [-0.15, -0.09, -0.07, -0.05, 0.15, 0.09, 0.07, 0.05],
            "gamma": [0.01] * 8,
            "open_interest": [1000.0] * 8,
            "iv": [0.16] * 8,
        }
    )


def _snap(y: int, m: int, d: int, hh: int, mm: int, spot: float, vix: float = 17.5) -> RawMarketSnapshot:
    dt = datetime(y, m, d, hh, mm, 10, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    exp = f"{y:04d}-{m:02d}-{d:02d}"
    return RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt,
        spot=spot,
        vix=vix,
        vix1d=vix,
        chain=_make_chain(exp, spot),
        source="THETADATA",
    )


def test_vwap_theta_consolidated_routing_and_strict_3k_5k_exclusion():
    assert "VWAP_THETA" in LIVE_GMAIL_SOURCE_TAGS
    assert "VWAP_THETA" in ALL_CONSOLIDATED_STRATEGIES
    assert "VWAP_THETA" in STRATEGY_DISPLAY_META
    assert "VWAP_THETA" not in THREE_K_GMAIL_SOURCE_TAGS
    assert "VWAP_THETA" not in FIVE_K_GMAIL_SOURCE_TAGS


def test_xsp_live_width_integer_mapping():
    assert _live_xsp_width(10) == 1.0
    assert _live_xsp_width(15) == 2.0
    assert _live_xsp_width(20) == 2.0


def test_vwap_theta_dual_tranche_live_and_settlement(tmp_path: Path):
    tracker = VwapThetaLiveTracker()
    ks = VwapThetaKillSwitchManager(tmp_path / "vt_ks.json")
    cfg = VwapThetaConfig(instrument="SPX", width_pts=20, delta_tier=15, enable_0935=True, enable_1300=True)

    # Seed morning open at 6000 -> rises to 6012 by 09:35 (Spot > VWAP -> Bull Put!)
    tracker.evaluate_and_step(_snap(2026, 7, 15, 8, 30, 6000.0), cfg, ks.get_status(), False, True)
    r1, ev1, sk1 = tracker.evaluate_and_step(_snap(2026, 7, 15, 9, 35, 6012.0), cfg, ks.get_status(), False, True)
    assert len(ev1) == 1
    assert ev1[0].event_type == "NEW_TICKET"
    assert ev1[0].strategy == "BULL_PUT_SPREAD"
    assert ev1[0].details.get("source_tag") == "VWAP_THETA"
    assert r1.tranche_0935.triggered is not None
    assert r1.tranche_0935.triggered.side == "BULL_PUT"
    assert sk1 == []

    # At 13:00 CST, Spot 6015 > VWAP -> Tranche 2 Bull Put fires!
    r2, ev2, _ = tracker.evaluate_and_step(_snap(2026, 7, 15, 13, 0, 6015.0), cfg, ks.get_status(), False, True)
    assert len(ev2) == 1
    assert ev2[0].strategy == "BULL_PUT_SPREAD"
    assert r2.tranche_1300.triggered is not None
    norm = normalize_vwap_theta_alert(r2.tranche_1300.triggered)
    assert norm.strategy_id == "VWAP_THETA"
    assert norm.direction == "BULLISH"

    # At 15:00 CST, settles both tranches to cash settlement and emits KS records
    r3, _, sk3 = tracker.evaluate_and_step(_snap(2026, 7, 15, 15, 0, 6020.0), cfg, ks.get_status(), False, True)
    assert len(sk3) == 2
    assert r3.tranche_0935.triggered is not None and r3.tranche_0935.triggered.settled is True
    assert r3.tranche_1300.triggered is not None and r3.tranche_1300.triggered.settled is True


def test_vwap_theta_bear_call_with_gap_up_trap_overlap_advisory(tmp_path: Path):
    tracker = VwapThetaLiveTracker()
    ks = VwapThetaKillSwitchManager(tmp_path / "vt_ks2.json")
    cfg = VwapThetaConfig(instrument="SPX", width_pts=20, delta_tier=15, enable_0935=True, enable_1300=True)

    # Open 6020, drops to 6005 by 09:35 (Spot < VWAP -> Bear Call!) with Gap-Up Trap active
    tracker.evaluate_and_step(_snap(2026, 7, 16, 8, 30, 6020.0), cfg, ks.get_status(), True, True)
    r1, ev1, _ = tracker.evaluate_and_step(_snap(2026, 7, 16, 9, 35, 6005.0), cfg, ks.get_status(), True, True)
    assert len(ev1) == 1
    assert ev1[0].strategy == "BEAR_CALL_SPREAD"
    assert r1.tranche_0935.triggered is not None
    assert r1.tranche_0935.triggered.gap_up_trap_overlap is True
    assert "Gap-Up Trap Bear Call Active" in ev1[0].title

    # At 13:00 CST, still below VWAP -> Tranche 2 (Bull Put Only) must NOT fire!
    r2, ev2, _ = tracker.evaluate_and_step(_snap(2026, 7, 16, 13, 0, 6002.0), cfg, ks.get_status(), True, True)
    assert ev2 == []
    assert r2.tranche_1300.triggered is None
