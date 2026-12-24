from __future__ import annotations

from datetime import datetime, timezone

import polars as pl

from app.bwb_desk import (
    BWB_SHADOW_TRANCHES,
    BwbLiveAlertTracker,
    evaluate_bwb_live,
)
from app.consolidated_alerts import build_consolidated_live_alerts
from app.models import (
    BwbBacktestRequest,
    BwbSimRequest,
    RawMarketSnapshot,
)


def _sample_snapshot(hour_cst: int, minute_cst: int = 5) -> RawMarketSnapshot:
    # 2026-07-15 is CDT (UTC-5)
    ts = datetime(2026, 7, 15, hour_cst + 5, minute_cst, 0, tzinfo=timezone.utc)
    rows = []
    spot = 6000.0
    for strike in range(5950, 6055, 5):
        dist = abs(strike - spot)
        rows.append(
            {
                "expiration": "2026-07-15",
                "strike": float(strike),
                "right": "P",
                "bid": max(0.5, 18.0 - dist * 0.25),
                "ask": max(0.7, 18.4 - dist * 0.25),
                "mid": max(0.6, 18.2 - dist * 0.25),
                "iv": 0.16 + max(0.0, (spot - strike) / 500.0) * 0.08,
                "delta": -max(0.05, min(0.95, 0.50 - (spot - strike) * 0.01)),
                "gamma": 0.01,
                "open_interest": 1000,
            }
        )
        rows.append(
            {
                "expiration": "2026-07-15",
                "strike": float(strike),
                "right": "C",
                "bid": max(0.5, 18.0 - dist * 0.25),
                "ask": max(0.7, 18.4 - dist * 0.25),
                "mid": max(0.6, 18.2 - dist * 0.25),
                "iv": 0.15 + max(0.0, (strike - spot) / 800.0) * 0.02,
                "delta": max(0.05, min(0.95, 0.50 - (strike - spot) * 0.01)),
                "gamma": 0.01,
                "open_interest": 1000,
            }
        )
    return RawMarketSnapshot(
        ticker="SPX",
        timestamp=ts,
        spot=spot,
        vix=17.5,
        vix1d=14.0,
        chain=pl.DataFrame(rows),
    )


def test_bwb_request_defaults_to_b3_only() -> None:
    bt_req = BwbBacktestRequest()
    sim_req = BwbSimRequest(date="2026-07-15")
    assert bt_req.tranche_mode == "B3_ONLY"
    assert sim_req.tranche_mode == "B3_ONLY"
    assert BWB_SHADOW_TRANCHES == {"B1_0900_PUT_BWB", "B2_1200_PUT_BWB_25D"}


def test_bwb_live_and_tracker_block_b1_and_b2_shadow_tranches() -> None:
    # 09:05 CST is right inside B1's entry window; B1 must still be blocked as PAPER / SHADOW ONLY.
    snap_0905 = _sample_snapshot(9, 5)
    resp = evaluate_bwb_live(
        snap_0905,
        source="LIVE_FEED",
        open_price=5990.0,
        open_vix=16.5,
        rv_intra=11.0,
    )
    by_id = {t.tranche: t for t in resp.tranches}
    for shadow_id in ("B1_0900_PUT_BWB", "B2_1200_PUT_BWB_25D"):
        tr = by_id[shadow_id]
        assert tr.is_shadow_only is True
        assert tr.readiness == "STAND_DOWN"
        assert tr.recommendation is None
        assert tr.triggered_alert is None
        assert tr.gates[0].key == "shadow_only"
        assert tr.gates[0].status == "FAIL"
        assert "PAPER / SHADOW ONLY" in tr.gates[0].value

    # B3 should remain active (not shadow-only).
    b3 = by_id["B3_1300_CALL_BWB"]
    assert b3.is_shadow_only is False
    assert all(g.key != "shadow_only" for g in b3.gates)

    # Tracker must never emit alerts for B1 at 09:05 or B2 at 12:05.
    tracker = BwbLiveAlertTracker()
    tracker.seed_intraday_context("2026-07-15", open_price=5990.0, open_vix=16.5)
    _, events_0905 = tracker.process_snapshot(snap_0905)
    assert events_0905 == []

    snap_1205 = _sample_snapshot(12, 5)
    _, events_1205 = tracker.process_snapshot(snap_1205)
    assert events_1205 == []


def test_consolidated_live_alerts_shows_b3_only_and_b1_b2_shadow() -> None:
    snap = _sample_snapshot(12, 30)
    bwb_live = evaluate_bwb_live(snap, source="LIVE_FEED", open_price=5990.0, open_vix=16.5, rv_intra=11.0)
    consolidated = build_consolidated_live_alerts(
        session_date="2026-07-15",
        now_utc=snap.timestamp,
        bwb_live=bwb_live,
    )
    bwb_desk = next(d for d in consolidated.desks if d.strategy_id == "BWB_DESK")
    assert "B3 Only" in bwb_desk.window_label
    assert "B1/B2 Shadow" in bwb_desk.window_label
    assert "B3 13:00 Live" in bwb_desk.detail
    assert "B1/B2 Shadow" in bwb_desk.detail
