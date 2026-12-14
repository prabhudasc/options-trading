from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.consolidated_alerts import (
    build_consolidated_live_alerts,
    normalize_db_alert_fallback,
)
from app.main import create_app
from app.models import (
    AlertEvent,
    CrowdedFlowSpreadCandidate,
    CrowdedFlowTriggeredAlert,
    GammaFlipCandidate,
    GammaFlipTriggeredAlert,
    Last30mSpreadCandidate,
    Last30mTriggeredAlert,
    LiveAlertRecord,
    LiveSessionStatus,
    MiddayButterflyCandidate,
    MiddayButterflyTriggeredAlert,
    PostMocAltSpread,
    PostMocSignal,
    PostMocTriggeredAlert,
    WallBreakCandidate,
    WallBreakTriggeredAlert,
)


def _sample_alerts(session_date: str = "2026-12-07"):
    live_ic = LiveAlertRecord(
        id=101,
        trade_date=session_date,
        triggered_at=f"{session_date}T15:45:00+00:00",  # 09:45 CST
        ticker="SPX",
        strategy="IRON_CONDOR",
        contract="SPX 7615/7605P · 7690/7700C",
        expiration=session_date,
        strike=7615.0,
        delta=-0.16,
        macro_regime="MEAN_REVERSION",
        sub_regime="CALM_CONTANGO",
        ticker_price_at_alert=7652.5,
        entry_price=2.45,
        take_profit=0.0,
        stop_loss=10.0,
        status="OPEN",
    )
    live_spy = LiveAlertRecord(
        id=102,
        trade_date=session_date,
        triggered_at=f"{session_date}T15:15:00+00:00",  # 09:15 CST
        ticker="SPY",
        strategy="LONG_CALL",
        contract="SPY 605 C",
        expiration=session_date,
        strike=605.0,
        delta=0.31,
        macro_regime="TREND_VOLATILE",
        sub_regime="MOMENTUM_BULL",
        ticker_price_at_alert=603.2,
        entry_price=1.20,
        take_profit=1.80,
        stop_loss=0.84,
        exit_price=1.80,
        exit_spot=606.1,
        profit_loss=0.60,
        profit_loss_pct=50.0,
        profit_loss_contract=60.0,
        exit_reason="TAKE_PROFIT",
        closed_at=f"{session_date}T15:40:00+00:00",
        status="CLOSED",
    )
    gf_cand = GammaFlipCandidate(
        strategy="LONG_CALL",
        right="C",
        expiration=session_date,
        strike=7660.0,
        delta_tier="45D_OTM",
        bid=10.60,
        ask=10.80,
        mid=10.70,
        limit_entry=10.75,
        spread_cost=0.20,
        spread_pct=0.0185,
        delta=0.45,
        gamma=0.012,
        iv=0.18,
        max_risk_contract=1081.3,
        limit_risk_contract=1076.3,
        stop_loss_price=7.02,
        stop_loss_risk_contract=380.6,
        trail_arm_price=15.12,
        trail_floor_price=12.42,
        take_profit_price=27.00,
        time_stop_minutes=45,
        breakeven=7670.8,
        gamma_flip_level=7655.0,
        dist_from_gflip_pts=5.0,
        passes_liquidity_guard=True,
        passes_risk_cap=True,
        order_ticket_text="BUY 1x SPX 7660C @ $10.80 Ask",
    )
    gf_fired = GammaFlipTriggeredAlert(
        alert_id=201,
        session_date=session_date,
        triggered_at=f"{session_date}T16:10:00+00:00",  # 10:10 CST
        triggered_time_cst="10:10:00 CST",
        ticker="SPX",
        direction="LONG_CALL",
        spot_at_trigger=7658.0,
        gamma_flip_level=7655.0,
        net_gex=1.2e9,
        vix=17.5,
        ema9=7654.0,
        atr14=4.5,
        mom5=6.2,
        primary=gf_cand,
        status="OPEN",
        current_bid=16.0,
        peak_bid=16.5,
        trail_armed=True,
        active_stop_price=13.2,
        unrealized_pnl=517.4,
        unrealized_roi_pct=47.9,
        minutes_held=12,
        minutes_remaining=33,
    )
    mb_cand = MiddayButterflyCandidate(
        expiration=session_date,
        center_strike=7400.0,
        long_call_strike=7420.0,
        long_put_strike=7380.0,
        wing_width=20.0,
        short_call_bid=7.0,
        short_call_ask=7.2,
        short_call_mid=7.1,
        short_put_bid=6.9,
        short_put_ask=7.1,
        short_put_mid=7.0,
        long_call_bid=0.6,
        long_call_ask=0.8,
        long_call_mid=0.7,
        long_put_bid=0.5,
        long_put_ask=0.7,
        long_put_mid=0.6,
        credit_mid=12.8,
        credit_limit=12.6,
        credit_natural=12.4,
        net_credit_contract=1254.8,
        max_risk_contract=745.2,
        reward_to_risk=1.68,
        lower_breakeven=7387.4,
        upper_breakeven=7412.6,
        profit_zone_pts=25.2,
        order_ticket_text="IRON BUTTERFLY 1x SPX BUY 7380P / SELL 7400P+C / BUY 7420C @ $12.60 Limit Credit",
    )
    mb_fired = MiddayButterflyTriggeredAlert(
        alert_id=202,
        session_date=session_date,
        triggered_at=f"{session_date}T18:01:00+00:00",  # 12:01 CST
        triggered_time_cst="12:01:00 CST",
        ticker="SPX",
        spot_at_trigger=7401.2,
        net_gex=18.5e9,
        vix=17.2,
        vix1d=11.4,
        primary_20w=mb_cand,
    )
    wb_cand = WallBreakCandidate(
        strategy="BEAR_PUT_DEBIT",
        right="P",
        expiration=session_date,
        long_strike=7360.0,
        short_strike=7345.0,
        wing_width=15.0,
        long_bid=6.0,
        long_ask=6.2,
        long_mid=6.1,
        long_delta=-0.50,
        short_bid=1.5,
        short_ask=1.7,
        short_mid=1.6,
        short_delta=-0.20,
        debit_mid=4.5,
        debit_limit=4.6,
        debit_natural=4.7,
        spread_cost=0.40,
        debit_pct_of_width=0.31,
        max_risk_contract=462.6,
        max_profit_contract=1037.4,
        reward_to_risk=2.24,
        breakeven=7355.4,
        wall_level=7365.0,
        wall_distance_pts=4.0,
        order_ticket_text="BEAR PUT DEBIT 1x SPX BUY 7360P / SELL 7345P (15-Wide) @ $4.60 Limit Debit",
    )
    wb_fired = WallBreakTriggeredAlert(
        alert_id=203,
        session_date=session_date,
        triggered_at=f"{session_date}T19:15:00+00:00",  # 13:15 CST
        triggered_time_cst="13:15:00 CST",
        ticker="SPX",
        direction="BEAR_PUT_DEBIT",
        spot_at_trigger=7361.0,
        wall_level=7365.0,
        net_gex=-9.5e9,
        vix=19.4,
        vix1d=14.1,
        primary_15w=wb_cand,
    )
    l30_cand = Last30mSpreadCandidate(
        strategy="BULL_PUT_SPREAD",
        right="P",
        expiration=session_date,
        short_strike=7350.0,
        long_strike=7340.0,
        wing_width=10.0,
        short_delta=-0.30,
        short_bid=2.4,
        short_ask=2.6,
        short_mid=2.5,
        long_bid=0.9,
        long_ask=1.1,
        long_mid=1.0,
        credit_mid=1.5,
        credit_limit=1.4,
        credit_natural=1.3,
        net_credit_contract=137.4,
        max_risk_contract=862.6,
        return_on_risk_pct=15.9,
        breakeven=7348.6,
        distance_to_short_pts=12.0,
        wall_level=7345.0,
        wall_distance_pts=17.0,
        order_ticket_text="BULL PUT 1x SPX SELL 7350P / BUY 7340P (10-Wide) @ $1.40 Limit Credit",
    )
    l30_fired = Last30mTriggeredAlert(
        alert_id=204,
        session_date=session_date,
        triggered_at=f"{session_date}T20:30:10+00:00",  # 14:30 CST
        triggered_time_cst="14:30:10 CST",
        ticker="SPX",
        strategy="BULL_PUT_SPREAD",
        spot_at_trigger=7362.0,
        day_open=7340.0,
        day_change_pts=22.0,
        net_gex=14.2e9,
        wall_level=7345.0,
        wall_distance_pts=17.0,
        primary_10w=l30_cand,
        settled_spot=7368.0,
        settled_limit_pnl=137.4,
    )
    pm_sig = PostMocSignal(
        status="SIGNAL_FIRED",
        session_date=session_date,
        triggered_time_cst="14:51:05 CST",
        spot_1449=7360.0,
        spot_1451=7365.2,
        moc_shock_pts=5.2,
        shock_threshold_pts=3.5,
        direction="BULL_PUT_SPREAD",
        right="P",
        expiration=session_date,
        short_strike=7365.0,
        long_strike=7355.0,
        wing_width=10.0,
        credit_mid=2.10,
        credit_limit=2.00,
        credit_natural=1.85,
        net_credit_contract=197.4,
        max_risk_contract=802.6,
        breakeven=7363.0,
        catastrophe_sl_debit=6.00,
        catastrophe_sl_note="3.0× Credit Catastrophe SL @ $6.00 mark",
        order_ticket_text="POST-MOC BULL PUT 1x SPX 2026-12-07 • SELL 7365P / BUY 7355P (10-Wide) @ $2.00 Limit Credit",
        headline="MOC BUY WAVE (+5.20 pts) → BULL PUT 7365/7355P (10w)",
        detail="Hold 9m to 15:00 CST cash settle.",
        conservative_otm=PostMocAltSpread(
            short_strike=7360.0,
            long_strike=7350.0,
            wing_width=10.0,
            credit_mid=1.00,
            credit_limit=0.95,
            credit_natural=0.85,
            net_credit_contract=92.4,
            max_risk_contract=907.6,
            breakeven=7359.05,
            order_ticket_text="POST-MOC CONSERVATIVE (+5pt OTM) BULL PUT 1x SPX 2026-12-07 • SELL 7360P / BUY 7350P (10-Wide) @ $0.95 Limit Credit",
        ),
    )
    pm_fired = PostMocTriggeredAlert(
        alert_id=205,
        session_date=session_date,
        triggered_at=f"{session_date}T20:51:05+00:00",  # 14:51 CST
        triggered_time_cst="14:51:05 CST",
        ticker="SPX",
        signal=pm_sig,
    )
    cf_cand = CrowdedFlowSpreadCandidate(
        label="STANDARD (15pt OTM · 91.7% WR)",
        direction="BEAR_CALL_SPREAD",
        right="C",
        expiration=session_date,
        short_strike=7415.0,
        long_strike=7425.0,
        wing_width=10.0,
        otm_distance_pts=15.0,
        short_delta=0.14,
        short_bid=1.40,
        short_ask=1.50,
        short_mid=1.45,
        long_bid=0.35,
        long_ask=0.45,
        long_mid=0.40,
        credit_mid=1.05,
        credit_limit=1.00,
        credit_natural=0.95,
        net_credit_contract=97.4,
        max_risk_contract=902.6,
        return_on_risk_pct=10.8,
        breakeven=7416.0,
        distance_to_short_pts=14.8,
        order_ticket_text="CROWDED-FLOW FADE BEAR CALL 1x SPX 2026-12-07 • SELL 7415C / BUY 7425C (10-Wide, 15pt OTM) @ $1.00 Limit Credit",
    )
    cf_alt = CrowdedFlowSpreadCandidate(
        label="CONSERVATIVE (20pt OTM · λ ≤ 8 · 96.4% WR)",
        direction="BEAR_CALL_SPREAD",
        right="C",
        expiration=session_date,
        short_strike=7420.0,
        long_strike=7430.0,
        wing_width=10.0,
        otm_distance_pts=20.0,
        short_delta=0.09,
        short_bid=0.80,
        short_ask=0.90,
        short_mid=0.85,
        long_bid=0.20,
        long_ask=0.30,
        long_mid=0.25,
        credit_mid=0.60,
        credit_limit=0.55,
        credit_natural=0.50,
        net_credit_contract=52.4,
        max_risk_contract=947.6,
        return_on_risk_pct=5.5,
        breakeven=7420.55,
        distance_to_short_pts=19.8,
        order_ticket_text="CROWDED-FLOW CONSERVATIVE (20pt OTM, λ≤8) BEAR CALL 1x SPX 2026-12-07 • SELL 7420C / BUY 7430C (10-Wide) @ $0.55 Limit Credit",
    )
    cf_fired = CrowdedFlowTriggeredAlert(
        alert_id=206,
        session_date=session_date,
        triggered_at=f"{session_date}T17:45:00+00:00",  # 11:45 CST
        triggered_time_cst="11:45:00 CST",
        ticker="SPX",
        direction="BEAR_CALL_SPREAD",
        spot_at_trigger=7400.2,
        aggr_ofi_15m=3120.0,
        kyles_lambda=5.4,
        amihud=1.15,
        markout_1m=-0.04,
        primary=cf_cand,
        conservative_alt=cf_alt,
    )
    return [live_ic, live_spy], gf_fired, mb_fired, wb_fired, l30_fired, pm_fired, cf_fired


