from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import polars as pl
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.ingestion import CandleStore
from app.live_alerts import CENTRAL_TZ, LiveAlertEngine, is_active_live_session
from app.main import create_app
from app.models import CandleBar, RawMarketSnapshot
from app.simulation import HistoricalBarSlice, HistoricalDayDataset
from app.strategy import BlackoutConfigLoader


class _DummyWebSocket:
    def __init__(self) -> None:
        self.accepted = False
        self.sent: list[dict[str, Any]] = []

    async def accept(self) -> None:
        self.accepted = True

    async def send_json(self, data: dict[str, Any]) -> None:
        self.sent.append(data)


def _make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "mock_mode": True,
        "mock_tick_interval_seconds": 0.3,
        "database_path": str(tmp_path / "live_alerts_test.db"),
        "discord_webhook_url": "",
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "long_otm_min_warmup_bars": 20,
        "long_otm_min_conviction_score": 70,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _build_bullish_chain(
    exp_str: str,
    spot: float,
    call_mid: float,
    put_mid: float = 5.0,
) -> pl.DataFrame:
    # Build negative-GEX puts below spot, high call wall at 6045, and liquid 25-35 delta call at 6005
    return pl.DataFrame(
        {
            "expiration": [exp_str] * 4,
            "strike": [5950.0, 5975.0, 6005.0, 6045.0],
            "right": ["P", "P", "C", "C"],
            "bid": [max(0.05, put_mid - 0.10), max(0.05, put_mid - 0.10), max(0.05, call_mid - 0.10), 0.90],
            "ask": [put_mid + 0.10, put_mid + 0.10, call_mid + 0.10, 1.00],
            "mid": [put_mid, put_mid, call_mid, 0.95],
            "delta": [-0.24, -0.32, 0.30, 0.12],
            "gamma": [-0.025, -0.020, 0.004, 0.008],
            "iv": [0.14, 0.14, 0.12, 0.12],
            "open_interest": [15000.0, 12000.0, 1200.0, 6000.0],
        }
    )


