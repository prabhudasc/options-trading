from __future__ import annotations

from datetime import datetime, timezone
import polars as pl

from app.bwb_desk import BwbLiveAlertTracker, evaluate_bwb_tranche_gates
from app.consolidated_alerts import build_consolidated_live_alerts
from app.models import RawMarketSnapshot


def _make_bwb_chain(exp0: str = "2026-06-15") -> pl.DataFrame:
    # ATM = 6000; Put BWB: Buy 6000P @ 12.0, Sell 2x 5990P @ 8.5, Buy 5970P @ 4.0 -> net debit = -1.0 (Net Credit $100!)
    # 25D Put = 5985P with iv=0.22 (vs ATM iv=0.18 -> Put Slope = +4.0v!)
    # 25D Call = 6015C with iv=0.15 (Smile Bfly = 0.5*(22+15) - 18 = +0.5v <= +1.0v!)
    rows = [
        {"expiration": exp0, "strike": 6000.0, "right": "C", "bid": 11.8, "ask": 12.2, "mid": 12.0, "delta": 0.50, "gamma": 0.015, "iv": 0.18, "open_interest": 2000.0},
        {"expiration": exp0, "strike": 6000.0, "right": "P", "bid": 11.8, "ask": 12.2, "mid": 12.0, "delta": -0.50, "gamma": 0.015, "iv": 0.18, "open_interest": 1000.0},
        {"expiration": exp0, "strike": 5990.0, "right": "P", "bid": 8.3, "ask": 8.7, "mid": 8.5, "delta": -0.35, "gamma": 0.012, "iv": 0.20, "open_interest": 1000.0},
        {"expiration": exp0, "strike": 5985.0, "right": "P", "bid": 6.8, "ask": 7.2, "mid": 7.0, "delta": -0.25, "gamma": 0.010, "iv": 0.22, "open_interest": 1000.0},
        {"expiration": exp0, "strike": 5970.0, "right": "P", "bid": 3.8, "ask": 4.2, "mid": 4.0, "delta": -0.12, "gamma": 0.006, "iv": 0.23, "open_interest": 500.0},
        {"expiration": exp0, "strike": 6010.0, "right": "C", "bid": 8.3, "ask": 8.7, "mid": 8.5, "delta": 0.35, "gamma": 0.012, "iv": 0.16, "open_interest": 1000.0},
        {"expiration": exp0, "strike": 6015.0, "right": "C", "bid": 6.3, "ask": 6.7, "mid": 6.5, "delta": 0.25, "gamma": 0.010, "iv": 0.15, "open_interest": 1000.0},
        {"expiration": exp0, "strike": 6030.0, "right": "C", "bid": 3.8, "ask": 4.2, "mid": 4.0, "delta": 0.10, "gamma": 0.005, "iv": 0.15, "open_interest": 500.0},
    ]
    return pl.DataFrame(rows)


def test_bwb_tranche_gates_all_three_rules() -> None:
    # B1: UP_VOL_BID + Put Slope > +1.5v
    ok1, _ = evaluate_bwb_tranche_gates(
        "B1_0900_PUT_BWB", spot=6005.0, open_price=6000.0, vix=17.0, dvix_am=0.3,
        put_skew_slope=2.2, smile_bfly=0.5, rv_intra=11.0, has_valid_candidate=True,
    )
    assert ok1 is True
    bad1, _ = evaluate_bwb_tranche_gates(
        "B1_0900_PUT_BWB", spot=5995.0, open_price=6000.0, vix=17.0, dvix_am=0.3,
        put_skew_slope=2.2, smile_bfly=0.5, rv_intra=11.0, has_valid_candidate=True,
    )
    assert bad1 is False

    # B2: Put Slope > +2.0v + VIX <= 25
    ok2, _ = evaluate_bwb_tranche_gates(
        "B2_1200_PUT_BWB_25D", spot=6000.0, open_price=6000.0, vix=22.0, dvix_am=-0.2,
        put_skew_slope=2.5, smile_bfly=0.8, rv_intra=12.0, has_valid_candidate=True,
    )
    assert ok2 is True
    bad2, _ = evaluate_bwb_tranche_gates(
        "B2_1200_PUT_BWB_25D", spot=6000.0, open_price=6000.0, vix=28.0, dvix_am=1.0,
        put_skew_slope=2.5, smile_bfly=0.8, rv_intra=12.0, has_valid_candidate=True,
    )
    assert bad2 is False

    # B3: Flat Smile <= +1.0v + RV_intra <= 15%
    ok3, _ = evaluate_bwb_tranche_gates(
        "B3_1300_CALL_BWB", spot=6000.0, open_price=6000.0, vix=16.5, dvix_am=-0.1,
        put_skew_slope=1.0, smile_bfly=0.6, rv_intra=12.0, has_valid_candidate=True,
    )
    assert ok3 is True
    bad3, _ = evaluate_bwb_tranche_gates(
        "B3_1300_CALL_BWB", spot=6000.0, open_price=6000.0, vix=16.5, dvix_am=-0.1,
        put_skew_slope=1.0, smile_bfly=0.6, rv_intra=18.5, has_valid_candidate=True,
    )
    assert bad3 is False


