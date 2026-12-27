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
    format_midday_butterfly_alert_event,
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
    wing_smile_pts: float = 0.5,
    outside_0dte_walls: bool = False,
) -> pl.DataFrame:
    rows: list[dict] = []
    strikes = [spot - 30.0 + 5.0 * i for i in range(13)]  # -30 .. +30 in 5-pt steps
    for k in strikes:
        offset = round(k - spot, 2)
        if pos_gex:
            if outside_0dte_walls:
                # 0DTE Call Wall below spot (spot-10) and Put Wall at spot-25 -> spot sits ABOVE CW0 while Net GEX > +$1B
                if abs(offset - (-10.0)) < 1e-6:
                    c_oi, p_oi = 25000, 500
                elif abs(offset - (-25.0)) < 1e-6:
                    c_oi, p_oi = 500, 8000
                else:
                    c_oi, p_oi = 8000, 500
            else:
                # Realistic positive-gamma 0DTE pin corridor: Put Wall at spot-20, Call Wall at spot+20, Net GEX >> +$1B
                if abs(offset - 20.0) < 1e-6:
                    c_oi, p_oi = 25000, 500
                elif abs(offset - (-20.0)) < 1e-6:
                    c_oi, p_oi = 500, 8000
                else:
                    c_oi, p_oi = 10000, 500
        else:
            c_oi = 500
            p_oi = 10000
        dist = abs(k - spot)
        # ATM call/put ~$7.00 each -> straddle ~$14.00; 20w wings ~$1.15 each -> fly credit ~$11.70
        c_mid = round(max(0.25, 7.00 - 0.30 * dist + max(0.0, spot - k)), 2)
        p_mid = round(max(0.25, 7.00 - 0.30 * dist + max(0.0, k - spot)), 2)
        # Realistic 0DTE IV smile (body = 15.0%, 20-pt wings = 15.0% + wing_smile_pts)
        iv_val = round((15.0 + wing_smile_pts * (dist / 20.0)) / 100.0, 4)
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
                "iv": iv_val,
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
                "iv": iv_val,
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

    # Exact 2.5-pt midpoint tie deterministically rounds UP (6002.50 -> 6005 center)
    z_tie = {
        "C": {
            6000.0: (6.90, 7.10, 7.00, 0.50),
            6005.0: (6.90, 7.10, 7.00, 0.50),
            6020.0: (0.95, 1.05, 1.00, 0.10),
            6025.0: (0.95, 1.05, 1.00, 0.10),
        },
        "P": {
            6000.0: (6.90, 7.10, 7.00, -0.50),
            6005.0: (6.90, 7.10, 7.00, -0.50),
            5980.0: (0.95, 1.05, 1.00, -0.10),
            5985.0: (0.95, 1.05, 1.00, -0.10),
        },
    }
    f_tie = pick_midday_iron_butterfly(z_tie, spot=6002.5, expiration="2026-12-07", ticker="SPX", wing_width=20.0)
    assert f_tie is not None
    assert f_tie.center_strike == 6005.0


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
    assert res_pos.alt_width_recommendation is None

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
        assert fired.alt_15w is None

        alerts = [a for a in await rt.db.get_recent_alerts(limit=10) if a.details.get("source_tag") == "MIDDAY_BUTTERFLY"]
        assert len(alerts) == 1
        assert "Buy 5980P / Sell 6000P+C / Buy 6020C (20w)" in alerts[0].title
        assert alerts[0].details.get("primary_20w") == "Buy 5980P / Sell 6000P+C / Buy 6020C (20w)"
        assert "alt_15w" not in alerts[0].details
        assert alerts[0].details.get("exit_rule") == "Hold to 15:00 CST Cash Settlement"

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


