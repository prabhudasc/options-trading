from __future__ import annotations

from datetime import datetime, timezone

import polars as pl
import pytest

from app.consolidated_alerts import build_consolidated_live_alerts
from app.midday_diagonal import (
    MiddayDiagonalLiveAlertTracker,
    build_midday_diagonal_candidate,
    evaluate_midday_diagonal_gates,
    evaluate_midday_diagonal_live,
)
from app.models import RawMarketSnapshot


def _make_0dte_1dte_chain(
    spot: float = 6000.0,
    exp0: str = "2026-06-15",
    exp1: str = "2026-06-16",
    call_oi: float = 5000.0,
    put_oi: float = 1000.0,
    m0_put_atm: float = 12.0,
    m1_put_otm: float = 20.0,
    m0_call_30d: float = 8.0,
    m1_call_60d: float = 52.0,
) -> pl.DataFrame:
    rows = [
        # 0DTE ATM Call & Put (controls Net GEX sign via call_oi vs put_oi)
        {"expiration": exp0, "strike": 6000.0, "right": "C", "bid": 11.8, "ask": 12.2, "mid": 12.0, "delta": 0.50, "gamma": 0.015, "iv": 0.18, "open_interest": call_oi},
        {"expiration": exp0, "strike": 6000.0, "right": "P", "bid": m0_put_atm - 0.2, "ask": m0_put_atm + 0.2, "mid": m0_put_atm, "delta": -0.50, "gamma": 0.015, "iv": 0.18, "open_interest": put_oi},
        # 0DTE 30D Call & Put for PT-1b
        {"expiration": exp0, "strike": 6025.0, "right": "C", "bid": m0_call_30d - 0.2, "ask": m0_call_30d + 0.2, "mid": m0_call_30d, "delta": 0.30, "gamma": 0.010, "iv": 0.18, "open_interest": 100.0},
        {"expiration": exp0, "strike": 5975.0, "right": "P", "bid": 7.8, "ask": 8.2, "mid": 8.0, "delta": -0.30, "gamma": 0.010, "iv": 0.18, "open_interest": 100.0},
        # 1DTE (ATM - 15) Put for SF-2b
        {"expiration": exp1, "strike": 5985.0, "right": "P", "bid": m1_put_otm - 0.2, "ask": m1_put_otm + 0.2, "mid": m1_put_otm, "delta": -0.42, "gamma": 0.008, "iv": 0.17, "open_interest": 200.0},
        # 1DTE 60D Call & Put for PT-1b
        {"expiration": exp1, "strike": 5980.0, "right": "C", "bid": m1_call_60d - 0.3, "ask": m1_call_60d + 0.3, "mid": m1_call_60d, "delta": 0.60, "gamma": 0.008, "iv": 0.19, "open_interest": 200.0},
        {"expiration": exp1, "strike": 6020.0, "right": "P", "bid": 51.7, "ask": 52.3, "mid": 52.0, "delta": -0.60, "gamma": 0.008, "iv": 0.19, "open_interest": 200.0},
    ]
    return pl.DataFrame(rows)


def test_sf2b_gates_put_only_and_dvix_guard() -> None:
    # Qualifying SF-2b: Pos GEX > +$200M, VIX >= 15, Spot >= TWAP, dVIX <= +1.0
    reg, ok, _ = evaluate_midday_diagonal_gates(
        spot=6005.0, open_price=5995.0, twap=6000.0, net_gex=500_000_000.0, vix=17.5, dvix_am=0.4, has_1dte_chain=True
    )
    assert reg == "SF_2B_POS_GEX"
    assert ok is True

    # Blocked when Spot < TWAP (Call fade blocked!)
    reg2, ok2, _ = evaluate_midday_diagonal_gates(
        spot=5995.0, open_price=6000.0, twap=6000.0, net_gex=500_000_000.0, vix=17.5, dvix_am=0.2, has_1dte_chain=True
    )
    assert reg2 == "SF_2B_POS_GEX"
    assert ok2 is False

    # Blocked when dVIX_AM > +1.0
    reg3, ok3, _ = evaluate_midday_diagonal_gates(
        spot=6005.0, open_price=5995.0, twap=6000.0, net_gex=500_000_000.0, vix=17.5, dvix_am=1.4, has_1dte_chain=True
    )
    assert reg3 == "SF_2B_POS_GEX"
    assert ok3 is False