def test_bwb_live_tracker_trigger_settle_and_consolidated() -> None:
    tracker = BwbLiveAlertTracker()
    # 08:30 CDT (13:30 UTC) open bar
    t_open = datetime(2026, 6, 15, 13, 30, 0, tzinfo=timezone.utc)
    tracker.process_snapshot(RawMarketSnapshot(timestamp=t_open, ticker="SPX", spot=6000.0, vix=17.0, vix1d=14.0, chain=_make_bwb_chain(), source="THETADATA"))

    # 09:00 CDT (14:00 UTC): B1 is demoted to PAPER / SHADOW ONLY -> must NOT emit live alert
    t_0900 = datetime(2026, 6, 15, 14, 0, 0, tzinfo=timezone.utc)
    _, events_b1 = tracker.process_snapshot(RawMarketSnapshot(timestamp=t_0900, ticker="SPX", spot=6001.0, vix=17.5, vix1d=14.2, chain=_make_bwb_chain(), source="THETADATA"))
    assert len(events_b1) == 0

    # 13:00 CDT (18:00 UTC): Smile Bfly=+0.5v <= +1.0v, calm RV_intra -> active B3_1300_CALL_BWB fires!
    t_1300 = datetime(2026, 6, 15, 18, 0, 0, tzinfo=timezone.utc)
    resp, events = tracker.process_snapshot(RawMarketSnapshot(timestamp=t_1300, ticker="SPX", spot=6000.0, vix=16.5, vix1d=13.5, chain=_make_bwb_chain(), source="THETADATA"))
    assert len(events) == 1
    assert events[0][0] == "B3_1300_CALL_BWB"
    assert events[0][1].strategy == "BROKEN_WING_BUTTERFLY"
    assert resp.triggered_alerts[0].candidate.zero_risk_side == "DOWNSIDE"

    cons = build_consolidated_live_alerts(
        session_date="2026-06-15",
        now_utc=t_1300,
        spot=6000.0,
        vix=16.5,
        vix1d=13.5,
        is_live_feed=True,
        bwb_live=resp,
        bwb_fired=resp.triggered_alerts,
    )
    assert any(d.strategy_id == "BWB_DESK" and d.status == "FIRED" for d in cons.desks)
    assert any(a.strategy_id == "BWB_DESK" for a in cons.alerts)

    # 15:00 CDT (20:00 UTC) cash settle at 6010 (dead center of B3 short strike 6010C -> max profit!)
    t_1500 = datetime(2026, 6, 15, 20, 0, 0, tzinfo=timezone.utc)
    resp_end, ev_end = tracker.process_snapshot(RawMarketSnapshot(timestamp=t_1500, ticker="SPX", spot=6010.0, vix=16.5, vix1d=13.5, chain=_make_bwb_chain(), source="THETADATA"))
    assert len(ev_end) == 0
    assert resp_end.triggered_alerts[0].settled_cob_pnl is not None
    assert resp_end.triggered_alerts[0].settled_cob_pnl > 1000.0
