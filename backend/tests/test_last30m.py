from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import polars as pl
from fastapi.testclient import TestClient

from app.config import Settings
from app.last30m import (
    evaluate_last30m_live,
    pick_last30m_credit_spread,
    run_last30m_backtest,
)
from app.main import create_app
from app.models import Last30mBacktestRequest, RawMarketSnapshot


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
    assert res_pos.alt_width_recommendation is not None
    assert res_pos.alt_width_recommendation.wing_width == 5.0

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


async def test_auto_alert_fires_once_at_1430_with_10w_and_5w_and_hydrates_day_open(tmp_path: Path) -> None:
    import json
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
        # 14:30:15 CST on Monday Dec 7, 2026 = 20:30:15 UTC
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

        # Fired once, hydrated day_open = 5982.0 (+18 pts Up Day), includes both 10w & 5w
        fired = rt._last30m_fired_by_date.get("2026-12-07")
        assert fired is not None
        assert fired.day_open == 5982.0
        assert fired.strategy == "BEAR_CALL_SPREAD"
        assert fired.primary_10w.wing_width == 10.0
        assert fired.alt_5w is not None
        assert fired.alt_5w.wing_width == 5.0

        alerts_db = await rt.db.get_recent_alerts(limit=10)
        l30_alerts = [a for a in alerts_db if a.details.get("source_tag") == "LAST_30_MINS"]
        assert len(l30_alerts) == 1
        assert "primary_10w" in l30_alerts[0].details
        assert "alt_5w" in l30_alerts[0].details

        # Second tick at 14:31:15 CST must NOT double-fire
        from dataclasses import replace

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
