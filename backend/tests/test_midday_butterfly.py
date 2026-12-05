from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import EngineRuntime, create_app
from app.midday_butterfly import (
    evaluate_midday_butterfly_live,
    list_butterfly_simulation_dates,
    pick_midday_iron_butterfly,
    run_midday_butterfly_backtest,
    simulate_midday_butterfly_day,
)
from app.models import (
    MiddayButterflyBacktestRequest,
    MiddayButterflySimRequest,
    RawMarketSnapshot,
)


def _build_butterfly_chain(
    spot: float,
    *,
    pos_gex: bool = True,
    exp: str = "2026-12-07",
) -> pl.DataFrame:
    rows: list[dict] = []
    strikes = [spot - 30.0 + 5.0 * i for i in range(13)]  # -30 .. +30 in 5-pt steps
    for k in strikes:
        c_oi = 10000 if pos_gex else 500
        p_oi = 500 if pos_gex else 10000
        dist = abs(k - spot)
        # ATM call/put ~$7.00 each -> straddle ~$14.00; 20w wings ~$1.15 each -> fly credit ~$11.70
        c_mid = round(max(0.25, 7.00 - 0.30 * dist + max(0.0, spot - k)), 2)
        p_mid = round(max(0.25, 7.00 - 0.30 * dist + max(0.0, k - spot)), 2)
        rows.append(
            {
                "strike": k,
                "right": "C",
                "expiration": exp,
                "bid": round(max(0.10, c_mid - 0.05), 2),
                "ask": round(c_mid + 0.05, 2),
                "mid": c_mid,
                "delta": 0.50,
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
                "delta": -0.50,
                "gamma": 0.015,
                "open_interest": p_oi,
            }
        )
    return pl.DataFrame(rows)


def test_pick_midday_iron_butterfly_20w_and_15w() -> None:
    z = {
        "C": {
            6000.0: (6.90, 7.10, 7.00, 0.50),
            6015.0: (1.70, 1.80, 1.75, 0.16),
            6020.0: (0.95, 1.05, 1.00, 0.10),
        },
        "P": {
            6000.0: (6.90, 7.10, 7.00, -0.50),
            5985.0: (1.70, 1.80, 1.75, -0.16),
            5980.0: (0.95, 1.05, 1.00, -0.10),
        },
    }
    f20 = pick_midday_iron_butterfly(z, spot=6001.2, expiration="2026-12-07", ticker="SPX", wing_width=20.0)
    assert f20 is not None
    assert f20.center_strike == 6000.0
    assert f20.long_put_strike == 5980.0
    assert f20.long_call_strike == 6020.0
    assert f20.credit_mid == 12.00
    assert f20.credit_natural == 11.70  # (6.90+6.90) - (1.05+1.05)
    assert f20.max_risk_contract < 900.0

    f15 = pick_midday_iron_butterfly(z, spot=6001.2, expiration="2026-12-07", ticker="SPX", wing_width=15.0)
    assert f15 is not None
    assert f15.long_put_strike == 5985.0
    assert f15.long_call_strike == 6015.0
    assert f15.max_risk_contract < f20.max_risk_contract