def test_build_consolidated_merges_all_seven_desks_with_legs_and_filters() -> None:
    session_date = "2026-12-07"
    live_rows, gf_fired, mb_fired, wb_fired, l30_fired, pm_fired, cf_fired = _sample_alerts(session_date)
    now_utc = datetime(2026, 12, 7, 21, 5, 0, tzinfo=timezone.utc)

    res = build_consolidated_live_alerts(
        session_date=session_date,
        now_utc=now_utc,
        ticker_filter="ALL",
        spot=7368.0,
        net_gex=14.2e9,
        vix=17.2,
        vix1d=11.4,
        is_live_feed=True,
        live_session_status=LiveSessionStatus(
            active=True,
            session_date=session_date,
            current_time_cst="14:52:00 CST",
            feed_mode="THETADATA_AUTO",
            feed_active=True,
        ),
        live_alert_rows=live_rows,
        last30m_fired=l30_fired,
        butterfly_fired=mb_fired,
        wall_break_fired=wb_fired,
        gamma_flip_fired=gf_fired,
        post_moc_fired=pm_fired,
        crowded_flow_fired=cf_fired,
    )

    assert len(res.desks) == 10
    assert [d.strategy_id for d in res.desks] == [
        "GAMMA_FLIP",
        "LIVE_ALERTS",
        "IRON_CONDOR",
        "LONG_STRANGLE_ME",
        "CROWDED_FLOW",
        "MIDDAY_BUTTERFLY",
        "WALL_BREAK",
        "LAST_30_MINS",
        "POST_MOC",
        "LAST_5_MINS",
    ]
    assert res.summary.total_fired == 8
    assert res.summary.active_count == 6  # IC OPEN, GF OPEN, CF ACTIVE, MB ACTIVE, WB ACTIVE, POST_MOC ACTIVE
    assert res.summary.closed_count == 2  # SPY CLOSED (+$60), Last 30m SETTLED (+$137.40)
    assert res.summary.realized_or_settled_pnl == 197.4

    # Newest first order: Post-MOC (14:51) -> Last 30m (14:30) -> Wall-Break (13:15) -> Butterfly (12:01) -> Crowded-Flow (11:45) -> GF (10:10) -> IC (09:45) -> SPY (09:15)
    assert [a.strategy_id for a in res.alerts] == [
        "POST_MOC",
        "LAST_30_MINS",
        "WALL_BREAK",
        "MIDDAY_BUTTERFLY",
        "CROWDED_FLOW",
        "GAMMA_FLIP",
        "IRON_CONDOR",
        "LIVE_ALERTS",
    ]

    # Verify exact 2-leg Crowded-Flow Fade Bear Call Spread checklist
    cf_item = next(a for a in res.alerts if a.strategy_id == "CROWDED_FLOW")
    assert [(l.action, l.option_type, l.strike) for l in cf_item.legs] == [
        ("SELL", "CALL", 7415.0),
        ("BUY", "CALL", 7425.0),
    ]
    assert cf_item.order_side == "CREDIT"
    assert cf_item.strategy_href == "/crowded-flow"
    assert any("Alt 20pt OTM" in t and "7420/7430C" in t for t in cf_item.context_tags)

    # Verify exact 2-leg Post-MOC Bull Put Spread checklist
    pm_item = next(a for a in res.alerts if a.strategy_id == "POST_MOC")
    assert [(l.action, l.option_type, l.strike) for l in pm_item.legs] == [
        ("SELL", "PUT", 7365.0),
        ("BUY", "PUT", 7355.0),
    ]
    assert pm_item.order_side == "CREDIT"
    assert pm_item.strategy_href == "/predicted-close"
    assert "3.0× SL $6.00" in pm_item.exit_rule_label
    assert any("Alt +5pt OTM" in t and "7360/7350P" in t for t in pm_item.context_tags)

    # Verify exact 4-leg Robinhood checklists for Iron Butterfly & Iron Condor
    mb_item = next(a for a in res.alerts if a.strategy_id == "MIDDAY_BUTTERFLY")
    assert [(l.action, l.option_type, l.strike) for l in mb_item.legs] == [
        ("BUY", "PUT", 7380.0),
        ("SELL", "PUT", 7400.0),
        ("SELL", "CALL", 7400.0),
        ("BUY", "CALL", 7420.0),
    ]
    assert mb_item.order_side == "CREDIT"

    ic_item = next(a for a in res.alerts if a.uid == "iron_condor:101")
    assert ic_item.strategy_id == "IRON_CONDOR"
    assert ic_item.strategy_href == "/iron-condor"
    assert [(l.action, l.option_type, l.strike) for l in ic_item.legs] == [
        ("BUY", "PUT", 7605.0),
        ("SELL", "PUT", 7615.0),
        ("SELL", "CALL", 7690.0),
        ("BUY", "CALL", 7700.0),
    ]
    assert ic_item.order_side == "CREDIT"

    # Ticker filter SPY returns strictly SPY alerts
    res_spy = build_consolidated_live_alerts(
        session_date=session_date,
        now_utc=now_utc,
        ticker_filter="SPY",
        live_alert_rows=live_rows,
        last30m_fired=l30_fired,
        butterfly_fired=mb_fired,
        wall_break_fired=wb_fired,
        gamma_flip_fired=gf_fired,
    )
    assert res_spy.summary.total_fired == 1
    assert res_spy.alerts[0].ticker == "SPY"