async def test_midday_butterfly_strict_1215_cutoff_research_bounds_and_3way_parity(tmp_path: Path) -> None:
    """Verify strict 12:00-12:14:59 CST window (hard cutoff 12:15:00), 11:45-12:45 Research bounds, and Live/Hist/Sim parity."""
    import pytest

    cache_dir = tmp_path / "cache"
    live_dir = tmp_path / "live_ticks"

    # Day 1 (2026-12-14): Qualifying POS_GEX + Contango at 12:10 CST (blocked 12:00-12:09 by NEG_GEX, clears at 12:10!)
    # Day 2 (2026-12-15): Blocked 12:00-12:14 by NEG_GEX, clears at 12:15 CST -> MUST trigger 0 trades across all 3 engines!
    live_snap_1210 = None
    for d_str, clear_idx in [("2026-12-14", 40), ("2026-12-15", 45)]:  # base 11:30 => idx 40 = 12:10, idx 45 = 12:15
        day_dir = cache_dir / f"SPX_{d_str}_1m"
        day_dir.mkdir(parents=True, exist_ok=True)
        year, month, day = map(int, d_str.split("-"))
        base_ep = int(datetime(year, month, day, 17, 30, 0, tzinfo=timezone.utc).timestamp())  # 11:30 CST
        bars = []
        chains = []
        for idx in range(211):  # 11:30..15:00 CST
            ep = base_ep + idx * 60
            px = 6002.0 if idx >= 200 else 6000.0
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
            if 10 <= idx <= 90:  # 11:40..13:00 CST
                # Chain rows are timestamped at exact minute ep -> idx 40 = 12:10 CST, idx 45 = 12:15 CST
                is_pos = idx >= clear_idx
                ch = _build_butterfly_chain(px, pos_gex=is_pos, exp=d_str)
                if d_str == "2026-12-14" and idx == clear_idx:
                    live_snap_1210 = RawMarketSnapshot(
                        timestamp=datetime.fromtimestamp(ep, tz=timezone.utc),
                        ticker="SPX",
                        spot=px,
                        vix=16.5,
                        vix1d=13.0,
                        chain=ch,
                        source="THETADATA",
                    )
                chains.append(ch.with_columns(pl.lit(ep).alias("bar_epoch")))
        pl.DataFrame(bars).write_parquet(day_dir / "bars.parquet")
        pl.concat(chains).write_parquet(day_dir / "chains.parquet")

    # 1. Historical backtest (default Live Parity 12:00 = 12:00-12:14) triggers ONLY Day 1 (at 12:10 CST) and skips Day 2 (12:15+ cutoff)
    bt = run_midday_butterfly_backtest(MiddayButterflyBacktestRequest(ticker="SPX"), cache_dir=cache_dir)
    assert bt.summary.total_days_scanned == 2
    assert bt.summary.total_trades == 1
    tr = bt.trades[0]
    assert tr.date == "2026-12-14"
    assert tr.entry_time_cst == "12:10 CST"
    assert tr.wing_width == 20.0

    # 2. Hard entry bounds enforced: before 11:45 AM or after 12:45 PM CST rejected
    with pytest.raises(ValueError, match="11:45 and 12:45 CST"):
        run_midday_butterfly_backtest(
            MiddayButterflyBacktestRequest(ticker="SPX", entry_time_cst="11:30"),
            cache_dir=cache_dir,
        )
    with pytest.raises(ValueError, match="11:45 and 12:45 CST"):
        run_midday_butterfly_backtest(
            MiddayButterflyBacktestRequest(ticker="SPX", entry_time_cst="13:00"),
            cache_dir=cache_dir,
        )

    # 3. Simulated Midday Butterfly matches Historical 1:1 on both Day 1 (triggers 12:10, identical P&L) and Day 2 (0 trades)
    sim1 = simulate_midday_butterfly_day(
        MiddayButterflySimRequest(ticker="SPX", date="2026-12-14"),
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
    )
    assert sim1.triggered is True
    assert sim1.entry_frame_index is not None
    assert sim1.frames[sim1.entry_frame_index].time_cst == "12:10 CST"
    assert sim1.final_limit_pnl == tr.limit_pnl
    assert sim1.frames[sim1.entry_frame_index].alt_width_recommendation is None

    sim2 = simulate_midday_butterfly_day(
        MiddayButterflySimRequest(ticker="SPX", date="2026-12-15"),
        live_ticks_dir=live_dir,
        cache_dir=cache_dir,
    )
    assert sim2.triggered is False

    # 4. Live auto-alert strictly blocks 11:59:59, 12:15:00, 12:15:01, delayed wall-clock >=12:15:00, and fires inside 12:00-12:14:59
    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "fly_strict.db"),
        thetadata_cache_dir=str(cache_dir),
        live_ticks_dir=str(live_dir),
    )
    rt = EngineRuntime(settings)
    await rt.db.init()
    await rt.alerts.start()
    try:
        assert live_snap_1210 is not None
        # Use Friday 2026-12-18 (non-Wed, non-Thu, non-Month-End) to test exact second-level cutoff
        for ts_blocked in [
            datetime(2026, 12, 18, 17, 59, 59, tzinfo=timezone.utc),  # 11:59:59 CST (Fri)
            datetime(2026, 12, 18, 18, 15, 0, tzinfo=timezone.utc),   # 12:15:00 CST (exact hard cutoff)
            datetime(2026, 12, 18, 18, 15, 1, tzinfo=timezone.utc),   # 12:15:01 CST
            datetime(2026, 12, 18, 18, 16, 0, tzinfo=timezone.utc),   # 12:16:00 CST
        ]:
            s_blk = replace(live_snap_1210, timestamp=ts_blocked)
            await rt._evaluate_midday_butterfly_auto_alert(s_blk, ts_blocked)
            ev = evaluate_midday_butterfly_live(
                ticker="SPX",
                latest_snapshot=s_blk,
                live_ticks_dir=live_dir,
                cache_dir=cache_dir,
            )
            assert ev.readiness != "ACTIONABLE"
            if ts_blocked.minute >= 15 and ts_blocked.hour == 18:
                assert ev.readiness == "POST_WINDOW"
                with pytest.raises(ValueError, match="Blocked Midday Butterfly alert"):
                    format_midday_butterfly_alert_event(ev)

        assert "2026-12-18" not in rt._butterfly_fired_by_date

        # Delayed-feed wall-clock guard: 12:14:55 snapshot arriving at 12:15:00 CST -> blocked!
        ts_121455 = datetime(2026, 12, 18, 18, 14, 55, tzinfo=timezone.utc)
        wall_121500 = datetime(2026, 12, 18, 18, 15, 0, tzinfo=timezone.utc)
        await rt._evaluate_midday_butterfly_auto_alert(
            replace(live_snap_1210, timestamp=ts_121455), ts_121455, wall_now_utc=wall_121500
        )
        assert "2026-12-18" not in rt._butterfly_fired_by_date

        # Valid 12:14:59 CST tick with 12:14:59 wall clock -> fires strictly 20-Wide once!
        ts_121459 = datetime(2026, 12, 18, 18, 14, 59, tzinfo=timezone.utc)
        await rt._evaluate_midday_butterfly_auto_alert(
            replace(live_snap_1210, timestamp=ts_121459), ts_121459, wall_now_utc=ts_121459
        )
        fired = rt._butterfly_fired_by_date.get("2026-12-18")
        assert fired is not None
        assert fired.primary_20w.wing_width == 20.0
        assert fired.alt_15w is None
    finally:
        await rt.alerts.stop()
        await rt.db.close()

    # 5. Live & Simulate REST APIs strictly lock 20-Wide / 12:00 / POS_GEX + Contango (ignoring 15-Wide overrides)
    with TestClient(create_app(settings)) as client:
        r_sim_locked = client.post(
            "/api/midday-butterfly/simulate",
            json={
                "ticker": "SPX",
                "date": "2026-12-14",
                "wing_width": 15.0,
                "entry_time_cst": "12:30",
                "require_pos_gex": False,
            },
        )
        assert r_sim_locked.status_code == 200
        sbody = r_sim_locked.json()
        assert sbody["wing_width"] == 20.0
        assert sbody["entry_time_cst"] == "12:00"
        assert sbody["require_pos_gex"] is True
        assert sbody["require_contango"] is True
        assert sbody["final_limit_pnl"] == tr.limit_pnl


