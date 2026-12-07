from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import polars as pl
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.gamma_flip import (
    SCALP_TIME_STOP_MINUTES,
    compute_close_strength,
    compute_wall_room,
    detect_gamma_flip_cross,
    evaluate_scalp_exit_step,
    load_gamma_flip_config,
    pick_gamma_flip_option,
    run_gamma_flip_backtest,
    save_gamma_flip_config,
    settle_gamma_flip_payout,
    simulate_gamma_flip_day,
)
from app.main import EngineRuntime, create_app
from app.models import (
    GammaFlipBacktestRequest,
    GammaFlipConfig,
    GammaFlipSimRequest,
    RawMarketSnapshot,
)


def _make_chain_for_spot(
    spot: float,
    *,
    gamma_flip_target: float,
    exp: str = "2026-12-07",
    ask_45d: float = 12.0,
    spread_width: float = 0.40,
    override_call_bid: float | None = None,
    override_strike: float | None = None,
) -> pl.DataFrame:
    """Build a synthetic 0DTE chain whose GEX zero-crossing sits cleanly near gamma_flip_target."""
    rows: list[dict] = []
    base = round(spot / 5.0) * 5.0
    strikes = sorted(set(round(base - 40.0 + 5.0 * i, 2) for i in range(17)))
    if override_strike is not None and override_strike not in strikes:
        strikes = sorted(set(strikes + [override_strike]))
    half = spread_width / 2.0

    for k in strikes:
        c_oi = 25000 if k >= gamma_flip_target else 500
        # Concentrate peak Call Wall +30 pts above Gamma Flip & Put Wall -30 pts below so Wall Room >= 0.35 EM passes cleanly
        if abs(k - (gamma_flip_target + 30.0)) <= 2.6:
            c_oi = 60000
        p_oi = 25000 if k < gamma_flip_target else 500
        if abs(k - (gamma_flip_target - 30.0)) <= 2.6:
            p_oi = 60000

        c_delta = max(0.05, min(0.95, 0.50 - (k - spot) * 0.012))
        p_delta = -max(0.05, min(0.95, 0.50 + (k - spot) * 0.012))

        c_mid = round(max(0.50, ask_45d - half + (c_delta - 0.44) * 35.0), 2)
        p_mid = round(max(0.50, ask_45d - half + (abs(p_delta) - 0.44) * 35.0), 2)

        c_bid = round(max(0.05, c_mid - half), 2)
        c_ask = round(c_mid + half, 2)
        if override_call_bid is not None and (override_strike is None or abs(k - override_strike) < 0.01):
            c_bid = round(override_call_bid, 2)
            c_ask = round(c_bid + spread_width, 2)
            c_mid = round(0.5 * (c_bid + c_ask), 2)

        rows.append(
            {
                "strike": k,
                "right": "C",
                "expiration": exp,
                "bid": c_bid,
                "ask": c_ask,
                "mid": c_mid,
                "delta": round(c_delta, 4),
                "gamma": 0.015,
                "iv": 0.19,
                "open_interest": c_oi,
            }
        )
        rows.append(
            {
                "strike": k,
                "right": "P",
                "expiration": exp,
                "bid": round(max(0.05, p_mid - half), 2),
                "ask": round(p_mid + half, 2),
                "mid": p_mid,
                "delta": round(p_delta, 4),
                "gamma": 0.015,
                "iv": 0.19,
                "open_interest": p_oi,
            }
        )
    return pl.DataFrame(rows)


