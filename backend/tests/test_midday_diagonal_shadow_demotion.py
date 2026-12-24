from __future__ import annotations

from datetime import datetime, timezone

import polars as pl

from app.consolidated_alerts import build_consolidated_live_alerts
from app.midday_diagonal import (
    MiddayDiagonalLiveAlertTracker,
    evaluate_midday_diagonal_live,
)
from app.models import (
    MiddayDiagonalBacktestRequest,
    MiddayDiagonalSimRequest,
    RawMarketSnapshot,
)


def _neg_gex_snapshot() -> RawMarketSnapshot:
    # 12:05 CDT (17:05 UTC) on 2026-07-15 with heavy put OI -> deeply negative 0DTE Net GEX
    ts = datetime(2026, 7, 15, 17, 5, 0, tzinfo=timezone.utc)
    spot = 6000.0
    rows = []
    for exp in ("2026-07-15", "2026-07-16"):
        for strike in (5985.0, 5995.0, 6000.0, 6005.0, 6015.0):
            rows.append(
                {
                    "expiration": exp,
                    "strike": strike,
                    "right": "P",
                    "bid": 14.0 if exp == "2026-07-15" else 22.0,
                    "ask": 14.4 if exp == "2026-07-15" else 22.4,
                    "mid": 14.2 if exp == "2026-07-15" else 22.2,
                    "delta": -0.50 if strike == 6000.0 else (-0.30 if strike < 6000.0 else -0.60),
                    "gamma": 0.02,
                    "open_interest": 50000,
                }
            )
            rows.append(
                {
                    "expiration": exp,
                    "strike": strike,
                    "right": "C",
                    "bid": 14.0 if exp == "2026-07-15" else 22.0,
                    "ask": 14.4 if exp == "2026-07-15" else 22.4,
                    "mid": 14.2 if exp == "2026-07-15" else 22.2,
                    "delta": 0.50 if strike == 6000.0 else (0.60 if strike < 6000.0 else 0.30),
                    "gamma": 0.001,
                    "open_interest": 100,
                }
            )
    return RawMarketSnapshot(
        ticker="SPX",
        timestamp=ts,
        spot=spot,
        vix=24.0,
        vix1d=22.0,
        chain=pl.DataFrame(rows),
    )


def test_midday_diagonal_defaults_to_sf2b_only() -> None:
    bt = MiddayDiagonalBacktestRequest()
    sim = MiddayDiagonalSimRequest(date="2026-07-15")
    assert bt.mode == "SF_2B_ONLY"
    assert sim.mode == "SF_2B_ONLY"


def test_pt1b_neg_gex_blocked_live_and_in_tracker() -> None:
    snap = _neg_gex_snapshot()
    resp = evaluate_midday_diagonal_live(
        snap,
        source="LIVE_FEED",
        open_price=6020.0,
        open_vix=23.5,
        twap=6010.0,
    )
    assert resp.is_neg_gex is True
    assert resp.readiness == "STAND_DOWN"
    assert resp.active_regime is None
    assert resp.recommendation is None
    assert resp.gates[0].key == "pt1b_shadow"
    assert resp.gates[0].status == "FAIL"
    assert "PAPER / SHADOW ONLY" in resp.gates[0].value

    tracker = MiddayDiagonalLiveAlertTracker()
    tracker.seed_intraday_context("2026-07-15", open_price=6020.0, open_vix=23.5)
    _, ev = tracker.process_snapshot(snap)
    assert ev is None


def test_consolidated_live_alerts_shows_sf2b_only_and_10k_warning() -> None:
    snap = _neg_gex_snapshot()
    md_live = evaluate_midday_diagonal_live(
        snap,
        source="LIVE_FEED",
        open_price=6020.0,
        open_vix=23.5,
        twap=6010.0,
    )
    consolidated = build_consolidated_live_alerts(
        session_date="2026-07-15",
        now_utc=snap.timestamp,
        diagonal_live=md_live,
    )
    md_desk = next(d for d in consolidated.desks if d.strategy_id == "MIDDAY_DIAGONAL")
    assert "SF-2b" in md_desk.window_label
    assert "$10k+" in md_desk.window_label
    assert "PT-1b Shadow" in md_desk.detail