def test_is_active_live_session_cst_boundaries() -> None:
    # Monday Nov 23, 2026 in CST (UTC-6)
    pre_open = datetime(2026, 11, 23, 8, 29, 59, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    exact_open = datetime(2026, 11, 23, 8, 30, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    just_before_close = datetime(2026, 11, 23, 14, 59, 59, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    exact_close = datetime(2026, 11, 23, 15, 0, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    saturday = datetime(2026, 11, 28, 10, 30, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)

    assert is_active_live_session(pre_open) is False
    assert is_active_live_session(exact_open) is True
    assert is_active_live_session(just_before_close) is True
    assert is_active_live_session(exact_close) is False
    assert is_active_live_session(saturday) is False


def test_live_alert_engine_lifecycle_tp_cap_and_session_gates(tmp_path: Path) -> None:
    async def _run() -> None:
        settings = _make_settings(tmp_path, long_otm_entry_start_et="10:05")
        db = Database(settings.resolved_database_path)
        await db.init()
        blackouts = BlackoutConfigLoader(settings.resolved_blackouts_path)
        candle_store = CandleStore()
        engine = LiveAlertEngine(settings=settings, db=db, blackouts=blackouts, candle_store=candle_store)
        await engine.start()

        dummy_ws = _DummyWebSocket()
        await engine.ws_hub.connect(dummy_ws)  # type: ignore[arg-type]

        try:
            trade_date_str = "2026-11-23"  # Monday
            start_cst = datetime(2026, 11, 23, 9, 5, 0, tzinfo=CENTRAL_TZ)

            # 1. Mock source snapshots MUST be ignored completely
            mock_snap = RawMarketSnapshot(
                timestamp=start_cst.astimezone(timezone.utc),
                ticker="SPX",
                spot=5985.0,
                vix=16.5,
                vix1d=13.0,
                chain=_build_bullish_chain(trade_date_str, 5985.0, call_mid=4.0),
                source="MOCK",
            )
            await engine.process_snapshot(mock_snap, blackout_windows=[])
            assert await db.get_live_alerts(trade_date=trade_date_str) == []

            # 2. Outside CST active window (08:25 CST) must not create alerts
            early_cst = datetime(2026, 11, 23, 8, 25, 0, tzinfo=CENTRAL_TZ)
            await engine.process_snapshot(
                RawMarketSnapshot(
                    timestamp=early_cst.astimezone(timezone.utc),
                    ticker="SPX",
                    spot=5975.0,
                    vix=16.5,
                    vix1d=13.0,
                    chain=_build_bullish_chain(trade_date_str, 5975.0, call_mid=4.0),
                    source="THETADATA",
                ),
                blackout_windows=[],
                greeks_tier="all",
            )
            assert await db.get_live_alerts(trade_date=trade_date_str) == []

            # 3. Feed 25 warming 1m bars of steadily rising spot with realistic candle range (mom_atr ~ 1.8)
            for i in range(25):
                bar_cst = start_cst + timedelta(minutes=i)
                spot_px = 5980.0 + i * 0.65  # 5-bar momentum ~ 3.25
                candle_store._bars.setdefault("SPX", []).append(
                    {
                        "time": int(bar_cst.astimezone(timezone.utc).timestamp()) // 60 * 60,
                        "open": round(spot_px - 0.8, 2),
                        "high": round(spot_px + 1.0, 2),
                        "low": round(spot_px - 1.2, 2),
                        "close": round(spot_px, 2),
                    }
                )
                engine._live_candle_store._bars.setdefault("SPX", []).append(
                    candle_store._bars["SPX"][-1]
                )
                vix1d_px = 14.5 - i * 0.04   # falling VIX1D adds conviction points
                snap = RawMarketSnapshot(
                    timestamp=bar_cst.astimezone(timezone.utc),
                    ticker="SPX",
                    spot=spot_px,
                    vix=17.0,
                    vix1d=vix1d_px,
                    chain=_build_bullish_chain(trade_date_str, spot_px, call_mid=4.0),
                    source="THETADATA",
                )
                await engine.process_snapshot(snap, blackout_windows=[], greeks_tier="all")

            alerts = await db.get_live_alerts(trade_date=trade_date_str)
            assert len(alerts) == 1
            open_alert = alerts[0]
            assert open_alert.ticker == "SPX"
            assert open_alert.strategy == "LONG_CALL"
            assert open_alert.macro_regime in ("MEAN_REVERSION", "TREND_VOLATILE")
            assert "CALM_CONTANGO" in open_alert.sub_regime
            assert open_alert.entry_price == 4.00
            assert open_alert.take_profit == 6.00  # 4.00 * 1.50
            assert open_alert.status == "OPEN"
            assert open_alert.exit_price is None
            assert open_alert.profit_loss is None

            created_frames = [m for m in dummy_ws.sent if m.get("type") == "alert_created"]
            assert len(created_frames) == 1
            assert created_frames[0]["alert"]["exit_price"] is None
            assert created_frames[0]["alert"]["profit_loss"] is None

            # 4. Next ThetaData snapshot: option spikes to $7.20 (+80%), above TP $6.00 (+50%)
            # Option 1 must cap fill at take_profit = $6.00
            exit_cst = datetime.fromisoformat(open_alert.triggered_at.replace("Z", "+00:00")).astimezone(
                CENTRAL_TZ
            ) + timedelta(minutes=3)
            exit_snap = RawMarketSnapshot(
                timestamp=exit_cst.astimezone(timezone.utc),
                ticker="SPX",
                spot=6012.0,
                vix=17.0,
                vix1d=13.2,
                chain=_build_bullish_chain(trade_date_str, 6012.0, call_mid=7.20),
                source="THETADATA",
            )
            await engine.process_snapshot(exit_snap, blackout_windows=[], greeks_tier="all")

            closed_alerts = await db.get_live_alerts(trade_date=trade_date_str)
            assert len(closed_alerts) == 1
            closed = closed_alerts[0]
            assert closed.status == "CLOSED"
            assert closed.exit_reason == "TAKE_PROFIT"
            assert closed.exit_price == 6.00
            assert closed.profit_loss == 2.00
            assert closed.profit_loss_pct == 50.0
            assert closed.profit_loss_contract == 200.0
            assert closed.closed_at is not None

            updated_frames = [m for m in dummy_ws.sent if m.get("type") == "alert_updated"]
            assert len(updated_frames) == 1
            assert updated_frames[0]["alert"]["exit_price"] == 6.00
            assert updated_frames[0]["alert"]["profit_loss"] == 2.00
        finally:
            await engine.stop()
            await db.close()

    asyncio.run(_run())


def test_close_expired_session_alerts_at_3pm_cst(tmp_path: Path) -> None:
    async def _run() -> None:
        settings = _make_settings(tmp_path)
        db = Database(settings.resolved_database_path)
        await db.init()
        blackouts = BlackoutConfigLoader(settings.resolved_blackouts_path)
        engine = LiveAlertEngine(settings=settings, db=db, blackouts=blackouts, candle_store=CandleStore())

        open_row = await db.create_live_alert(
            trade_date="2026-11-23",
            triggered_at="2026-11-23T19:00:00Z",  # 13:00 CST
            ticker="SPY",
            strategy="LONG_PUT",
            contract="SPY 595 P",
            expiration="2026-11-23",
            strike=595.0,
            delta=-0.30,
            macro_regime="TREND_VOLATILE",
            sub_regime="NEG_GEX + CALM_CONTANGO",
            ticker_price_at_alert=598.40,
            entry_price=2.50,
            take_profit=3.75,
            stop_loss=1.63,
        )
        await engine.start()
        try:
            # Update simulated last mark to 2.95 before EOD
            engine._open_meta[open_row.id]["last_mark"] = 2.95
            engine._open_meta[open_row.id]["last_spot"] = 597.10

            eod_utc = datetime(2026, 11, 23, 15, 0, 5, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
            closed_list = await engine.close_expired_session_alerts(eod_utc)
            assert len(closed_list) == 1
            closed = closed_list[0]
            assert closed.status == "CLOSED"
            assert closed.exit_reason == "EOD_CLOSE"
            assert closed.exit_price == 2.95
            assert closed.profit_loss == 0.45
            assert closed.profit_loss_pct == 18.0
        finally:
            await engine.stop()
            await db.close()

    asyncio.run(_run())


def test_live_alerts_rest_and_websocket_endpoints(tmp_path: Path) -> None:
    async def _seed_history(db_path: Path) -> None:
        db = Database(db_path)
        await db.init()
        await db.create_live_alert(
            trade_date="2026-11-20",
            triggered_at="2026-11-20T16:15:00Z",
            ticker="SPX",
            strategy="LONG_CALL",
            contract="SPX 6010 C",
            expiration="2026-11-20",
            strike=6010.0,
            delta=0.29,
            macro_regime="TREND_VOLATILE",
            sub_regime="NEG_GEX + CALM_CONTANGO",
            ticker_price_at_alert=5990.0,
            entry_price=4.0,
            take_profit=6.0,
            stop_loss=2.6,
        )
        today_cst = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        await db.create_live_alert(
            trade_date=today_cst,
            triggered_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            ticker="SPY",
            strategy="LONG_PUT",
            contract="SPY 595 P",
            expiration=today_cst,
            strike=595.0,
            delta=-0.30,
            macro_regime="MEAN_REVERSION",
            sub_regime="POS_GEX + CALM_CONTANGO",
            ticker_price_at_alert=598.2,
            entry_price=2.2,
            take_profit=3.3,
            stop_loss=1.43,
        )
        await db.close()

    settings = _make_settings(tmp_path)
    asyncio.run(_seed_history(settings.resolved_database_path))

    app = create_app(settings)
    with TestClient(app) as client:
        # 1. Default GET /api/live-alerts loads today CST & available dates
        res_today = client.get("/api/live-alerts")
        assert res_today.status_code == 200
        body_today = res_today.json()
        assert body_today["status"]["feed_mode"] == "MOCK_STANDBY"
        assert body_today["status"]["session_window"] == "08:30 AM – 03:00 PM CST"
        assert "2026-11-20" in body_today["available_dates"]
        assert len(body_today["alerts"]) == 1
        assert body_today["alerts"][0]["ticker"] == "SPY"
        assert body_today["alerts"][0]["exit_price"] is None
        assert body_today["alerts"][0]["profit_loss"] is None

        # 2. Historical date filter + ticker filter
        res_hist = client.get("/api/live-alerts?date=2026-11-20&ticker=SPX")
        assert res_hist.status_code == 200
        hist = res_hist.json()
        assert hist["session_date"] == "2026-11-20"
        assert len(hist["alerts"]) == 1
        assert hist["alerts"][0]["ticker"] == "SPX"

        # 3. WS /ws/live-alerts sends immediate snapshot
        with client.websocket_connect("/ws/live-alerts") as ws:
            snap_msg = ws.receive_json()
        assert snap_msg["type"] == "snapshot"
        assert len(snap_msg["alerts"]) == 1
        assert snap_msg["alerts"][0]["ticker"] == "SPY"

        # 4. Toggle on-demand feed off cleanly (never invokes live network while off; stop is immediate)
        res_off = client.post("/api/live-alerts/feed", json={"enabled": False})
        assert res_off.status_code == 200
        assert res_off.json()["feed_active"] is False


class _FakeSimulatedLiveAlertsLoader:
    """Deterministic historical dataset loader for Simulated Live Alerts tests."""

    def __init__(self, trade_date_str: str = "2026-11-23") -> None:
        self._trade_date_str = trade_date_str

    async def load_day(self, ticker: str, date_str: str, interval: str) -> HistoricalDayDataset:
        from datetime import date as date_cls

        sim_date = date_cls.fromisoformat(date_str)
        start_cst = datetime(sim_date.year, sim_date.month, sim_date.day, 9, 5, 0, tzinfo=CENTRAL_TZ)
        bars: list[HistoricalBarSlice] = []
        for i in range(30):
            bar_utc = (start_cst + timedelta(minutes=i)).astimezone(timezone.utc)
            spot_px = round(5980.0 + i * 0.65, 2)
            vix1d_px = round(14.5 - i * 0.04, 2)
            call_mid = 7.20 if i >= 26 else 4.00
            chain = _build_bullish_chain(date_str, spot_px, call_mid=call_mid)
            epoch = int(bar_utc.timestamp())
            bars.append(
                HistoricalBarSlice(
                    timestamp_utc=bar_utc,
                    candle=CandleBar(
                        time=epoch,
                        open=round(spot_px - 0.8, 2),
                        high=round(spot_px + 1.0, 2),
                        low=round(spot_px - 1.2, 2),
                        close=spot_px,
                    ),
                    spot=spot_px,
                    vix=17.0,
                    vix1d=vix1d_px,
                    chain=chain,
                )
            )
        return HistoricalDayDataset(
            ticker=ticker.upper(),
            sim_date=sim_date,
            interval="1m",
            bars=bars,
        )


def test_simulated_live_alerts_replay_progression_and_isolation(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    fake_loader = _FakeSimulatedLiveAlertsLoader()
    app = create_app(settings, sim_loader=fake_loader)  # type: ignore[arg-type]

    with TestClient(app) as client:
        start_res = client.post(
            "/api/simulated-live-alerts/start",
            json={"ticker": "SPX", "date": "2026-11-23", "speed": "60x"},
        )
        assert start_res.status_code == 200
        start_body = start_res.json()
        session_id = start_body["session_id"]
        assert start_body["ticker"] == "SPX"
        assert start_body["sim_date"] == "2026-11-23"
        assert start_body["speed"] == "60x"
        assert start_body["total_bars"] == 30

        frames: list[dict[str, Any]] = []
        with client.websocket_connect(f"/ws/simulated-live-alerts/{session_id}") as ws:
            for _ in range(80):
                frame = ws.receive_json()
                frames.append(frame)
                if frame["status"] == "COMPLETED":
                    break

        assert frames[-1]["status"] == "COMPLETED"
        assert frames[-1]["bar_index"] == 30

        created_frames = [f for f in frames if f["event_type"] == "alert_created"]
        updated_frames = [f for f in frames if f["event_type"] == "alert_updated"]
        assert len(created_frames) == 1
        assert len(updated_frames) == 1

        # When triggered, Exit Price and Profit / Loss are None while status is OPEN
        opened_alert = created_frames[0]["alerts"][0]
        assert opened_alert["status"] == "OPEN"
        assert opened_alert["exit_price"] is None
        assert opened_alert["profit_loss"] is None
        assert opened_alert["macro_regime"] in ("MEAN_REVERSION", "TREND_VOLATILE")
        assert "CALM_CONTANGO" in opened_alert["sub_regime"]

        # When TP exits (+80% mark spike capped at +50% Option 1 limit fill), Exit Price & P/L populate
        closed_alert = updated_frames[0]["alerts"][0]
        assert closed_alert["status"] == "CLOSED"
        assert closed_alert["exit_reason"] == "TAKE_PROFIT"
        assert closed_alert["exit_price"] == 6.00
        assert closed_alert["profit_loss"] == 2.00
        assert closed_alert["profit_loss_pct"] == 50.0
        assert closed_alert["profit_loss_contract"] == 200.0

        # Strictly isolated: live_alert_trades SQLite must remain untouched
        live_res = client.get("/api/live-alerts?date=2026-11-23")
        assert live_res.status_code == 200
        assert live_res.json()["alerts"] == []

        # Control endpoint: Reset with new speed 15x
        ctrl_res = client.post(
            f"/api/simulated-live-alerts/{session_id}/control",
            json={"action": "reset", "speed": "15x"},
        )
        assert ctrl_res.status_code == 200
        assert ctrl_res.json()["speed"] == "15x"
