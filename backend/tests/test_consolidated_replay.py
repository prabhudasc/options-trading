from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import polars as pl
from fastapi.testclient import TestClient

CENTRAL_TZ = ZoneInfo("America/Chicago")

from app.config import Settings
from app.consolidated_replay import (
    compute_peak_concurrent_risk,
    list_consolidated_simulation_dates,
    run_consolidated_alerts_backtest,
    simulate_consolidated_alerts_day,
)
from app.main import create_app
from app.models import (
    ConsolidatedBacktestRequest,
    ConsolidatedHistoricalTrade,
    ConsolidatedSimRequest,
)


def _make_trade(
    *,
    date: str,
    sid: str,
    entry_m: int,
    exit_m: int,
    risk: float,
    pnl: float,
) -> ConsolidatedHistoricalTrade:
    return ConsolidatedHistoricalTrade(
        id=f"{date}:{sid}:{entry_m}",
        date=date,
        strategy_id=sid,  # type: ignore[arg-type]
        strategy_label=sid,
        direction="NEUTRAL",
        order_side="CREDIT",
        contract="TEST",
        entry_time_cst=f"{entry_m // 60:02d}:{entry_m % 60:02d} CST",
        exit_time_cst=f"{exit_m // 60:02d}:{exit_m % 60:02d} CST",
        entry_mins_cst=entry_m,
        exit_mins_cst=exit_m,
        spot_entry=6000.0,
        spot_exit=6000.0,
        entry_price=5.0,
        exit_value=0.0,
        max_risk_contract=risk,
        limit_pnl=pnl,
        natural_pnl=pnl - 10.0,
        exit_reason="CASH_SETTLED",
        is_win=pnl > 0.0,
    )


def test_compute_peak_concurrent_risk_sweep_line() -> None:
    trades = [
        # Day 1: 09:45-15:00 ($800) overlaps with 12:00-15:00 ($900) and 14:30-15:00 ($700) -> peak $2,400 (3 open)
        _make_trade(date="2026-12-07", sid="IRON_CONDOR", entry_m=585, exit_m=900, risk=800.0, pnl=150.0),
        _make_trade(date="2026-12-07", sid="MIDDAY_BUTTERFLY", entry_m=720, exit_m=900, risk=900.0, pnl=400.0),
        _make_trade(date="2026-12-07", sid="LAST_30_MINS", entry_m=870, exit_m=900, risk=700.0, pnl=120.0),
        # Day 2: 09:05-09:40 ($500) closes BEFORE 12:00-15:00 ($900) -> peak $900 (1 open)
        _make_trade(date="2026-12-08", sid="GAMMA_FLIP", entry_m=545, exit_m=580, risk=500.0, pnl=200.0),
        _make_trade(date="2026-12-08", sid="MIDDAY_BUTTERFLY", entry_m=720, exit_m=900, risk=900.0, pnl=300.0),
    ]
    peak_risk, peak_pos, peak_dt, peak_tm, avg_day_peak = compute_peak_concurrent_risk(trades)
    assert peak_risk == 2400.0
    assert peak_pos == 3
    assert peak_dt == "2026-12-07"
    assert peak_tm == "14:30 CST"
    assert avg_day_peak == 1650.0