def _write_synthetic_day_cache(
    cache_dir: Path,
    *,
    date_str: str = "2026-12-07",
    vix: float = 19.5,
    ask_45d: float = 12.0,
    scenario: str = "TRAIL_WIN",  # "TRAIL_WIN" | "STOP_LOSS" | "TIME_STOP"
) -> None:
    """Create a 90-minute synthetic 1m Parquet session with a clean upward Gamma-Flip cross at 09:00 CST."""
    day_dir = cache_dir / f"SPX_{date_str}_1m"
    day_dir.mkdir(parents=True, exist_ok=True)

    # Start 08:30 CST = 14:30 UTC (CST = UTC-6)
    start_dt = datetime(2026, 12, 7, 14, 30, 0, tzinfo=timezone.utc)
    gflip = 6005.0
    bar_rows: list[dict] = []
    chain_frames: list[pl.DataFrame] = []

    for i in range(85):
        ep = int((start_dt + timedelta(minutes=i)).timestamp())
        override_bid: float | None = None
        if i < 25:
            o = 5997.0 + (i % 3) * 0.4
            c = 5997.5 + (i % 2) * 0.4
            h = max(o, c) + 0.8
            l = min(o, c) - 0.8
        elif i < 30:
            step = i - 25
            o = 5998.0 + step * 1.1
            c = o + 1.0
            h = c + 0.5
            l = o - 0.3
        elif i == 30:
            # 09:00 CST: clean impulse upward cross across Gamma Flip 6005!
            o = 6003.5
            c = 6010.0
            h = 6010.5
            l = 6003.2
        elif i == 31:
            # Causal entry fill bar (chains[31] quotes 6015C ~ $12 Ask)
            o = 6010.0
            c = 6011.0
            h = 6011.5
            l = 6009.5
        else:
            mins_after = i - 31
            o = 6012.0
            c = 6012.5
            h = 6013.0
            l = 6011.5
            if scenario == "TRAIL_WIN":
                # Rally to +70% ($20.40) by min 5 (arms trail @ +40%), then pull back >20% to $15.80 at min 8!
                if mins_after <= 5:
                    override_bid = 12.0 + mins_after * 1.7
                elif mins_after <= 7:
                    override_bid = 19.5
                else:
                    override_bid = 15.6  # <= 0.80 * 20.50 = 16.40 -> TRAILING_STOP win!
            elif scenario == "STOP_LOSS":
                # Drop below -35% ($7.80) at min 4 -> STOP_LOSS!
                override_bid = 11.0 if mins_after < 4 else 7.20
            else:
                # Hover flat at $12.50 -> triggers 45m TIME_STOP at mins_after == 45!
                override_bid = 12.50

        bar_rows.append(
            {
                "bar_epoch": ep,
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(l, 2),
                "close": round(c, 2),
                "vix": vix,
                "vix1d": vix - 1.8,
            }
        )
        ch = _make_chain_for_spot(
            o,
            gamma_flip_target=gflip,
            exp=date_str,
            ask_45d=ask_45d,
            override_call_bid=override_bid,
            override_strike=None,
        ).with_columns(pl.lit(ep).alias("bar_epoch"))
        chain_frames.append(ch)

    pl.DataFrame(bar_rows).write_parquet(day_dir / "bars.parquet")
    pl.concat(chain_frames).write_parquet(day_dir / "chains.parquet")


def test_detect_gamma_flip_cross_causal_rules() -> None:
    assert (
        detect_gamma_flip_cross(
            prev_close=6002.0,
            close=6008.0,
            prev_gamma_flip=6005.0,
            gamma_flip=6005.0,
            bar_body=4.0,
            ema9=6003.0,
            atr14=3.0,
            mom5=4.5,
            warmup_bars=20,
            side_mode="BOTH",
        )
        == "LONG_CALL"
    )
    assert (
        detect_gamma_flip_cross(
            prev_close=6008.0,
            close=6001.0,
            prev_gamma_flip=6005.0,
            gamma_flip=6005.0,
            bar_body=-4.0,
            ema9=6006.0,
            atr14=3.0,
            mom5=-4.5,
            warmup_bars=20,
            side_mode="BOTH",
        )
        == "LONG_PUT"
    )
    assert (
        detect_gamma_flip_cross(
            prev_close=6002.0,
            close=6008.0,
            prev_gamma_flip=6005.0,
            gamma_flip=6005.0,
            bar_body=4.0,
            ema9=6003.0,
            atr14=3.0,
            mom5=4.5,
            warmup_bars=10,
            side_mode="BOTH",
        )
        is None
    )


def test_sniper_pack_entry_guards_unit() -> None:
    # Strong close >= 70% passes; big rejection wick < 70% fails
    assert compute_close_strength(high=6010.0, low=6000.0, close=6008.5, right="C") == 0.85
    assert compute_close_strength(high=6010.0, low=6000.0, close=6005.0, right="C") == 0.50
    assert compute_close_strength(high=6010.0, low=6000.0, close=6001.5, right="P") == 0.85

    # Opposing dealer wall room >= 0.35 * EM
    pts_ok, em_ok = compute_wall_room(spot=6000.0, call_wall=6025.0, put_wall=5975.0, expected_move=30.0, right="C")
    assert pts_ok == 25.0 and em_ok >= 0.35
    pts_col, em_col = compute_wall_room(spot=6000.0, call_wall=6005.0, put_wall=5975.0, expected_move=30.0, right="C")
    assert pts_col == 5.0 and em_col < 0.35


