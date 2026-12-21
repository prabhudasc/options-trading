"""Unit & integration tests for Non-Month-End Long Strangles (Sniper Retail-Cap & Sniper Apex)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from app.consolidated_alerts import normalize_non_me_strangle_alert
from app.models import (
    NonMeStrangleBacktestRequest,
    NonMeStrangleCandidate,
    NonMeStrangleTriggeredAlert,
    RawMarketSnapshot,
)
from app.non_me_strangle import (
    NonMeStrangleLiveAlertTracker,
    evaluate_non_me_strangle_live,
    run_non_me_strangle_backtest,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")


def _make_mock_chain(spot: float = 6000.0, exp0: str = "2026-04-14", exp1: str = "2026-04-15") -> pl.DataFrame:
    rows = []
    # Put wall at 6050 so spot 6000 is BELOW put wall
    for k in range(5900, 6110, 5):
        dist = k - spot
        # Simple monotonic delta & IV
        put_d = -max(0.05, min(0.95, 0.50 + dist / 120.0))
        call_d = max(0.05, min(0.95, 0.50 - dist / 120.0))
        p_mid = max(0.50, 8.0 * abs(put_d))
        c_mid = max(0.50, 8.0 * abs(call_d))
        p_oi = 50000.0 if k == 6050 else 500.0
        c_oi = 50000.0 if k == 6100 else 500.0
        rows.append({
            "expiration": exp0, "strike": float(k), "right": "P",
            "bid": round(p_mid - 0.10, 2), "ask": round(p_mid + 0.10, 2), "mid": round(p_mid, 2),
            "delta": round(put_d, 3), "gamma": 0.015, "iv": 16.0, "open_interest": p_oi,
        })
        rows.append({
            "expiration": exp0, "strike": float(k), "right": "C",
            "bid": round(c_mid - 0.10, 2), "ask": round(c_mid + 0.10, 2), "mid": round(c_mid, 2),
            "delta": round(call_d, 3), "gamma": 0.015, "iv": 16.0, "open_interest": c_oi,
        })
        # 1DTE IV = 20.0% so Term_Slope = 16.0 - 20.0 = -4.0v (< -2.0v)
        rows.append({
            "expiration": exp1, "strike": float(k), "right": "C",
            "bid": 10.0, "ask": 10.4, "mid": 10.2,
            "delta": round(call_d, 3), "gamma": 0.01, "iv": 20.0, "open_interest": 1000.0,
        })
    return pl.DataFrame(rows)


def test_normalize_non_me_strangle_alert_contract() -> None:
    cand = NonMeStrangleCandidate(
        tranche="E2_1430_TERM_DISC",
        tranche_label="E2 · 14:30 Term-Discount Close",
        preset="RETAIL_CAP",
        structure_label="30Δ Strangle",
        put_strike=5990.0,
        call_strike=6015.0,
        put_ask=2.50,
        call_ask=2.40,
        put_mid=2.40,
        call_mid=2.30,
        debit_nat_usd=490.0,
        debit_cob_usd=475.0,
        spread_pct=8.5,
        exit_rule_label="Hold 30m to 15:00 CST Cash Settle",
        order_ticket_text="Buy 5990P / Buy 6015C (30Δ Strangle) @ $4.90 Nat ($490)",
    )
    trig = NonMeStrangleTriggeredAlert(
        session_date="2026-04-14",
        tranche="E2_1430_TERM_DISC",
        preset="RETAIL_CAP",
        triggered_at="2026-04-14T19:30:05+00:00",
        triggered_time_cst="14:30:05 CST",
        ticker="SPX",
        spot_at_trigger=6000.0,
        vix=19.5,
        hv5=18.0,
        hv20=12.0,
        hv5_hv20_ratio=1.50,
        put_wall=6050.0,
        iv_atm=16.0,
        iv_1dte=20.0,
        term_slope=-4.0,
        pre30m_range_pts=12.5,
        candidate=cand,
    )
    item = normalize_non_me_strangle_alert(trig)
    assert item.strategy_id == "NON_ME_STRANGLE"
    assert item.strategy_href == "/non-me-strangles"
    assert item.order_side == "DEBIT"
    assert item.robinhood_strategy_name == "Long Strangle"
    assert len(item.legs) == 2
    assert item.legs[0].action == "BUY" and item.legs[1].action == "BUY"


def test_live_e2_actionable_for_both_presets(tmp_path: Path) -> None:
    dt_cst = datetime(2026, 4, 14, 14, 31, 0, tzinfo=CENTRAL_TZ)
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt_cst.astimezone(timezone.utc),
        spot=6000.0,
        vix=19.5,
        vix1d=18.0,
        chain=_make_mock_chain(6000.0),
    )
    # RETAIL_CAP -> 30Δ Strangle
    res_rc = evaluate_non_me_strangle_live(
        snapshot=snap,
        cache_dir=tmp_path,
        preset="RETAIL_CAP",
        open_price=6025.0,
        pre30m_range_pts=11.0,
        now_utc=dt_cst.astimezone(timezone.utc),
    )
    e2_rc = next(t for t in res_rc.tranches if t.tranche == "E2_1430_TERM_DISC")
    assert e2_rc.readiness == "ACTIONABLE"
    assert e2_rc.recommendation is not None
    assert e2_rc.recommendation.structure_label == "30Δ Strangle"

    # APEX -> ATM Straddle
    res_ap = evaluate_non_me_strangle_live(
        snapshot=snap,
        cache_dir=tmp_path,
        preset="APEX",
        open_price=6025.0,
        pre30m_range_pts=11.0,
        now_utc=dt_cst.astimezone(timezone.utc),
    )
    e2_ap = next(t for t in res_ap.tranches if t.tranche == "E2_1430_TERM_DISC")
    assert e2_ap.readiness == "ACTIONABLE"
    assert e2_ap.recommendation is not None
    assert e2_ap.recommendation.structure_label == "ATM Straddle"
    assert e2_ap.recommendation.put_strike == e2_ap.recommendation.call_strike == 6000.0


def test_tracker_emits_once_per_tranche(tmp_path: Path) -> None:
    dt_cst = datetime(2026, 4, 14, 14, 31, 0, tzinfo=CENTRAL_TZ)
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt_cst.astimezone(timezone.utc),
        spot=6000.0,
        vix=19.5,
        vix1d=18.0,
        chain=_make_mock_chain(6000.0),
    )
    tracker = NonMeStrangleLiveAlertTracker("RETAIL_CAP")
    # Seed open > spot and 14:00-14:30 range >= 8pt
    tracker._session_date = "2026-04-14"
    tracker._open_price = 6030.0
    tracker._high_1400 = 6012.0
    tracker._low_1400 = 5998.0

    _, ev1 = tracker.process_snapshot(snap, tmp_path)
    _, ev2 = tracker.process_snapshot(snap, tmp_path)
    assert len(ev1) == 1
    assert ev1[0][0] == "E2_1430_TERM_DISC"
    assert len(ev2) == 0


def test_3yr_backtest_retail_cap_and_apex_parity() -> None:
    cache_dir = Path("backend/data/thetadata_cache")
    if not cache_dir.exists():
        return
    res_rc = run_non_me_strangle_backtest(
        NonMeStrangleBacktestRequest(ticker="SPX", start_date="2024-01-01", end_date="2026-12-31", preset="RETAIL_CAP"),
        cache_dir=cache_dir,
    )
    assert res_rc.summary.total_trades >= 60
    assert res_rc.summary.max_debit_nat <= 1200.0
    assert res_rc.summary.win_rate_pct >= 65.0
    assert res_rc.summary.total_nat_pnl > 20000.0

    res_ap = run_non_me_strangle_backtest(
        NonMeStrangleBacktestRequest(ticker="SPX", start_date="2024-01-01", end_date="2026-12-31", preset="APEX"),
        cache_dir=cache_dir,
    )
    assert res_ap.summary.total_trades >= 60
    assert res_ap.summary.win_rate_pct >= 70.0
    assert res_ap.summary.total_nat_pnl > 30000.0
