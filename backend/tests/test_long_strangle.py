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
    format_long_strangle_ratchet_event,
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
    assert sig.be_arm_pts == 16.8     # 1.75x debit_natural (+75% MFE)
    assert sig.be_floor_pts == 10.56  # 1.10x debit_natural (+10% floor)

    # Simulate MFE reaching +75% -> arms Breakeven Ratchet, then fading to <= +10% floor -> BE_LOCK
    snap_arm = _mock_snapshot("2026-11-30", spot=7040.0, c_ask=17.0, p_ask=0.4)  # bids 16.8 + 0.2 = 17.0 >= 16.8
    armed_sig = update_long_strangle_live_mtm(sig, snap_arm, "12:15:00 CST", 12 * 60 + 15)
    assert armed_sig.status == "OPEN"
    assert armed_sig.be_armed is True
    assert armed_sig.be_armed_time_cst == "12:15:00 CST"

    arm_ev = format_long_strangle_ratchet_event(
        LongStrangleTriggeredAlert(
            date="2026-11-30",
            tranche="PRIMARY_1030",
            fired_at_cst="10:30:00 CST",
            fired_at_iso="2026-11-30T16:30:00+00:00",
            signal=armed_sig,
        ),
        "BE_ARMED",
        "2026-11-30T18:15:00+00:00",
        "12:15:00 CST",
        ticker="SPX",
    )
    assert arm_ev.event_type == "EXIT_TAKE_PROFIT"
    assert "BE RATCHET ARMED" in arm_ev.title

    snap_fade = _mock_snapshot("2026-11-30", spot=7010.0, c_ask=9.0, p_ask=1.8)  # bids 8.8 + 1.6 = 10.4 <= 10.56
    locked_sig = update_long_strangle_live_mtm(armed_sig, snap_fade, "13:05:00 CST", 13 * 60 + 5)
    assert locked_sig.status == "BE_LOCK"
    assert locked_sig.exit_reason == "BE_LOCK_+10%"
    assert locked_sig.settled_pnl_nat is not None and locked_sig.settled_pnl_nat > 0.0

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
    # 2024-07-31 is a Non-QE Month-End that overlaps FOMC -> Plan 2B blocks BOTH Primary 10:30 and Bonus 14:45
    snap_fomc = _mock_snapshot("2024-07-31", spot=7000.0)
    resp_fomc = evaluate_long_strangle_live(
        ticker="SPX",
        snapshot=snap_fomc,
        data_source="LIVE_FEED",
        now_utc=datetime(2024, 7, 31, 19, 45, 0, tzinfo=timezone.utc),  # 14:45 CDT
    )
    assert resp_fomc.primary_1030.eligible_today is False
    assert resp_fomc.primary_1030.state == "STAND_DOWN"
    assert "FOMC" in resp_fomc.primary_1030.state_reason
    assert resp_fomc.bonus_1445.eligible_today is False
    assert resp_fomc.bonus_1445.state == "STAND_DOWN"
    assert "FOMC" in resp_fomc.bonus_1445.state_reason

    # Plan 2B Primary 10:30: Dealer Positive-Gamma Wall Pin (>+$1B 0DTE GEX & Spot inside [PW, CW]) blocks Primary
    pin_df = pl.DataFrame(
        [
            {"expiration": "2026-11-30", "strike": 7025.0, "right": "C", "bid": 4.8, "ask": 5.0, "mid": 4.9, "delta": 0.25, "gamma": 0.02, "open_interest": 25000.0, "iv": 0.18},
            {"expiration": "2026-11-30", "strike": 6975.0, "right": "P", "bid": 4.4, "ask": 4.6, "mid": 4.5, "delta": -0.25, "gamma": 0.01, "open_interest": 5000.0, "iv": 0.19},
            {"expiration": "2026-11-30", "strike": 7000.0, "right": "C", "bid": 14.0, "ask": 14.4, "mid": 14.2, "delta": 0.50, "gamma": 0.02, "open_interest": 5000.0, "iv": 0.18},
            {"expiration": "2026-11-30", "strike": 7000.0, "right": "P", "bid": 13.8, "ask": 14.2, "mid": 14.0, "delta": -0.50, "gamma": 0.02, "open_interest": 1000.0, "iv": 0.18},
        ]
    )
    snap_pin = RawMarketSnapshot(
        timestamp=datetime(2026, 11, 30, 16, 30, 0, tzinfo=timezone.utc),
        ticker="SPX",
        spot=7000.0,
        vix=17.5,
        vix1d=15.0,
        chain=pin_df,
        source="THETADATA",
    )
    resp_pin = evaluate_long_strangle_live(
        ticker="SPX",
        snapshot=snap_pin,
        data_source="LIVE_FEED",
        now_utc=datetime(2026, 11, 30, 16, 30, 0, tzinfo=timezone.utc),  # 10:30 CST
    )
    assert resp_pin.primary_1030.state == "STAND_DOWN"
    assert "Positive-Gamma Pin" in resp_pin.primary_1030.state_reason

    # Plan 2B Bonus 14:45: Overpriced 0DTE IV (ATM IV / VIX > 1.80x) and Up-Month Neg-GEX both block Bonus
    iv_spike_df = pl.DataFrame(
        [
            {"expiration": "2026-11-30", "strike": 7000.0, "right": "C", "bid": 6.0, "ask": 6.2, "mid": 6.1, "delta": 0.50, "gamma": 0.01, "open_interest": 1000.0, "iv": 0.42},
            {"expiration": "2026-11-30", "strike": 7000.0, "right": "P", "bid": 6.0, "ask": 6.2, "mid": 6.1, "delta": -0.50, "gamma": 0.01, "open_interest": 1000.0, "iv": 0.42},
            {"expiration": "2026-11-30", "strike": 7015.0, "right": "C", "bid": 2.9, "ask": 3.0, "mid": 2.95, "delta": 0.25, "gamma": 0.01, "open_interest": 1000.0, "iv": 0.40},
            {"expiration": "2026-11-30", "strike": 6985.0, "right": "P", "bid": 2.9, "ask": 3.0, "mid": 2.95, "delta": -0.25, "gamma": 0.01, "open_interest": 1000.0, "iv": 0.40},
        ]
    )
    snap_iv = RawMarketSnapshot(
        timestamp=datetime(2026, 11, 30, 20, 45, 0, tzinfo=timezone.utc),
        ticker="SPX",
        spot=7000.0,
        vix=18.5,
        vix1d=18.0,
        chain=iv_spike_df,
        source="THETADATA",
    )
    resp_iv = evaluate_long_strangle_live(
        ticker="SPX",
        snapshot=snap_iv,
        data_source="LIVE_FEED",
        now_utc=datetime(2026, 11, 30, 20, 45, 0, tzinfo=timezone.utc),
        mtd_ret_pct=0.5,
    )
    assert resp_iv.bonus_1445.state == "STAND_DOWN"
    assert "Overpriced 0DTE IV" in resp_iv.bonus_1445.state_reason

    neg_gex_df = pl.DataFrame(
        [
            {"expiration": "2026-11-30", "strike": 7000.0, "right": "C", "bid": 4.0, "ask": 4.1, "mid": 4.05, "delta": 0.50, "gamma": 0.01, "open_interest": 500.0, "iv": 0.18},
            {"expiration": "2026-11-30", "strike": 7000.0, "right": "P", "bid": 4.0, "ask": 4.1, "mid": 4.05, "delta": -0.50, "gamma": 0.02, "open_interest": 20000.0, "iv": 0.18},
            {"expiration": "2026-11-30", "strike": 7015.0, "right": "C", "bid": 1.9, "ask": 2.0, "mid": 1.95, "delta": 0.25, "gamma": 0.01, "open_interest": 500.0, "iv": 0.18},
            {"expiration": "2026-11-30", "strike": 6985.0, "right": "P", "bid": 1.9, "ask": 2.0, "mid": 1.95, "delta": -0.25, "gamma": 0.01, "open_interest": 10000.0, "iv": 0.18},
        ]
    )
    snap_neg = RawMarketSnapshot(
        timestamp=datetime(2026, 11, 30, 20, 45, 0, tzinfo=timezone.utc),
        ticker="SPX",
        spot=7000.0,
        vix=17.5,
        vix1d=15.0,
        chain=neg_gex_df,
        source="THETADATA",
    )
    resp_neg = evaluate_long_strangle_live(
        ticker="SPX",
        snapshot=snap_neg,
        data_source="LIVE_FEED",
        now_utc=datetime(2026, 11, 30, 20, 45, 0, tzinfo=timezone.utc),
        mtd_ret_pct=2.8,
    )
    assert resp_neg.bonus_1445.state == "STAND_DOWN"
    assert "Up-Month Neg-GEX" in resp_neg.bonus_1445.state_reason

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
    # Exact verified Plan 2B 5-year Natural parity (2022-2026)
    assert s.primary_1030.trades == 37
    assert s.primary_1030.wins == 23 and s.primary_1030.losses == 14
    assert s.primary_1030.win_rate_pct == 62.2
    assert s.primary_1030.profit_factor_natural == 4.44
    assert s.primary_1030.t_stat_natural == 3.32

    assert s.bonus_1445.trades == 24
    assert s.bonus_1445.wins == 20 and s.bonus_1445.losses == 4
    assert s.bonus_1445.win_rate_pct == 83.3
    assert s.bonus_1445.profit_factor_natural == 26.87
    assert s.bonus_1445.t_stat_natural == 4.91

    assert s.total_trades == 61
    assert s.wins == 43 and s.losses == 18
    assert s.win_rate_pct == 70.5
    assert s.green_years == 5 and s.total_years == 5
    assert s.profit_factor_natural == 5.88
    assert s.t_stat_natural == 4.76

    # Verify FOMC overlap (2024-07-31) skips BOTH Primary 10:30 and Bonus 14:45 in Simulated replay
    sim_fomc = simulate_long_strangle_day(LongStrangleSimRequest(date="2024-07-31"), cache_dir=CACHE_DIR)
    assert sim_fomc.final_primary.status == "SKIPPED"
    assert "FOMC" in (sim_fomc.final_primary.skip_reason or "")
    assert sim_fomc.final_bonus.status == "SKIPPED"
    assert "FOMC" in (sim_fomc.final_bonus.skip_reason or "")

    # Verify Dealer Positive-Gamma Wall Pin (2026-05-29, GEX +40.1B in walls) skips Primary 10:30
    sim_pin = simulate_long_strangle_day(LongStrangleSimRequest(date="2026-05-29"), cache_dir=CACHE_DIR)
    assert sim_pin.final_primary.status == "SKIPPED"
    assert "Positive-Gamma Wall Pin" in (sim_pin.final_primary.skip_reason or "")

    # Verify Overpriced 0DTE IV (2025-05-30, IV/VIX 2.22x) skips Bonus 14:45
    sim_iv = simulate_long_strangle_day(LongStrangleSimRequest(date="2025-05-30"), cache_dir=CACHE_DIR)
    assert sim_iv.final_bonus.status == "SKIPPED"
    assert "Overpriced 0DTE IV" in (sim_iv.final_bonus.skip_reason or "")

    # Verify Up-Month Neg-GEX d-Quote Guard (2025-01-31, GEX < 0 & MTD +3.22%) skips Bonus 14:45
    sim_neg = simulate_long_strangle_day(LongStrangleSimRequest(date="2025-01-31"), cache_dir=CACHE_DIR)
    assert sim_neg.final_bonus.status == "SKIPPED"
    assert "Up-Month Neg-GEX" in (sim_neg.final_bonus.skip_reason or "")

    # Verify Breakeven Ratchet rescues 2022-05-31 Primary from -$1,263 wipeout to BE_LOCK (+$55)
    sim_be = simulate_long_strangle_day(LongStrangleSimRequest(date="2022-05-31"), cache_dir=CACHE_DIR)
    assert sim_be.final_primary.status == "BE_LOCK"
    assert sim_be.final_primary.exit_reason == "BE_LOCK_+10%"
    assert sim_be.final_primary.mtm_pnl_nat is not None and sim_be.final_primary.mtm_pnl_nat > 0.0

    # Verify wide bid-ask spread > 10% (2023-04-28) skips Bonus 14:45 in Simulated replay
    sim_sprd = simulate_long_strangle_day(LongStrangleSimRequest(date="2023-04-28"), cache_dir=CACHE_DIR)
    assert sim_sprd.final_bonus.status == "SKIPPED"
    assert "spread" in (sim_sprd.final_bonus.skip_reason or "").lower()

    # Verify 2026-11-30: Primary skipped by POS-GEX Wall Pin (+7.55B in walls); Bonus settles cleanly
    sim = simulate_long_strangle_day(LongStrangleSimRequest(date="2026-11-30"), cache_dir=CACHE_DIR)
    assert sim.is_month_end is True
    assert sim.is_quarter_end is False
    assert len(sim.frames) > 200
    assert sim.final_primary.status == "SKIPPED"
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