def test_midday_butterfly_thin_pos_gex_below_1b_stands_down(tmp_path: Path) -> None:
    """Knife-edge positive GEX ($0 < Net GEX < +$1.0B) must stand down and block alert formatting."""
    import pytest
    from app.midday_butterfly import BUTTERFLY_MIN_POS_GEX, evaluate_midday_butterfly_gates

    # Direct gate boundary verification
    assert evaluate_midday_butterfly_gates(net_gex=999_999_999.0, vix=18.0, vix1d=12.0)["is_pos_gex"] is False
    assert evaluate_midday_butterfly_gates(net_gex=BUTTERFLY_MIN_POS_GEX, vix=18.0, vix1d=12.0)["is_pos_gex"] is True

    # Build a synthetic chain whose net GEX is positive (~+$0.4B) but strictly below +$1.0B
    thin_chain = _build_butterfly_chain(6000.0, pos_gex=True).with_columns(
        pl.when(pl.col("right") == "C").then(pl.lit(560)).otherwise(pl.lit(500)).alias("open_interest")
    )
    ts_1205 = datetime(2026, 12, 7, 18, 5, 0, tzinfo=timezone.utc)
    snap_thin = RawMarketSnapshot(
        ticker="SPX",
        timestamp=ts_1205,
        spot=6000.0,
        vix=17.0,
        vix1d=12.0,
        chain=thin_chain,
    )
    res_thin = evaluate_midday_butterfly_live(
        ticker="SPX",
        latest_snapshot=snap_thin,
        live_ticks_dir=tmp_path / "ticks",
        cache_dir=tmp_path / "cache",
        wing_width=20.0,
        entry_time_cst="12:00",
    )
    assert 0.0 < res_thin.net_gex < BUTTERFLY_MIN_POS_GEX
    assert res_thin.is_pos_gex is False
    assert res_thin.readiness == "STAND_DOWN"
    gex_gate = next(g for g in res_thin.gates if g.key == "gex")
    assert gex_gate.status == "FAIL"
    assert "THIN GEX" in gex_gate.value
    with pytest.raises(ValueError, match="\\+\\$1\\.0B"):
        format_midday_butterfly_alert_event(res_thin)


