"""Unit, parity, and FastAPI endpoint tests for Long Strangles (Month-End) desk."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import polars as pl
from fastapi.testclient import TestClient

from app.consolidated_alerts import build_consolidated_live_alerts
from app.long_strangle import (
    build_long_strangle_signal,
    evaluate_long_strangle_live,
    format_long_strangle_alert_event,
    is_quarter_end_date,
    next_month_end_info,
    run_long_strangle_backtest,
    simulate_long_strangle_day,
    update_long_strangle_live_mtm,
)
from app.main import create_app
from app.models import (
    LongStrangleBacktestRequest,
    LongStrangleSimRequest,
    LongStrangleTriggeredAlert,
    RawMarketSnapshot,
)

CACHE_DIR = Path(__file__).resolve().parents[1] / "data" / "thetadata_cache"


def _mock_snapshot(session_date: str, spot: float = 7000.0, c_ask: float = 5.0, p_ask: float = 4.6) -> RawMarketSnapshot:
    df = pl.DataFrame(
        [
            {"expiration": session_date, "strike": 7000.0, "right": "C", "bid": 14.0, "ask": 14.4, "mid": 14.2, "delta": 0.50},
            {"expiration": session_date, "strike": 7000.0, "right": "P", "bid": 13.8, "ask": 14.2, "mid": 14.0, "delta": -0.50},
            {"expiration": session_date, "strike": 7025.0, "right": "C", "bid": c_ask - 0.2, "ask": c_ask, "mid": c_ask - 0.1, "delta": 0.25},
            {"expiration": session_date, "strike": 6975.0, "right": "P", "bid": p_ask - 0.2, "ask": p_ask, "mid": p_ask - 0.1, "delta": -0.25},
        ]
    )
    return RawMarketSnapshot(
        timestamp=datetime(2026, 11, 30, 16, 30, 0, tzinfo=timezone.utc),
        ticker="SPX",
        spot=spot,
        vix=17.5,
        vix1d=15.0,
        chain=df,
        source="THETADATA",
    )


def test_quarter_end_and_next_month_end_calendar() -> None:
    assert is_quarter_end_date("2026-03-31") is True
    assert is_quarter_end_date("2026-06-30") is True
    assert is_quarter_end_date("2026-11-30") is False

    next_me, is_qe, days = next_month_end_info("2026-11-15")
    assert next_me == "2026-11-30"
    assert is_qe is False
    assert days == 15

    next_me2, is_qe2, days2 = next_month_end_info("2026-12-10")
    assert next_me2 == "2026-12-31"
    assert is_qe2 is True
    assert days2 == 21


def test_live_signal_mtm_tp_hit_and_alert_event() -> None:
    snap = _mock_snapshot("2026-11-30", spot=7000.0, c_ask=5.0, p_ask=4.6)
    sig = build_long_strangle_signal(
        snapshot=snap,
        session_date="2026-11-30",
        entry_time_cst="10:30:00 CST",
        tranche="PRIMARY_1030",
    )
    assert sig is not None
    assert sig.call_strike == 7025.0
    assert sig.put_strike == 6975.0
    assert sig.debit_natural == 9.6
    assert sig.tp_target_pts == 28.8  # 3.0x debit_natural (+200% TP)

    # Simulate rally where call bid surges past 3.0x debit (28.8) -> TP_HIT
    snap_rally = _mock_snapshot("2026-11-30", spot=7060.0, c_ask=30.0, p_ask=0.4)
    updated = update_long_strangle_live_mtm(sig, snap_rally, "13:15:00 CST", 13 * 60 + 15)
    assert updated.status == "TP_HIT"
    assert updated.exit_reason == "TP_+200%"
    assert updated.settled_pnl_nat is not None and updated.settled_pnl_nat > 1800.0

    # Alert event formatting
    tr = LongStrangleTriggeredAlert(
        date="2026-11-30",
        tranche="PRIMARY_1030",
        fired_at_cst="10:30:00 CST",
        fired_at_iso="2026-11-30T16:30:00+00:00",
        signal=sig,
    )
    ev = format_long_strangle_alert_event(tr, ticker="SPX")
    assert ev.strategy == "LONG_STRANGLE"
    assert ev.details["source_tag"] == "LONG_STRANGLE_ME"
    assert "7025C" in ev.title

    # Consolidated alerts includes LONG_STRANGLE_ME desk + item
    live_resp = evaluate_long_strangle_live(
        ticker="SPX",
        snapshot=snap,
        data_source="LIVE_FEED",
        now_utc=datetime(2026, 11, 30, 16, 31, 0, tzinfo=timezone.utc),
        fired_primary=tr,
    )
    cons = build_consolidated_live_alerts(
        session_date="2026-11-30",
        now_utc=datetime(2026, 11, 30, 16, 31, 0, tzinfo=timezone.utc),
        long_strangle_live=live_resp,
        long_strangle_fired=[tr],
    )
    assert len(cons.desks) == 10
    assert any(d.strategy_id == "LONG_STRANGLE_ME" and d.status == "FIRED" for d in cons.desks)
    assert any(a.strategy_id == "LONG_STRANGLE_ME" for a in cons.alerts)


def test_quarter_end_live_readiness_skips_bonus_1445() -> None:
    snap = _mock_snapshot("2026-03-31", spot=7000.0)
    resp = evaluate_long_strangle_live(
        ticker="SPX",
        snapshot=snap,
        data_source="LIVE_FEED",
        now_utc=datetime(2026, 3, 31, 15, 30, 0, tzinfo=timezone.utc),  # 10:30 CDT
    )
    assert resp.is_month_end is True
    assert resp.is_quarter_end is True
    assert resp.primary_1030.eligible_today is True
    assert resp.bonus_1445.eligible_today is False
    assert resp.bonus_1445.state == "STAND_DOWN"


def test_fomc_and_wide_spread_block_bonus_1445_live() -> None:
    # 2024-07-31 is a Non-QE Month-End that overlaps FOMC
    snap_fomc = _mock_snapshot("2024-07-31", spot=7000.0)
    resp_fomc = evaluate_long_strangle_live(
        ticker="SPX",
        snapshot=snap_fomc,
        data_source="LIVE_FEED",
        now_utc=datetime(2024, 7, 31, 19, 45, 0, tzinfo=timezone.utc),  # 14:45 CDT
    )
    assert resp_fomc.bonus_1445.eligible_today is False
    assert resp_fomc.bonus_1445.state == "STAND_DOWN"
    assert "FOMC" in resp_fomc.bonus_1445.state_reason

    # Wide spread (> 10%) at 14:45 CST on a Non-QE, Non-FOMC Month-End (2026-11-30)
    wide_df = pl.DataFrame(
        [
            {"expiration": "2026-11-30", "strike": 7000.0, "right": "C", "bid": 4.0, "ask": 4.4, "mid": 4.2, "delta": 0.50},
            {"expiration": "2026-11-30", "strike": 7000.0, "right": "P", "bid": 4.0, "ask": 4.4, "mid": 4.2, "delta": -0.50},
            {"expiration": "2026-11-30", "strike": 7015.0, "right": "C", "bid": 1.6, "ask": 2.0, "mid": 1.8, "delta": 0.25},
            {"expiration": "2026-11-30", "strike": 6985.0, "right": "P", "bid": 1.6, "ask": 2.0, "mid": 1.8, "delta": -0.25},
        ]
    )
    snap_wide = RawMarketSnapshot(
        timestamp=datetime(2026, 11, 30, 20, 45, 0, tzinfo=timezone.utc),
        ticker="SPX",
        spot=7000.0,
        vix=17.5,
        vix1d=15.0,
        chain=wide_df,
        source="THETADATA",
    )
    resp_wide = evaluate_long_strangle_live(
        ticker="SPX",
        snapshot=snap_wide,
        data_source="LIVE_FEED",
        now_utc=datetime(2026, 11, 30, 20, 45, 0, tzinfo=timezone.utc),  # 14:45 CST
    )
    assert resp_wide.bonus_1445.state == "STAND_DOWN"
    assert "Liquidity Guard" in resp_wide.bonus_1445.state_reason


def test_real_5y_cache_parity_and_simulation() -> None:
    if not (CACHE_DIR / "SPX_2026-11-30_1m" / "chains.parquet").exists():
        return
    bt = run_long_strangle_backtest(LongStrangleBacktestRequest(), cache_dir=CACHE_DIR)
    s = bt.summary
    # Exact verified 5-year Natural parity (2022-2026)
    assert s.primary_1030.trades == 55
    assert s.primary_1030.win_rate_pct == 54.5
    assert s.primary_1030.profit_factor_natural == 2.72
    assert s.primary_1030.t_stat_natural == 3.0

    assert s.bonus_1445.trades == 31
    assert s.bonus_1445.win_rate_pct == 71.0
    assert s.bonus_1445.profit_factor_natural == 6.29
    assert s.bonus_1445.t_stat_natural == 3.63

    assert s.total_trades == 86
    assert s.win_rate_pct == 60.5
    assert s.green_years == 5 and s.total_years == 5
    assert s.profit_factor_natural == 3.19
    assert s.t_stat_natural == 4.13

    # Verify FOMC overlap (2024-07-31) skips Bonus 14:45 in Simulated replay
    sim_fomc = simulate_long_strangle_day(LongStrangleSimRequest(date="2024-07-31"), cache_dir=CACHE_DIR)
    assert sim_fomc.final_bonus.status == "SKIPPED"
    assert "FOMC" in (sim_fomc.final_bonus.skip_reason or "")

    # Verify wide bid-ask spread > 10% (2023-04-28) skips Bonus 14:45 in Simulated replay
    sim_sprd = simulate_long_strangle_day(LongStrangleSimRequest(date="2023-04-28"), cache_dir=CACHE_DIR)
    assert sim_sprd.final_bonus.status == "SKIPPED"
    assert "spread" in (sim_sprd.final_bonus.skip_reason or "").lower()

    sim = simulate_long_strangle_day(LongStrangleSimRequest(date="2026-11-30"), cache_dir=CACHE_DIR)
    assert sim.is_month_end is True
    assert sim.is_quarter_end is False
    assert len(sim.frames) > 200
    assert sim.final_primary.status in ("TP_HIT", "CASH_SETTLED")
    assert sim.final_bonus.status == "CASH_SETTLED"


def test_fastapi_long_strangle_endpoints() -> None:
    app = create_app()
    with TestClient(app) as client:
        r_live = client.get("/api/long-strangles/live?ticker=SPX")
        assert r_live.status_code == 200
        body = r_live.json()
        assert body["ticker"] == "SPX"
        assert "primary_1030" in body and "bonus_1445" in body

        r_dates = client.get("/api/long-strangles/dates?ticker=SPX")
        assert r_dates.status_code == 200
        assert "month_end_dates" in r_dates.json()

        r_bt = client.post("/api/long-strangles/backtest", json={"ticker": "SPX"})
        assert r_bt.status_code == 200
        assert "summary" in r_bt.json()
