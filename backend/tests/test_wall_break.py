from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import EngineRuntime, create_app
from app.models import (
    RawMarketSnapshot,
    WallBreakBacktestRequest,
    WallBreakSimRequest,
)
from app.wall_break import (
    evaluate_wall_break_live,
    list_wall_break_simulation_dates,
    pick_wall_break_debit_vertical,
    run_wall_break_backtest,
    simulate_wall_break_day,
)


def _build_wall_break_chain(
    spot: float,
    *,
    neg_gex: bool = True,
    put_wall_strike: float = 6000.0,
    call_wall_strike: float = 6030.0,
    wide_spread: bool = False,
    overpriced_debit: bool = False,
    exp: str = "2026-12-07",
) -> pl.DataFrame:
    rows: list[dict] = []
    base_k = round(spot / 5.0) * 5.0
    strikes = [base_k - 40.0 + 5.0 * i for i in range(17)]  # clean 5-pt SPX strikes around ATM
    if put_wall_strike not in strikes:
        strikes.append(put_wall_strike)
    if call_wall_strike not in strikes:
        strikes.append(call_wall_strike)
    strikes = sorted(set(round(s, 2) for s in strikes))

    half_sp = 0.35 if wide_spread else 0.05  # 2-leg spread = 4*half_sp ($1.40 vs $0.20)
    for k in strikes:
        # Concentrate put OI at put_wall_strike and call OI at call_wall_strike
        if neg_gex:
            p_oi = 40000 if abs(k - put_wall_strike) < 0.1 else 2500
            c_oi = 12000 if abs(k - call_wall_strike) < 0.1 else 300
        else:
            p_oi = 500 if abs(k - put_wall_strike) < 0.1 else 200
            c_oi = 40000 if abs(k - call_wall_strike) < 0.1 else 2500

        # Price ATM puts/calls so 15-wide ATM debit is ~$5.00 (33% of width) normally, or ~$8.50 (57%) if overpriced
        p_intr = max(0.0, k - spot)
        c_intr = max(0.0, spot - k)
        dist = abs(k - spot)
        if overpriced_debit:
            p_mid = round(max(0.25, p_intr + max(0.2, 9.20 - 0.58 * dist)), 2)
            c_mid = round(max(0.25, c_intr + max(0.2, 9.20 - 0.58 * dist)), 2)
        else:
            p_mid = round(max(0.25, p_intr + max(0.2, 6.20 - 0.34 * dist)), 2)
            c_mid = round(max(0.25, c_intr + max(0.2, 6.20 - 0.34 * dist)), 2)

        rows.append(
            {
                "strike": k,
                "right": "C",
                "expiration": exp,
                "bid": round(max(0.05, c_mid - half_sp), 2),
                "ask": round(c_mid + half_sp, 2),
                "mid": c_mid,
                "delta": 0.50 if abs(k - spot) < 2.5 else (0.20 if k > spot else 0.80),
                "gamma": 0.015,
                "open_interest": c_oi,
            }
        )
        rows.append(
            {
                "strike": k,
                "right": "P",
                "expiration": exp,
                "bid": round(max(0.05, p_mid - half_sp), 2),
                "ask": round(p_mid + half_sp, 2),
                "mid": p_mid,
                "delta": -0.50 if abs(k - spot) < 2.5 else (-0.20 if k < spot else -0.80),
                "gamma": 0.015,
                "open_interest": p_oi,
            }
        )
    return pl.DataFrame(rows)