def test_evaluate_scalp_exit_step_all_rules() -> None:
    # 1. Strict -35% Stop Loss ($10 entry -> $6.50 SL)
    pk, armed, stop, reason = evaluate_scalp_exit_step(
        entry_ask=10.0, current_bid=6.40, prev_peak_bid=10.0, prev_trail_armed=False, minutes_held=3, cur_mins_cst=560
    )
    assert armed is False
    assert stop == 6.50
    assert reason == "STOP_LOSS"

    # 2. Trail Arms at +40% ($14.00) with guaranteed +15% profit floor ($11.50)
    pk, armed, stop, reason = evaluate_scalp_exit_step(
        entry_ask=10.0, current_bid=14.20, prev_peak_bid=10.0, prev_trail_armed=False, minutes_held=5, cur_mins_cst=565
    )
    assert pk == 14.20
    assert armed is True
    assert stop == 11.50  # max(11.50, 0.80 * 14.20 = 11.36) == 11.50 (+15% floor!)
    assert reason is None

    # 3. Trail climbs on peak $20.00 -> 20% pullback stop = $16.00, exits on $15.90
    pk, armed, stop, reason = evaluate_scalp_exit_step(
        entry_ask=10.0, current_bid=15.90, prev_peak_bid=20.0, prev_trail_armed=True, minutes_held=12, cur_mins_cst=572
    )
    assert armed is True
    assert stop == 16.00
    assert reason == "TRAILING_STOP"

    # 4. Hard Take Profit +150% ($25.00)
    _, _, _, reason_tp = evaluate_scalp_exit_step(
        entry_ask=10.0, current_bid=25.10, prev_peak_bid=22.0, prev_trail_armed=True, minutes_held=15, cur_mins_cst=575
    )
    assert reason_tp == "TAKE_PROFIT"

    # 5. 45-Minute Time Stop
    _, _, _, reason_tm = evaluate_scalp_exit_step(
        entry_ask=10.0, current_bid=10.80, prev_peak_bid=11.50, prev_trail_armed=False, minutes_held=SCALP_TIME_STOP_MINUTES, cur_mins_cst=605
    )
    assert reason_tm == "TIME_STOP"

    # 6. 14:45 CST EOD Flatten
    _, _, _, reason_eod = evaluate_scalp_exit_step(
        entry_ask=10.0, current_bid=10.20, prev_peak_bid=10.50, prev_trail_armed=False, minutes_held=10, cur_mins_cst=885
    )
    assert reason_eod == "EOD_FLATTEN"


def test_pick_gamma_flip_option_bracket_cap_and_liquidity() -> None:
    z = {
        "C": {
            6000.0: (19.5, 20.0, 19.75, 0.62, 0.015, 0.19),
            6010.0: (11.6, 12.0, 11.80, 0.45, 0.016, 0.19),
            6025.0: (5.4, 5.7, 5.55, 0.29, 0.014, 0.19),
        },
        "P": {},
    }
    c45 = pick_gamma_flip_option(
        z, right="C", spot=6008.0, gamma_flip_level=6005.0, expiration="2026-12-07", delta_tier="45D_OTM"
    )
    assert c45 is not None
    assert c45.strike == 6010.0
    assert c45.stop_loss_price == 7.80
    assert c45.trail_arm_price == 16.80
    assert c45.trail_floor_price == 13.80
    assert c45.take_profit_price == 30.00
    assert c45.time_stop_minutes == 45
    assert c45.stop_loss_risk_contract == 422.60  # (12.00 - 7.80) * 100 + 2.60 RT fee
    assert settle_gamma_flip_payout(c45, 6035.0) == 25.0

    # Optional $10 risk cap rejects $12.00 Ask cleanly
    c_capped = pick_gamma_flip_option(
        z,
        right="C",
        spot=6008.0,
        gamma_flip_level=6005.0,
        expiration="2026-12-07",
        delta_tier="45D_OTM",
        max_entry_ask=10.0,
    )
    assert c_capped is not None and c_capped.passes_risk_cap is False


