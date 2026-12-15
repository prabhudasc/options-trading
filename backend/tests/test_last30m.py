from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import polars as pl
from fastapi.testclient import TestClient

from app.config import Settings
from app.last30m import (
    evaluate_last30m_live,
    format_last30m_alert_event,
    list_last30m_simulation_dates,
    pick_last30m_credit_spread,
    run_last30m_backtest,
    simulate_last30m_day,
)
from app.main import create_app
from app.models import Last30mBacktestRequest, Last30mSimRequest, RawMarketSnapshot


def _build_synthetic_chain(
    spot: float,
    *,
    pos_gex: bool = True,
    call_wall_strike: float = 6020.0,
    put_wall_strike: float = 5980.0,
    exp: str = "2026-12-04",
) -> pl.DataFrame:
    """Create a realistic synthetic 0DTE SPX option chain with 5-pt strikes."""
    rows: list[dict] = []
    strikes = [spot - 30.0 + 5.0 * i for i in range(13)]
    for k in strikes:
        # Calls
        c_oi = 12000 if abs(k - call_wall_strike) < 0.1 else (3000 if pos_gex else 500)
        p_oi = 12000 if abs(k - put_wall_strike) < 0.1 else (500 if pos_gex else 3500)
        dist_c = k - spot
        dist_p = spot - k
        c_delta = max(0.05, min(0.95, 0.50 - 0.02 * dist_c))
        p_delta = -max(0.05, min(0.95, 0.50 - 0.02 * dist_p))

        c_mid = round(max(0.20, 4.00 - 0.18 * max(0.0, dist_c)), 2)
        p_mid = round(max(0.20, 4.00 - 0.18 * max(0.0, dist_p)), 2)

        rows.append(
            {
                "strike": k,
                "right": "C",
                "expiration": exp,
                "bid": round(max(0.10, c_mid - 0.05), 2),
                "ask": round(c_mid + 0.05, 2),
                "mid": c_mid,
                "delta": round(c_delta, 3),
                "gamma": 0.015,
                "open_interest": c_oi,
            }
        )
        rows.append(
            {
                "strike": k,
                "right": "P",
                "expiration": exp,
                "bid": round(max(0.10, p_mid - 0.05), 2),
                "ask": round(p_mid + 0.05, 2),
                "mid": p_mid,
                "delta": round(p_delta, 3),
                "gamma": 0.015,
                "open_interest": p_oi,
            }
        )
    return pl.DataFrame(rows)


def test_pick_spread_10w_and_5w_and_wall_anchor() -> None:
    z_chain = {
        "C": {
            6005.0: (3.20, 3.40, 3.30, 0.42),
            6010.0: (2.20, 2.40, 2.30, 0.31),
            6015.0: (1.05, 1.15, 1.10, 0.21),
            6020.0: (0.45, 0.55, 0.50, 0.12),
            6025.0: (0.20, 0.30, 0.25, 0.06),
        },
        "P": {},
    }
    sp10 = pick_last30m_credit_spread(
        z_chain,
        right="C",
        spot=6000.0,
        expiration="2026-12-04",
        ticker="SPX",
        wall_level=6020.0,
        wing_width=10.0,
        delta_min=0.25,
        delta_max=0.35,
    )
    assert sp10 is not None
    assert sp10.strategy == "BEAR_CALL_SPREAD"
    assert sp10.short_strike == 6010.0
    assert sp10.long_strike == 6020.0
    # mid = 2.30 - 0.50 = 1.80, spread_cost = 0.20 + 0.10 = 0.30, lim = 1.80 - 0.075 = 1.72/1.73
    assert 1.65 <= sp10.credit_limit <= 1.80
    assert sp10.credit_natural == 1.65  # 2.20 - 0.55

    sp5 = pick_last30m_credit_spread(
        z_chain,
        right="C",
        spot=6000.0,
        expiration="2026-12-04",
        ticker="SPX",
        wall_level=6020.0,
        wing_width=5.0,
        delta_min=0.25,
        delta_max=0.35,
    )
    assert sp5 is not None
    assert sp5.short_strike == 6010.0
    assert sp5.long_strike == 6015.0
    assert 1.10 <= sp5.credit_limit <= 1.25


def test_live_readiness_actionable_pos_gex_bear_call_and_neg_gex_bull_put(tmp_path: Path) -> None:
    # 14:31 CST on 2026-12-04 = 20:31 UTC (CST is UTC-6)
    ts_entry = datetime(2026, 12, 4, 20, 31, 0, tzinfo=timezone.utc)

    # Case 1: POS_GEX + Up Day + Call Wall Intact -> ACTIONABLE Bear Call Spread
    chain_pos = _build_synthetic_chain(6000.0, pos_gex=True, call_wall_strike=6020.0, put_wall_strike=5980.0)
    snap_pos = RawMarketSnapshot(
        timestamp=ts_entry,
        ticker="SPX",
        spot=6000.0,
        vix=16.5,
        vix1d=13.2,
        chain=chain_pos,
    )
    res_pos = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_pos,
        day_open_override=5985.0,  # Up +15 pts
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
        wing_width=10.0,
        delta_min=0.25,
        delta_max=0.35,
    )
    assert res_pos.source == "LIVE_FEED"
    assert res_pos.readiness == "ACTIONABLE"
    assert res_pos.bias_strategy == "BEAR_CALL_SPREAD"
    assert res_pos.active_wall_intact is True
    assert res_pos.recommendation is not None
    assert res_pos.recommendation.strategy == "BEAR_CALL_SPREAD"
    assert res_pos.recommendation.wing_width == 10.0
    assert res_pos.alt_width_recommendation is None

    # Case 2: POS_GEX + Down Day (disagrees with GEX) -> STAND_DOWN
    res_conflict = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_pos,
        day_open_override=6015.0,  # Down -15 pts
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
    )
    assert res_conflict.readiness == "STAND_DOWN"

    # Case 3: NEG_GEX + Down Day + Put Wall Intact -> ACTIONABLE Bull Put Spread
    chain_neg = _build_synthetic_chain(6000.0, pos_gex=False, call_wall_strike=6025.0, put_wall_strike=5985.0)
    snap_neg = RawMarketSnapshot(
        timestamp=ts_entry,
        ticker="SPX",
        spot=6000.0,
        vix=19.0,
        vix1d=17.5,
        chain=chain_neg,
    )
    res_neg = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_neg,
        day_open_override=6018.0,  # Down -18 pts
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
    )
    assert res_neg.readiness == "ACTIONABLE"
    assert res_neg.bias_strategy == "BULL_PUT_SPREAD"
    assert res_neg.active_wall_intact is True
    assert res_neg.recommendation is not None
    assert res_neg.recommendation.strategy == "BULL_PUT_SPREAD"

    # Case 4: NEG_GEX + Put Wall BROKEN (spot < put_wall) -> STAND_DOWN
    chain_broken = _build_synthetic_chain(5975.0, pos_gex=False, call_wall_strike=6005.0, put_wall_strike=5985.0)
    snap_broken = RawMarketSnapshot(
        timestamp=ts_entry,
        ticker="SPX",
        spot=5975.0,
        vix=21.0,
        vix1d=20.0,
        chain=chain_broken,
    )
    res_broken = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_broken,
        day_open_override=6010.0,
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
    )
    assert res_broken.active_wall_intact is False
    assert res_broken.readiness == "STAND_DOWN"