def test_live_midday_butterfly_pos_gex_actionable_vs_neg_gex_stand_down(tmp_path: Path) -> None:
    # 12:01 CST = 18:01 UTC (CST is UTC-6)
    ts_1201 = datetime(2026, 12, 7, 18, 1, 0, tzinfo=timezone.utc)
    snap_pos = RawMarketSnapshot(
        timestamp=ts_1201,
        ticker="SPX",
        spot=6000.0,
        vix=16.5,
        vix1d=13.0,
        chain=_build_butterfly_chain(6000.0, pos_gex=True),
    )
    res_pos = evaluate_midday_butterfly_live(
        ticker="SPX",
        latest_snapshot=snap_pos,
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
        wing_width=20.0,
        entry_time_cst="12:00",
    )
    assert res_pos.readiness == "ACTIONABLE"
    assert res_pos.is_pos_gex is True
    assert res_pos.is_contango is True
    assert res_pos.recommendation is not None
    assert res_pos.recommendation.wing_width == 20.0
    assert res_pos.alt_width_recommendation is not None
    assert res_pos.alt_width_recommendation.wing_width == 15.0

    # NEG_GEX control -> STAND_DOWN
    snap_neg = RawMarketSnapshot(
        timestamp=ts_1201,
        ticker="SPX",
        spot=6000.0,
        vix=16.5,
        vix1d=13.0,
        chain=_build_butterfly_chain(6000.0, pos_gex=False),
    )
    res_neg = evaluate_midday_butterfly_live(
        ticker="SPX",
        latest_snapshot=snap_neg,
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
    )
    assert res_neg.readiness == "STAND_DOWN"

    # Backwardation (VIX1D >= VIX) -> STAND_DOWN
    snap_backw = replace(snap_pos, vix1d=18.5)
    res_backw = evaluate_midday_butterfly_live(
        ticker="SPX",
        latest_snapshot=snap_backw,
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
    )
    assert res_backw.readiness == "STAND_DOWN"


async def test_midday_butterfly_auto_alert_backtest_and_api_routes(tmp_path: Path) -> None:
    # 1. Synthetic cached 1m session (POS_GEX + Contango pinning at 6003 -> winner!)
    cache_dir = tmp_path / "cache"
    d_str = "2026-12-07"
    day_dir = cache_dir / f"SPX_{d_str}_1m"
    day_dir.mkdir(parents=True, exist_ok=True)

    # 11:30 CST (17:30 UTC) .. 15:00 CST (21:00 UTC) = 211 bars
    base_ep = int(datetime(2026, 12, 7, 17, 30, 0, tzinfo=timezone.utc).timestamp())
    bars = []
    chain_frames = []
    for idx in range(211):
        ep = base_ep + idx * 60
        px = 6003.0 if idx >= 200 else 6000.0
        bars.append(
            {
                "bar_epoch": ep,
                "open": px,
                "high": px + 1.0,
                "low": px - 1.0,
                "close": px,
                "vix": 16.5,
                "vix1d": 13.0,
            }
        )
        if 15 <= idx <= 95:  # 11:45..13:05 CST
            chain_frames.append(
                _build_butterfly_chain(px, pos_gex=True, exp=d_str).with_columns(
                    pl.lit(ep).alias("bar_epoch")
                )
            )
    pl.DataFrame(bars).write_parquet(day_dir / "bars.parquet")
    pl.concat(chain_frames).write_parquet(day_dir / "chains.parquet")

    bt = run_midday_butterfly_backtest(
        MiddayButterflyBacktestRequest(ticker="SPX", wing_width=20.0, entry_time_cst="12:00"),
        cache_dir=cache_dir,
    )
    assert bt.summary.total_days_scanned == 1
    assert bt.summary.total_trades == 1
    assert bt.summary.wins == 1
    assert bt.summary.total_limit_pnl > 0
    assert bt.trades[0].spot_entry == 6000.0
    assert bt.trades[0].settle_spot == 6003.0

    # 2. Auto-alert 1x/day at 12:00 CST + dedup + 15:00 CST settlement
    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "fly_auto.db"),
        thetadata_cache_dir=str(cache_dir),
        live_ticks_dir=str(tmp_path / "live_ticks"),
    )
    rt = EngineRuntime(settings)
    await rt.db.init()
    await rt.alerts.start()
    try:
        ts_1200 = datetime(2026, 12, 7, 18, 0, 15, tzinfo=timezone.utc)
        snap = RawMarketSnapshot(
            timestamp=ts_1200,
            ticker="SPX",
            spot=6000.0,
            vix=16.5,
            vix1d=13.0,
            chain=_build_butterfly_chain(6000.0, pos_gex=True, exp=d_str),
            source="THETADATA",
        )
        await rt._evaluate_midday_butterfly_auto_alert(snap, ts_1200)
        fired = rt._butterfly_fired_by_date.get(d_str)
        assert fired is not None
        assert fired.primary_20w.wing_width == 20.0
        assert fired.alt_15w is not None and fired.alt_15w.wing_width == 15.0

        alerts = [a for a in await rt.db.get_recent_alerts(limit=10) if a.details.get("source_tag") == "MIDDAY_BUTTERFLY"]
        assert len(alerts) == 1
        assert "primary_20w" in alerts[0].details
        assert "alt_15w" in alerts[0].details

        # Second tick at 12:02 CST must NOT double-fire
        ts_1202 = datetime(2026, 12, 7, 18, 2, 15, tzinfo=timezone.utc)
        await rt._evaluate_midday_butterfly_auto_alert(replace(snap, timestamp=ts_1202), ts_1202)
        alerts2 = [a for a in await rt.db.get_recent_alerts(limit=10) if a.details.get("source_tag") == "MIDDAY_BUTTERFLY"]
        assert len(alerts2) == 1

        # 15:00:05 CST closing tick settles P&L
        ts_1500 = datetime(2026, 12, 7, 21, 0, 5, tzinfo=timezone.utc)
        await rt._evaluate_midday_butterfly_auto_alert(replace(snap, timestamp=ts_1500, spot=6003.0), ts_1500)
        assert fired.settled_spot == 6003.0
        assert fired.settled_limit_pnl is not None and fired.settled_limit_pnl > 0
    finally:
        await rt.alerts.stop()
        await rt.db.close()

    # 3. REST API routes
    with TestClient(create_app(settings)) as client:
        r_live = client.get("/api/midday-butterfly/live?ticker=SPX&wing_width=20&entry_time_cst=12:00")
        assert r_live.status_code == 200
        assert r_live.json()["ticker"] == "SPX"

        r_bt = client.post(
            "/api/midday-butterfly/backtest",
            json={"ticker": "SPX", "wing_width": 20.0, "entry_time_cst": "12:00"},
        )
        assert r_bt.status_code == 200
        assert r_bt.json()["summary"]["total_trades"] == 1