def _write_synthetic_day(cache_dir: Path, d_str: str) -> None:
    day_dir = cache_dir / f"SPX_{d_str}_1m"
    day_dir.mkdir(parents=True, exist_ok=True)
    y, m, d = map(int, d_str.split("-"))
    base_ep = int(datetime(y, m, d, 14, 30, 0, tzinfo=timezone.utc).timestamp())  # 08:30 CST
    bars = []
    chains = []
    for idx in range(391):  # 08:30..15:00 CST
        ep = base_ep + idx * 60
        px = 6001.0 if idx >= 360 else 6000.0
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
        if idx in (210, 211, 212):  # 12:00..12:02 CST for Midday Butterfly
            for k in [5970.0 + 5.0 * i for i in range(13)]:
                offset = round(k - px, 2)
                if abs(offset - 20.0) < 1e-6:
                    c_oi, p_oi = 25000, 500
                elif abs(offset - (-20.0)) < 1e-6:
                    c_oi, p_oi = 500, 8000
                else:
                    c_oi, p_oi = 10000, 500
                dist = abs(k - px)
                c_mid = round(max(0.25, 7.00 - 0.30 * dist + max(0.0, px - k)), 2)
                p_mid = round(max(0.25, 7.00 - 0.30 * dist + max(0.0, k - px)), 2)
                iv_val = round((15.0 + 0.5 * (dist / 20.0)) / 100.0, 4)
                chains.append(
                    {
                        "bar_epoch": ep,
                        "strike": k,
                        "right": "C",
                        "expiration": d_str,
                        "bid": round(max(0.10, c_mid - 0.05), 2),
                        "ask": round(c_mid + 0.05, 2),
                        "mid": c_mid,
                        "delta": 0.50,
                        "gamma": 0.015,
                        "iv": iv_val,
                        "open_interest": c_oi,
                    }
                )
                chains.append(
                    {
                        "bar_epoch": ep,
                        "strike": k,
                        "right": "P",
                        "expiration": d_str,
                        "bid": round(max(0.10, p_mid - 0.05), 2),
                        "ask": round(p_mid + 0.05, 2),
                        "mid": p_mid,
                        "delta": -0.50,
                        "gamma": 0.015,
                        "iv": iv_val,
                        "open_interest": p_oi,
                    }
                )
    pl.DataFrame(bars).write_parquet(day_dir / "bars.parquet")
    pl.DataFrame(chains).write_parquet(day_dir / "chains.parquet")