def test_pick_wall_break_debit_vertical_and_protective_guards() -> None:
    z = {
        "P": {
            6000.0: (6.15, 6.25, 6.20, -0.50),
            5990.0: (2.35, 2.45, 2.40, -0.25),
            5985.0: (1.15, 1.25, 1.20, -0.16),
        },
        "C": {
            6000.0: (6.15, 6.25, 6.20, 0.50),
            6015.0: (1.15, 1.25, 1.20, 0.16),
        },
    }
    p15 = pick_wall_break_debit_vertical(
        z, right="P", spot=5999.0, wall_level=6000.0, expiration="2026-12-07", wing_width=15.0
    )
    assert p15 is not None
    assert p15.strategy == "BEAR_PUT_DEBIT"
    assert p15.long_strike == 6000.0
    assert p15.short_strike == 5985.0
    assert p15.debit_mid == 5.00
    assert p15.debit_natural == 5.10
    assert p15.passes_liquidity_guard is True
    assert p15.passes_debit_cap is True
    assert p15.reward_to_risk > 1.8

    # Wide spread (> $0.60) fails liquidity guard
    z_wide = {
        "P": {
            6000.0: (5.80, 6.60, 6.20, -0.50),
            5985.0: (0.90, 1.50, 1.20, -0.16),
        }
    }
    p_wide = pick_wall_break_debit_vertical(
        z_wide, right="P", spot=5999.0, wall_level=6000.0, expiration="2026-12-07", wing_width=15.0
    )
    assert p_wide is not None
    assert p_wide.passes_liquidity_guard is False


def test_live_wall_break_five_protective_gates(tmp_path: Path) -> None:
    # 13:00 CST = 19:00 UTC (CST is UTC-6)
    ts_1300 = datetime(2026, 12, 7, 19, 0, 0, tzinfo=timezone.utc)
    snap_ok = RawMarketSnapshot(
        timestamp=ts_1300,
        ticker="SPX",
        spot=5998.0,
        vix=18.5,
        vix1d=14.2,
        chain=_build_wall_break_chain(5998.0, neg_gex=True, put_wall_strike=6000.0, call_wall_strike=6030.0),
    )

    # 1. All 5 protective gates PASS -> ACTIONABLE
    res_ok = evaluate_wall_break_live(
        ticker="SPX",
        latest_snapshot=snap_ok,
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
        wing_width=15.0,
    )
    assert res_ok.readiness == "ACTIONABLE"
    assert res_ok.is_neg_gex is True
    assert res_ok.is_contango is True
    assert res_ok.wall_broken_side == "PUT_WALL"
    assert len(res_ok.gates) == 5
    assert all(g.status == "PASS" for g in res_ok.gates)
    assert res_ok.recommendation is not None
    assert res_ok.recommendation.strategy == "BEAR_PUT_DEBIT"
    assert res_ok.alt_width_recommendation is not None
    assert res_ok.alt_width_recommendation.wing_width == 10.0

    # 2. POS_GEX control -> STAND_DOWN (blocks -$19.8K POS_GEX trap!)
    snap_pos = replace(snap_ok, chain=_build_wall_break_chain(5998.0, neg_gex=False, put_wall_strike=6000.0))
    res_pos = evaluate_wall_break_live(ticker="SPX", latest_snapshot=snap_pos, live_ticks_dir=tmp_path, cache_dir=tmp_path)
    assert res_pos.readiness == "STAND_DOWN"

    # 3. Backwardation (VIX1D >= VIX) -> STAND_DOWN
    snap_backw = replace(snap_ok, vix1d=20.0)
    res_backw = evaluate_wall_break_live(ticker="SPX", latest_snapshot=snap_backw, live_ticks_dir=tmp_path, cache_dir=tmp_path)
    assert res_backw.readiness == "STAND_DOWN"

    # 3b. Dead-Tape Floor (VIX1D < 12.50, e.g. Dec 22 holiday tape 10.93) -> STAND_DOWN
    snap_dead = replace(snap_ok, vix1d=10.93)
    res_dead = evaluate_wall_break_live(ticker="SPX", latest_snapshot=snap_dead, live_ticks_dir=tmp_path, cache_dir=tmp_path)
    assert res_dead.readiness == "STAND_DOWN"
    vol_gate = next(g for g in res_dead.gates if g.key == "volatility")
    assert vol_gate.status == "FAIL"
    assert "Dead Tape" in vol_gate.value

    # 4. Wide spread (> $0.60) -> STAND_DOWN via Liquidity Guard
    snap_wide = replace(snap_ok, chain=_build_wall_break_chain(5998.0, neg_gex=True, wide_spread=True))
    res_wide = evaluate_wall_break_live(ticker="SPX", latest_snapshot=snap_wide, live_ticks_dir=tmp_path, cache_dir=tmp_path)
    assert res_wide.readiness == "STAND_DOWN"

    # 5. Overpriced debit (> 45% width) -> STAND_DOWN via Debit Cap
    snap_rich = replace(snap_ok, chain=_build_wall_break_chain(5998.0, neg_gex=True, overpriced_debit=True))
    res_rich = evaluate_wall_break_live(ticker="SPX", latest_snapshot=snap_rich, live_ticks_dir=tmp_path, cache_dir=tmp_path)
    assert res_rich.readiness == "STAND_DOWN"

    # 6. Fresh Break guard (> 20 pts past Put Wall) -> STAND_DOWN
    snap_late = RawMarketSnapshot(
        timestamp=ts_1300,
        ticker="SPX",
        spot=5975.0,
        vix=18.5,
        vix1d=14.2,
        chain=_build_wall_break_chain(5975.0, neg_gex=True, put_wall_strike=6000.0, call_wall_strike=6030.0),
    )
    res_late = evaluate_wall_break_live(
        ticker="SPX",
        latest_snapshot=snap_late,
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
        require_fresh_break=True,
        max_wall_dist_past=20.0,
    )
    assert res_late.readiness == "STAND_DOWN"