def test_sqlite_restart_fallback_rehydrates_alerts_without_duplicates() -> None:
    session_date = "2026-12-07"
    db_fly = AlertEvent(
        id=501,
        timestamp=f"{session_date}T18:02:00+00:00",
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="IRON_CONDOR",
        title="MIDDAY BUTTERFLY (12:00–12:15 CST) • ATM 7400 (20-Wide)",
        message="IRON BUTTERFLY 1x SPX BUY 7380P / SELL 7400P+C / BUY 7420C",
        details={
            "source_tag": "MIDDAY_BUTTERFLY",
            "session_date": session_date,
            "triggered_cst": "12:02:00 CST",
            "primary_20w": "7380P / 7400P+C / 7420C (20-Wide)",
            "credit_20w": "$12.60 Lim",
            "max_risk_20w": "$745",
            "spot_price": 7400.5,
            "net_gex": "+$18.2B",
        },
    )
    db_gf_entry = AlertEvent(
        id=502,
        timestamp=f"{session_date}T15:30:00+00:00",
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="LONG_CALL",
        title="GAMMA-FLIP CROSS • BUY 7410C",
        message="BUY 1x SPX 7410C",
        details={
            "source_tag": "GAMMA_FLIP",
            "session_date": session_date,
            "time_cst": "09:30:00 CST",
            "direction": "LONG_CALL",
            "primary_ticket": "BUY 1x SPX 2026-12-07 7410C @ $9.50 Ask",
            "entry_ask": 9.5,
            "stop_loss_risk_contract": 335.0,
            "spot": 7405.0,
        },
    )
    db_gf_exit = AlertEvent(
        id=503,
        timestamp=f"{session_date}T16:00:00+00:00",
        ticker="SPX",
        event_type="EXIT_TAKE_PROFIT",
        strategy="LONG_CALL",
        title="GAMMA-FLIP EXIT",
        message="Closed",
        details={
            "source_tag": "GAMMA_FLIP",
            "session_date": session_date,
            "exit_reason": "TRAILING_STOP",
            "exit_natural_pnl": 420.0,
            "exit_roi_pct": 44.2,
            "exit_bid": 13.7,
        },
    )

    db_pm_entry = AlertEvent(
        id=504,
        timestamp=f"{session_date}T20:51:05+00:00",
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="BEAR_CALL_SPREAD",
        title="POST-MOC 14:51 CST (-4.8 pts) • BEAR CALL SPREAD 7360/7370C (10-Wide)",
        message="POST-MOC BEAR CALL 1x SPX SELL 7360C / BUY 7370C (10-Wide) @ $1.95 Limit Credit",
        details={
            "source_tag": "POST_MOC",
            "session_date": session_date,
            "triggered_cst": "14:51:05 CST",
            "direction": "BEAR_CALL_SPREAD",
            "primary_10w": "7360/7370C (10-Wide)",
            "moc_shock_pts": -4.8,
            "spot_price": 7358.2,
            "credit_10w": "$1.95 Lim / $1.80 Nat",
            "max_risk_10w": "$808 (Max +$192)",
        },
    )

    db_cf_entry = AlertEvent(
        id=505,
        timestamp=f"{session_date}T17:45:00+00:00",
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="BEAR_CALL_SPREAD",
        title="CROWDED-FLOW FADE (11:45:00 CST) • BEAR CALL 7415/7425C (15pt OTM)",
        message="CROWDED-FLOW FADE BEAR CALL 1x SPX SELL 7415C / BUY 7425C (10-Wide, 15pt OTM) @ $1.00 Limit Credit",
        details={
            "source_tag": "CROWDED_FLOW",
            "session_date": session_date,
            "triggered_cst": "11:45:00 CST",
            "direction": "BEAR_CALL_SPREAD",
            "primary_10w": "7415/7425C (10-Wide, 15pt OTM)",
            "aggr_ofi_15m": 3120.0,
            "kyles_lambda": 5.4,
            "spot_price": 7400.2,
            "credit_10w": "$1.00 Lim / $0.95 Nat",
            "max_risk_10w": "$903 (Max +$97)",
        },
    )

    rehydrated = normalize_db_alert_fallback(db_fly)
    assert rehydrated is not None
    assert len(rehydrated.legs) == 4
    assert rehydrated.legs[1].strike == 7400.0

    pm_rehydrated = normalize_db_alert_fallback(db_pm_entry)
    assert pm_rehydrated is not None
    assert pm_rehydrated.strategy_id == "POST_MOC"
    assert [(l.action, l.option_type, l.strike) for l in pm_rehydrated.legs] == [
        ("SELL", "CALL", 7360.0),
        ("BUY", "CALL", 7370.0),
    ]

    cf_rehydrated = normalize_db_alert_fallback(db_cf_entry)
    assert cf_rehydrated is not None
    assert cf_rehydrated.strategy_id == "CROWDED_FLOW"
    assert cf_rehydrated.strategy_href == "/crowded-flow"
    assert [(l.action, l.option_type, l.strike) for l in cf_rehydrated.legs] == [
        ("SELL", "CALL", 7415.0),
        ("BUY", "CALL", 7425.0),
    ]

    # When built with empty in-memory dicts, SQLite fallback recovers all 4 and merges GF exit cleanly
    res = build_consolidated_live_alerts(
        session_date=session_date,
        now_utc=datetime(2026, 12, 7, 21, 0, 0, tzinfo=timezone.utc),
        recent_db_alerts=[db_gf_exit, db_fly, db_gf_entry, db_pm_entry, db_cf_entry],
    )
    assert res.summary.total_fired == 4
    gf_item = next(a for a in res.alerts if a.strategy_id == "GAMMA_FLIP")
    assert gf_item.status == "CLOSED"
    assert gf_item.live_pnl == 420.0
    assert gf_item.legs[0].strike == 7410.0