async def test_consolidated_backtest_simulate_parity_and_api_routes(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    live_dir = tmp_path / "live_ticks"
    d_str = "2026-12-07"
    _write_synthetic_day(cache_dir, d_str)

    dates = list_consolidated_simulation_dates("SPX", live_ticks_dir=live_dir, cache_dir=cache_dir)
    assert dates == [d_str]

    bt = await run_consolidated_alerts_backtest(
        ConsolidatedBacktestRequest(ticker="SPX", start_date=d_str, end_date=d_str, strategies=["MIDDAY_BUTTERFLY"]),
        cache_dir=cache_dir,
    )
    assert bt.summary.total_trades == 1
    assert bt.summary.wins == 1
    assert len(bt.quarterly) == 1
    assert bt.quarterly[0].period == "2026Q4"
    assert len(bt.monthly) == 1
    assert bt.monthly[0].period == "2026-12"
    assert bt.trades[0].strategy_id == "MIDDAY_BUTTERFLY"

    sim = await simulate_consolidated_alerts_day(
        ConsolidatedSimRequest(ticker="SPX", date=d_str, strategies=["MIDDAY_BUTTERFLY"]),
        cache_dir=cache_dir,
        live_ticks_dir=live_dir,
    )
    assert sim.total_bars == 391
    assert sim.total_alerts == 1
    assert sim.total_limit_pnl == bt.summary.total_limit_pnl
    assert sim.alerts[0].id == bt.trades[0].id

    # FastAPI routes + auto-fetch on missing date + zero email dispatch
    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "cons.db"),
        thetadata_cache_dir=str(cache_dir),
        live_ticks_dir=str(live_dir),
    )
    with TestClient(create_app(settings)) as client:
        r_dates = client.get("/api/consolidated-alerts/simulate/dates?ticker=SPX")
        assert r_dates.status_code == 200
        assert r_dates.json()["latest_date"] == d_str

        r_bt = client.post(
            "/api/consolidated-alerts/backtest",
            json={"ticker": "SPX", "start_date": d_str, "end_date": d_str, "strategies": ["MIDDAY_BUTTERFLY"]},
        )
        assert r_bt.status_code == 200
        assert r_bt.json()["summary"]["total_trades"] == 1

        r_sim = client.post(
            "/api/consolidated-alerts/simulate",
            json={"ticker": "SPX", "date": d_str, "strategies": ["MIDDAY_BUTTERFLY"]},
        )
        assert r_sim.status_code == 200
        assert r_sim.json()["total_alerts"] == 1

        # Verify missing date with fetch_if_missing=True invokes ensure_day_cached
        rt = client.app.state.runtime  # type: ignore[attr-defined]
        missing_date = "2026-12-08"

        async def _fake_fetch(ticker: str, dt_s: str, interval: str = "1m") -> None:
            _write_synthetic_day(cache_dir, dt_s)

        rt.simulation.ensure_day_cached = AsyncMock(side_effect=_fake_fetch)
        r_fetch = client.post(
            "/api/consolidated-alerts/simulate",
            json={
                "ticker": "SPX",
                "date": missing_date,
                "fetch_if_missing": True,
                "strategies": ["MIDDAY_BUTTERFLY"],
            },
        )
        assert r_fetch.status_code == 200
        assert rt.simulation.ensure_day_cached.await_count == 1
        assert r_fetch.json()["total_alerts"] == 1

        # Verify RECORDED_LIVE date without Parquet STILL proactively calls ensure_day_cached,
        # and if ThetaData fails, falls back cleanly to SQLite alerts instead of returning 0!
        from app.models import AlertEvent
        from app.simulation import SimulationDataError

        rec_date = "2026-12-15"
        live_dir.mkdir(parents=True, exist_ok=True)
        base_ep = int(datetime(2026, 12, 15, 14, 30, 0, tzinfo=timezone.utc).timestamp())
        (live_dir / f"SPX_{rec_date}_ticks.jsonl").write_text(
            f'{{"epoch": {base_ep}, "spot": 6950.0, "vix": 20.0, "vix1d": 17.0}}\n'
            f'{{"epoch": {base_ep + 360 * 60}, "spot": 6960.0, "vix": 19.5, "vix1d": 16.5}}\n',
            encoding="utf-8",
        )
        (live_dir / f"SPX_{rec_date}_chains.jsonl").write_text("", encoding="utf-8")
        await rt.db.log_alert(
            AlertEvent(
                timestamp="2026-12-15T20:30:21Z",
                ticker="SPX",
                event_type="NEW_TICKET",
                strategy="BULL_PUT_SPREAD",
                title="LAST 30 MINS • BULL PUT 6925/6915P",
                message="Test",
                details={
                    "source_tag": "LAST_30_MINS",
                    "session_date": rec_date,
                    "triggered_cst": "14:30:21 CST",
                    "primary_10w": "6925/6915P (10-Wide)",
                    "credit_10w": "$1.95 Lim / $1.90 Nat",
                    "max_risk_10w": "$808",
                    "spot_price": 6950.0,
                },
            )
        )
        rt.simulation.ensure_day_cached = AsyncMock(
            side_effect=SimulationDataError("ThetaData archive not published yet", status_code=503)
        )
        r_rec = client.post(
            "/api/consolidated-alerts/simulate",
            json={"ticker": "SPX", "date": rec_date, "fetch_if_missing": True},
        )
        assert r_rec.status_code == 200
        assert rt.simulation.ensure_day_cached.await_count == 1
        rec_body = r_rec.json()
        assert rec_body["source"] == "RECORDED_LIVE"
        assert rec_body["total_alerts"] == 1
        assert rec_body["alerts"][0]["strategy_id"] == "LAST_30_MINS"
        assert rec_body["alerts"][0]["limit_pnl"] > 0

        # Verify THETADATA_CACHE day without Crowded-Flow _micro.parquet falls back to SQLite CROWDED_FLOW alert
        await rt.db.log_alert(
            AlertEvent(
                timestamp="2026-12-07T18:08:17Z",
                ticker="SPX",
                event_type="NEW_TICKET",
                strategy="BEAR_CALL_SPREAD",
                title="CROWDED-FLOW FADE (+2,701 Δ OFI) • BEAR CALL SPREAD 6015/6025C",
                message="Test CF",
                details={
                    "source_tag": "CROWDED_FLOW",
                    "session_date": d_str,
                    "triggered_cst": "12:08:17 CST",
                    "direction": "BEAR_CALL_SPREAD",
                    "primary_10w": "6015/6025C (10-Wide, 15pt OTM)",
                    "credit_10w": "$2.25 Lim / $2.20 Nat",
                    "max_risk_10w": "$778",
                    "spot_price": 6000.0,
                },
            )
        )
        r_cf = client.post(
            "/api/consolidated-alerts/simulate",
            json={"ticker": "SPX", "date": d_str, "strategies": ["MIDDAY_BUTTERFLY", "CROWDED_FLOW"]},
        )
        assert r_cf.status_code == 200
        cf_body = r_cf.json()
        assert cf_body["source"] == "THETADATA_CACHE"
        sids = {a["strategy_id"] for a in cf_body["alerts"]}
        assert sids == {"MIDDAY_BUTTERFLY", "CROWDED_FLOW"}

        # Verify when BOTH borderline _micro.parquet (<2500) AND recorded live crowded_flow.jsonl (>2500, negative/bull put)
        # exist, BOTH /simulate and /backtest fire CROWDED_FLOW with 1:1 parity and direction=BULLISH!
        import json as _json

        cf_idx_dir = cache_dir / ".crowded_flow_index_v1"
        cf_idx_dir.mkdir(parents=True, exist_ok=True)
        bars_df = pl.read_parquet(cache_dir / f"SPX_{d_str}_1m" / "bars.parquet").sort("bar_epoch")
        # Borderline micro parquet (never crosses +-2500)
        micro_rows = [
            {
                "date": d_str,
                "bar_epoch": int(r["bar_epoch"]),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "vix": float(r["vix"]),
                "vix1d": float(r["vix1d"]),
                "sl_delta_ofi": 5.0,
                "aggr_delta_ofi": 5.0,
                "sl_abs_delta_vol": 200.0,
                "atm_net_qi": 0.0,
                "atm_mp_edge_abs": 0.01,
                "sl_contracts": 500.0,
                "cob_contracts": 200.0,
            }
            for r in bars_df.iter_rows(named=True)
        ]
        pl.DataFrame(micro_rows).write_parquet(cf_idx_dir / f"SPX_{d_str}_micro.parquet")

        # Recorded live crowded_flow.jsonl crossing -2,700 (put chasers -> fade BULL_PUT_SPREAD) around 12:00 CST
        live_cf_lines = []
        for r in bars_df.iter_rows(named=True):
            ep_i = int(r["bar_epoch"])
            dt_c = datetime.fromtimestamp(ep_i, tz=timezone.utc).astimezone(CENTRAL_TZ)
            mins_c = dt_c.hour * 60 + dt_c.minute
            if 11 * 60 <= mins_c <= 14 * 60 + 20:
                # Crosses -2,500 at 12:00 CST (where synthetic chains.parquet is seeded): 11 * -240 + 4 * -10 = -2,680
                aggr_v = -240.0 if (11 * 60 + 50 <= mins_c <= 12 * 60 + 2) else -10.0
                live_cf_lines.append(
                    _json.dumps(
                        {
                            "date": d_str,
                            "bar_epoch": ep_i,
                            "close": float(r["close"]),
                            "vix": float(r["vix"]),
                            "vix1d": float(r["vix1d"]),
                            "sl_delta_ofi": aggr_v * 1.1,
                            "aggr_delta_ofi": aggr_v,
                            "sl_abs_delta_vol": 600.0,
                            "atm_net_qi": -0.10,
                            "atm_mp_edge_abs": 0.02,
                            "sl_contracts": 900.0,
                            "cob_contracts": 300.0,
                        }
                    )
                )
        (live_dir / f"SPX_{d_str}_crowded_flow.jsonl").write_text("\n".join(live_cf_lines) + "\n", encoding="utf-8")

        r_cf_sim = client.post(
            "/api/consolidated-alerts/simulate",
            json={"ticker": "SPX", "date": d_str, "strategies": ["CROWDED_FLOW"]},
        )
        assert r_cf_sim.status_code == 200
        sim_cf_alerts = r_cf_sim.json()["alerts"]
        assert len(sim_cf_alerts) == 1
        assert sim_cf_alerts[0]["strategy_id"] == "CROWDED_FLOW"
        assert sim_cf_alerts[0]["direction"] == "BULLISH"

        r_cf_bt = client.post(
            "/api/consolidated-alerts/backtest",
            json={"ticker": "SPX", "start_date": d_str, "end_date": d_str, "strategies": ["CROWDED_FLOW"]},
        )
        assert r_cf_bt.status_code == 200
        bt_cf_trades = r_cf_bt.json()["trades"]
        assert len(bt_cf_trades) == 1
        assert bt_cf_trades[0]["direction"] == "BULLISH"
        assert bt_cf_trades[0]["limit_pnl"] == sim_cf_alerts[0]["limit_pnl"]