def test_backtest_end_to_end_synthetic_cache_and_api_routes(tmp_path: Path) -> None:
    # Create 2 synthetic cached 1m sessions: 1 winning Bear Call day & 1 winning Bull Put day
    cache_dir = tmp_path / "cache"
    for d_str, open_px, mid_spot, settle_px, is_pos in [
        ("2026-12-02", 5985.0, 6000.0, 5996.0, True),   # POS_GEX + UpDay + CW intact -> Bear Call expires worthless
        ("2026-12-03", 6020.0, 6000.0, 6005.0, False),  # NEG_GEX + DnDay + PW intact -> Bull Put expires worthless
    ]:
        day_dir = cache_dir / f"SPX_{d_str}_1m"
        day_dir.mkdir(parents=True, exist_ok=True)

        # Build 70 bars ending at 15:00 CST (21:00 UTC)
        base_dt = datetime.fromisoformat(f"{d_str}T19:50:00+00:00")
        base_ep = int(base_dt.timestamp())
        bars = []
        chain_frames = []
        for idx in range(71):  # 13:50 .. 15:00 CST
            ep = base_ep + idx * 60
            px = open_px if idx == 0 else (settle_px if idx >= 68 else mid_spot)
            bars.append(
                {
                    "bar_epoch": ep,
                    "open": open_px if idx == 0 else px,
                    "high": px + 1.0,
                    "low": px - 1.0,
                    "close": px,
                    "vix": 17.0,
                    "vix1d": 14.5,
                }
            )
            if idx >= 20:  # last 50 mins (from 14:10 CST) have chains
                ch = _build_synthetic_chain(
                    px,
                    pos_gex=is_pos,
                    call_wall_strike=6020.0,
                    put_wall_strike=5980.0,
                    exp=d_str,
                ).with_columns(pl.lit(ep).alias("bar_epoch"))
                chain_frames.append(ch)

        pl.DataFrame(bars).write_parquet(day_dir / "bars.parquet")
        pl.concat(chain_frames).write_parquet(day_dir / "chains.parquet")

    bt = run_last30m_backtest(
        Last30mBacktestRequest(
            ticker="SPX",
            wing_width=10.0,
            delta_min=0.25,
            delta_max=0.35,
            entry_time_cst="14:30",
        ),
        cache_dir=cache_dir,
    )
    assert bt.summary.total_days_scanned == 2
    assert bt.summary.total_trades == 2
    assert bt.summary.wins == 2
    assert bt.summary.win_rate_pct == 100.0
    assert bt.summary.bear_call.trades == 1
    assert bt.summary.bull_put.trades == 1
    assert bt.summary.total_limit_pnl > 0
    assert bt.summary.total_natural_pnl > 0

    bt_1415 = run_last30m_backtest(
        Last30mBacktestRequest(
            ticker="SPX",
            wing_width=10.0,
            delta_min=0.25,
            delta_max=0.35,
            entry_time_cst="14:15",
        ),
        cache_dir=cache_dir,
    )
    assert bt_1415.summary.total_trades == 2
    assert bt_1415.summary.win_rate_pct == 100.0

    # Verify REST API routes (/api/last30m/live and /api/last30m/backtest)
    settings = Settings(
        mock_mode=True,
        mock_tick_interval_seconds=0.5,
        database_path=str(tmp_path / "api_last30m.db"),
        thetadata_cache_dir=str(cache_dir),
        live_ticks_dir=str(tmp_path / "live_ticks"),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        live_resp = client.get("/api/last30m/live?ticker=SPX&wing_width=10&delta_min=0.25&delta_max=0.35")
        assert live_resp.status_code == 200
        ldata = live_resp.json()
        assert ldata["ticker"] == "SPX"
        assert "gates" in ldata

        bt_resp = client.post(
            "/api/last30m/backtest",
            json={"ticker": "SPX", "wing_width": 10.0, "delta_min": 0.25, "delta_max": 0.35},
        )
        assert bt_resp.status_code == 200
        bdata = bt_resp.json()
        assert bdata["summary"]["total_trades"] == 2
        assert bdata["summary"]["win_rate_pct"] == 100.0


async def test_auto_alert_fires_once_strict_10w_in_prime_and_hydrates_day_open(tmp_path: Path) -> None:
    import json
    from dataclasses import replace
    from app.main import EngineRuntime

    live_dir = tmp_path / "live_ticks"
    live_dir.mkdir(parents=True, exist_ok=True)
    # Simulate a mid-day restart: disk has the 08:30 CST opening tick (5982.0) even though candle_store is empty
    (live_dir / "SPX_2026-12-07_ticks.jsonl").write_text(
        json.dumps({"epoch": 1796653800, "spot": 5982.0, "vix": 16.0, "vix1d": 13.0}) + "\n",
        encoding="utf-8",
    )

    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "auto_alert.db"),
        thetadata_cache_dir=str(tmp_path / "cache"),
        live_ticks_dir=str(live_dir),
    )
    rt = EngineRuntime(settings)
    await rt.db.init()
    await rt.alerts.start()
    try:
        # 14:30:15 CST on Monday Dec 7, 2026 = 20:30:15 UTC (Prime 14:30–14:32 CST)
        ts_1430 = datetime(2026, 12, 7, 20, 30, 15, tzinfo=timezone.utc)
        chain_pos = _build_synthetic_chain(
            6000.0, pos_gex=True, call_wall_strike=6020.0, put_wall_strike=5980.0, exp="2026-12-07"
        )
        snap1 = RawMarketSnapshot(
            timestamp=ts_1430,
            ticker="SPX",
            spot=6000.0,
            vix=16.5,
            vix1d=13.2,
            chain=chain_pos,
            source="THETADATA",
        )
        await rt._evaluate_last30m_auto_alert(snap1, ts_1430)

        # Fired once, hydrated day_open = 5982.0 (+18 pts Up Day), strictly 10-Wide only (no 5-Wide alt)
        fired = rt._last30m_fired_by_date.get("2026-12-07")
        assert fired is not None
        assert fired.day_open == 5982.0
        assert fired.strategy == "BEAR_CALL_SPREAD"
        assert fired.primary_10w.wing_width == 10.0
        assert 0.25 <= abs(fired.primary_10w.short_delta) <= 0.35
        assert fired.alt_5w is None

        alerts_db = await rt.db.get_recent_alerts(limit=10)
        l30_alerts = [a for a in alerts_db if a.details.get("source_tag") == "LAST_30_MINS"]
        assert len(l30_alerts) == 1
        assert "primary_10w" in l30_alerts[0].details
        assert "alt_5w" not in l30_alerts[0].details
        assert "PRIME" in str(l30_alerts[0].details.get("entry_window", ""))
        assert l30_alerts[0].details.get("exit_rule") == "Hold to 15:00 CST Cash Settlement"

        # Second tick at 14:31:15 CST must NOT double-fire
        ts_1431 = datetime(2026, 12, 7, 20, 31, 15, tzinfo=timezone.utc)
        await rt._evaluate_last30m_auto_alert(replace(snap1, timestamp=ts_1431), ts_1431)
        alerts_db_2 = await rt.db.get_recent_alerts(limit=10)
        assert len([a for a in alerts_db_2 if a.details.get("source_tag") == "LAST_30_MINS"]) == 1

        # 15:00:05 CST closing tick settles the triggered alert automatically
        ts_1500 = datetime(2026, 12, 7, 21, 0, 5, tzinfo=timezone.utc)
        snap_close = replace(snap1, timestamp=ts_1500, spot=5995.0)
        await rt._evaluate_last30m_auto_alert(snap_close, ts_1500)
        assert fired.settled_spot == 5995.0
        assert fired.settled_limit_pnl is not None and fired.settled_limit_pnl > 0
    finally:
        await rt.alerts.stop()
        await rt.db.close()