def test_simulate_midday_butterfly_day_and_api_routes(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    live_ticks_dir = tmp_path / "live_ticks"

    # 1. Build a POS_GEX + Contango pinning session (2026-12-07) and a NEG_GEX stand-down session (2026-12-08)
    for d_str, pos_gex in [("2026-12-07", True), ("2026-12-08", False)]:
        day_dir = cache_dir / f"SPX_{d_str}_1m"
        day_dir.mkdir(parents=True, exist_ok=True)
        year, month, day = map(int, d_str.split("-"))
        base_ep = int(datetime(year, month, day, 17, 30, 0, tzinfo=timezone.utc).timestamp())  # 11:30 CST
        bars = []
        chain_frames = []
        for idx in range(211):  # 11:30 .. 15:00 CST
            ep = base_ep + idx * 60
            px = 6002.0 if idx >= 180 else 6000.0
            bars.append(
                {
                    "bar_epoch": ep,
                    "open": px,
                    "high": px + 1.0,
                    "low": px - 1.0,
                    "close": px,
                    "vix": 16.5,
                    "vix1d": 13.0,
                }
            )
            # Sample chains across pre-entry, entry window (12:00 & 12:15), afternoon, and 15:00 close
            if idx in (0, 15, 30, 45, 60, 120, 180, 210):
                chain_frames.append(
                    _build_butterfly_chain(px, pos_gex=pos_gex, exp=d_str).with_columns(
                        pl.lit(ep).alias("bar_epoch")
                    )
                )
        pl.DataFrame(bars).write_parquet(day_dir / "bars.parquet")
        pl.concat(chain_frames).write_parquet(day_dir / "chains.parquet")

    # Date discovery
    dates = list_butterfly_simulation_dates("SPX", live_ticks_dir=live_ticks_dir, cache_dir=cache_dir)
    assert dates == ["2026-12-08", "2026-12-07"]

    # 2. Simulate POS_GEX day at 12:00 CST (20-Wide)
    sim_1200 = simulate_midday_butterfly_day(
        MiddayButterflySimRequest(
            ticker="SPX",
            date="2026-12-07",
            wing_width=20.0,
            entry_time_cst="12:00",
            start_time_cst="11:30",
        ),
        live_ticks_dir=live_ticks_dir,
        cache_dir=cache_dir,
    )
    assert sim_1200.triggered is True
    assert sim_1200.entry_frame_index is not None
    assert sim_1200.frames[0].time_cst == "11:30 CST"
    assert sim_1200.frames[0].readiness == "READY_BEFORE_WINDOW"
    assert sim_1200.frames[0].position is None
    entry_frame = sim_1200.frames[sim_1200.entry_frame_index]
    assert entry_frame.time_cst == "12:00 CST"
    assert entry_frame.position is not None
    assert entry_frame.position.status == "OPEN"
    assert entry_frame.position.ticket.wing_width == 20.0
    final_frame = sim_1200.frames[-1]
    assert final_frame.time_cst == "15:00 CST"
    assert final_frame.position is not None
    assert final_frame.position.status == "SETTLED"
    assert final_frame.position.settled_spot == 6002.0
    assert sim_1200.final_limit_pnl is not None and sim_1200.final_limit_pnl > 0

    # 3. Simulate POS_GEX day at 12:15 CST (15-Wide)
    sim_1215 = simulate_midday_butterfly_day(
        MiddayButterflySimRequest(
            ticker="SPX",
            date="2026-12-07",
            wing_width=15.0,
            entry_time_cst="12:15",
            start_time_cst="11:30",
        ),
        live_ticks_dir=live_ticks_dir,
        cache_dir=cache_dir,
    )
    assert sim_1215.triggered is True
    assert sim_1215.entry_frame_index is not None
    assert sim_1215.frames[sim_1215.entry_frame_index].time_cst == "12:15 CST"
    assert sim_1215.frames[sim_1215.entry_frame_index].position is not None
    assert sim_1215.frames[sim_1215.entry_frame_index].position.ticket.wing_width == 15.0

    # 4. Simulate NEG_GEX stand-down day -> no position opened
    sim_standdown = simulate_midday_butterfly_day(
        MiddayButterflySimRequest(
            ticker="SPX",
            date="2026-12-08",
            wing_width=20.0,
            entry_time_cst="12:00",
            start_time_cst="11:30",
        ),
        live_ticks_dir=live_ticks_dir,
        cache_dir=cache_dir,
    )
    assert sim_standdown.triggered is False
    assert sim_standdown.entry_frame_index is None
    assert all(f.position is None for f in sim_standdown.frames)

    # 5. FastAPI routes (dates, valid sim, missing date 404, bad date 400)
    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "fly_sim.db"),
        thetadata_cache_dir=str(cache_dir),
        live_ticks_dir=str(live_ticks_dir),
    )
    with TestClient(create_app(settings)) as client:
        r_dates = client.get("/api/midday-butterfly/simulate/dates?ticker=SPX")
        assert r_dates.status_code == 200
        assert r_dates.json()["latest_date"] == "2026-12-08"
        assert r_dates.json()["available_dates"] == ["2026-12-08", "2026-12-07"]

        r_sim = client.post(
            "/api/midday-butterfly/simulate",
            json={
                "ticker": "SPX",
                "date": "2026-12-07",
                "wing_width": 20.0,
                "entry_time_cst": "12:00",
                "start_time_cst": "11:30",
            },
        )
        assert r_sim.status_code == 200
        body = r_sim.json()
        assert body["triggered"] is True
        assert body["final_limit_pnl"] > 0

        r_missing = client.post(
            "/api/midday-butterfly/simulate",
            json={"ticker": "SPX", "date": "2020-01-02", "wing_width": 20.0, "entry_time_cst": "12:00"},
        )
        assert r_missing.status_code == 404

        r_bad = client.post(
            "/api/midday-butterfly/simulate",
            json={"ticker": "SPX", "date": "not-a-date", "wing_width": 20.0, "entry_time_cst": "12:00"},
        )
        assert r_bad.status_code == 400