def test_consolidated_live_alerts_rest_endpoint(tmp_path: Path) -> None:
    from app.models import CircuitBreakerState, GexMetrics, MarketStatePayload

    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "test_consolidated.db"),
        thetadata_cache_dir=str(tmp_path / "cache"),
        live_ticks_dir=str(tmp_path / "ticks"),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        # Simulate live market state populated on SPX (regression guard for MarketStatePayload.vix/vix1d)
        app.state.runtime.latest_states["SPX"] = MarketStatePayload(
            timestamp="2026-12-08T14:31:00+00:00",
            ticker="SPX",
            spot=7450.25,
            vix=19.4,
            vix1d=15.1,
            regime="TREND_VOLATILE",
            gex=GexMetrics(
                net_gex=-12_500_000_000.0,
                call_wall=7500.0,
                put_wall=7400.0,
                gamma_flip=7480.0,
                expected_move=42.5,
                profile=[],
            ),
            active_ticket=None,
            circuit_breaker=CircuitBreakerState(active=False, reasons=[]),
        )
        resp = client.get("/api/consolidated-live-alerts")
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["desks"]) == 10
        assert body["ticker_filter"] == "ALL"
        assert body["spot"] > 0
        assert body["vix"] > 0
        assert body["vix1d"] > 0
        assert "summary" in body
        assert isinstance(body["alerts"], list)