async def test_last30m_strict_hard_cutoff_1433_and_strategy_h_boundaries(tmp_path: Path) -> None:
    """Strictly verify zero alerts at/after 14:33:00 CST hard cutoff, delayed-feed guard, and locked Live API."""
    import json
    import pytest
    from dataclasses import replace
    from app.main import EngineRuntime

    live_dir = tmp_path / "live_ticks"
    live_dir.mkdir(parents=True, exist_ok=True)
    for d_str in ("2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"):
        (live_dir / f"SPX_{d_str}_ticks.jsonl").write_text(
            json.dumps({"epoch": 1796740200, "spot": 5985.0, "vix": 16.0, "vix1d": 13.0}) + "\n",
            encoding="utf-8",
        )

    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "strict_cutoff.db"),
        thetadata_cache_dir=str(tmp_path / "cache"),
        live_ticks_dir=str(live_dir),
    )
    rt = EngineRuntime(settings)
    await rt.db.init()
    await rt.alerts.start()
    try:
        chain_pos = _build_synthetic_chain(
            6000.0, pos_gex=True, call_wall_strike=6020.0, put_wall_strike=5980.0, exp="2026-12-08"
        )
        base_snap = RawMarketSnapshot(
            timestamp=datetime(2026, 12, 8, 20, 35, 0, tzinfo=timezone.utc),
            ticker="SPX",
            spot=6000.0,
            vix=16.5,
            vix1d=13.2,
            chain=chain_pos,
            source="THETADATA",
        )

        # 1. Pre-window (14:29:59) and hard cutoff (14:33:00, 14:34:59, 14:35:00, 14:36:00) -> ZERO alerts
        blocked_times = [
            datetime(2026, 12, 8, 20, 29, 59, tzinfo=timezone.utc),  # 14:29:59 CST
            datetime(2026, 12, 8, 20, 33, 0, tzinfo=timezone.utc),   # 14:33:00 CST (EXACT hard cutoff)
            datetime(2026, 12, 8, 20, 34, 59, tzinfo=timezone.utc),  # 14:34:59 CST
            datetime(2026, 12, 8, 20, 35, 0, tzinfo=timezone.utc),   # 14:35:00 CST
            datetime(2026, 12, 8, 20, 35, 1, tzinfo=timezone.utc),   # 14:35:01 CST
            datetime(2026, 12, 8, 20, 35, 59, tzinfo=timezone.utc),  # 14:35:59 CST
            datetime(2026, 12, 8, 20, 36, 0, tzinfo=timezone.utc),   # 14:36:00 CST
        ]
        for ts in blocked_times:
            snap_t = replace(base_snap, timestamp=ts)
            await rt._evaluate_last30m_auto_alert(snap_t, ts)
            live_eval = evaluate_last30m_live(
                ticker="SPX",
                latest_snapshot=snap_t,
                day_open_override=5985.0,
                live_ticks_dir=live_dir,
                cache_dir=tmp_path / "cache",
            )
            assert live_eval.readiness != "ACTIONABLE"
            if ts.minute >= 33:
                assert live_eval.readiness == "POST_WINDOW"
                with pytest.raises(ValueError, match="hard cutoff 14:33:00 CST"):
                    format_last30m_alert_event(live_eval)
            else:
                assert live_eval.readiness == "READY_BEFORE_WINDOW"

        assert "2026-12-08" not in rt._last30m_fired_by_date
        assert len(await rt.db.get_recent_alerts(limit=20)) == 0

        # Even if entry_time_cst="14:33" is passed directly to evaluate_last30m_live, 14:33:00+ is STILL POST_WINDOW
        ts_exact_1433 = datetime(2026, 12, 8, 20, 33, 0, tzinfo=timezone.utc)
        live_1433_override = evaluate_last30m_live(
            ticker="SPX",
            latest_snapshot=replace(base_snap, timestamp=ts_exact_1433),
            day_open_override=5985.0,
            live_ticks_dir=live_dir,
            cache_dir=tmp_path / "cache",
            entry_time_cst="14:33",
        )
        assert live_1433_override.readiness == "POST_WINDOW"

        # 2. Delayed-feed wall-clock guard: snapshot stamped 14:32:55 CST arriving at live clock 14:33:00 CST -> BLOCKED
        ts_143255 = datetime(2026, 12, 9, 20, 32, 55, tzinfo=timezone.utc)
        wall_143300 = datetime(2026, 12, 9, 20, 33, 0, tzinfo=timezone.utc)
        snap_delayed = replace(base_snap, timestamp=ts_143255)
        await rt._evaluate_last30m_auto_alert(snap_delayed, ts_143255, wall_now_utc=wall_143300)
        assert "2026-12-09" not in rt._last30m_fired_by_date

        # 3. Exact end of prime window (14:32:59 CST with wall clock 14:32:59 CST) -> FIRES ONCE, strictly 10-Wide, tagged PRIME
        ts_143259 = datetime(2026, 12, 9, 20, 32, 59, tzinfo=timezone.utc)
        snap_prime_end = replace(base_snap, timestamp=ts_143259)
        await rt._evaluate_last30m_auto_alert(snap_prime_end, ts_143259, wall_now_utc=ts_143259)
        fired_prime = rt._last30m_fired_by_date.get("2026-12-09")
        assert fired_prime is not None
        assert fired_prime.primary_10w.wing_width == 10.0
        assert fired_prime.alt_5w is None
        prime_alerts = [
            a for a in await rt.db.get_recent_alerts(limit=10)
            if a.details.get("session_date") == "2026-12-09"
        ]
        assert len(prime_alerts) == 1
        assert "PRIME" in str(prime_alerts[0].details.get("entry_window", ""))
        assert "alt_5w" not in prime_alerts[0].details

        # 4. Flat GEX (0.0) & Mock source & Broken Wall all fail closed inside prime window (14:31:00 CST)
        ts_prime_10 = datetime(2026, 12, 10, 20, 31, 0, tzinfo=timezone.utc)
        chain_zero_gex = chain_pos.with_columns(pl.lit(0.0).alias("gamma"))
        snap_zero_gex = replace(base_snap, timestamp=ts_prime_10, chain=chain_zero_gex)
        eval_zero = evaluate_last30m_live(
            ticker="SPX",
            latest_snapshot=snap_zero_gex,
            day_open_override=5985.0,
            live_ticks_dir=live_dir,
            cache_dir=tmp_path / "cache",
        )
        assert eval_zero.readiness == "STAND_DOWN"
        await rt._evaluate_last30m_auto_alert(snap_zero_gex, ts_prime_10)
        assert "2026-12-10" not in rt._last30m_fired_by_date

        # Mock source must never trigger auto-alert even in prime window
        snap_mock = replace(base_snap, timestamp=ts_prime_10, source="MOCK")
        await rt._evaluate_last30m_auto_alert(snap_mock, ts_prime_10)
        assert "2026-12-10" not in rt._last30m_fired_by_date

        # Broken Call Wall (spot > call_wall) must never trigger auto-alert
        chain_broken_cw = _build_synthetic_chain(
            6025.0, pos_gex=True, call_wall_strike=6020.0, put_wall_strike=5980.0, exp="2026-12-10"
        )
        snap_broken_cw = replace(base_snap, timestamp=ts_prime_10, spot=6025.0, chain=chain_broken_cw)
        await rt._evaluate_last30m_auto_alert(snap_broken_cw, ts_prime_10)
        assert "2026-12-10" not in rt._last30m_fired_by_date
    finally:
        await rt.alerts.stop()
        await rt.db.close()

    # 5. Live REST endpoint strictly locks parameters (ignores 5-Wide / relaxed query overrides)
    app = create_app(settings)
    with TestClient(app) as client:
        # Inject live snapshot at 14:31:00 CST into runtime
        ts_live = datetime(2026, 12, 11, 20, 31, 0, tzinfo=timezone.utc)
        app.state.runtime.latest_snapshots["SPX"] = RawMarketSnapshot(
            timestamp=ts_live,
            ticker="SPX",
            spot=6000.0,
            vix=16.5,
            vix1d=13.2,
            chain=_build_synthetic_chain(
                6000.0, pos_gex=True, call_wall_strike=6020.0, put_wall_strike=5980.0, exp="2026-12-11"
            ),
            source="THETADATA",
        )
        # Attempt to pass relaxed/non-strict params -> endpoint MUST enforce strict 10-Wide, 25–35Δ, 14:30, no alt_5w
        r_live = client.get(
            "/api/last30m/live?ticker=SPX&wing_width=5&delta_min=0.15&delta_max=0.25&entry_time_cst=14:35&require_wall_intact=false"
        )
        assert r_live.status_code == 200
        payload = r_live.json()
        assert payload["entry_time_cst"] == "14:30"
        assert payload["recommendation"]["wing_width"] == 10.0
        assert 0.25 <= abs(payload["recommendation"]["short_delta"]) <= 0.35
        assert payload["alt_width_recommendation"] is None

        # Inject snapshot at 14:33:00 CST -> endpoint MUST return POST_WINDOW (never ACTIONABLE)
        ts_cutoff = datetime(2026, 12, 11, 20, 33, 0, tzinfo=timezone.utc)
        app.state.runtime.latest_snapshots["SPX"] = replace(
            app.state.runtime.latest_snapshots["SPX"], timestamp=ts_cutoff
        )
        r_post = client.get("/api/last30m/live?ticker=SPX")
        assert r_post.status_code == 200
        assert r_post.json()["readiness"] == "POST_WINDOW"


