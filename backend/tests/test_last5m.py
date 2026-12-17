from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
from fastapi.testclient import TestClient

from app.alerts import LIVE_GMAIL_SOURCE_TAGS
from app.consolidated_alerts import build_consolidated_live_alerts
from app.last5m import (
    build_last5m_signal,
    classify_dquote_type,
    evaluate_last5m_live,
    format_last5m_alert_event,
    is_triple_conflict_reversal,
    price_last5m_credit_spread,
    run_last5m_backtest,
    settle_last5m_signal,
    simulate_last5m_day,
)
from app.main import create_app
from app.models import (
    Last5mBacktestRequest,
    Last5mSimRequest,
    Last5mTriggeredAlert,
    RawMarketSnapshot,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")


def _sample_chain_dict() -> dict[str, dict[float, tuple[float, float, float, float]]]:
    # Spot ~ 6002.0 -> Bull Put +5pt OTM = 5995/5985P; Bear Call +5pt OTM = 6010/6020C
    return {
        "P": {
            6000.0: (1.50, 1.70, 1.60, -0.45),
            5995.0: (0.70, 0.85, 0.775, -0.22),
            5990.0: (0.30, 0.40, 0.35, -0.10),
            5985.0: (0.00, 0.00, 0.00, -0.02),  # Zero ask tests CBOE $0.05 min protective-wing enforcement!
            5980.0: (0.00, 0.05, 0.025, -0.01),
        },
        "C": {
            6005.0: (1.40, 1.60, 1.50, 0.42),
            6010.0: (0.65, 0.80, 0.725, 0.20),
            6015.0: (0.30, 0.40, 0.35, 0.10),
            6020.0: (0.00, 0.05, 0.025, 0.02),
            6025.0: (0.00, 0.05, 0.025, 0.01),
        },
    }


def _sample_chain_df(exp: str = "2026-12-08") -> pl.DataFrame:
    rows = []
    z = _sample_chain_dict()
    for right, strikes in z.items():
        for k, (b, a, _m, d) in strikes.items():
            rows.append(
                {
                    "expiration": exp,
                    "right": right,
                    "strike": k,
                    "bid": b,
                    "ask": a,
                    "mid": _m,
                    "delta": d,
                    "gamma": 0.01,
                    "open_interest": 500,
                }
            )
    return pl.DataFrame(rows)


def test_classify_dquote_type() -> None:
    assert classify_dquote_type(4.0, 3.5) == "ACCEL"
    assert classify_dquote_type(-4.0, -3.5) == "ACCEL"
    assert classify_dquote_type(4.0, -3.5) == "REVERSAL"
    assert classify_dquote_type(-3.0, 3.2) == "REVERSAL"
    assert classify_dquote_type(1.0, 4.0) == "FRESH"
    assert classify_dquote_type(None, -4.0) == "FRESH"


def test_triple_conflict_guard_step_out_10pt_and_skip() -> None:
    # Day trend DOWN (open 6050 -> 14:54 5998), MOC DOWN (14:49 6004 -> 14:54 5998), 14:55 UP (+4.0 REVERSAL), Neg GEX
    assert is_triple_conflict_reversal(
        dquote_type="REVERSAL", bar55_pts=4.0, spot_1454=5998.0, day_open=6050.0, net_gex=-10e9
    )
    # Not triple-conflict if Positive GEX, or aligned with day trend, or ACCEL/FRESH
    assert not is_triple_conflict_reversal(
        dquote_type="REVERSAL", bar55_pts=4.0, spot_1454=5998.0, day_open=6050.0, net_gex=5e9
    )
    assert not is_triple_conflict_reversal(
        dquote_type="REVERSAL", bar55_pts=4.0, spot_1454=5998.0, day_open=5950.0, net_gex=-10e9
    )
    assert not is_triple_conflict_reversal(
        dquote_type="ACCEL", bar55_pts=4.0, spot_1454=5998.0, day_open=6050.0, net_gex=-10e9
    )

    z = _sample_chain_dict()
    # Option A (default STEP_OUT_10PT): steps out Bull Put from 5995/5985P (+5pt) -> 5990/5980P (+10pt)
    sig_step = build_last5m_signal(
        session_date="2026-12-08",
        ticker="SPX",
        spot_1449=6004.0,
        spot_1454=5998.0,
        spot_1456=6002.0,
        day_open=6050.0,
        net_gex=-15e9,
        z_chain_1456=z,
        expiration="2026-12-08",
        triggered_time_cst="14:56:00 CST",
    )
    assert sig_step.status == "SIGNAL_FIRED"
    assert sig_step.triple_conflict is True
    assert sig_step.stepped_out_10pt is True
    assert sig_step.otm_cushion_pts == 10.0
    assert sig_step.short_strike == 5990.0
    assert sig_step.long_strike == 5980.0
    assert sig_step.catastrophe_sl_debit is not None
    assert "+10pt TC GUARD" in sig_step.headline

    ev_step = format_last5m_alert_event(sig_step, ticker="SPX", timestamp_iso="2026-12-08T20:56:00+00:00")
    assert ev_step.details["triple_conflict"] is True
    assert ev_step.details["stepped_out_10pt"] is True
    assert "+10pt TC GUARD" in ev_step.title

    # Option B (SKIP): stands down cleanly
    sig_skip = build_last5m_signal(
        session_date="2026-12-08",
        ticker="SPX",
        spot_1449=6004.0,
        spot_1454=5998.0,
        spot_1456=6002.0,
        day_open=6050.0,
        net_gex=-15e9,
        triple_conflict_mode="SKIP",
        z_chain_1456=z,
        expiration="2026-12-08",
        triggered_time_cst="14:56:00 CST",
    )
    assert sig_skip.status == "NO_SIGNAL"
    assert sig_skip.triple_conflict is True
    assert "Triple-Conflict" in sig_skip.headline

    # OFF (Baseline): keeps standard +5pt OTM (5995/5985P)
    sig_off = build_last5m_signal(
        session_date="2026-12-08",
        ticker="SPX",
        spot_1449=6004.0,
        spot_1454=5998.0,
        spot_1456=6002.0,
        day_open=6050.0,
        net_gex=-15e9,
        triple_conflict_mode="OFF",
        z_chain_1456=z,
        expiration="2026-12-08",
        triggered_time_cst="14:56:00 CST",
    )
    assert sig_off.status == "SIGNAL_FIRED"
    assert sig_off.stepped_out_10pt is False
    assert sig_off.short_strike == 5995.0


def test_price_credit_spread_enforces_cboe_min_wing_and_min_credit() -> None:
    z = _sample_chain_dict()
    # Bull Put +5pt OTM: short=5995P (0.70/0.85, mid=0.775), long=5985P (raw ask 0.00 -> coerced to 0.05!)
    p = price_last5m_credit_spread(
        z,
        is_bull=True,
        spot_1456=6002.0,
        expiration="2026-12-08",
        ticker="SPX",
        wing_width=10.0,
        otm_cushion_pts=5.0,
        min_credit_limit=0.20,
    )
    assert p is not None
    assert p["short_strike"] == 5995.0
    assert p["long_strike"] == 5985.0
    # Natural must be sb - 0.05 = 0.65 (NOT 0.70 from a free $0.00 wing!)
    assert p["credit_natural"] == 0.65
    assert p["credit_limit"] >= 0.20

    # Min credit gate blocks spreads below threshold
    blocked = price_last5m_credit_spread(
        z,
        is_bull=True,
        spot_1456=6002.0,
        expiration="2026-12-08",
        ticker="SPX",
        wing_width=10.0,
        otm_cushion_pts=5.0,
        min_credit_limit=2.00,
    )
    assert blocked is None


def test_build_settle_format_and_live_gmail_tag() -> None:
    assert "LAST_5_MINS" in LIVE_GMAIL_SOURCE_TAGS
    z = _sample_chain_dict()
    sig = build_last5m_signal(
        session_date="2026-12-08",
        ticker="SPX",
        spot_1449=5994.0,
        spot_1454=5998.0,
        spot_1456=6002.0,
        z_chain_1456=z,
        expiration="2026-12-08",
        triggered_time_cst="14:56:00 CST",
    )
    assert sig.status == "SIGNAL_FIRED"
    assert sig.direction == "BULL_PUT_SPREAD"
    assert sig.dquote_type == "ACCEL"
    assert sig.short_strike == 5995.0
    assert sig.long_strike == 5985.0
    assert sig.alt_otm0_spread is not None
    assert sig.alt_otm0_spread.short_strike == 6000.0

    ev = format_last5m_alert_event(sig, ticker="SPX", timestamp_iso="2026-12-08T20:56:00+00:00")
    assert ev.details["source_tag"] == "LAST_5_MINS"
    assert ev.details["session_date"] == "2026-12-08"
    assert ev.details["dquote_type"] == "ACCEL"

    settled = settle_last5m_signal(sig, settle_spot=6003.0)
    assert settled.status == "SETTLED"
    assert settled.settled_payout == 0.0
    assert settled.settled_limit_pnl is not None and settled.settled_limit_pnl > 0.0


def test_evaluate_last5m_live_phases_and_consolidated_desk() -> None:
    df = _sample_chain_df("2026-12-08")
    t_pre = datetime(2026, 12, 8, 14, 52, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    snap_pre = RawMarketSnapshot(
        ticker="SPX", timestamp=t_pre, spot=5998.0, vix=15.0, vix1d=13.5, source="THETADATA", chain=df
    )
    res_pre = evaluate_last5m_live(ticker="SPX", latest_snapshot=snap_pre, spot_1449=5994.0, now_utc=t_pre)
    assert res_pre.readiness == "READY_BEFORE_WINDOW"
    assert res_pre.signal.status == "WAITING_1455"

    t_fire = datetime(2026, 12, 8, 14, 56, 5, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    snap_fire = RawMarketSnapshot(
        ticker="SPX", timestamp=t_fire, spot=6002.0, vix=15.0, vix1d=13.5, source="THETADATA", chain=df
    )
    res_fire = evaluate_last5m_live(
        ticker="SPX", latest_snapshot=snap_fire, spot_1449=5994.0, spot_1454=5998.0, now_utc=t_fire
    )
    assert res_fire.readiness == "ACTIONABLE"
    assert res_fire.signal.status == "SIGNAL_FIRED"

    tr = Last5mTriggeredAlert(
        alert_id=1,
        session_date="2026-12-08",
        triggered_at=t_fire.isoformat(),
        triggered_time_cst="14:56:05 CST",
        ticker="SPX",
        signal=res_fire.signal,
        webhook_dispatched=True,
    )
    cons = build_consolidated_live_alerts(
        session_date="2026-12-08",
        now_utc=t_fire,
        spot=6002.0,
        is_live_feed=True,
        last5m_live=res_fire,
        last5m_fired=tr,
    )
    assert len(cons.desks) == 10
    desk8 = [d for d in cons.desks if d.strategy_id == "LAST_5_MINS"]
    assert len(desk8) == 1 and desk8[0].status == "FIRED"
    assert any(a.strategy_id == "LAST_5_MINS" for a in cons.alerts)

    # Restart SQLite fallback rehydration
    ev = format_last5m_alert_event(res_fire.signal, ticker="SPX", timestamp_iso=t_fire.isoformat())
    cons_fb = build_consolidated_live_alerts(
        session_date="2026-12-08",
        now_utc=t_fire,
        spot=6002.0,
        is_live_feed=True,
        recent_db_alerts=[ev],
    )
    assert any(a.strategy_id == "LAST_5_MINS" and a.uid == "last5m:2026-12-08" for a in cons_fb.alerts)


def test_last5m_locks_1455_close_and_blocks_mid_1456_phantom_dquote(tmp_path: Path) -> None:
    """Regression for 2026-12-16 (-$960.60): if 14:55 closes flat/down (-0.76p vs 14:54), a mid-14:56 bounce
    at 14:56:36 (+2.97p vs 14:54) must NOT fabricate a phantom 14:55 d-Quote alert."""
    import asyncio
    from app.config import Settings

    df = _sample_chain_df("2026-12-16")
    # 1) evaluate_last5m_live with locked spot_1455_close=5997.24 vs spot_1454=5998.0 (-0.76p), even though live 14:56:36 spot=6001.5 (+3.5p)
    t_5636 = datetime(2026, 12, 16, 14, 56, 36, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    snap_5636 = RawMarketSnapshot(
        ticker="SPX", timestamp=t_5636, spot=6001.5, vix=23.5, vix1d=21.6, source="THETADATA", chain=df
    )
    res_locked = evaluate_last5m_live(
        ticker="SPX",
        latest_snapshot=snap_5636,
        spot_1449=5994.0,
        spot_1454=5998.0,
        spot_1455_close=5997.24,
        now_utc=t_5636,
    )
    assert res_locked.signal.status == "NO_SIGNAL"
    assert res_locked.signal.bar55_pts == -0.76

    # 2) Full EngineRuntime._evaluate_last5m_auto_alert tick sequence (14:54:58 -> 14:55:56 -> 14:56:36)
    settings = Settings(
        mock_mode=True,
        thetadata_api_key="",
        gmail_smtp_user="",
        gmail_app_password="",
        database_path=str(tmp_path / "l5_lock.db"),
        thetadata_cache_dir=str(tmp_path / "cache"),
        live_ticks_dir=str(tmp_path / "ticks"),
    )
    app = create_app(settings)
    with TestClient(app):
        rt = app.state.runtime
        t_54 = datetime(2026, 12, 16, 14, 54, 58, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
        t_55 = datetime(2026, 12, 16, 14, 55, 56, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
        snap_54 = RawMarketSnapshot(
            ticker="SPX", timestamp=t_54, spot=5998.0, vix=23.5, vix1d=21.5, source="THETADATA", chain=df
        )
        snap_55 = RawMarketSnapshot(
            ticker="SPX", timestamp=t_55, spot=5997.24, vix=23.5, vix1d=21.5, source="THETADATA", chain=df
        )
        asyncio.run(rt._evaluate_last5m_auto_alert(snap_54, t_54, wall_now_utc=t_54))
        asyncio.run(rt._evaluate_last5m_auto_alert(snap_55, t_55, wall_now_utc=t_55))
        asyncio.run(rt._evaluate_last5m_auto_alert(snap_5636, t_5636, wall_now_utc=t_5636))
        assert rt._last5m_1454_spot[("SPX", "2026-12-16")] == 5998.0
        assert rt._last5m_1455_close_spot[("SPX", "2026-12-16")] == 5997.24
        assert "2026-12-16" not in rt._last5m_fired_by_date


def test_last5m_api_routes_smoke() -> None:
    app = create_app()
    with TestClient(app) as client:
        r_live = client.get("/api/last5m/live?ticker=SPX")
        assert r_live.status_code == 200
        body = r_live.json()
        assert body["ticker"] == "SPX"
        assert "gates" in body and len(body["gates"]) == 6
        assert any(g["key"] == "triple_conflict" for g in body["gates"])

        r_dates = client.get("/api/last5m/simulate/dates?ticker=SPX")
        assert r_dates.status_code == 200
        assert "available_dates" in r_dates.json()


def test_last5m_simulate_auto_fetches_missing_date(tmp_path: Path) -> None:
    """POST /api/last5m/simulate must invoke ensure_day_cached when cache is missing and fetch_if_missing=True."""
    from unittest.mock import AsyncMock
    from app.config import Settings

    settings = Settings(
        mock_mode=True,
        thetadata_api_key="",
        gmail_smtp_user="",
        gmail_app_password="",
        database_path=str(tmp_path / "l5_fetch.db"),
        thetadata_cache_dir=str(tmp_path / "cache"),
        live_ticks_dir=str(tmp_path / "ticks"),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        rt = app.state.runtime
        rt.simulation.ensure_day_cached = AsyncMock(return_value=None)

        # fetch_if_missing=False -> 404 without calling ensure_day_cached
        r_no = client.post(
            "/api/last5m/simulate",
            json={"ticker": "SPX", "date": "2026-12-16", "fetch_if_missing": False},
        )
        assert r_no.status_code == 404
        assert rt.simulation.ensure_day_cached.await_count == 0

        # fetch_if_missing=True (default) -> calls ensure_day_cached(ticker, date, "1m")
        r_yes = client.post(
            "/api/last5m/simulate",
            json={"ticker": "SPX", "date": "2026-12-16"},
        )
        assert rt.simulation.ensure_day_cached.await_count == 1
        assert r_yes.status_code == 404  # mock didn't write parquet, so retry cleanly returns 404


def test_production_cache_parity_if_present() -> None:
    cache_dir = Path("backend/data/thetadata_cache")
    if not cache_dir.exists() or len(list(cache_dir.glob("SPX_*_1m"))) < 1000:
        return
    # Default Option A (±2.0p, STEP_OUT_10PT) through 2026-12-08: 200 trades, 9L, 95.5% WR, +$9,272 Lim / +$8,447 Nat, PF 6.92, MDD $600
    res = run_last5m_backtest(Last5mBacktestRequest(ticker="SPX", end_date="2026-12-08"), cache_dir=cache_dir)
    s = res.summary
    assert s.total_trades == 200
    assert s.losses == 9
    assert s.win_rate_pct == 95.5
    assert s.green_years == 5 and s.total_years == 5
    assert s.total_limit_pnl > 9200.0
    assert s.total_natural_pnl > 8400.0
    assert s.profit_factor >= 6.8
    assert s.max_drawdown < 620.0

    # Strict ±3.0p reference parity checks (141t/7L Option A, 152t/12L OFF, 130t/6L SKIP)
    res_3p = run_last5m_backtest(
        Last5mBacktestRequest(ticker="SPX", end_date="2026-12-08", bar55_threshold_pts=3.0), cache_dir=cache_dir
    )
    assert res_3p.summary.total_trades == 141 and res_3p.summary.losses == 7

    res_off = run_last5m_backtest(
        Last5mBacktestRequest(ticker="SPX", end_date="2026-12-08", bar55_threshold_pts=3.0, triple_conflict_mode="OFF"),
        cache_dir=cache_dir,
    )
    assert res_off.summary.total_trades == 152 and res_off.summary.losses == 12

    res_skip = run_last5m_backtest(
        Last5mBacktestRequest(ticker="SPX", end_date="2026-12-08", bar55_threshold_pts=3.0, triple_conflict_mode="SKIP"),
        cache_dir=cache_dir,
    )
    assert res_skip.summary.total_trades == 130 and res_skip.summary.losses == 6

    # Verify 2.0-2.99p trade (2026-11-23, -2.02p) now fires in both Historical & Simulated 1:1
    nov23 = next((t for t in res.trades if t.date == "2026-11-23"), None)
    assert nov23 is not None and nov23.is_win is True
    sim_nov23 = simulate_last5m_day(
        Last5mSimRequest(ticker="SPX", date="2026-11-23"),
        cache_dir=cache_dir,
        live_ticks_dir=Path("backend/data/live_ticks"),
    )
    assert sim_nov23.triggered is True
    assert sim_nov23.final_limit_pnl == nov23.limit_pnl

    # Verify Simulated Replay matches Historical 1:1 on:
    # 1) Most recent trade, 2) Stepped-out Triple-Conflict trade (2026-07-24), 3) Skipped Triple-Conflict day (2025-12-31)
    first_trade = res.trades[0]
    sim = simulate_last5m_day(
        Last5mSimRequest(ticker="SPX", date=first_trade.date),
        cache_dir=cache_dir,
        live_ticks_dir=Path("backend/data/live_ticks"),
    )
    assert sim.triggered is True
    assert sim.direction == first_trade.direction
    assert sim.final_limit_pnl == first_trade.limit_pnl

    tc_trade = next((t for t in res.trades if t.date == "2026-07-24"), None)
    assert tc_trade is not None and tc_trade.stepped_out_10pt is True and tc_trade.otm_cushion_pts == 10.0
    sim_tc = simulate_last5m_day(
        Last5mSimRequest(ticker="SPX", date="2026-07-24"),
        cache_dir=cache_dir,
        live_ticks_dir=Path("backend/data/live_ticks"),
    )
    assert sim_tc.triple_conflict is True
    assert sim_tc.triggered is True
    assert sim_tc.final_limit_pnl == tc_trade.limit_pnl

    sim_skip_cr = simulate_last5m_day(
        Last5mSimRequest(ticker="SPX", date="2025-12-31"),
        cache_dir=cache_dir,
        live_ticks_dir=Path("backend/data/live_ticks"),
    )
    assert sim_skip_cr.triple_conflict is True
    assert sim_skip_cr.triggered is False