def test_pt1b_gates_neg_gex_and_same_dir_open() -> None:
    # Qualifying PT-1b Bull: Neg GEX < -$200M, VIX >= 20, Spot >= TWAP & Open
    reg, ok, _ = evaluate_midday_diagonal_gates(
        spot=6015.0, open_price=6000.0, twap=6008.0, net_gex=-600_000_000.0, vix=22.5, dvix_am=0.5, has_1dte_chain=True
    )
    assert reg == "PT_1B_NEG_GEX"
    assert ok is True

    # Blocked when TWAP and Open disagree (choppy reversal)
    reg2, ok2, _ = evaluate_midday_diagonal_gates(
        spot=5998.0, open_price=6000.0, twap=5995.0, net_gex=-600_000_000.0, vix=22.5, dvix_am=0.5, has_1dte_chain=True
    )
    assert reg2 == "PT_1B_NEG_GEX"
    assert ok2 is False


def test_live_tracker_sf2b_trigger_mtm_tp_and_consolidated_alerts() -> None:
    tracker = MiddayDiagonalLiveAlertTracker()
    # 1. Morning bar at 09:00 CST (14:00 UTC in June CDT = 09:00 CDT)
    t_am = datetime(2026, 6, 15, 14, 0, 0, tzinfo=timezone.utc)
    snap_am = RawMarketSnapshot(
        timestamp=t_am, ticker="SPX", spot=5995.0, vix=17.0, vix1d=14.0,
        chain=_make_0dte_1dte_chain(call_oi=5000.0, put_oi=1000.0),
        source="THETADATA",
    )
    resp_am, ev_am = tracker.process_snapshot(snap_am)
    assert ev_am is None
    assert resp_am.readiness == "READY_BEFORE_WINDOW"

    # 2. Entry bar at 12:00 CDT (17:00 UTC) -> SF-2b triggers!
    t_1200 = datetime(2026, 6, 15, 17, 0, 0, tzinfo=timezone.utc)
    snap_1200 = RawMarketSnapshot(
        timestamp=t_1200, ticker="SPX", spot=6002.0, vix=17.4, vix1d=14.2,
        chain=_make_0dte_1dte_chain(call_oi=5000.0, put_oi=1000.0, m0_put_atm=12.0, m1_put_otm=20.0),
        source="THETADATA",
    )
    resp_1200, ev_1200 = tracker.process_snapshot(snap_1200)
    assert ev_1200 is not None
    assert ev_1200.strategy == "DIAGONAL_SPREAD"
    assert ev_1200.details["source_tag"] == "MIDDAY_DIAGONAL"
    assert resp_1200.triggered_alert is not None
    assert resp_1200.triggered_alert.candidate.regime == "SF_2B_POS_GEX"
    assert resp_1200.triggered_alert.candidate.short_strike == 6000.0
    assert resp_1200.triggered_alert.candidate.long_strike == 5985.0

    # Verify Consolidated Live Alerts picks up MIDDAY_DIAGONAL desk & fired alert
    cons = build_consolidated_live_alerts(
        session_date="2026-06-15",
        now_utc=t_1200,
        spot=6002.0,
        net_gex=resp_1200.net_gex,
        vix=17.4,
        vix1d=14.2,
        is_live_feed=True,
        diagonal_live=resp_1200,
        diagonal_fired=resp_1200.triggered_alert,
    )
    assert any(d.strategy_id == "MIDDAY_DIAGONAL" and d.status == "FIRED" for d in cons.desks)
    assert any(a.strategy_id == "MIDDAY_DIAGONAL" for a in cons.alerts)

    # 3. Afternoon MTM TP hit (+25% on risk_basis $2,300 -> +$5.75 spread gain -> val_mid >= 13.75)
    t_1330 = datetime(2026, 6, 15, 18, 30, 0, tzinfo=timezone.utc)
    snap_1330 = RawMarketSnapshot(
        timestamp=t_1330, ticker="SPX", spot=6000.0, vix=17.2, vix1d=14.0,
        chain=_make_0dte_1dte_chain(call_oi=5000.0, put_oi=1000.0, m0_put_atm=4.0, m1_put_otm=19.0),
        source="THETADATA",
    )
    resp_1330, ev_1330 = tracker.process_snapshot(snap_1330)
    assert ev_1330 is None  # no duplicate entry
    assert resp_1330.triggered_alert is not None
    assert resp_1330.triggered_alert.exit_reason == "TAKE_PROFIT"
    assert (resp_1330.triggered_alert.settled_cob_pnl or 0.0) > 500.0