def test_midday_butterfly_pack_b_guards_block_wednesday_month_end_and_extended_hod(tmp_path: Path) -> None:
    """Pack B guards (Skip Wed, Skip Month-End, Skip Extended HOD Rally) enforce 1:1 parity across Live, Sim, and Historical."""
    import pytest
    from app.midday_butterfly import evaluate_midday_butterfly_gates

    # 1. Pure gate verification
    g_wed = evaluate_midday_butterfly_gates(net_gex=5e9, vix=17.0, vix1d=12.0, session_date="2026-12-16")
    assert g_wed["is_wednesday"] is True and g_wed["structural_ok"] is False

    g_me = evaluate_midday_butterfly_gates(net_gex=5e9, vix=17.0, vix1d=12.0, session_date="2026-11-30")
    assert g_me["is_month_end"] is True and g_me["structural_ok"] is False

    g_hod = evaluate_midday_butterfly_gates(
        net_gex=5e9,
        vix=17.0,
        vix1d=12.0,
        session_date="2026-12-07",
        morning_range_pct=0.82,
        pos_in_morning_range=0.90,
    )
    assert g_hod["is_extended_hod_rally"] is True and g_hod["structural_ok"] is False

    # Quiet morning at HOD (range <= 0.70%) MUST still pass!
    g_quiet_hod = evaluate_midday_butterfly_gates(
        net_gex=5e9,
        vix=17.0,
        vix1d=12.0,
        session_date="2026-12-07",
        morning_range_pct=0.55,
        pos_in_morning_range=0.92,
    )
    assert g_quiet_hod["is_extended_hod_rally"] is False and g_quiet_hod["structural_ok"] is True

    # 2. Live evaluation blocks Wednesday (2026-12-16), Month-End (2026-11-30), and Extended HOD Rally
    for d_str, m_rng, m_pos, err_pat in [
        ("2026-12-16", 0.40, 0.50, "Wednesdays"),
        ("2026-11-30", 0.40, 0.50, "Month-End"),
        ("2026-12-07", 0.90, 0.91, "Extended Morning HOD"),
    ]:
        y, mo, da = map(int, d_str.split("-"))
        ts = datetime(y, mo, da, 18, 2, 0, tzinfo=timezone.utc)
        snap = RawMarketSnapshot(
            ticker="SPX",
            timestamp=ts,
            spot=6000.0,
            vix=17.0,
            vix1d=12.0,
            chain=_build_butterfly_chain(6000.0, pos_gex=True, exp=d_str),
        )
        res = evaluate_midday_butterfly_live(
            ticker="SPX",
            latest_snapshot=snap,
            live_ticks_dir=tmp_path / "ticks",
            cache_dir=tmp_path / "cache",
            morning_range_pct=m_rng,
            pos_in_morning_range=m_pos,
        )
        assert res.readiness == "STAND_DOWN"
        with pytest.raises(ValueError, match=err_pat):
            format_midday_butterfly_alert_event(res)

    # 3. Backtest + Simulated 1:1 parity on an Extended HOD Rally Monday (rallies +50 pts / +0.84% into 12:00 HOD)
    cache_dir = tmp_path / "hod_cache"
    d_str = "2026-12-07"
    day_dir = cache_dir / f"SPX_{d_str}_1m"
    day_dir.mkdir(parents=True, exist_ok=True)
    base_ep = int(datetime(2026, 12, 7, 14, 30, 0, tzinfo=timezone.utc).timestamp())  # 08:30 CST
    bars = []
    chains = []
    for idx in range(391):  # 08:30..15:00 CST
        ep = base_ep + idx * 60
        # Steady +50pt rally from 5950 at 08:30 to 6000 at 12:00 (idx 210) -> range ~0.84%, pos ~1.00
        px = 5950.0 + min(idx, 210) * (50.0 / 210.0)
        bars.append(
            {
                "bar_epoch": ep,
                "open": px,
                "high": px + 0.5,
                "low": px - 0.5,
                "close": px,
                "vix": 16.5,
                "vix1d": 12.5,
            }
        )
        if 195 <= idx <= 275:
            chains.append(_build_butterfly_chain(round(px, 2), pos_gex=True, exp=d_str).with_columns(pl.lit(ep).alias("bar_epoch")))
    pl.DataFrame(bars).write_parquet(day_dir / "bars.parquet")
    pl.concat(chains).write_parquet(day_dir / "chains.parquet")

    bt_blocked = run_midday_butterfly_backtest(
        MiddayButterflyBacktestRequest(ticker="SPX", wing_width=20.0, entry_time_cst="12:00"),
        cache_dir=cache_dir,
    )
    assert bt_blocked.summary.total_trades == 0

    sim_blocked = simulate_midday_butterfly_day(
        MiddayButterflySimRequest(ticker="SPX", date=d_str, start_time_cst="11:30"),
        live_ticks_dir=tmp_path / "ticks",
        cache_dir=cache_dir,
    )
    assert sim_blocked.triggered is False
    hod_gate = next(g for g in sim_blocked.frames[30].gates if g.key == "extended_hod")
    assert hod_gate.status == "FAIL"

    # Disabling Pack B HOD guard in Research Mode allows the trade
    bt_research = run_midday_butterfly_backtest(
        MiddayButterflyBacktestRequest(
            ticker="SPX", wing_width=20.0, entry_time_cst="12:00", skip_extended_hod_rally=False
        ),
        cache_dir=cache_dir,
    )
    assert bt_research.summary.total_trades == 1


