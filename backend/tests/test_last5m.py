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
            5990.0: (0.20, 0.30, 0.25, -0.09),
            5985.0: (0.00, 0.00, 0.00, -0.02),  # Zero ask tests CBOE $0.05 min protective-wing enforcement!
        },
        "C": {
            6005.0: (1.40, 1.60, 1.50, 0.42),
            6010.0: (0.65, 0.80, 0.725, 0.20),
            6015.0: (0.15, 0.25, 0.20, 0.08),
            6020.0: (0.00, 0.05, 0.025, 0.02),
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
    assert len(cons.desks) == 8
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


def test_last5m_api_routes_smoke() -> None:
    app = create_app()
    with TestClient(app) as client:
        r_live = client.get("/api/last5m/live?ticker=SPX")
        assert r_live.status_code == 200
        body = r_live.json()
        assert body["ticker"] == "SPX"
        assert "gates" in body and len(body["gates"]) == 5

        r_dates = client.get("/api/last5m/simulate/dates?ticker=SPX")
        assert r_dates.status_code == 200
        assert "available_dates" in r_dates.json()


def test_production_cache_parity_if_present() -> None:
    cache_dir = Path("backend/data/thetadata_cache")
    if not cache_dir.exists() or len(list(cache_dir.glob("SPX_*_1m"))) < 1000:
        return
    res = run_last5m_backtest(Last5mBacktestRequest(ticker="SPX"), cache_dir=cache_dir)
    s = res.summary
    assert s.total_trades == 152
    assert s.win_rate_pct == 92.1
    assert s.green_years == 5 and s.total_years == 5
    assert s.total_limit_pnl > 6000.0
    assert s.total_natural_pnl > 5500.0

    # Also verify Simulated Replay matches a known triggered date from the backtest
    first_trade = res.trades[0]
    sim = simulate_last5m_day(
        Last5mSimRequest(ticker="SPX", date=first_trade.date),
        cache_dir=cache_dir,
        live_ticks_dir=Path("backend/data/live_ticks"),
    )
    assert sim.triggered is True
    assert sim.direction == first_trade.direction
    assert sim.final_limit_pnl == first_trade.limit_pnl
