"""Unit & integration tests for Vertical Spread Desk — Clean All-4 (V1 / V2 / V3 / V4)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from app.consolidated_alerts import normalize_vertical_desk_alert
from app.models import (
    RawMarketSnapshot,
    VerticalDeskBacktestRequest,
    VerticalDeskCandidate,
    VerticalDeskTriggeredAlert,
)
from app.vertical_desk import (
    VerticalDeskLiveAlertTracker,
    evaluate_vertical_desk_live,
    run_vertical_desk_backtest,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")


def _make_mock_chain(
    spot: float = 6000.0,
    exp0: str = "2026-04-14",
    put_oi: float = 1500.0,
    call_oi: float = 1000.0,
    iv_25p: float = 18.5,
) -> pl.DataFrame:
    rows = []
    for k in range(5940, 6065, 5):
        dist = k - spot
        put_d = -max(0.05, min(0.95, 0.50 + dist / 80.0))
        call_d = max(0.05, min(0.95, 0.50 - dist / 80.0))
        c_m = max(0.8, 12.0 - abs(dist) * 0.16)
        p_m = max(0.8, 12.0 - abs(dist) * 0.16)
        # Ensure debit spreads & credit spreads have positive values
        if k < spot:
            c_m = (spot - k) + 4.0
        if k > spot:
            p_m = (k - spot) + 4.0
        iv_p = iv_25p if k < spot else 18.0
        iv_c = 16.5 if k > spot else 18.0
        rows.append(
            {
                "expiration": exp0,
                "strike": float(k),
                "right": "C",
                "bid": round(c_m - 0.10, 2),
                "ask": round(c_m + 0.10, 2),
                "mid": round(c_m, 2),
                "delta": round(call_d, 3),
                "gamma": 0.015 if k == 5990 else 0.01,
                "iv": iv_c,
                "open_interest": call_oi,
            }
        )
        rows.append(
            {
                "expiration": exp0,
                "strike": float(k),
                "right": "P",
                "bid": round(p_m - 0.10, 2),
                "ask": round(p_m + 0.10, 2),
                "mid": round(p_m, 2),
                "delta": round(put_d, 3),
                "gamma": 0.01,
                "iv": iv_p,
                "open_interest": put_oi,
            }
        )
    return pl.DataFrame(rows)


def test_normalize_vertical_desk_alert_no_bto_sto() -> None:
    cand = VerticalDeskCandidate(
        tranche="V3_1330_PUT_DEBIT",
        tranche_label="V3 · 13:30 Bear Put Debit (ATM/-10)",
        family="PUT_DEBIT",
        option_type="PUT",
        order_side="DEBIT",
        long_strike=6000.0,
        short_strike=5990.0,
        width=10.0,
        expiration="2026-04-14",
        entry_mid_usd=400.0,
        entry_cob_usd=404.0,
        entry_nat_usd=410.0,
        max_risk_cob_usd=404.0,
        max_risk_nat_usd=410.0,
        max_reward_cob_usd=596.0,
        max_reward_nat_usd=590.0,
        exit_rule_label="Hold to 15:00 CST Cash Settle ($0 exit fee)",
        order_ticket_text="Buy 1 6000P / Sell 1 5990P @ $4.04 DB COB ($4.10 Nat)",
    )
    trig = VerticalDeskTriggeredAlert(
        session_date="2026-04-14",
        tranche="V3_1330_PUT_DEBIT",
        triggered_at="2026-04-14T18:30:05+00:00",
        triggered_time_cst="13:30:05 CST",
        ticker="SPX",
        spot_at_trigger=6000.0,
        vix=16.5,
        dvix_am=-0.8,
        prev_day_ret_pct=0.25,
        pc_oi_ratio=1.50,
        put_skew_slope=0.5,
        call_wall=6020.0,
        candidate=cand,
    )
    item = normalize_vertical_desk_alert(trig)
    assert item.strategy_id == "VERTICAL_DESK"
    assert item.strategy_href == "/vertical-desk"
    assert item.direction == "BEARISH"
    assert item.order_side == "DEBIT"
    assert "Buy 6000P / Sell 5990P" in item.headline
    assert "BTO" not in item.headline and "STO" not in item.headline
    assert "BTO" not in item.order_ticket_text and "STO" not in item.order_ticket_text
    assert len(item.legs) == 2


def test_live_v3_actionable_and_tracker_fires_once() -> None:
    dt_cst = datetime(2026, 4, 14, 13, 31, 0, tzinfo=CENTRAL_TZ)
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt_cst.astimezone(timezone.utc),
        spot=6000.0,
        vix=16.2,
        vix1d=15.0,
        chain=_make_mock_chain(6000.0, put_oi=1500.0, call_oi=1000.0),
    )
    res = evaluate_vertical_desk_live(
        snapshot=snap,
        now_utc=dt_cst.astimezone(timezone.utc),
        open_price=5990.0,
        open_vix=17.0,
        prev_day_ret_pct=0.20,
    )
    v3 = next(t for t in res.tranches if t.tranche == "V3_1330_PUT_DEBIT")
    assert v3.readiness == "ACTIONABLE"
    assert v3.recommendation is not None
    assert v3.recommendation.long_strike == 6000.0
    assert v3.recommendation.short_strike == 5990.0

    tracker = VerticalDeskLiveAlertTracker()
    tracker.seed_intraday_context("2026-04-14", open_price=5990.0, open_vix=17.0)
    _, ev1 = tracker.process_snapshot(snap, prev_day_ret_override=0.20)
    _, ev2 = tracker.process_snapshot(snap, prev_day_ret_override=0.20)
    assert len(ev1) == 1
    assert ev1[0][0] == "V3_1330_PUT_DEBIT"
    assert len(ev2) == 0


def test_3yr_vertical_desk_backtest_parity() -> None:
    cache_dir = Path("backend/data/thetadata_cache")
    if not cache_dir.exists():
        return
    res = run_vertical_desk_backtest(
        VerticalDeskBacktestRequest(ticker="SPX", start_date="2024-01-01", end_date="2026-12-31"),
        cache_dir=cache_dir,
    )
    assert res.summary.total_trades >= 340
    assert res.summary.win_rate_pct >= 80.0
    assert res.summary.total_cob_pnl > 40000.0
    assert res.summary.total_nat_pnl > 36000.0
    assert res.summary.profit_factor_nat >= 3.0
    assert res.summary.max_drawdown_nat > -1500.0


def test_v1_live_intraday_tp100_exit_monitoring() -> None:
    dt_ent = datetime(2026, 4, 14, 9, 31, 0, tzinfo=CENTRAL_TZ)
    snap_ent = RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt_ent.astimezone(timezone.utc),
        spot=6000.0,
        vix=16.0,
        vix1d=15.0,
        chain=_make_mock_chain(6000.0),
    )
    tracker = VerticalDeskLiveAlertTracker()
    tracker.seed_intraday_context("2026-04-14", open_price=5995.0, open_vix=16.5)
    _, ev_open = tracker.process_snapshot(snap_ent, prev_day_ret_override=0.80)
    assert len(ev_open) == 1
    assert ev_open[0][1].event_type == "NEW_TICKET"

    # Price rallies strongly -> 6000C/6010C spread doubles (+100% TP)
    dt_tp = datetime(2026, 4, 14, 10, 45, 0, tzinfo=CENTRAL_TZ)
    chain_tp = pl.DataFrame(
        [
            {"expiration": "2026-04-14", "strike": 6000.0, "right": "C", "bid": 15.0, "ask": 15.2, "mid": 15.1, "delta": 0.90, "gamma": 0.01, "iv": 16.0, "open_interest": 1000.0},
            {"expiration": "2026-04-14", "strike": 6010.0, "right": "C", "bid": 6.4, "ask": 6.6, "mid": 6.5, "delta": 0.60, "gamma": 0.01, "iv": 16.0, "open_interest": 1000.0},
        ]
    )
    snap_tp = RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt_tp.astimezone(timezone.utc),
        spot=6014.0,
        vix=15.2,
        vix1d=14.2,
        chain=chain_tp,
    )
    resp_tp, ev_exit = tracker.process_snapshot(snap_tp, prev_day_ret_override=0.80)
    assert len(ev_exit) == 1
    assert ev_exit[0][1].event_type == "EXIT_TAKE_PROFIT"
    v1_alert = next(a for a in resp_tp.triggered_alerts if a.tranche == "V1_0930_CALL_DEBIT")
    assert v1_alert.exit_reason == "TP_100"
    assert v1_alert.settled_cob_pnl is not None and v1_alert.settled_cob_pnl > 0.0

