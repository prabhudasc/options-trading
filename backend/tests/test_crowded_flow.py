from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.crowded_flow import (
    CROWDED_FLOW_INDEX_DIRNAME,
    CrowdedFlowLiveTracker,
    compute_causal_micro_features,
    compute_crowded_flow_settled_pnl,
    evaluate_crowded_flow_live,
    format_crowded_flow_alert_event,
    pick_crowded_flow_spread,
    run_crowded_flow_backtest,
    simulate_crowded_flow_day,
)
from app.main import create_app
from app.models import (
    CrowdedFlowBacktestRequest,
    CrowdedFlowSimRequest,
    RawMarketSnapshot,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")


def _build_synthetic_chain_df(spot: float, expiration: str, bar_epoch: int | None = None) -> pl.DataFrame:
    rows: list[dict[str, object]] = []
    base_strike = int(round(spot / 5.0) * 5)
    for offset in range(-45, 50, 5):
        k = float(base_strike + offset)
        # Calls: monotonically cheaper above spot
        dist_c = k - spot
        c_mid = max(0.08, round(3.80 * (0.88 ** max(0.0, dist_c / 5.0)), 2)) if dist_c >= 0 else round(abs(dist_c) + 3.80, 2)
        c_bid = round(max(0.05, c_mid - 0.05), 2)
        c_ask = round(c_mid + 0.05, 2)
        c_delta = max(0.03, min(0.95, round(0.50 - dist_c * 0.02, 3)))
        # Puts: monotonically cheaper below spot
        dist_p = spot - k
        p_mid = max(0.08, round(3.80 * (0.88 ** max(0.0, dist_p / 5.0)), 2)) if dist_p >= 0 else round(abs(dist_p) + 3.80, 2)
        p_bid = round(max(0.05, p_mid - 0.05), 2)
        p_ask = round(p_mid + 0.05, 2)
        p_delta = -max(0.03, min(0.95, round(0.50 - dist_p * 0.02, 3)))

        for right, b, a, m, d in [("C", c_bid, c_ask, c_mid, c_delta), ("P", p_bid, p_ask, p_mid, p_delta)]:
            rec: dict[str, object] = {
                "expiration": expiration,
                "strike": k,
                "right": right,
                "bid": b,
                "ask": a,
                "mid": m,
                "delta": d,
                "gamma": 0.015,
                "open_interest": 1500,
                "volume": 500,
            }
            if bar_epoch is not None:
                rec["bar_epoch"] = bar_epoch
            rows.append(rec)
    return pl.DataFrame(rows)


def _seed_synthetic_day_cache(cache_dir: Path, date_str: str = "2026-12-07") -> None:
    """Create one deterministic cached session with a bullish call-chaser spike at 12:00 CST that mean-reverts."""
    idx_dir = cache_dir / CROWDED_FLOW_INDEX_DIRNAME
    idx_dir.mkdir(parents=True, exist_ok=True)
    day_dir = cache_dir / f"SPX_{date_str}_1m"
    day_dir.mkdir(parents=True, exist_ok=True)

    y, mo, da = map(int, date_str.split("-"))
    micro_rows: list[dict[str, object]] = []
    chain_frames: list[pl.DataFrame] = []

    # 11:00 CST (660) through 15:00 CST (900)
    for mins in range(11 * 60, 15 * 60 + 1):
        h, m = divmod(mins, 60)
        dt_cst = datetime(y, mo, da, h, m, 0, tzinfo=CENTRAL_TZ)
        ep = int(dt_cst.astimezone(timezone.utc).timestamp())
        # Price ramps up slightly into 12:00 then pins/fades back down to 7400 at 15:00
        if mins < 11 * 60 + 45:
            spot = 7400.0
            aggr = 40.0
        elif mins <= 12 * 60 + 2:
            spot = 7400.0 + (mins - (11 * 60 + 45)) * 0.35
            aggr = 240.0  # 15m rolling sum crosses +2,500 around 11:57-12:00 CST
        else:
            spot = 7402.0
            aggr = -10.0

        micro_rows.append(
            {
                "date": date_str,
                "bar_epoch": ep,
                "close": round(spot, 2),
                "vix": 16.8,
                "vix1d": 12.1,
                "sl_delta_ofi": aggr * 1.1,
                "aggr_delta_ofi": aggr,
                "sl_abs_delta_vol": max(200.0, abs(aggr) * 2.0),
                "atm_net_qi": 0.12,
                "atm_mp_edge_abs": 0.025,
                "sl_contracts": 850.0,
                "cob_contracts": 400.0,
            }
        )
        chain_frames.append(_build_synthetic_chain_df(spot=round(spot, 2), expiration=date_str, bar_epoch=ep))

    pl.DataFrame(micro_rows).write_parquet(idx_dir / f"SPX_{date_str}_micro.parquet")
    pl.concat(chain_frames).write_parquet(day_dir / "chains.parquet")
    # Also write minimal bars.parquet so list_crowded_flow_dates sees it in all_spx
    pl.DataFrame([{"bar_epoch": r["bar_epoch"], "close": r["close"]} for r in micro_rows]).write_parquet(
        day_dir / "bars.parquet"
    )


def test_pick_spread_and_settled_pnl_both_directions() -> None:
    z_chain = {
        "C": {
            7415.0: (1.70, 1.80, 1.75, 0.16),
            7425.0: (0.55, 0.65, 0.60, 0.06),
        },
        "P": {
            7385.0: (1.80, 1.90, 1.85, -0.17),
            7375.0: (0.60, 0.70, 0.65, -0.07),
        },
    }

    # Fade bullish call chasers -> Bear Call Spread 15pt OTM (7415/7425C)
    bc = pick_crowded_flow_spread(z_chain, sell_call=True, spot=7400.0, expiration="2026-12-07")
    assert bc is not None
    assert bc.direction == "BEAR_CALL_SPREAD"
    assert bc.short_strike == 7415.0
    assert bc.long_strike == 7425.0
    assert bc.credit_mid == 1.15
    assert bc.credit_limit == 1.10
    assert bc.credit_natural == 1.05

    # Winning settlement below short strike (7405 < 7415)
    payout_win, pnl_win = compute_crowded_flow_settled_pnl(bc, settle_spot=7405.0, fee_per_leg=1.30)
    assert payout_win == 0.0
    assert pnl_win == pytest.approx(107.4, abs=0.01)

    # Full loss settlement above long strike (7430 > 7425)
    payout_loss, pnl_loss = compute_crowded_flow_settled_pnl(bc, settle_spot=7430.0, fee_per_leg=1.30)
    assert payout_loss == 10.0
    assert pnl_loss == pytest.approx(-892.6, abs=0.01)

    # Fade bearish put chasers -> Bull Put Spread 15pt OTM (7385/7375P)
    bp = pick_crowded_flow_spread(z_chain, sell_call=False, spot=7400.0, expiration="2026-12-07")
    assert bp is not None
    assert bp.direction == "BULL_PUT_SPREAD"
    assert bp.short_strike == 7385.0
    assert bp.long_strike == 7375.0
    payout_bp, pnl_bp = compute_crowded_flow_settled_pnl(bp, settle_spot=7392.0, fee_per_leg=1.30)
    assert payout_bp == 0.0
    assert pnl_bp > 100.0


def test_compute_causal_micro_features_and_live_evaluation_and_alert_format(tmp_path: Path) -> None:
    session_date = "2026-12-07"
    tracker = CrowdedFlowLiveTracker(live_ticks_dir=tmp_path / "ticks")

    # Seed 20 minutes from 11:40 to 11:59 CST with strong bullish single-leg call-chasing sweeps
    buckets = []
    for i in range(20):
        dt_cst = datetime(2026, 12, 7, 11, 40 + i, 0, tzinfo=CENTRAL_TZ)
        ep = int(dt_cst.astimezone(timezone.utc).timestamp())
        buckets.append(
            {
                "date": session_date,
                "bar_epoch": ep,
                "close": 7400.0 + i * 0.15,
                "vix": 16.5,
                "vix1d": 11.8,
                "sl_delta_ofi": 250.0,
                "aggr_delta_ofi": 220.0,  # 15m rolling sum = 3,300 >= 2,500
                "sl_abs_delta_vol": 600.0,
                "atm_net_qi": 0.18,
                "atm_mp_edge_abs": 0.03,
                "sl_contracts": 900.0,
                "cob_contracts": 350.0,
            }
        )

    feats = compute_causal_micro_features(buckets)
    assert len(feats) == 20
    assert feats[-1]["aggr_ofi_15m"] == pytest.approx(3300.0, abs=0.5)
    assert feats[-1]["kyles_lambda"] <= 8.0

    tracker.inject_minute_buckets(session_date, buckets)

    snap_utc = datetime(2026, 12, 7, 12, 0, 10, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=snap_utc,
        spot=7403.0,
        vix=16.5,
        vix1d=11.8,
        chain=_build_synthetic_chain_df(spot=7403.0, expiration=session_date),
        source="THETADATA",
    )

    live_res = evaluate_crowded_flow_live(
        ticker="SPX",
        latest_snapshot=snap,
        tracker=tracker,
        webhooks_configured=True,
        now_utc=snap_utc,
    )
    assert live_res.readiness == "ACTIONABLE"
    assert live_res.aggr_ofi_15m >= 2500.0
    assert live_res.primary_recommendation is not None
    assert live_res.primary_recommendation.direction == "BEAR_CALL_SPREAD"
    assert live_res.primary_recommendation.otm_distance_pts == 15.0
    assert live_res.conservative_alt_recommendation is not None
    assert live_res.conservative_alt_recommendation.otm_distance_pts == 20.0

    ev = format_crowded_flow_alert_event(live_res)
    assert ev.event_type == "NEW_TICKET"
    assert ev.strategy == "BEAR_CALL_SPREAD"
    assert ev.details["source_tag"] == "CROWDED_FLOW"
    assert "conservative_20pt_10w" in ev.details
    assert "CONSERVATIVE ALT (20pt OTM" in ev.message


def test_auto_alert_fires_once_respects_cutoff_and_settles(tmp_path: Path) -> None:
    settings = Settings(
        mock_mode=True,
        thetadata_api_key="",
        gmail_smtp_user="",
        gmail_app_password="",
        database_path=str(tmp_path / "cf_auto.db"),
        thetadata_cache_dir=str(tmp_path / "cache"),
        live_ticks_dir=str(tmp_path / "ticks"),
    )
    app = create_app(settings)
    session_date = "2026-12-07"
    buckets = []
    for i in range(20):
        dt_cst = datetime(2026, 12, 7, 11, 35 + i, 0, tzinfo=CENTRAL_TZ)
        ep = int(dt_cst.astimezone(timezone.utc).timestamp())
        buckets.append(
            {
                "date": session_date,
                "bar_epoch": ep,
                "close": 7400.0 + i * 0.1,
                "vix": 16.5,
                "vix1d": 11.8,
                "sl_delta_ofi": 260.0,
                "aggr_delta_ofi": 230.0,
                "sl_abs_delta_vol": 600.0,
                "atm_net_qi": 0.15,
                "atm_mp_edge_abs": 0.02,
                "sl_contracts": 900.0,
                "cob_contracts": 300.0,
            }
        )

    with TestClient(app):
        rt = app.state.runtime
        ws_events: list[dict[str, object]] = []

        async def _capture_ws(payload: dict[str, object]) -> None:
            ws_events.append(payload)

        rt.live_alerts.ws_hub.broadcast_json = _capture_ws  # type: ignore[method-assign]
        rt._crowded_flow_tracker.inject_minute_buckets(session_date, buckets)
        chain = _build_synthetic_chain_df(spot=7402.0, expiration=session_date)

        # 1) After 14:15 CST cutoff -> must NOT fire
        late_utc = datetime(2026, 12, 7, 14, 16, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
        snap_late = RawMarketSnapshot(
            ticker="SPX", timestamp=late_utc, spot=7402.0, vix=16.5, vix1d=11.8, chain=chain, source="THETADATA"
        )
        asyncio.run(rt._evaluate_crowded_flow_auto_alert(snap_late, late_utc, wall_now_utc=late_utc))
        assert session_date not in rt._crowded_flow_fired_by_date
        assert ws_events == []

        # 1b) In-window snapshot arriving after 14:15 CST wall clock -> blocked by delayed-feed guard
        in_win_utc = datetime(2026, 12, 7, 11, 56, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
        snap_in = RawMarketSnapshot(
            ticker="SPX", timestamp=in_win_utc, spot=7402.0, vix=16.5, vix1d=11.8, chain=chain, source="THETADATA"
        )
        asyncio.run(rt._evaluate_crowded_flow_auto_alert(snap_in, in_win_utc, wall_now_utc=late_utc))
        assert session_date not in rt._crowded_flow_fired_by_date
        assert ws_events == []

        # 2) Inside 11:30-14:15 CST window with matching wall clock -> fires once, persists to SQLite, and pushes instant WS event
        asyncio.run(rt._evaluate_crowded_flow_auto_alert(snap_in, in_win_utc, wall_now_utc=in_win_utc))
        assert session_date in rt._crowded_flow_fired_by_date
        fired = rt._crowded_flow_fired_by_date[session_date]
        assert fired.direction == "BEAR_CALL_SPREAD"
        assert fired.settled_limit_pnl is None
        assert len(ws_events) == 1
        assert ws_events[0]["type"] == "desk_alert_fired"
        assert ws_events[0]["strategy_id"] == "CROWDED_FLOW"

        # Calling again in-window must NOT create a duplicate or duplicate WS push
        asyncio.run(rt._evaluate_crowded_flow_auto_alert(snap_in, in_win_utc, wall_now_utc=in_win_utc))
        recent = asyncio.run(rt.db.get_recent_alerts(limit=50))
        db_cf = [a for a in recent if a.details.get("source_tag") == "CROWDED_FLOW"]
        assert len(db_cf) == 1
        assert len(ws_events) == 1

        # 3) At 15:00 CST -> settles cash P&L automatically and pushes WS settle event
        settle_utc = datetime(2026, 12, 7, 15, 0, 5, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
        snap_settle = RawMarketSnapshot(
            ticker="SPX", timestamp=settle_utc, spot=7404.0, vix=16.5, vix1d=11.8, chain=chain, source="THETADATA"
        )
        asyncio.run(rt._evaluate_crowded_flow_auto_alert(snap_settle, settle_utc, wall_now_utc=settle_utc))
        assert fired.settled_spot == 7404.0
        assert fired.settled_limit_pnl is not None and fired.settled_limit_pnl > 0
        assert len(ws_events) == 2
        assert ws_events[1]["type"] == "desk_alert_settled"
        assert ws_events[1]["strategy_id"] == "CROWDED_FLOW"


def test_wall_clock_15m_ofi_window_excludes_stale_prints_after_quiet_gap() -> None:
    # Print at 11:00 CST (+2000) followed by a 25-minute quiet gap then a print at 11:25 CST (+600)
    ep1 = int(datetime(2026, 12, 7, 11, 0, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc).timestamp())
    ep2 = int(datetime(2026, 12, 7, 11, 25, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc).timestamp())
    feats = compute_causal_micro_features(
        [
            {"date": "2026-12-07", "bar_epoch": ep1, "close": 7400.0, "aggr_delta_ofi": 2000.0, "sl_delta_ofi": 2000.0},
            {"date": "2026-12-07", "bar_epoch": ep2, "close": 7401.0, "aggr_delta_ofi": 600.0, "sl_delta_ofi": 600.0},
        ]
    )
    assert feats[-1]["aggr_ofi_15m"] == pytest.approx(600.0, abs=0.01)


def test_simulate_backtest_and_rest_endpoints_on_synthetic_cache(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    _seed_synthetic_day_cache(cache_dir, "2026-12-07")

    sim = simulate_crowded_flow_day(
        CrowdedFlowSimRequest(date="2026-12-07", auto_fetch_if_missing=False),
        cache_dir=cache_dir,
    )
    assert sim.triggered is True
    assert sim.direction == "BEAR_CALL_SPREAD"
    assert sim.entry_frame_index is not None
    assert sim.final_limit_pnl is not None and sim.final_limit_pnl > 0
    assert sim.frames[-1].position is not None
    assert sim.frames[-1].position.status == "SETTLED"

    bt = run_crowded_flow_backtest(
        CrowdedFlowBacktestRequest(),
        cache_dir=cache_dir,
    )
    assert bt.cached_days_count == 1
    assert bt.summary.total_trades == 1
    assert bt.summary.wins == 1
    assert bt.summary.win_rate_pct == 100.0
    assert bt.summary.total_limit_pnl > 0

    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "cf_api.db"),
        thetadata_cache_dir=str(cache_dir),
        live_ticks_dir=str(tmp_path / "ticks"),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        r_live = client.get("/api/crowded-flow/live?ticker=SPX")
        assert r_live.status_code == 200
        assert r_live.json()["ticker"] == "SPX"

        r_dates = client.get("/api/crowded-flow/simulate/dates?ticker=SPX")
        assert r_dates.status_code == 200
        assert r_dates.json()["cached_dates"] == ["2026-12-07"]

        r_sim = client.post("/api/crowded-flow/simulate", json={"date": "2026-12-07", "auto_fetch_if_missing": False})
        assert r_sim.status_code == 200
        assert r_sim.json()["triggered"] is True

        r_bt = client.post("/api/crowded-flow/backtest", json={})
        assert r_bt.status_code == 200
        assert r_bt.json()["summary"]["total_trades"] == 1


def test_backtest_date_range_filtering_and_cache_coverage_counts(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    _seed_synthetic_day_cache(cache_dir, "2026-10-15")
    _seed_synthetic_day_cache(cache_dir, "2026-11-18")

    # Seed one SPX 1m session WITHOUT OPRA micro cache to verify missing_dates_in_range
    uncached_dir = cache_dir / "SPX_2026-11-10_1m"
    uncached_dir.mkdir(parents=True, exist_ok=True)
    pl.DataFrame([{"bar_epoch": 1, "close": 7400.0}]).write_parquet(uncached_dir / "bars.parquet")
    pl.DataFrame([{"bar_epoch": 1, "strike": 7400.0}]).write_parquet(uncached_dir / "chains.parquet")

    # Full range: 2 OPRA cached, 3 SPX sessions total -> 1 missing
    bt_all = run_crowded_flow_backtest(CrowdedFlowBacktestRequest(), cache_dir=cache_dir)
    assert bt_all.cached_days_count == 2
    assert bt_all.spx_sessions_in_range == 3
    assert bt_all.missing_dates_in_range == 1
    assert bt_all.summary.total_trades == 2
    assert [m.period for m in bt_all.monthly] == ["2026-10", "2026-11"]

    # Scoped to Nov 2026 only -> 1 OPRA cached, 2 SPX sessions, 1 missing
    bt_nov = run_crowded_flow_backtest(
        CrowdedFlowBacktestRequest(start_date="2026-11-01", end_date="2026-11-30"),
        cache_dir=cache_dir,
    )
    assert bt_nov.start_date == "2026-11-01"
    assert bt_nov.end_date == "2026-11-30"
    assert bt_nov.summary.total_days_scanned == 1
    assert bt_nov.spx_sessions_in_range == 2
    assert bt_nov.missing_dates_in_range == 1
    assert bt_nov.summary.total_trades == 1
    assert [m.period for m in bt_nov.monthly] == ["2026-11"]

    # Empty OPRA gap range (Nov 01..Nov 15) -> 0 OPRA cached, 1 SPX session missing
    bt_gap = run_crowded_flow_backtest(
        CrowdedFlowBacktestRequest(start_date="2026-11-01", end_date="2026-11-15"),
        cache_dir=cache_dir,
    )
    assert bt_gap.start_date == "2026-11-01"
    assert bt_gap.end_date == "2026-11-15"
    assert bt_gap.summary.total_trades == 0
    assert bt_gap.spx_sessions_in_range == 1
    assert bt_gap.missing_dates_in_range == 1
    assert bt_gap.monthly == []

