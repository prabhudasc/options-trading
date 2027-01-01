"""Unit & integration tests for Call Condor Pin Desk (C2 11:00 / C3 13:00 / C1 14:30 CST)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from app.call_condor import (
    CallCondorLiveAlertTracker,
    evaluate_call_condor_live,
    run_call_condor_backtest,
)
from app.consolidated_alerts import normalize_call_condor_alert
from app.models import (
    CallCondorBacktestRequest,
    CallCondorCandidate,
    CallCondorTriggeredAlert,
    RawMarketSnapshot,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")


def _make_mock_chain(spot: float = 6000.0, exp0: str = "2026-04-14", exp1: str = "2026-04-15") -> pl.DataFrame:
    rows = []
    # 0DTE ATM IV = 18.0, 25D Put IV = 20.5, 25D Call IV = 16.0 -> Skew = +4.5v (>3.0), Smile Bfly = +0.25v (<=0.5)
    # 1DTE ATM IV = 14.0 -> Term Slope = +4.0v (>2.0)
    for k in range(5950, 6060, 5):
        dist = k - spot
        put_d = -max(0.05, min(0.95, 0.50 + dist / 80.0))
        call_d = max(0.05, min(0.95, 0.50 - dist / 80.0))
        c_mid = max(0.50, max(0.0, spot - k) + 8.0 * (1.0 - abs(dist) / 100.0))
        p_mid = max(0.50, max(0.0, k - spot) + 8.0 * (1.0 - abs(dist) / 100.0))
        iv_p = 20.5 if k < spot else 18.0
        iv_c = 16.0 if k > spot else 18.0
        rows.append({
            "expiration": exp0, "strike": float(k), "right": "C",
            "bid": round(c_mid - 0.10, 2), "ask": round(c_mid + 0.10, 2), "mid": round(c_mid, 2),
            "delta": round(call_d, 3), "gamma": 0.015, "iv": iv_c, "open_interest": 1000.0,
        })
        rows.append({
            "expiration": exp0, "strike": float(k), "right": "P",
            "bid": round(p_mid - 0.10, 2), "ask": round(p_mid + 0.10, 2), "mid": round(p_mid, 2),
            "delta": round(put_d, 3), "gamma": 0.015, "iv": iv_p, "open_interest": 1000.0,
        })
        rows.append({
            "expiration": exp1, "strike": float(k), "right": "C",
            "bid": 10.0, "ask": 10.4, "mid": 10.2,
            "delta": round(call_d, 3), "gamma": 0.01, "iv": 14.0, "open_interest": 1000.0,
        })
    return pl.DataFrame(rows)


def test_normalize_call_condor_alert_contract() -> None:
    cand = CallCondorCandidate(
        tranche="C1_1430_TERM_SPIKE",
        tranche_label="C1 · 14:30 Term-Spike Close Pin",
        k1_long_low=5980.0,
        k2_short_low=5990.0,
        k3_short_high=6010.0,
        k4_long_high=6020.0,
        debit_mid_usd=850.0,
        debit_cob_usd=865.0,
        debit_harsh_usd=890.0,
        max_risk_contract=850.0,
        max_reward_contract=150.0,
        order_ticket_text="Buy 5980C / Sell 5990C / Sell 6010C / Buy 6020C @ $8.65 COB",
    )
    trig = CallCondorTriggeredAlert(
        session_date="2026-04-14",
        tranche="C1_1430_TERM_SPIKE",
        triggered_at="2026-04-14T19:30:05+00:00",
        triggered_time_cst="14:30:05 CST",
        ticker="SPX",
        spot_at_trigger=6000.0,
        vix=16.5,
        hv5_hv20_ratio=0.78,
        skew_25d=4.5,
        smile_bfly=0.25,
        term_slope=4.0,
        pre30m_range_pts=4.2,
        candidate=cand,
    )
    item = normalize_call_condor_alert(trig)
    assert item.strategy_id == "CALL_CONDOR_PIN"
    assert item.strategy_href == "/call-condor"
    assert item.order_side == "DEBIT"
    assert item.robinhood_strategy_name == "Long Call Condor"
    assert len(item.legs) == 4
    assert [leg.action for leg in item.legs] == ["BUY", "SELL", "SELL", "BUY"]


def test_live_c1_actionable_and_tracker_once(tmp_path: Path) -> None:
    dt_cst = datetime(2026, 4, 14, 14, 31, 0, tzinfo=CENTRAL_TZ)
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt_cst.astimezone(timezone.utc),
        spot=6000.0,
        vix=16.5,
        vix1d=15.0,
        chain=_make_mock_chain(6000.0),
    )
    res = evaluate_call_condor_live(
        snapshot=snap,
        cache_dir=tmp_path,
        pre30m_range_pts=4.5,
        now_utc=dt_cst.astimezone(timezone.utc),
    )
    c1 = next(t for t in res.tranches if t.tranche == "C1_1430_TERM_SPIKE")
    assert c1.readiness == "ACTIONABLE"
    assert c1.recommendation is not None
    assert (c1.recommendation.k1_long_low, c1.recommendation.k2_short_low, c1.recommendation.k3_short_high, c1.recommendation.k4_long_high) == (5980.0, 5990.0, 6010.0, 6020.0)

    tracker = CallCondorLiveAlertTracker()
    tracker.seed_intraday_context("2026-04-14", high_1400=6002.0, low_1400=5998.0)
    _, ev1 = tracker.process_snapshot(snap, tmp_path)
    _, ev2 = tracker.process_snapshot(snap, tmp_path)
    assert len(ev1) == 1
    assert ev1[0][0] == "C1_1430_TERM_SPIKE"
    assert len(ev2) == 0


def test_3yr_call_condor_backtest_parity() -> None:
    cache_dir = Path("backend/data/thetadata_cache")
    if not cache_dir.exists():
        return
    # Default tranche_mode is live-active C1_1430_TERM_SPIKE only (C2/C3 shadow-demoted) with 0.50x true natural & 1.25pt spread cap
    res = run_call_condor_backtest(
        CallCondorBacktestRequest(ticker="SPX", start_date="2024-01-01", end_date="2026-12-31"),
        cache_dir=cache_dir,
    )
    assert res.tranche_mode == "C1_1430_TERM_SPIKE"
    assert res.summary.c2_trades == 0
    assert res.summary.c3_trades == 0
    assert res.summary.total_trades >= 40
    assert res.summary.win_rate_pct >= 80.0
    assert res.summary.total_cob_pnl > 2500.0
    assert res.summary.total_harsh_pnl > 1000.0
    assert res.summary.profit_factor_cob >= 2.5