async def test_wall_break_auto_alert_backtest_sim_and_api_routes(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    live_ticks_dir = tmp_path / "live_ticks"

    # Build 2 cached sessions:
    # - 2026-12-07: NEG_GEX + Contango, breaks Put Wall 6000 at 12:35 CST -> cascades to 5980 at 15:00 CST (max winner!)
    # - 2026-12-08: POS_GEX stand-down session -> 0 trades
    for d_str, neg_gex in [("2026-12-07", True), ("2026-12-08", False)]:
        day_dir = cache_dir / f"SPX_{d_str}_1m"
        day_dir.mkdir(parents=True, exist_ok=True)
        year, month, day = map(int, d_str.split("-"))
        base_ep = int(datetime(year, month, day, 18, 0, 0, tzinfo=timezone.utc).timestamp())  # 12:00 CST
        bars = []
        chains = []
        for idx in range(181):  # 12:00 .. 15:00 CST
            ep = base_ep + idx * 60
            if idx < 35:
                px = 6005.0  # above PW 6000
            elif idx < 120:
                px = 5998.0  # breaks PW 6000 at 12:35 CST!
            else:
                px = 5980.0  # settles deep ITM for full $15 payout
            bars.append(
                {
                    "bar_epoch": ep,
                    "open": px,
                    "high": px + 1.0,
                    "low": px - 1.0,
                    "close": px,
                    "vix": 18.5,
                    "vix1d": 14.2,
                }
            )
            if idx in (0, 30, 35, 36, 40, 90, 150, 180):
                chains.append(
                    _build_wall_break_chain(
                        px, neg_gex=neg_gex, put_wall_strike=6000.0, call_wall_strike=6035.0, exp=d_str
                    ).with_columns(pl.lit(ep).alias("bar_epoch"))
                )
        pl.DataFrame(bars).write_parquet(day_dir / "bars.parquet")
        pl.concat(chains).write_parquet(day_dir / "chains.parquet")

    # 1. Backtest
    bt = run_wall_break_backtest(
        WallBreakBacktestRequest(ticker="SPX", wing_width=15.0, fill_delay_minutes=1),
        cache_dir=cache_dir,
    )
    assert bt.summary.total_days_scanned == 2
    assert bt.summary.total_trades == 1
    assert bt.summary.wins == 1
    assert bt.summary.total_limit_pnl > 800.0
    assert bt.trades[0].date == "2026-12-07"
    assert bt.trades[0].strategy == "BEAR_PUT_DEBIT"
    assert bt.trades[0].is_max_profit is True

    # 2. Minute-by-minute Simulation
    dates = list_wall_break_simulation_dates("SPX", live_ticks_dir=live_ticks_dir, cache_dir=cache_dir)
    assert dates == ["2026-12-08", "2026-12-07"]

    sim = simulate_wall_break_day(
        WallBreakSimRequest(ticker="SPX", date="2026-12-07", wing_width=15.0, fill_delay_minutes=1),
        live_ticks_dir=live_ticks_dir,
        cache_dir=cache_dir,
    )
    assert sim.triggered is True
    assert sim.entry_frame_index is not None
    assert sim.frames[0].time_cst == "12:00 CST"
    assert sim.frames[sim.entry_frame_index].position is not None
    assert sim.frames[sim.entry_frame_index].position.status == "OPEN"
    assert sim.frames[-1].position is not None
    assert sim.frames[-1].position.status == "SETTLED"
    assert sim.final_limit_pnl is not None and sim.final_limit_pnl > 800.0

    sim_sd = simulate_wall_break_day(
        WallBreakSimRequest(ticker="SPX", date="2026-12-08", wing_width=15.0),
        live_ticks_dir=live_ticks_dir,
        cache_dir=cache_dir,
    )
    assert sim_sd.triggered is False
    assert all(f.position is None for f in sim_sd.frames)

    # 3. Auto-Alert 1x/day + Dedup + 15:00 CST Settlement
    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "wb_auto.db"),
        thetadata_cache_dir=str(cache_dir),
        live_ticks_dir=str(live_ticks_dir),
    )
    rt = EngineRuntime(settings)
    await rt.db.init()
    await rt.alerts.start()
    try:
        ts_1235 = datetime(2026, 12, 7, 18, 35, 10, tzinfo=timezone.utc)  # 12:35:10 CST (intrabar poke!)
        snap = RawMarketSnapshot(
            timestamp=ts_1235,
            ticker="SPX",
            spot=5998.0,
            vix=18.5,
            vix1d=14.2,
            chain=_build_wall_break_chain(5998.0, neg_gex=True, put_wall_strike=6000.0, exp="2026-12-07"),
            source="THETADATA",
        )
        # First intrabar poke at 12:35:10 must NOT fire before 12:35 1m candle closes!
        await rt._evaluate_wall_break_auto_alert(snap, ts_1235)
        assert rt._wall_break_fired_by_date.get("2026-12-07") is None

        # Once 12:35 candle closes <= 6000 and 12:36:05 tick holds <= 6000 -> FIRES 1x/day!
        ts_1236 = datetime(2026, 12, 7, 18, 36, 5, tzinfo=timezone.utc)
        await rt._evaluate_wall_break_auto_alert(replace(snap, timestamp=ts_1236, spot=5997.5), ts_1236)
        fired = rt._wall_break_fired_by_date.get("2026-12-07")
        assert fired is not None
        assert fired.primary_15w.wing_width == 15.0
        assert fired.alt_10w is not None and fired.alt_10w.wing_width == 10.0

        wb_alerts = [a for a in await rt.db.get_recent_alerts(limit=10) if a.details.get("source_tag") == "WALL_BREAK"]
        assert len(wb_alerts) == 1
        assert "primary_15w" in wb_alerts[0].details

        # Second tick at 12:40 CST must NOT double-fire
        ts_1240 = datetime(2026, 12, 7, 18, 40, 10, tzinfo=timezone.utc)
        await rt._evaluate_wall_break_auto_alert(replace(snap, timestamp=ts_1240), ts_1240)
        wb_alerts2 = [a for a in await rt.db.get_recent_alerts(limit=10) if a.details.get("source_tag") == "WALL_BREAK"]
        assert len(wb_alerts2) == 1

        # 15:00 CST settlement
        ts_1500 = datetime(2026, 12, 7, 21, 0, 5, tzinfo=timezone.utc)
        await rt._evaluate_wall_break_auto_alert(replace(snap, timestamp=ts_1500, spot=5980.0), ts_1500)
        assert fired.settled_spot == 5980.0
        assert fired.settled_limit_pnl is not None and fired.settled_limit_pnl > 800.0
    finally:
        await rt.alerts.stop()
        await rt.db.close()

    # 4. REST API routes
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/wall-break/live?ticker=SPX&wing_width=15").status_code == 200
        r_bt = client.post("/api/wall-break/backtest", json={"ticker": "SPX", "wing_width": 15.0})
        assert r_bt.status_code == 200
        assert r_bt.json()["summary"]["total_trades"] == 1
        r_dates = client.get("/api/wall-break/simulate/dates?ticker=SPX")
        assert r_dates.status_code == 200
        assert r_dates.json()["latest_date"] == "2026-12-08"
        r_sim = client.post("/api/wall-break/simulate", json={"ticker": "SPX", "date": "2026-12-07", "wing_width": 15.0})
        assert r_sim.status_code == 200
        assert r_sim.json()["triggered"] is True
        assert client.post("/api/wall-break/simulate", json={"ticker": "SPX", "date": "2020-01-02"}).status_code == 404
        assert client.post("/api/wall-break/simulate", json={"ticker": "SPX", "date": "bad-date"}).status_code == 400


