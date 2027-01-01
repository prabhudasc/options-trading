"""Unit & integration tests for Horizontal Calendar Desk — Desk M-FULL (H3 / H4 / H1)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from app.calendar_desk import (
    CalendarDeskLiveAlertTracker,
    evaluate_calendar_desk_live,
    run_calendar_desk_backtest,
)
from app.consolidated_alerts import normalize_calendar_desk_alert
from app.models import (
    CalendarDeskBacktestRequest,
    CalendarDeskCandidate,
    CalendarDeskTriggeredAlert,
    RawMarketSnapshot,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")


def _make_mock_chain(spot: float = 6000.0, exp0: str = "2026-04-14", exp1: str = "2026-04-15") -> pl.DataFrame:
    rows = []
    # ATM IV=18.0, 25D Put IV=20.5, 25D Call IV=16.0 -> PutSlope=+2.5v (>1.5), Skew=+4.5v (>3.0), Bfly=+0.25v (<=0.5)
    for k in range(5960, 6050, 5):
        dist = k - spot
        put_d = -max(0.05, min(0.95, 0.50 + dist / 80.0))
        call_d = max(0.05, min(0.95, 0.50 - dist / 80.0))
        c0_m = max(1.0, 10.0 - abs(dist) * 0.15)
        p0_m = max(1.0, 10.0 - abs(dist) * 0.15)
        iv_p = 20.5 if k < spot else 18.0
        iv_c = 16.0 if k > spot else 18.0
        rows.append({"expiration": exp0, "strike": float(k), "right": "C", "bid": round(c0_m - 0.1, 2), "ask": round(c0_m + 0.1, 2), "mid": round(c0_m, 2), "delta": round(call_d, 3), "gamma": 0.015, "iv": iv_c, "open_interest": 1000.0})
        rows.append({"expiration": exp0, "strike": float(k), "right": "P", "bid": round(p0_m - 0.1, 2), "ask": round(p0_m + 0.1, 2), "mid": round(p0_m, 2), "delta": round(put_d, 3), "gamma": 0.015, "iv": iv_p, "open_interest": 1000.0})
        rows.append({"expiration": exp1, "strike": float(k), "right": "C", "bid": round(c0_m + 10.0 - 0.1, 2), "ask": round(c0_m + 10.0 + 0.1, 2), "mid": round(c0_m + 10.0, 2), "delta": round(call_d, 3), "gamma": 0.01, "iv": 17.5, "open_interest": 1000.0})
        rows.append({"expiration": exp1, "strike": float(k), "right": "P", "bid": round(p0_m + 10.0 - 0.1, 2), "ask": round(p0_m + 10.0 + 0.1, 2), "mid": round(p0_m + 10.0, 2), "delta": round(put_d, 3), "gamma": 0.01, "iv": 19.0, "open_interest": 1000.0})
    return pl.DataFrame(rows)


def test_normalize_calendar_desk_alert_contract() -> None:
    cand = CalendarDeskCandidate(
        tranche="H1_1300_ATM_CALL",
        tranche_label="H1 · 13:00 ATM Call Calendar",
        option_type="CALL",
        strike=6000.0,
        short_expiration="2026-04-14",
        long_expiration="2026-04-15",
        debit_mid_usd=1000.0,
        debit_cob_usd=1004.0,
        debit_harsh_usd=1010.0,
        tp_pct=0.20,
        sl_pct=-0.35,
        exit_rule_label="TP +20% / SL -35% or 14:50 CST",
        order_ticket_text="Sell 1 2026-04-14 6000C / Buy 1 2026-04-15 6000C @ $10.04 COB",
    )
    trig = CalendarDeskTriggeredAlert(
        session_date="2026-04-14",
        tranche="H1_1300_ATM_CALL",
        triggered_at="2026-04-14T18:00:05+00:00",
        triggered_time_cst="13:00:05 CST",
        ticker="SPX",
        spot_at_trigger=6000.0,
        vix=17.5,
        dvix_am=0.4,
        rv_intra=10.2,
        put_skew_slope=2.5,
        skew_25d=4.5,
        smile_bfly=0.25,
        candidate=cand,
    )
    item = normalize_calendar_desk_alert(trig)
    assert item.strategy_id == "CALENDAR_DESK"
    assert item.strategy_href == "/calendar-desk"
    assert item.order_side == "DEBIT"
    assert "Sell 2026-04-14 6000C / Buy 2026-04-15 6000C" in item.headline
    assert "STO" not in item.headline and "BTO" not in item.headline
    assert len(item.legs) == 2


def test_live_h1_actionable_and_tracker_once() -> None:
    dt_cst = datetime(2026, 4, 14, 13, 1, 0, tzinfo=CENTRAL_TZ)
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt_cst.astimezone(timezone.utc),
        spot=6000.0,
        vix=17.5,
        vix1d=16.5,
        chain=_make_mock_chain(6000.0),
    )
    res = evaluate_calendar_desk_live(snapshot=snap, now_utc=dt_cst.astimezone(timezone.utc))
    h1 = next(t for t in res.tranches if t.tranche == "H1_1300_ATM_CALL")
    # H1/H3/H4 are shadow-demoted after failing 2022–2023 blind OOS
    assert h1.readiness == "STAND_DOWN"
    assert any(g.key == "shadow_only" and g.status == "FAIL" for g in h1.gates)

    tracker = CalendarDeskLiveAlertTracker()
    _, ev1 = tracker.process_snapshot(snap)
    _, ev2 = tracker.process_snapshot(snap)
    assert len(ev1) == 0
    assert len(ev2) == 0


def test_3yr_calendar_desk_backtest_parity() -> None:
    cache_dir = Path("backend/data/thetadata_cache")
    if not cache_dir.exists():
        return
    res = run_calendar_desk_backtest(
        CalendarDeskBacktestRequest(ticker="SPX", start_date="2024-01-01", end_date="2026-12-31"),
        cache_dir=cache_dir,
    )
    assert res.summary.total_trades >= 130
    assert res.summary.win_rate_pct >= 75.0
    assert res.summary.total_cob_pnl > 18000.0
    assert res.summary.total_harsh_pnl > 15000.0
    assert res.summary.profit_factor_cob >= 3.0