def test_simulate_last30m_day_and_api_routes(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    live_ticks_dir = tmp_path / "live_ticks"

    # Build 2 cached 1m sessions (14:00..15:00 CST = 61 bars):
    # - 2026-12-07: POS_GEX + Up Day -> Bear Call Spread wins OTM at 15:00
    # - 2026-12-08: POS_GEX + Down Day -> Strategy H stand-down (GEX disagrees with day move)
    for d_str, day_open, mid_px, settle_px in [
        ("2026-12-07", 5985.0, 6000.0, 5995.0),
        ("2026-12-08", 6020.0, 6000.0, 5995.0),
    ]:
        day_dir = cache_dir / f"SPX_{d_str}_1m"
        day_dir.mkdir(parents=True, exist_ok=True)
        year, month, day = map(int, d_str.split("-"))
        base_ep = int(datetime(year, month, day, 20, 0, 0, tzinfo=timezone.utc).timestamp())  # 14:00 CST
        bars = []
        chains = []
        for idx in range(61):  # 14:00 .. 15:00 CST
            ep = base_ep + idx * 60
            px = settle_px if idx >= 55 else mid_px
            bars.append(
                {
                    "bar_epoch": ep,
                    "open": day_open if idx == 0 else px,
                    "high": px + 1.0,
                    "low": px - 1.0,
                    "close": px,
                    "vix": 16.5,
                    "vix1d": 13.5,
                }
            )
            if idx in (0, 15, 25, 30, 45, 60):
                chains.append(
                    _build_synthetic_chain(
                        px, pos_gex=True, call_wall_strike=6020.0, put_wall_strike=5980.0, exp=d_str
                    ).with_columns(pl.lit(ep).alias("bar_epoch"))
                )
        pl.DataFrame(bars).write_parquet(day_dir / "bars.parquet")
        pl.concat(chains).write_parquet(day_dir / "chains.parquet")

    dates = list_last30m_simulation_dates("SPX", live_ticks_dir=live_ticks_dir, cache_dir=cache_dir)
    assert dates == ["2026-12-08", "2026-12-07"]

    # 1. Simulate winning 14:30 CST Bear Call (10-Wide, 25-35d)
    sim_1430 = simulate_last30m_day(
        Last30mSimRequest(
            ticker="SPX",
            date="2026-12-07",
            wing_width=10.0,
            delta_min=0.25,
            delta_max=0.35,
            entry_time_cst="14:30",
            start_time_cst="14:00",
        ),
        live_ticks_dir=live_ticks_dir,
        cache_dir=cache_dir,
    )
    assert sim_1430.triggered is True
    assert sim_1430.entry_frame_index is not None
    assert sim_1430.frames[0].time_cst == "14:00 CST"
    assert sim_1430.frames[0].readiness == "READY_BEFORE_WINDOW"
    assert sim_1430.frames[0].position is None
    ef = sim_1430.frames[sim_1430.entry_frame_index]
    assert ef.time_cst == "14:30 CST"
    assert ef.position is not None
    assert ef.position.status == "OPEN"
    assert ef.position.ticket.strategy == "BEAR_CALL_SPREAD"
    assert ef.position.short_strike_cushion_pts > 0
    ff = sim_1430.frames[-1]
    assert ff.time_cst == "15:00 CST"
    assert ff.position is not None
    assert ff.position.status == "SETTLED"
    assert sim_1430.final_limit_pnl is not None and sim_1430.final_limit_pnl > 0

    # 2. Simulate 14:25 CST entry (5-Wide, 15-25d Safe)
    sim_1425 = simulate_last30m_day(
        Last30mSimRequest(
            ticker="SPX",
            date="2026-12-07",
            wing_width=5.0,
            delta_min=0.15,
            delta_max=0.25,
            entry_time_cst="14:25",
            start_time_cst="14:00",
        ),
        live_ticks_dir=live_ticks_dir,
        cache_dir=cache_dir,
    )
    assert sim_1425.triggered is True
    assert sim_1425.entry_frame_index is not None
    assert sim_1425.frames[sim_1425.entry_frame_index].time_cst == "14:25 CST"

    # 3. Simulate stand-down day (POS_GEX + Down Day)
    sim_sd = simulate_last30m_day(
        Last30mSimRequest(ticker="SPX", date="2026-12-08", wing_width=10.0, entry_time_cst="14:30"),
        live_ticks_dir=live_ticks_dir,
        cache_dir=cache_dir,
    )
    assert sim_sd.triggered is False
    assert all(f.position is None for f in sim_sd.frames)

    # 4. REST API routes
    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "l30_sim.db"),
        thetadata_cache_dir=str(cache_dir),
        live_ticks_dir=str(live_ticks_dir),
    )
    with TestClient(create_app(settings)) as client:
        r_dates = client.get("/api/last30m/simulate/dates?ticker=SPX")
        assert r_dates.status_code == 200
        assert r_dates.json()["latest_date"] == "2026-12-08"

        r_sim = client.post(
            "/api/last30m/simulate",
            json={"ticker": "SPX", "date": "2026-12-07", "wing_width": 10.0, "entry_time_cst": "14:30"},
        )
        assert r_sim.status_code == 200
        assert r_sim.json()["triggered"] is True
        assert r_sim.json()["final_limit_pnl"] > 0

        assert client.post("/api/last30m/simulate", json={"ticker": "SPX", "date": "2020-01-02"}).status_code == 404
        assert client.post("/api/last30m/simulate", json={"ticker": "SPX", "date": "bad-date"}).status_code == 400