def test_pack_s_sniper_guards_and_bracket_itm() -> None:
    from app.wall_break import compute_spot_norm_gex, evaluate_sniper_bar_checks

    # 1. Bracketing ITM1 strike: spot=5996.20 -> Put picks 6000P (ceil), Call picks 5995C (floor)
    z = {
        "P": {
            6000.0: (7.10, 7.20, 7.15, -0.58),
            5995.0: (4.80, 4.90, 4.85, -0.45),
            5985.0: (1.50, 1.60, 1.55, -0.18),
            5980.0: (0.80, 0.90, 0.85, -0.10),
        },
        "C": {
            5995.0: (7.10, 7.20, 7.15, 0.58),
            6000.0: (4.80, 4.90, 4.85, 0.45),
            6010.0: (1.50, 1.60, 1.55, 0.18),
            6015.0: (0.80, 0.90, 0.85, 0.10),
        },
    }
    p_itm = pick_wall_break_debit_vertical(
        z, right="P", spot=5996.20, wall_level=6000.0, expiration="2026-12-07", wing_width=15.0, bracket_itm=True
    )
    p_atm = pick_wall_break_debit_vertical(
        z, right="P", spot=5996.20, wall_level=6000.0, expiration="2026-12-07", wing_width=15.0, bracket_itm=False
    )
    assert p_itm is not None and p_itm.long_strike == 6000.0 and p_itm.short_strike == 5985.0
    assert p_atm is not None and p_atm.long_strike == 5995.0 and p_atm.short_strike == 5980.0

    # 2. Scale-invariant Norm GEX (-Net_GEX / Spot^2 >= 60)
    assert compute_spot_norm_gex(-1.0e9, 7200.0) < 60.0
    assert compute_spot_norm_gex(-4.0e9, 7200.0) >= 60.0

    # 3. Directional EM Exhaustion (> 1.10x EM) latches day stand-down
    sc_blk, ex_latch, vs_latch = evaluate_sniper_bar_checks(
        direction="P", spot=6940.0, day_open=7000.0, hi_so_far=7005.0, lo_so_far=6935.0,
        em_ref=40.0, bar_high=6945.0, bar_low=6938.0, bar_close=6940.0, c5=6945.0, c15=6950.0,
    )
    assert not sc_blk and ex_latch and not vs_latch

    # 4. V-Bottom Squeeze Counter-Bounce latches day stand-down
    sc_blk2, ex_latch2, vs_latch2 = evaluate_sniper_bar_checks(
        direction="P", spot=6980.0, day_open=7000.0, hi_so_far=7005.0, lo_so_far=6950.0,
        em_ref=40.0, bar_high=6980.5, bar_low=6975.0, bar_close=6980.0, c5=6974.0, c15=6968.0,
    )
    assert not sc_blk2 and not ex_latch2 and vs_latch2

    # 5. Red-day lower-half Bull Call is blocked without latching Put side
    sc_blk3, ex_latch3, vs_latch3 = evaluate_sniper_bar_checks(
        direction="C", spot=6970.0, day_open=7000.0, hi_so_far=7010.0, lo_so_far=6950.0,
        em_ref=40.0, bar_high=6972.0, bar_low=6968.0, bar_close=6970.0, c5=6967.0, c15=6962.0,
    )
    assert sc_blk3 and not ex_latch3 and not vs_latch3