def test_backtest_and_simulation_exact_scalp_parity(tmp_path: Path) -> None:
    # Test all 3 exit paths (TRAILING_STOP, STOP_LOSS, TIME_STOP) for 100% Backtest == Simulation parity!
    for idx, (d_str, scen, exp_reason) in enumerate(
        [
            ("2026-12-07", "TRAIL_WIN", "TRAILING_STOP"),
            ("2026-12-08", "STOP_LOSS", "STOP_LOSS"),
            ("2026-12-09", "TIME_STOP", "TIME_STOP"),
        ]
    ):
        _write_synthetic_day_cache(tmp_path, date_str=d_str, vix=19.5, ask_45d=12.0, scenario=scen)

    bt = run_gamma_flip_backtest(
        GammaFlipBacktestRequest(window_start_cst="08:55", window_end_cst="11:00", min_vix=16.0),
        tmp_path,
    )
    assert bt.summary.total_trades == 3
    assert bt.summary.trailing_stops == 1
    assert bt.summary.stop_losses == 1
    assert bt.summary.time_stops == 1

    by_date = {t.date: t for t in bt.trades}
    for d_str, exp_reason in [
        ("2026-12-07", "TRAILING_STOP"),
        ("2026-12-08", "STOP_LOSS"),
        ("2026-12-09", "TIME_STOP"),
    ]:
        tr = by_date[d_str]
        assert tr.exit_reason == exp_reason
        sim = simulate_gamma_flip_day(
            GammaFlipSimRequest(date=d_str, window_start_cst="08:55", window_end_cst="11:00", min_vix=16.0),
            live_ticks_dir=tmp_path,
            cache_dir=tmp_path,
        )
        assert sim.triggered is True
        assert sim.exit_reason == tr.exit_reason
        assert sim.hold_minutes == tr.hold_minutes
        assert sim.final_natural_pnl == tr.natural_pnl
        assert sim.final_limit_pnl == tr.limit_pnl
        assert sim.exit_frame_index is not None


@pytest.mark.asyncio
async def test_config_persistence_and_live_scalp_entry_plus_exit_alerts(tmp_path: Path) -> None:
    cfg_path = tmp_path / "gamma_flip_config.json"
    default_cfg = load_gamma_flip_config(cfg_path)
    assert default_cfg.window_end_cst == "11:00"
    assert default_cfg.max_entry_ask is None

    saved = save_gamma_flip_config(
        cfg_path,
        GammaFlipConfig(window_end_cst="14:00", max_entry_ask=15.0, min_vix=18.0),
    )
    assert load_gamma_flip_config(cfg_path) == saved

    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "test.db"),
        thetadata_cache_dir=str(tmp_path / "cache"),
        live_ticks_dir=str(tmp_path / "ticks"),
        discord_webhook_url="",
        telegram_bot_token="",
        telegram_chat_id="",
        gmail_smtp_user="",
        gmail_app_password="",
        gmail_to_email="",
    )
    runtime = EngineRuntime(settings)
    await runtime.db.init()
    await runtime.alerts.start()
    try:
        runtime._gamma_flip_config = GammaFlipConfig(
            window_start_cst="08:55", window_end_cst="11:00", min_vix=16.0, max_entry_ask=15.0
        )

        # Warm up 20 bars below Gamma Flip 6005, then cross up cleanly at 09:01 CST (15:01 UTC)
        start_dt = datetime(2026, 12, 7, 14, 40, 0, tzinfo=timezone.utc)
        gflip = 6005.0
        for i in range(20):
            ts = start_dt + timedelta(minutes=i)
            spot = 5998.0 + (i * 0.25 if i < 16 else (i - 15) * 1.1)
            snap = RawMarketSnapshot(
                timestamp=ts,
                ticker="SPX",
                spot=round(spot, 2),
                vix=19.5,
                vix1d=17.0,
                chain=_make_chain_for_spot(spot, gamma_flip_target=gflip, ask_45d=12.0),
                source="THETADATA",
            )
            await runtime._evaluate_gamma_flip_auto_alert(snap, ts)

        # Impulse bar crossing above 6005 at 09:01 CST
        cross_ts = datetime(2026, 12, 7, 15, 1, 0, tzinfo=timezone.utc)
        await runtime._evaluate_gamma_flip_auto_alert(
            RawMarketSnapshot(
                timestamp=cross_ts,
                ticker="SPX",
                spot=6003.0,
                vix=19.5,
                vix1d=17.0,
                chain=_make_chain_for_spot(6003.0, gamma_flip_target=gflip, ask_45d=12.0),
                source="THETADATA",
            ),
            cross_ts,
        )
        await runtime._evaluate_gamma_flip_auto_alert(
            RawMarketSnapshot(
                timestamp=cross_ts + timedelta(seconds=30),
                ticker="SPX",
                spot=6011.0,
                vix=19.5,
                vix1d=17.0,
                chain=_make_chain_for_spot(6011.0, gamma_flip_target=gflip, ask_45d=12.0),
                source="THETADATA",
            ),
            cross_ts + timedelta(seconds=30),
        )

        fired = runtime._gamma_flip_fired_by_date.get("2026-12-07")
        assert fired is not None
        assert fired.status == "OPEN"
        assert fired.direction == "LONG_CALL"
        strike_k = fired.primary.strike

        # Spike option bid to +70% (arms Trailing Stop!)
        spike_ts = cross_ts + timedelta(minutes=5)
        await runtime._evaluate_gamma_flip_auto_alert(
            RawMarketSnapshot(
                timestamp=spike_ts,
                ticker="SPX",
                spot=6025.0,
                vix=19.0,
                vix1d=16.5,
                chain=_make_chain_for_spot(
                    6025.0,
                    gamma_flip_target=gflip,
                    override_call_bid=fired.primary.ask * 1.70,
                    override_strike=strike_k,
                ),
                source="THETADATA",
            ),
            spike_ts,
        )
        assert fired.status == "OPEN"
        assert fired.trail_armed is True
        assert fired.active_stop_price is not None and fired.active_stop_price > fired.primary.ask * 1.15

        # Pull back >20% from peak -> triggers automatic TRAILING_STOP exit + fires Exit Alert!
        exit_ts = cross_ts + timedelta(minutes=8)
        await runtime._evaluate_gamma_flip_auto_alert(
            RawMarketSnapshot(
                timestamp=exit_ts,
                ticker="SPX",
                spot=6018.0,
                vix=19.0,
                vix1d=16.5,
                chain=_make_chain_for_spot(
                    6018.0,
                    gamma_flip_target=gflip,
                    override_call_bid=fired.primary.ask * 1.30,
                    override_strike=strike_k,
                ),
                source="THETADATA",
            ),
            exit_ts,
        )
        assert fired.status == "CLOSED"
        assert fired.exit_reason == "TRAILING_STOP"
        assert fired.exit_natural_pnl is not None and fired.exit_natural_pnl > 0.0
        assert fired.exit_alert_id is not None

        # Verify SQLite recorded BOTH the Entry (NEW_TICKET) and Exit (EXIT_TAKE_PROFIT) alerts cleanly!
        alerts = await runtime.db.get_recent_alerts(limit=10)
        gf_alerts = [a for a in alerts if a.details.get("source_tag") == "GAMMA_FLIP"]
        event_types = {a.event_type for a in gf_alerts}
        assert event_types == {"NEW_TICKET", "EXIT_TAKE_PROFIT"}
    finally:
        await runtime.alerts.stop()
        await runtime.db.close()