def test_live_historical_simulated_exact_parity_including_flat_gex_and_1435_cutoff(tmp_path: Path) -> None:
    """Verify 1:1 Strategy H parity across Live, Historical, and Simulated (14:30-14:32, 10-Wide, flat-GEX fail-closed, 14:35 hard cutoff)."""
    cache_dir = tmp_path / "cache"
    live_dir = tmp_path / "live_ticks"

    # Day 1 (2026-12-14): Qualifying POS_GEX + Up Day + CW intact at 14:30 CST -> ALL 3 must take identical 10-Wide Bear Call & P&L
    # Day 2 (2026-12-15): Flat $0 GEX -> ALL 3 must stand down (0 trades)
    # Day 3 (2026-12-16): Wall broken during 14:30-14:32 CST, recovers at 14:33-14:34 CST -> ALL 3 must take 0 trades
    scenarios = [
        ("2026-12-14", "QUALIFYING"),
        ("2026-12-15", "FLAT_GEX"),
        ("2026-12-16", "LATE_1433_ONLY"),
    ]
    live_snap_day1 = None
    for d_str, mode in scenarios:
        day_dir = cache_dir / f"SPX_{d_str}_1m"
        day_dir.mkdir(parents=True, exist_ok=True)
        year, month, day = map(int, d_str.split("-"))
        base_ep = int(datetime(year, month, day, 19, 50, 0, tzinfo=timezone.utc).timestamp())  # 13:50 CST
        bars = []
        chains = []
        for idx in range(71):  # 13:50..15:00 CST (idx 40 = 14:30, idx 43 = 14:33, idx 70 = 15:00)
            ep = base_ep + idx * 60
            day_open = 5985.0
            if mode == "LATE_1433_ONLY" and 39 <= idx <= 41:
                px = 6025.0  # Breaches 6020 Call Wall across 14:30, 14:31, 14:32 CST bar closes (recovers at 14:33 CST)
            elif idx >= 68:
                px = 5995.0  # 15:00 CST settlement
            else:
                px = 6000.0
            bars.append(
                {
                    "bar_epoch": ep,
                    "open": day_open if idx == 0 else px,
                    "high": px + 1.0,
                    "low": px - 1.0,
                    "close": px,
                    "vix": 16.5,
                    "vix1d": 13.5,
                }
            )
            if idx >= 20:
                ch = _build_synthetic_chain(
                    px, pos_gex=True, call_wall_strike=6020.0, put_wall_strike=5980.0, exp=d_str
                )
                if mode == "FLAT_GEX":
                    ch = ch.with_columns(pl.lit(0.0).alias("gamma"))
                if mode == "QUALIFYING" and idx == 40:
                    live_snap_day1 = RawMarketSnapshot(
                        timestamp=datetime.fromtimestamp(ep, tz=timezone.utc),
                        ticker="SPX",
                        spot=px,
                        vix=16.5,
                        vix1d=13.5,
                        chain=ch,
                        source="THETADATA",
                    )
                chains.append(ch.with_columns(pl.lit(ep).alias("bar_epoch")))
        pl.DataFrame(bars).write_parquet(day_dir / "bars.parquet")
        pl.concat(chains).write_parquet(day_dir / "chains.parquet")

    # 1. Historical backtest with default Live Parity settings
    bt = run_last30m_backtest(Last30mBacktestRequest(ticker="SPX"), cache_dir=cache_dir)
    assert bt.summary.total_days_scanned == 3
    assert bt.summary.total_trades == 1  # Only Day 1 qualifies; Flat-GEX and Late-14:33-Only both skipped!
    tr = bt.trades[0]
    assert tr.date == "2026-12-14"
    assert tr.entry_time_cst == "14:30 CST"
    assert tr.wing_width == 10.0
    assert 0.25 <= abs(tr.short_delta) <= 0.35

    # 2. Live evaluation on Day 1 at 14:30 CST matches Historical trade penny-for-penny
    assert live_snap_day1 is not None
    live_res = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=live_snap_day1,
        day_open_override=5985.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
    )
    assert live_res.readiness == "ACTIONABLE"
    assert live_res.recommendation is not None
    assert live_res.recommendation.short_strike == tr.short_strike
    assert live_res.recommendation.long_strike == tr.long_strike
    assert live_res.recommendation.credit_limit == tr.credit_limit

    # 3. Simulated Last 30 Mins matches Historical & Live penny-for-penny on all 3 days
    sim_d1 = simulate_last30m_day(
        Last30mSimRequest(ticker="SPX", date="2026-12-14"),
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
    )
    assert sim_d1.triggered is True
    assert sim_d1.final_limit_pnl == tr.limit_pnl

    sim_d2 = simulate_last30m_day(
        Last30mSimRequest(ticker="SPX", date="2026-12-15"),
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
    )
    assert sim_d2.triggered is False

    sim_d3 = simulate_last30m_day(
        Last30mSimRequest(ticker="SPX", date="2026-12-16"),
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
    )
    assert sim_d3.triggered is False

    # 4. Hard cutoff 14:33 CST enforced in Historical backtest too (entry_time_cst="14:33" & "14:35" -> 0 trades)
    bt_1433 = run_last30m_backtest(
        Last30mBacktestRequest(ticker="SPX", entry_time_cst="14:33"),
        cache_dir=cache_dir,
    )
    assert bt_1433.summary.total_trades == 0
    bt_1435 = run_last30m_backtest(
        Last30mBacktestRequest(ticker="SPX", entry_time_cst="14:35"),
        cache_dir=cache_dir,
    )
    assert bt_1435.summary.total_trades == 0


