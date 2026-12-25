"""Tests for Opening GEX-Pin Dip Fade Desk (Live, Kill Switch, Backtest, Simulation, Consolidated)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
import pytest

from app.consolidated_alerts import build_consolidated_live_alerts
from app.models import (
    LiveSessionStatus,
    OpeningDipFadeBacktestRequest,
    OpeningDipFadeSimRequest,
    OpeningDipFadeTriggeredAlert,
    RawMarketSnapshot,
)
from app.opening_dip_fade import (
    OpeningDipFadeKillSwitchManager,
    evaluate_opening_dip_fade_live,
    format_opening_dip_fade_alert_event,
    run_opening_dip_fade_backtest,
    simulate_opening_dip_fade_day,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")
REAL_CACHE_DIR = Path(__file__).resolve().parents[1] / "data" / "thetadata_cache"


def _make_synthetic_chain(session_date: str, spot: float, net_gex_positive: bool = True) -> pl.DataFrame:
    rows = []
    for k in range(int(spot - 60), int(spot + 65), 5):
        # Calls create positive GEX, Puts create negative GEX
        call_oi = 5000.0 if net_gex_positive else 200.0
        put_oi = 400.0 if net_gex_positive else 5000.0
        dist = (spot - k) / spot
        # Rough put delta ~ -0.25 around spot - 20
        put_delta = max(-0.95, min(-0.02, -0.50 + (spot - k) * 0.0125))
        p_mid = max(0.30, 12.0 - (spot - k) * 0.35)
        rows.append(
            {
                "expiration": session_date,
                "strike": float(k),
                "right": "C",
                "bid": 8.0,
                "ask": 8.2,
                "mid": 8.1,
                "delta": 0.45,
                "gamma": 0.015,
                "iv": 0.16,
                "open_interest": call_oi,
            }
        )
        rows.append(
            {
                "expiration": session_date,
                "strike": float(k),
                "right": "P",
                "bid": round(max(0.20, p_mid - 0.10), 2),
                "ask": round(p_mid + 0.10, 2),
                "mid": round(p_mid, 2),
                "delta": round(put_delta, 4),
                "gamma": 0.015,
                "iv": 0.17,
                "open_interest": put_oi,
            }
        )
    return pl.DataFrame(rows)


def _make_snapshot(dt_cst: datetime, spot: float, net_gex_positive: bool = True) -> RawMarketSnapshot:
    d_str = dt_cst.date().isoformat()
    return RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt_cst.astimezone(timezone.utc),
        spot=spot,
        vix=15.5,
        vix1d=12.0,
        chain=_make_synthetic_chain(d_str, spot, net_gex_positive=net_gex_positive),
    )


def test_opening_dip_fade_live_gates_and_armed(tmp_path: Path):
    ks = OpeningDipFadeKillSwitchManager(state_path=tmp_path / "odf_ks.json")
    open_spot = 6000.0
    # 08:32 CST -> WAITING_WINDOW
    snap_early = _make_snapshot(datetime(2026, 6, 10, 8, 32, 0, tzinfo=CENTRAL_TZ), 5985.0, True)
    r_early = evaluate_opening_dip_fade_live(snap_early, open_spot, ks.get_state())
    assert r_early.state == "WAITING_WINDOW"

    # 08:38 CST, dip = -0.25% (<= -0.20%), Pos GEX -> ARMED with plain Sell/Buy ticket
    snap_arm = _make_snapshot(datetime(2026, 6, 10, 8, 38, 0, tzinfo=CENTRAL_TZ), 5985.0, True)
    r_arm = evaluate_opening_dip_fade_live(snap_arm, open_spot, ks.get_state())
    assert r_arm.state == "ARMED"
    assert r_arm.candidate is not None
    assert "Sell 1 " in r_arm.candidate.order_ticket_text
    assert "Buy 1 " in r_arm.candidate.order_ticket_text
    assert "STO" not in r_arm.candidate.order_ticket_text
    assert "BTO" not in r_arm.candidate.order_ticket_text

    # Negative GEX -> SCANNING (not ARMED)
    snap_neg = _make_snapshot(datetime(2026, 6, 10, 8, 38, 0, tzinfo=CENTRAL_TZ), 5985.0, False)
    r_neg = evaluate_opening_dip_fade_live(snap_neg, open_spot, ks.get_state())
    assert r_neg.state == "SCANNING"

    # 08:48 CST -> SKIPPED (outside 08:34-08:45 window)
    snap_late = _make_snapshot(datetime(2026, 6, 10, 8, 48, 0, tzinfo=CENTRAL_TZ), 5985.0, True)
    r_late = evaluate_opening_dip_fade_live(snap_late, open_spot, ks.get_state())
    assert r_late.state == "SKIPPED"


def test_opening_dip_fade_kill_switch_trips_and_resets(tmp_path: Path):
    ks_path = tmp_path / "odf_ks.json"
    ks = OpeningDipFadeKillSwitchManager(state_path=ks_path)
    # 3 trades below min_trades=4 -> still inactive
    ks.record_trade("2026-01-05", -800.0)
    ks.record_trade("2026-01-06", -800.0)
    st3 = ks.record_trade("2026-01-07", 150.0)
    assert st3.active is False

    # 4th trade pushes rolling P&L < -$1,200 and WR = 25% < 65% -> TRIPS!
    st4 = ks.record_trade("2026-01-08", -800.0)
    assert st4.active is True
    assert st4.rolling_trades == 4

    # Persists across reload
    ks2 = OpeningDipFadeKillSwitchManager(state_path=ks_path)
    assert ks2.get_state().active is True

    # Blocks live signal
    snap_arm = _make_snapshot(datetime(2026, 6, 10, 8, 38, 0, tzinfo=CENTRAL_TZ), 5985.0, True)
    r_locked = evaluate_opening_dip_fade_live(snap_arm, 6000.0, ks2.get_state())
    assert r_locked.state == "LOCKED_KILL_SWITCH"

    # Reset clears kill switch
    st_reset = ks2.reset()
    assert st_reset.active is False
    assert st_reset.rolling_trades == 0


def test_opening_dip_fade_consolidated_live_integration(tmp_path: Path):
    ks = OpeningDipFadeKillSwitchManager(state_path=tmp_path / "odf_ks.json")
    dt_cst = datetime(2026, 6, 10, 8, 38, 0, tzinfo=CENTRAL_TZ)
    snap = _make_snapshot(dt_cst, 5985.0, True)
    live_res = evaluate_opening_dip_fade_live(snap, 6000.0, ks.get_state())
    assert live_res.candidate is not None

    trig = OpeningDipFadeTriggeredAlert(
        session_date="2026-06-10",
        triggered_at=dt_cst.astimezone(timezone.utc).isoformat(),
        triggered_time_cst="08:38:00 CST",
        ticker="SPX",
        open_spot=6000.0,
        spot_at_trigger=5985.0,
        ret_open_pct=-0.25,
        dip_threshold_pct=-0.20,
        net_gex=live_res.net_gex,
        vix=15.5,
        candidate=live_res.candidate,
    )
    ev = format_opening_dip_fade_alert_event(trig)
    assert ev.event_type == "NEW_TICKET"
    assert ev.strategy == "BULL_PUT_SPREAD"

    cons = build_consolidated_live_alerts(
        session_date="2026-06-10",
        now_utc=dt_cst.astimezone(timezone.utc),
        ticker_filter="SPX",
        spot=5985.0,
        net_gex=live_res.net_gex,
        vix=15.5,
        vix1d=12.0,
        is_live_feed=True,
        live_session_status=LiveSessionStatus(
            session_date="2026-06-10",
            active=True,
            current_time_cst="08:38:00 CST",
            feed_mode="THETADATA_AUTO",
            feed_active=True,
        ),
        live_alert_rows=[],
        opening_dip_fade_live=live_res,
        opening_dip_fade_fired=trig,
    )
    assert cons.desks[0].strategy_id == "OPENING_DIP_FADE"
    assert any(a.strategy_id == "OPENING_DIP_FADE" for a in cons.alerts)


@pytest.mark.skipif(not REAL_CACHE_DIR.exists(), reason="Real ThetaData parquet cache not present")
def test_opening_dip_fade_real_cache_backtest_and_sim():
    bt = run_opening_dip_fade_backtest(
        OpeningDipFadeBacktestRequest(
            ticker="SPX",
            start_date="2022-01-03",
            end_date="2026-12-24",
            dip_threshold_pct=-0.20,
            width_pts=10.0,
            target_delta=0.25,
        ),
        cache_dir=REAL_CACHE_DIR,
    )
    assert bt.summary.total_trades >= 60
    assert bt.summary.total_natural_pnl > 3000.0
    assert bt.summary.profit_factor_nat >= 1.7
    assert bt.summary.avg_delay1m_natural_pnl > 0.0

    # Simulate one triggered session from the backtest
    sample_date = bt.trades[-1].date
    sim = simulate_opening_dip_fade_day(
        OpeningDipFadeSimRequest(ticker="SPX", date=sample_date),
        cache_dir=REAL_CACHE_DIR,
    )
    assert sim.triggered is True
    assert sim.trade is not None
    assert sim.total_bars >= 60