def test_gamma_flip_rest_api_endpoints(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    _write_synthetic_day_cache(cache_dir, date_str="2026-12-07", vix=19.5, ask_45d=12.0, scenario="TRAIL_WIN")

    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "api.db"),
        thetadata_cache_dir=str(cache_dir),
        live_ticks_dir=str(tmp_path / "ticks"),
        discord_webhook_url="",
        telegram_bot_token="",
        telegram_chat_id="",
        gmail_smtp_user="",
        gmail_app_password="",
        gmail_to_email="",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        r_cfg = client.get("/api/gamma-flip/config")
        assert r_cfg.status_code == 200
        assert r_cfg.json()["window_end_cst"] == "11:00"

        r_save = client.post(
            "/api/gamma-flip/config",
            json={"window_start_cst": "08:55", "window_end_cst": "14:00", "max_entry_ask": 15.0},
        )
        assert r_save.status_code == 200
        assert r_save.json()["max_entry_ask"] == 15.0

        r_live = client.get("/api/gamma-flip/live?ticker=SPX")
        assert r_live.status_code == 200
        assert r_live.json()["ticker"] == "SPX"

        r_bt = client.post(
            "/api/gamma-flip/backtest",
            json={"ticker": "SPX", "window_start_cst": "08:55", "window_end_cst": "11:00"},
        )
        assert r_bt.status_code == 200
        bt_json = r_bt.json()
        assert bt_json["summary"]["total_trades"] == 1
        assert bt_json["summary"]["trailing_stops"] == 1

        r_sim = client.post(
            "/api/gamma-flip/simulate",
            json={"ticker": "SPX", "date": "2026-12-07", "window_start_cst": "08:55", "window_end_cst": "11:00"},
        )
        assert r_sim.status_code == 200
        sim_json = r_sim.json()
        assert sim_json["triggered"] is True
        assert sim_json["exit_reason"] == "TRAILING_STOP"