def test_pack_g_plus_guardrails_live_alert_backtest_and_sim_parity(tmp_path: Path) -> None:
    """Verify Pack G+ guardrails (Month-End, 15m Rush <= +10p, Min Credit >= $1.00, 30m VIX <= +0.30) across Live, Alerts, Backtest, and Simulated."""
    import json
    import pytest

    cache_dir = tmp_path / "cache"
    live_dir = tmp_path / "live_ticks"
    live_dir.mkdir(parents=True, exist_ok=True)

    # 1. Live Guardrails: Month-End (Mon 2026-11-30 is last trading day of Nov 2026)
    ts_me = datetime(2026, 11, 30, 20, 31, 0, tzinfo=timezone.utc)  # 14:31 CST
    chain_me = _build_synthetic_chain(6000.0, pos_gex=True, call_wall_strike=6020.0, put_wall_strike=5980.0, exp="2026-11-30")
    snap_me = RawMarketSnapshot(timestamp=ts_me, ticker="SPX", spot=6000.0, vix=16.5, vix1d=13.5, chain=chain_me, source="THETADATA")
    res_me = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_me,
        day_open_override=5985.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
    )
    assert res_me.is_month_end is True
    assert res_me.readiness == "STAND_DOWN"
    with pytest.raises(ValueError, match="Month-End"):
        format_last30m_alert_event(res_me)

    res_me_off = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_me,
        day_open_override=5985.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
        skip_month_end=False,
    )
    assert res_me_off.readiness == "ACTIONABLE"

    # 2. Live Guardrails: Directional 15m Pre-Entry Rush (> +10.0 pts toward short strike)
    ts_norm = datetime(2026, 12, 4, 20, 31, 0, tzinfo=timezone.utc)
    chain_pos = _build_synthetic_chain(6000.0, pos_gex=True, call_wall_strike=6020.0, put_wall_strike=5980.0, exp="2026-12-04")
    snap_pos = RawMarketSnapshot(timestamp=ts_norm, ticker="SPX", spot=6000.0, vix=16.5, vix1d=13.5, chain=chain_pos, source="THETADATA")
    # Bear Call +12.5p 15m rally -> rushing INTO call short strike -> BLOCKED
    res_bc_rush = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_pos,
        day_open_override=5985.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
        mom_15m_override=12.5,
        vix_chg_30m_override=0.0,
    )
    assert res_bc_rush.rush_15m_pts == 12.5
    assert res_bc_rush.readiness == "STAND_DOWN"
    with pytest.raises(ValueError, match="15m rush"):
        format_last30m_alert_event(res_bc_rush)

    # Bear Call -12.5p 15m pullback -> moving AWAY from call short strike -> ALLOWED
    res_bc_away = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_pos,
        day_open_override=5985.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
        mom_15m_override=-12.5,
        vix_chg_30m_override=0.0,
    )
    assert res_bc_away.rush_15m_pts == -12.5
    assert res_bc_away.readiness == "ACTIONABLE"

    # Bull Put -12.5p 15m selloff -> rushing INTO put short strike -> BLOCKED
    chain_neg = _build_synthetic_chain(6000.0, pos_gex=False, call_wall_strike=6020.0, put_wall_strike=5980.0, exp="2026-12-04")
    snap_neg = RawMarketSnapshot(timestamp=ts_norm, ticker="SPX", spot=6000.0, vix=18.5, vix1d=16.5, chain=chain_neg, source="THETADATA")
    res_bp_rush = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_neg,
        day_open_override=6018.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
        mom_15m_override=-12.5,
        vix_chg_30m_override=0.0,
    )
    assert res_bp_rush.rush_15m_pts == 12.5
    assert res_bp_rush.readiness == "STAND_DOWN"

    # 3. Live Guardrails: 30m VIX Surge (> +0.30)
    res_vix = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_pos,
        day_open_override=5985.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
        mom_15m_override=1.0,
        vix_chg_30m_override=0.45,
    )
    assert res_vix.vix_chg_30m == 0.45
    assert res_vix.readiness == "STAND_DOWN"
    with pytest.raises(ValueError, match="VIX surge"):
        format_last30m_alert_event(res_vix)

    # 4. Live Guardrails: Min Limit Credit (< $1.00 on 10-Wide)
    thin_chain = chain_pos.with_columns(
        (pl.col("bid") * 0.35).round(2).alias("bid"),
        (pl.col("ask") * 0.35).round(2).alias("ask"),
        (pl.col("mid") * 0.35).round(2).alias("mid"),
    )
    snap_thin = RawMarketSnapshot(timestamp=ts_norm, ticker="SPX", spot=6000.0, vix=16.5, vix1d=13.5, chain=thin_chain, source="THETADATA")
    res_thin = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_thin,
        day_open_override=5985.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
        mom_15m_override=0.0,
        vix_chg_30m_override=0.0,
    )
    assert res_thin.recommendation is not None
    assert res_thin.recommendation.credit_limit < 1.00
    assert res_thin.readiness == "STAND_DOWN"
    with pytest.raises(ValueError, match="Limit Credit"):
        format_last30m_alert_event(res_thin)

    res_thin_off = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_thin,
        day_open_override=5985.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
        mom_15m_override=0.0,
        vix_chg_30m_override=0.0,
        require_min_credit=False,
    )
    assert res_thin_off.readiness == "ACTIONABLE"

    # 5. Recorded live ticks fallback: reads exact T-15m/T-30m ticks and ignores stale 08:30 ticks
    ts_live_ep = int(ts_norm.timestamp())
    tick_file = live_dir / "SPX_2026-12-04_ticks.jsonl"
    tick_file.write_text(
        "\n".join(
            [
                json.dumps({"epoch": ts_live_ep - 30 * 60, "spot": 5990.0, "vix": 16.0, "vix1d": 13.0}),
                json.dumps({"epoch": ts_live_ep - 15 * 60, "spot": 5987.0, "vix": 16.2, "vix1d": 13.1}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    res_from_ticks = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_pos,
        day_open_override=5985.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
    )
    assert res_from_ticks.rush_15m_pts == 13.0
    assert res_from_ticks.vix_chg_30m == 0.50
    assert res_from_ticks.readiness == "STAND_DOWN"

    # 6. Historical Backtest + Simulated 1:1 parity across all 4 Pack G+ failure modes + 1 clean pass day
    scenarios = [
        ("2026-11-30", "MONTH_END"),     # Month-End blackout
        ("2026-12-01", "RUSH_15M"),      # +14p 15m surge into 14:30
        ("2026-12-02", "VIX_SURGE"),     # +0.50 30m VIX spike into 14:30
        ("2026-12-03", "THIN_CREDIT"),   # Credit < $1.00 on 10-Wide
        ("2026-12-04", "CLEAN_PASS"),    # Clean qualifying session
    ]
    for d_str, mode in scenarios:
        day_dir = cache_dir / f"SPX_{d_str}_1m"
        day_dir.mkdir(parents=True, exist_ok=True)
        year, month, day = map(int, d_str.split("-"))
        base_ep = int(datetime(year, month, day, 19, 50, 0, tzinfo=timezone.utc).timestamp())  # 13:50 CST
        bars = []
        chains = []
        for idx in range(71):  # 13:50..15:00 CST (idx 10=14:00, idx 25=14:15, idx 40=14:30, idx 70=15:00)
            ep = base_ep + idx * 60
            day_open = 5985.0
            if mode == "RUSH_15M":
                px = 5986.0 if idx <= 26 else (5995.0 if idx >= 68 else 6000.0)
            else:
                px = 5995.0 if idx >= 68 else 6000.0
            vix_val = 16.0 if (mode == "VIX_SURGE" and idx <= 12) else (16.5 if mode == "VIX_SURGE" else 16.5)
            bars.append(
                {
                    "bar_epoch": ep,
                    "open": day_open if idx == 0 else px,
                    "high": px + 1.0,
                    "low": px - 1.0,
                    "close": px,
                    "vix": vix_val,
                    "vix1d": 13.5,
                }
            )
            if idx >= 20:
                ch = _build_synthetic_chain(px, pos_gex=True, call_wall_strike=6020.0, put_wall_strike=5980.0, exp=d_str)
                if mode == "THIN_CREDIT":
                    ch = ch.with_columns(
                        (pl.col("bid") * 0.35).round(2).alias("bid"),
                        (pl.col("ask") * 0.35).round(2).alias("ask"),
                        (pl.col("mid") * 0.35).round(2).alias("mid"),
                    )
                chains.append(ch.with_columns(pl.lit(ep).alias("bar_epoch")))
        pl.DataFrame(bars).write_parquet(day_dir / "bars.parquet")
        pl.concat(chains).write_parquet(day_dir / "chains.parquet")

    bt_pack = run_last30m_backtest(Last30mBacktestRequest(ticker="SPX"), cache_dir=cache_dir)
    assert [t.date for t in bt_pack.trades] == ["2026-12-04"]

    bt_off = run_last30m_backtest(
        Last30mBacktestRequest(
            ticker="SPX",
            skip_month_end=False,
            require_rush_guard=False,
            require_min_credit=False,
            require_vix_surge_guard=False,
        ),
        cache_dir=cache_dir,
    )
    assert len(bt_off.trades) == 5

    # Simulated 1:1 parity across all 5 synthetic days
    for d_str, mode in scenarios:
        sim = simulate_last30m_day(
            Last30mSimRequest(ticker="SPX", date=d_str),
            live_ticks_dir=tmp_path / "empty_live",
            cache_dir=cache_dir,
        )
        if mode == "CLEAN_PASS":
            assert sim.triggered is True
            assert sim.final_limit_pnl == bt_pack.trades[0].limit_pnl
        else:
            assert sim.triggered is False, f"Expected Sim to block {mode} on {d_str}"


def test_pack_h_clean_a_guardrails_live_historical_and_simulated_parity(tmp_path: Path) -> None:
    """Verify Pack H-Clean A guards (BC Midday Fade, BC VIX1D/VIX >= 1.05, BP Min Credit >= $1.10) with 1:1 parity."""
    import json
    import pytest

    live_dir = tmp_path / "live_ticks"
    live_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    # 14:30 CST on 2026-12-04 = 20:30 UTC
    ts_norm = datetime(2026, 12, 4, 20, 30, 0, tzinfo=timezone.utc)
    chain_pos = _build_synthetic_chain(6000.0, pos_gex=True, call_wall_strike=6020.0, put_wall_strike=5980.0, exp="2026-12-04")
    chain_neg = _build_synthetic_chain(6000.0, pos_gex=False, call_wall_strike=6020.0, put_wall_strike=5980.0, exp="2026-12-04")

    # 1. Bear Call Midday Fade Guard: spot=6000 vs spot_1130=6010 -> -0.166% <= -0.10% -> BLOCKED
    snap_bc = RawMarketSnapshot(timestamp=ts_norm, ticker="SPX", spot=6000.0, vix=16.5, vix1d=13.5, chain=chain_pos, source="THETADATA")
    res_bc_faded = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_bc,
        day_open_override=5985.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
        mom_15m_override=0.0,
        vix_chg_30m_override=0.0,
        spot_1130_override=6010.0,
    )
    assert res_bc_faded.bc_midday_ret_pct is not None and res_bc_faded.bc_midday_ret_pct <= -0.10
    assert res_bc_faded.readiness == "STAND_DOWN"
    with pytest.raises(ValueError, match="11:30 CST"):
        format_last30m_alert_event(res_bc_faded)

    # Research toggle disables Bear Call midday fade guard
    res_bc_fade_off = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_bc,
        day_open_override=5985.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
        mom_15m_override=0.0,
        vix_chg_30m_override=0.0,
        spot_1130_override=6010.0,
        require_bc_midday_trend=False,
    )
    assert res_bc_fade_off.readiness == "ACTIONABLE"

    # Bull Put is EXEMPT from midday fade guard (afternoon bounce is positive confirmation)
    snap_bp_backw = RawMarketSnapshot(timestamp=ts_norm, ticker="SPX", spot=6000.0, vix=18.0, vix1d=21.0, chain=chain_neg, source="THETADATA")
    res_bp_exempt = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_bp_backw,
        day_open_override=6020.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
        mom_15m_override=0.0,
        vix_chg_30m_override=0.0,
        spot_1130_override=5980.0,
    )
    assert res_bp_exempt.readiness == "ACTIONABLE"
    assert res_bp_exempt.bias_strategy == "BULL_PUT_SPREAD"

    # 2. Bear Call Event Backwardation Guard: VIX1D/VIX = 19.0/18.0 = 1.056 >= 1.05 -> BLOCKED
    snap_bc_backw = RawMarketSnapshot(timestamp=ts_norm, ticker="SPX", spot=6000.0, vix=18.0, vix1d=19.0, chain=chain_pos, source="THETADATA")
    res_bc_backw = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_bc_backw,
        day_open_override=5985.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
        mom_15m_override=0.0,
        vix_chg_30m_override=0.0,
        spot_1130_override=5995.0,
    )
    assert res_bc_backw.vix_ratio is not None and res_bc_backw.vix_ratio >= 1.05
    assert res_bc_backw.readiness == "STAND_DOWN"
    with pytest.raises(ValueError, match="event backwardation"):
        format_last30m_alert_event(res_bc_backw)

    # 3. Side-Aware Min Credit Floor: credit_limit ~$1.05 PASSES Bear Call (>= $1.00) but BLOCKS Bull Put (< $1.10)
    scale_105 = 0.62  # base synthetic 10-wide mid is 1.80 -> *0.62 ~= 1.12 mid, lim ~= 1.07 ($1.00 <= 1.07 < $1.10)
    chain_bc_105 = chain_pos.with_columns(
        (pl.col("bid") * scale_105).round(2).alias("bid"),
        (pl.col("ask") * scale_105).round(2).alias("ask"),
        (pl.col("mid") * scale_105).round(2).alias("mid"),
    )
    chain_bp_105 = chain_neg.with_columns(
        (pl.col("bid") * scale_105).round(2).alias("bid"),
        (pl.col("ask") * scale_105).round(2).alias("ask"),
        (pl.col("mid") * scale_105).round(2).alias("mid"),
    )
    res_bc_105 = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=RawMarketSnapshot(timestamp=ts_norm, ticker="SPX", spot=6000.0, vix=16.5, vix1d=13.5, chain=chain_bc_105, source="THETADATA"),
        day_open_override=5985.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
        mom_15m_override=0.0,
        vix_chg_30m_override=0.0,
        spot_1130_override=5995.0,
    )
    assert res_bc_105.recommendation is not None
    assert 1.00 <= res_bc_105.recommendation.credit_limit < 1.10
    assert res_bc_105.readiness == "ACTIONABLE"

    res_bp_105 = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=RawMarketSnapshot(timestamp=ts_norm, ticker="SPX", spot=6000.0, vix=16.5, vix1d=13.5, chain=chain_bp_105, source="THETADATA"),
        day_open_override=6020.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
        mom_15m_override=0.0,
        vix_chg_30m_override=0.0,
        spot_1130_override=6010.0,
    )
    assert res_bp_105.recommendation is not None
    assert 1.00 <= res_bp_105.recommendation.credit_limit < 1.10
    assert res_bp_105.readiness == "STAND_DOWN"
    with pytest.raises(ValueError, match="Limit Credit"):
        format_last30m_alert_event(res_bp_105)

    # 4. Recorded live ticks JSONL resolves causal 11:30 CST spot
    ts_1130_ep = int(datetime(2026, 12, 4, 17, 30, 0, tzinfo=timezone.utc).timestamp())  # 11:30 CST
    tick_file = live_dir / "SPX_2026-12-04_ticks.jsonl"
    tick_file.write_text(
        json.dumps({"epoch": ts_1130_ep, "spot": 6012.0, "vix": 16.5, "vix1d": 13.5}) + "\n",
        encoding="utf-8",
    )
    res_from_ticks = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap_bc,
        day_open_override=5985.0,
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
        mom_15m_override=0.0,
        vix_chg_30m_override=0.0,
    )
    assert res_from_ticks.bc_midday_ret_pct is not None and res_from_ticks.bc_midday_ret_pct <= -0.10
    assert res_from_ticks.readiness == "STAND_DOWN"

    # 5. Historical Backtest & Simulated 1:1 parity across full-day 08:30..15:00 synthetic sessions
    scenarios = [
        ("2026-12-01", "BC_MIDDAY_FADE"),  # BC faded -0.20% since 11:30 -> BLOCK
        ("2026-12-02", "BC_BACKW_108"),    # BC VIX1D/VIX = 1.08 -> BLOCK
        ("2026-12-03", "BP_CR_105"),       # BP credit ~$1.07 (< $1.10) -> BLOCK
        ("2026-12-04", "BP_BACKW_PASS"),   # BP VIX1D/VIX = 1.15, credit ~$1.72 -> PASS
        ("2026-12-07", "BC_CR_105_PASS"),  # BC trend ok, calm VIX, credit ~$1.07 (>= $1.00) -> PASS
    ]
    for d_str, mode in scenarios:
        day_dir = cache_dir / f"SPX_{d_str}_1m"
        day_dir.mkdir(parents=True, exist_ok=True)
        year, month, day = map(int, d_str.split("-"))
        open_ep = int(datetime(year, month, day, 14, 30, 0, tzinfo=timezone.utc).timestamp())  # 08:30 CST
        bars = []
        chains = []
        is_bc_day = mode.startswith("BC_")
        for idx in range(391):  # 08:30..15:00 CST (idx 180 = 11:30, idx 360 = 14:30, idx 390 = 15:00)
            ep = open_ep + idx * 60
            day_open = 5985.0 if is_bc_day else 6020.0
            if mode == "BC_MIDDAY_FADE" and 170 <= idx <= 185:
                px = 6012.0  # 11:30 peak -> 14:30 spot 6000 is -0.20% fade!
            elif is_bc_day:
                px = 5995.0 if idx >= 388 else (5992.0 if idx <= 185 else 6000.0)
            else:
                px = 6005.0 if idx >= 388 else 6000.0
            vix_val = 18.0
            if mode == "BC_BACKW_108":
                vix1d_val = 19.44  # 1.08x
            elif mode == "BP_BACKW_PASS":
                vix1d_val = 20.70  # 1.15x (allowed for Bull Put!)
            else:
                vix1d_val = 14.5
            bars.append(
                {
                    "bar_epoch": ep,
                    "open": day_open if idx == 0 else px,
                    "high": px + 1.0,
                    "low": px - 1.0,
                    "close": px,
                    "vix": vix_val,
                    "vix1d": vix1d_val,
                }
            )
            if idx >= 340:
                ch = _build_synthetic_chain(
                    px, pos_gex=is_bc_day, call_wall_strike=6020.0, put_wall_strike=5980.0, exp=d_str
                )
                if mode in ("BP_CR_105", "BC_CR_105_PASS"):
                    ch = ch.with_columns(
                        (pl.col("bid") * scale_105).round(2).alias("bid"),
                        (pl.col("ask") * scale_105).round(2).alias("ask"),
                        (pl.col("mid") * scale_105).round(2).alias("mid"),
                    )
                chains.append(ch.with_columns(pl.lit(ep).alias("bar_epoch")))
        pl.DataFrame(bars).write_parquet(day_dir / "bars.parquet")
        pl.concat(chains).write_parquet(day_dir / "chains.parquet")

    bt_pack_h = run_last30m_backtest(Last30mBacktestRequest(ticker="SPX"), cache_dir=cache_dir)
    assert sorted(t.date for t in bt_pack_h.trades) == ["2026-12-04", "2026-12-07"]
    pnl_by_date = {t.date: t.limit_pnl for t in bt_pack_h.trades}

    bt_off = run_last30m_backtest(
        Last30mBacktestRequest(
            ticker="SPX",
            require_min_credit=False,
            require_bc_midday_trend=False,
            require_bc_vol_guard=False,
        ),
        cache_dir=cache_dir,
    )
    assert len(bt_off.trades) == 5

    for d_str, mode in scenarios:
        sim = simulate_last30m_day(
            Last30mSimRequest(ticker="SPX", date=d_str),
            live_ticks_dir=tmp_path / "empty_live",
            cache_dir=cache_dir,
        )
        if mode in ("BP_BACKW_PASS", "BC_CR_105_PASS"):
            assert sim.triggered is True, f"Expected Sim to trigger {mode} on {d_str}"
            assert sim.final_limit_pnl == pnl_by_date[d_str]
        else:
            assert sim.triggered is False, f"Expected Sim to block {mode} on {d_str}"