def test_midday_butterfly_pack_m3_guards_3way_parity(tmp_path: Path) -> None:
    """Pack M3 guards (Skip Thu, Inside 0DTE Walls, Wing Smile <= +2.0v, Skip Low-VIX HOD Creep) enforce 1:1 parity across Live, Sim, and Historical."""
    import pytest
    from app.midday_butterfly import evaluate_midday_butterfly_gates

    # 1. Pure gate boundary verification
    g_thu = evaluate_midday_butterfly_gates(net_gex=5e9, vix=17.0, vix1d=12.0, session_date="2026-12-17")
    assert g_thu["is_thursday"] is True and g_thu["structural_ok"] is False

    g_out = evaluate_midday_butterfly_gates(
        net_gex=5e9, vix=17.0, vix1d=12.0, session_date="2026-12-07", spot=6010.0, call_wall_0dte=6000.0, put_wall_0dte=5960.0
    )
    assert g_out["is_inside_0dte_walls"] is False and g_out["structural_ok"] is False

    g_inv = evaluate_midday_butterfly_gates(
        net_gex=5e9, vix=17.0, vix1d=12.0, session_date="2026-12-07", spot=6000.0, call_wall_0dte=5990.0, put_wall_0dte=6010.0
    )
    assert g_inv["is_inside_0dte_walls"] is False and g_inv["structural_ok"] is False

    g_smile = evaluate_midday_butterfly_gates(
        net_gex=5e9, vix=17.0, vix1d=12.0, session_date="2026-12-07", wing_smile_iv_pts=2.01
    )
    assert g_smile["is_steep_wing_smile"] is True and g_smile["structural_ok"] is False

    g_smile_ok = evaluate_midday_butterfly_gates(
        net_gex=5e9, vix=17.0, vix1d=12.0, session_date="2026-12-07", wing_smile_iv_pts=2.00
    )
    assert g_smile_ok["is_steep_wing_smile"] is False and g_smile_ok["structural_ok"] is True

    g_lv_hod = evaluate_midday_butterfly_gates(
        net_gex=5e9, vix=13.5, vix1d=11.0, session_date="2026-12-07", morning_range_pct=0.45, pos_in_morning_range=0.80
    )
    assert g_lv_hod["is_low_vix_hod_creep"] is True and g_lv_hod["is_extended_hod_rally"] is False and g_lv_hod["structural_ok"] is False

    # Same morning HOD with VIX >= 14.0 and range <= 0.70% MUST pass!
    g_mid_vix = evaluate_midday_butterfly_gates(
        net_gex=5e9, vix=14.0, vix1d=11.0, session_date="2026-12-07", morning_range_pct=0.45, pos_in_morning_range=0.80
    )
    assert g_mid_vix["is_low_vix_hod_creep"] is False and g_mid_vix["structural_ok"] is True

    # 2. Live evaluator + format_midday_butterfly_alert_event enforce all 4 Pack M3 blocks
    scenarios = [
        # (date, vix, vix1d, pos_rng, wing_smile, outside_walls, gate_key, err_pat)
        ("2026-12-17", 17.0, 12.0, 0.50, 0.5, False, "calendar", "Thursdays"),
        ("2026-12-07", 17.0, 12.0, 0.50, 0.5, True, "walls_0dte", "0DTE"),
        ("2026-12-07", 17.0, 12.0, 0.50, 2.8, False, "wing_smile", "Wing Smile"),
        ("2026-12-07", 13.2, 11.0, 0.82, 0.5, False, "extended_hod", "Low-VIX HOD"),
    ]
    for d_str, vix_v, v1d_v, pos_r, sm_pts, out_w, g_key, err_pat in scenarios:
        y, mo, da = map(int, d_str.split("-"))
        ts = datetime(y, mo, da, 18, 2, 0, tzinfo=timezone.utc)
        snap = RawMarketSnapshot(
            ticker="SPX",
            timestamp=ts,
            spot=6000.0,
            vix=vix_v,
            vix1d=v1d_v,
            chain=_build_butterfly_chain(
                6000.0, pos_gex=True, exp=d_str, wing_smile_pts=sm_pts, outside_0dte_walls=out_w
            ),
        )
        res = evaluate_midday_butterfly_live(
            ticker="SPX",
            latest_snapshot=snap,
            live_ticks_dir=tmp_path / "ticks",
            cache_dir=tmp_path / "cache",
            morning_range_pct=0.45,
            pos_in_morning_range=pos_r,
        )
        assert res.readiness == "STAND_DOWN"
        gate = next(g for g in res.gates if g.key == g_key)
        assert gate.status == "FAIL"
        with pytest.raises(ValueError, match=err_pat):
            format_midday_butterfly_alert_event(res)

    # 3. Historical + Simulated 1:1 parity across 5 cached days (1 clean Mon + 4 Pack M3-blocked days)
    cache_dir = tmp_path / "m3_cache"
    days_cfg = [
        ("2026-12-07", 17.0, 12.0, False, 0.5, False, True),   # Clean Mon -> TRIGGERS
        ("2026-12-10", 17.0, 12.0, False, 0.5, False, False),  # Thursday -> BLOCKED
        ("2026-12-08", 17.0, 12.0, False, 0.5, True, False),   # Tue Outside 0DTE Walls -> BLOCKED
        ("2026-12-11", 17.0, 12.0, False, 2.6, False, False),  # Fri Steep Wing Smile -> BLOCKED
        ("2026-12-14", 13.0, 10.5, True, 0.5, False, False),   # Mon Low-VIX HOD Creep -> BLOCKED
    ]
    for d_str, vix_v, v1d_v, creep_hod, sm_pts, out_w, _expect in days_cfg:
        day_dir = cache_dir / f"SPX_{d_str}_1m"
        day_dir.mkdir(parents=True, exist_ok=True)
        y, mo, da = map(int, d_str.split("-"))
        base_ep = int(datetime(y, mo, da, 14, 30, 0, tzinfo=timezone.utc).timestamp())  # 08:30 CST
        bars = []
        chains = []
        for idx in range(391):
            ep = base_ep + idx * 60
            # Quiet +20pt (+0.33% <= 0.70%) creep to HOD at 12:00 if creep_hod else flat
            if creep_hod:
                px = round(5980.0 + min(idx, 210) * (20.0 / 210.0), 2)
            else:
                px = 6001.0 if idx >= 360 else 6000.0
            bars.append(
                {
                    "bar_epoch": ep,
                    "open": px,
                    "high": px + 0.5,
                    "low": px - 0.5,
                    "close": px,
                    "vix": vix_v,
                    "vix1d": v1d_v,
                }
            )
            if 195 <= idx <= 275:
                chains.append(
                    _build_butterfly_chain(
                        px, pos_gex=True, exp=d_str, wing_smile_pts=sm_pts, outside_0dte_walls=out_w
                    ).with_columns(pl.lit(ep).alias("bar_epoch"))
                )
        pl.DataFrame(bars).write_parquet(day_dir / "bars.parquet")
        pl.concat(chains).write_parquet(day_dir / "chains.parquet")

    bt_m3 = run_midday_butterfly_backtest(
        MiddayButterflyBacktestRequest(ticker="SPX", wing_width=20.0, entry_time_cst="12:00"),
        cache_dir=cache_dir,
    )
    assert bt_m3.summary.total_days_scanned == 5
    assert bt_m3.summary.total_trades == 1
    assert bt_m3.trades[0].date == "2026-12-07"
    assert bt_m3.trades[0].wing_smile_iv_pts == 0.5
    assert bt_m3.trades[0].call_wall_0dte == 6020.0
    assert bt_m3.trades[0].put_wall_0dte == 5980.0

    # Simulated matches Historical 1:1 on ALL 5 days!
    for d_str, _, _, _, _, _, expect_trig in days_cfg:
        sim = simulate_midday_butterfly_day(
            MiddayButterflySimRequest(ticker="SPX", date=d_str, start_time_cst="11:30"),
            live_ticks_dir=tmp_path / "ticks",
            cache_dir=cache_dir,
        )
        assert sim.triggered is expect_trig

    # Research Mode disabling Pack M3 flags unlocks all 5 days
    bt_all = run_midday_butterfly_backtest(
        MiddayButterflyBacktestRequest(
            ticker="SPX",
            wing_width=20.0,
            entry_time_cst="12:00",
            skip_thursday=False,
            require_inside_0dte_walls=False,
            skip_steep_wing_smile=False,
            skip_low_vix_hod_creep=False,
        ),
        cache_dir=cache_dir,
    )
    assert bt_all.summary.total_trades == 5


