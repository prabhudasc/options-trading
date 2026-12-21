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
        "live_ticks_dir": str(tmp_path / "live_ticks"),
        "discord_webhook_url": "",
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "long_otm_require_level_conquest": False,
        "long_otm_default_regime_mode": "POS_GEX_ONLY",
        "long_otm_max_twap_em_ratio": 0.25,
        "long_otm_max_daily_trades": 6,
        "long_otm_stop_loss_multiplier": 0.70,
        "long_otm_panic_stop_loss_multiplier": 0.70,
        "long_otm_trailing_arm_multiplier": 1.45,
        "long_otm_trailing_floor_multiplier": 1.20,
        "long_otm_trailing_pullback_pct": 0.20,
        "long_otm_trailing_stage2_arm_multiplier": 0.0,
        "long_otm_time_stop_minutes": 30,
        "long_otm_min_warmup_bars": 20,
        "long_otm_min_conviction_score": 70,
        "live_alert_strategy_mode": "LONG_OTM",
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
        settings = _make_settings(
            tmp_path, long_otm_entry_start_et="10:05", long_otm_take_profit_multiplier=1.50
        )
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

            # 2b. Disallowed tickers (e.g. SPY) must be excluded from Live Alerts
            await engine.process_snapshot(
                RawMarketSnapshot(
                    timestamp=start_cst.astimezone(timezone.utc),
                    ticker="SPY",
                    spot=598.5,
                    vix=16.5,
                    vix1d=13.0,
                    chain=_build_bullish_chain(trade_date_str, 598.5, call_mid=4.0),
                    source="THETADATA",
                ),
                blackout_windows=[],
                greeks_tier="all",
            )
            assert "SPY" not in engine.get_status().tickers
            assert engine.get_status().monitored_tickers == ["SPX"]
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

            # 4. Next completed 1m close after warmup loop: option spikes to $7.20 (+80%), above TP $6.00 (+50%)
            # Option 1 must cap fill at take_profit = $6.00
            exit_cst = datetime.fromisoformat(open_alert.triggered_at.replace("Z", "+00:00")).astimezone(
                CENTRAL_TZ
            ) + timedelta(minutes=5)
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
            ticker="SPX",
            strategy="LONG_PUT",
            contract="SPX 5950 P",
            expiration="2026-11-23",
            strike=5950.0,
            delta=-0.30,
            macro_regime="TREND_VOLATILE",
            sub_regime="NEG_GEX + CALM_CONTANGO",
            ticker_price_at_alert=5984.0,
            entry_price=2.50,
            take_profit=3.75,
            stop_loss=1.63,
        )
        await engine.start()
        try:
            # Update simulated last mark to 2.95 before EOD
            engine._open_meta[open_row.id]["last_mark"] = 2.95
            engine._open_meta[open_row.id]["last_spot"] = 5971.0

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
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        await db.create_live_alert(
            trade_date=today_cst,
            triggered_at=now_iso,
            ticker="SPX",
            strategy="LONG_PUT",
            contract="SPX 5950 P",
            expiration=today_cst,
            strike=5950.0,
            delta=-0.30,
            macro_regime="MEAN_REVERSION",
            sub_regime="POS_GEX + CALM_CONTANGO",
            ticker_price_at_alert=5982.0,
            entry_price=3.6,
            take_profit=5.4,
            stop_loss=2.34,
        )
        # Seed a SPY row as well to ensure Live Alerts excludes SPY from REST and WS outputs
        await db.create_live_alert(
            trade_date=today_cst,
            triggered_at=now_iso,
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
        # 1. Default GET /api/live-alerts loads today CST & excludes SPY
        res_today = client.get("/api/live-alerts")
        assert res_today.status_code == 200
        body_today = res_today.json()
        assert body_today["status"]["feed_mode"] == "MOCK_STANDBY"
        assert body_today["status"]["monitored_tickers"] == ["SPX"]
        assert body_today["status"]["session_window"] == "08:30 AM – 03:00 PM CST"
        assert "2026-11-20" in body_today["available_dates"]
        assert len(body_today["alerts"]) == 1
        assert body_today["alerts"][0]["ticker"] == "SPX"
        assert body_today["alerts"][0]["exit_price"] is None
        assert body_today["alerts"][0]["profit_loss"] is None

        # 2. Historical date filter + ticker filter
        res_hist = client.get("/api/live-alerts?date=2026-11-20&ticker=SPX")
        assert res_hist.status_code == 200
        hist = res_hist.json()
        assert hist["session_date"] == "2026-11-20"
        assert len(hist["alerts"]) == 1
        assert hist["alerts"][0]["ticker"] == "SPX"

        # 3. WS /ws/live-alerts sends immediate snapshot excluding SPY
        with client.websocket_connect("/ws/live-alerts") as ws:
            snap_msg = ws.receive_json()
        assert snap_msg["type"] == "snapshot"
        assert len(snap_msg["alerts"]) == 1
        assert snap_msg["alerts"][0]["ticker"] == "SPX"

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
    settings = _make_settings(tmp_path, long_otm_take_profit_multiplier=1.50)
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


class _Fake5sLiveParityLoader:
    """5-second sub-minute dataset testing mid-minute entry (:25) and mid-minute TP (:30)."""

    async def load_day(self, ticker: str, date_str: str, interval: str) -> HistoricalDayDataset:
        from datetime import date as date_cls

        sim_date = date_cls.fromisoformat(date_str)
        start_cst = datetime(sim_date.year, sim_date.month, sim_date.day, 9, 5, 0, tzinfo=CENTRAL_TZ)
        bars: list[HistoricalBarSlice] = []
        # 22 minutes at 5s intervals (264 ticks): first 20 mins warm up CandleStore & tracker
        total_ticks = 22 * 12
        for i in range(total_ticks):
            bar_utc = (start_cst + timedelta(seconds=i * 5)).astimezone(timezone.utc)
            minute_idx = i // 12
            sec_in_min = (i % 12) * 5
            if minute_idx <= 14:
                # Alternating swings during warmup keep 1-tick ATR14 ~ 2.0
                base_px = round(5980.0 + (minute_idx // 2) * 0.80 + (3.00 if minute_idx % 2 == 1 else 0.0), 2)
            elif minute_idx <= 20:
                # Smooth +0.60/min ramp into minute 20 -> mom ~ +3.00, ATR ~ 1.7 -> ~1.76 ATR
                base_px = round(5985.60 + (minute_idx - 14) * 0.60, 2)
            else:
                base_px = 5989.60
            if minute_idx == 20:
                # 09:25 CST: minute-open passes EMA/momentum, liquidity clears mid-minute at :25
                spot_px = round(base_px + (0.20 if sec_in_min >= 25 else 0.0), 2)
            else:
                spot_px = base_px
            vix1d_px = round(14.5 - minute_idx * 0.04, 2)
            call_mid = 7.20 if (minute_idx == 21 and sec_in_min == 30) else 4.00
            chain = _build_bullish_chain(date_str, spot_px, call_mid=call_mid)
            if (minute_idx == 19) or (minute_idx == 20 and sec_in_min < 25):
                # Widen 6005 C spread prior to 09:25:25 CST so entry must trigger mid-minute at :25Z
                chain = chain.with_columns(
                    pl.when((pl.col("strike") == 6005.0) & (pl.col("right") == "C"))
                    .then(3.20)
                    .otherwise(pl.col("bid"))
                    .alias("bid"),
                    pl.when((pl.col("strike") == 6005.0) & (pl.col("right") == "C"))
                    .then(4.80)
                    .otherwise(pl.col("ask"))
                    .alias("ask"),
                )
            epoch = int(bar_utc.timestamp())
            bars.append(
                HistoricalBarSlice(
                    timestamp_utc=bar_utc,
                    candle=CandleBar(time=epoch, open=spot_px, high=spot_px, low=spot_px, close=spot_px),
                    spot=spot_px,
                    vix=17.0,
                    vix1d=vix1d_px,
                    chain=chain,
                )
            )
        return HistoricalDayDataset(
            ticker=ticker.upper(),
            sim_date=sim_date,
            interval="5s",
            bars=bars,
        )


def test_simulated_live_alerts_5s_live_parity_intrabar_tp_and_mid_minute_entry(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, long_otm_take_profit_multiplier=1.50)
    app = create_app(settings, sim_loader=_Fake5sLiveParityLoader())  # type: ignore[arg-type]

    with TestClient(app) as client:
        start_res = client.post(
            "/api/simulated-live-alerts/start",
            json={"ticker": "SPX", "date": "2026-11-23", "speed": "60x", "resolution": "5s"},
        )
        assert start_res.status_code == 200
        start_body = start_res.json()
        session_id = start_body["session_id"]
        assert start_body["resolution"] == "5s"
        assert start_body["total_bars"] == 264

        frames: list[dict[str, Any]] = []
        with client.websocket_connect(f"/ws/simulated-live-alerts/{session_id}") as ws:
            for _ in range(300):
                frame = ws.receive_json()
                frames.append(frame)
                if frame["status"] == "COMPLETED":
                    break

        assert frames[-1]["status"] == "COMPLETED"
        assert frames[-1]["resolution"] == "5s"
        assert frames[-1]["bar_index"] == 264

        created_frames = [f for f in frames if f["event_type"] == "alert_created"]
        updated_frames = [f for f in frames if f["event_type"] == "alert_updated"]
        assert len(created_frames) == 1
        assert len(updated_frames) == 1

        opened_alert = created_frames[0]["alerts"][0]
        assert opened_alert["triggered_at"].endswith(":25Z")
        assert created_frames[0]["telemetry"]["warmup_bars"] == 21

        # Intrabar +80% spike at :30Z (capped at +50% Option 1 TP = $6.00) must close at :30Z
        closed_alert = updated_frames[0]["alerts"][0]
        assert closed_alert["status"] == "CLOSED"
        assert closed_alert["exit_reason"] == "TAKE_PROFIT"
        assert closed_alert["closed_at"].endswith(":30Z")
        assert closed_alert["exit_price"] == 6.00
        assert closed_alert["profit_loss"] == 2.00

        # Reset must clear sub-minute CandleStore & bar_minute tracker cleanly
        ctrl_res = client.post(
            f"/api/simulated-live-alerts/{session_id}/control",
            json={"action": "reset"},
        )
        assert ctrl_res.status_code == 200
        replay_sess = app.state.runtime.simulation.get_live_alert_session(session_id)
        assert replay_sess is not None
        assert replay_sess.resolution == "5s"


class _Fake5sWithRealQuotesLoader:
    """5s loader whose base 1m chain stays below TP while real 5s quotes + OHLC low hit +50% TP."""

    async def load_day(self, ticker: str, date_str: str, interval: str) -> HistoricalDayDataset:
        from datetime import date as date_cls

        sim_date = date_cls.fromisoformat(date_str)
        start_cst = datetime(sim_date.year, sim_date.month, sim_date.day, 9, 5, 0, tzinfo=CENTRAL_TZ)
        bars: list[HistoricalBarSlice] = []
        total_ticks = 22 * 12
        for i in range(total_ticks):
            bar_utc = (start_cst + timedelta(seconds=i * 5)).astimezone(timezone.utc)
            minute_idx = i // 12
            sec_in_min = (i % 12) * 5
            if minute_idx <= 14:
                base_px = round(5980.0 + (minute_idx // 2) * 0.80 + (3.00 if minute_idx % 2 == 1 else 0.0), 2)
            elif minute_idx <= 20:
                base_px = round(5985.60 + (minute_idx - 14) * 0.60, 2)
            else:
                base_px = 5989.60
            spot_px = round(base_px + (0.20 if minute_idx == 20 and sec_in_min >= 25 else 0.0), 2)
            # Intrabar high spike at minute 21 :30 (+6.0 pts high while open stays flat)
            high_px = round(spot_px + (6.0 if (minute_idx == 21 and sec_in_min == 30) else 0.0), 2)
            vix1d_px = round(14.5 - minute_idx * 0.04, 2)
            chain = _build_bullish_chain(date_str, spot_px, call_mid=4.00)
            epoch = int(bar_utc.timestamp())
            bars.append(
                HistoricalBarSlice(
                    timestamp_utc=bar_utc,
                    candle=CandleBar(time=epoch, open=spot_px, high=high_px, low=spot_px, close=spot_px),
                    spot=spot_px,
                    vix=17.0,
                    vix1d=vix1d_px,
                    chain=chain,
                )
            )
        return HistoricalDayDataset(ticker=ticker.upper(), sim_date=sim_date, interval="5s", bars=bars)

    async def load_contract_quotes_5s(
        self, ticker: str, sim_date: Any, expiration: str, strike: float, right: str
    ) -> dict[int, float]:
        start_cst = datetime(sim_date.year, sim_date.month, sim_date.day, 9, 5, 0, tzinfo=CENTRAL_TZ)
        # Real 5s quote at minute 21 :30 jumps to $5.60 (still < $6.00 TP on open alone),
        # and combined with 5s candle.high (+6.0 pts * delta 0.30 = +1.80) reaches $7.40 >= $6.00 TP!
        spike_utc = (start_cst + timedelta(minutes=21, seconds=30)).astimezone(timezone.utc)
        return {int(spike_utc.timestamp()): 5.60}


def test_simulated_live_alerts_5s_real_contract_quotes_and_intrabar_high_tp(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, long_otm_take_profit_multiplier=1.50)
    app = create_app(settings, sim_loader=_Fake5sWithRealQuotesLoader())  # type: ignore[arg-type]

    with TestClient(app) as client:
        start_res = client.post(
            "/api/simulated-live-alerts/start",
            json={"ticker": "SPX", "date": "2026-11-23", "speed": "60x", "resolution": "5s"},
        )
        assert start_res.status_code == 200
        start_body = start_res.json()
        assert start_body["data_source"] == "HISTORICAL"
        session_id = start_body["session_id"]

        frames: list[dict[str, Any]] = []
        with client.websocket_connect(f"/ws/simulated-live-alerts/{session_id}") as ws:
            for _ in range(320):
                frame = ws.receive_json()
                frames.append(frame)
                if frame["status"] == "COMPLETED":
                    break

        updated_frames = [f for f in frames if f["event_type"] == "alert_updated"]
        assert len(updated_frames) == 1
        closed = updated_frames[0]["alerts"][0]
        assert closed["exit_reason"] == "TAKE_PROFIT"
        assert closed["closed_at"].endswith(":30Z")
        assert closed["exit_price"] == 6.00
        assert closed["exit_spot"] == 5995.60


def test_live_tick_recorder_and_exact_recorded_live_replay(tmp_path: Path) -> None:
    async def _seed_live() -> dict[str, Any]:
        settings = _make_settings(
            tmp_path,
            live_alert_tickers="SPX",
            long_otm_entry_start_et="10:05",
            live_alert_execution_mode="LIVE_5S",
            live_ticks_dir=str(tmp_path / "live_ticks"),
        )
        db = Database(settings.resolved_database_path)
        await db.init()
        blackouts = BlackoutConfigLoader(settings.resolved_blackouts_path)
        engine = LiveAlertEngine(
            settings=settings, db=db, blackouts=blackouts, candle_store=CandleStore()
        )
        await engine.start()
        try:
            start_cst = datetime(2026, 11, 23, 9, 5, 0, tzinfo=CENTRAL_TZ)
            # Run 25 minutes + TP exit ticks with realistic warmup ATR (~1.7)
            for i in range(28):
                ts_utc = (start_cst + timedelta(minutes=i)).astimezone(timezone.utc)
                if i <= 14:
                    spot_px = round(5980.0 + (i // 2) * 0.80 + (3.00 if i % 2 == 1 else 0.0), 2)
                else:
                    spot_px = round(5985.60 + (i - 14) * 0.60, 2)
                vix1d_px = round(14.5 - i * 0.04, 2)
                # Bar 26 spikes +80% ($7.20, arms +45% C6-SL30 trail @ $5.76); bar 27 pulls back to $5.60 -> TRAILING_STOP
                call_mid = 7.20 if i == 26 else (5.60 if i >= 27 else 4.00)
                snap = RawMarketSnapshot(
                    ticker="SPX",
                    timestamp=ts_utc,
                    spot=spot_px,
                    vix=17.0,
                    vix1d=vix1d_px,
                    chain=_build_bullish_chain("2026-11-23", spot_px, call_mid=call_mid),
                    source="THETADATA",
                )
                await engine.process_snapshot(snap)
            rows = await db.get_live_alerts(trade_date="2026-11-23")
            assert len(rows) == 1
            return rows[0].model_dump()
        finally:
            await engine.stop()
            await db.close()

    live_alert = asyncio.run(_seed_live())

    ticks_file = tmp_path / "live_ticks" / "SPX_2026-11-23_ticks.jsonl"
    chains_file = tmp_path / "live_ticks" / "SPX_2026-11-23_chains.jsonl"
    assert ticks_file.exists() and ticks_file.stat().st_size > 0
    assert chains_file.exists() and chains_file.stat().st_size > 0

    # Even with an empty/failing historical loader, SimulationManager replays recorded live ticks identically
    settings = _make_settings(
        tmp_path,
        live_alert_tickers="SPX",
        long_otm_entry_start_et="10:05",
        live_ticks_dir=str(tmp_path / "live_ticks"),
    )
    app = create_app(settings, sim_loader=_FakeSimulatedLiveAlertsLoader())  # type: ignore[arg-type]
    with TestClient(app) as client:
        res = client.post(
            "/api/simulated-live-alerts/start",
            json={"ticker": "SPX", "date": "2026-11-23", "speed": "60x", "resolution": "5s"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["data_source"] == "RECORDED_LIVE"
        assert body["total_bars"] == 28
        sid = body["session_id"]

        frames: list[dict[str, Any]] = []
        with client.websocket_connect(f"/ws/simulated-live-alerts/{sid}") as ws:
            for _ in range(60):
                frame = ws.receive_json()
                frames.append(frame)
                if frame["status"] == "COMPLETED":
                    break

        assert frames[-1]["status"] == "COMPLETED"
        assert frames[-1]["data_source"] == "RECORDED_LIVE"
        sim_alerts = frames[-1]["alerts"]
        assert len(sim_alerts) == 1
        sim_alert = sim_alerts[0]
        assert sim_alert["triggered_at"] == live_alert["triggered_at"]
        assert sim_alert["closed_at"] == live_alert["closed_at"]
        assert sim_alert["contract"] == live_alert["contract"]
        assert sim_alert["entry_price"] == live_alert["entry_price"]
        assert sim_alert["exit_price"] == live_alert["exit_price"]
        assert sim_alert["exit_reason"] == live_alert["exit_reason"]
        assert sim_alert["profit_loss"] == live_alert["profit_loss"]


def test_live_alerts_history_endpoints_and_db_index(tmp_path: Path) -> None:
    db_path = tmp_path / "live_history_test.db"

    async def _seed_history() -> None:
        db = Database(db_path)
        await db.init()
        try:
            conn = db._require_conn()
            cur = await conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'idx_live_alert_trades_date_ticker'"
            )
            idx_row = await cur.fetchone()
            assert idx_row is not None

            # Seed Nov 30 SPX (closed win) + SPY (closed loss) and Nov 28 SPX
            spx_row = await db.create_live_alert(
                trade_date="2026-11-30",
                triggered_at="2026-11-30T15:10:00Z",
                ticker="SPX",
                strategy="LONG_CALL",
                contract="SPX 6010 C",
                expiration="2026-11-30",
                strike=6010.0,
                delta=0.31,
                macro_regime="TREND_VOLATILE",
                sub_regime="NEG_GEX + CALM_CONTANGO",
                ticker_price_at_alert=6001.25,
                entry_price=4.0,
                take_profit=6.0,
                stop_loss=2.6,
                conviction_score=84,
                signal_reasons=["EMA9/21/50", "Mom +1.5ATR"],
                panic_mode=False,
            )
            await db.close_live_alert(
                spx_row.id,
                exit_price=6.0,
                exit_spot=6014.5,
                profit_loss=2.0,
                profit_loss_pct=50.0,
                profit_loss_contract=200.0,
                exit_reason="TAKE_PROFIT",
                closed_at="2026-11-30T15:24:00Z",
            )

            spy_row = await db.create_live_alert(
                trade_date="2026-11-30",
                triggered_at="2026-11-30T15:30:00Z",
                ticker="SPY",
                strategy="LONG_PUT",
                contract="SPY 598 P",
                expiration="2026-11-30",
                strike=598.0,
                delta=-0.29,
                macro_regime="TREND_VOLATILE",
                sub_regime="NEG_GEX + CALM_CONTANGO",
                ticker_price_at_alert=600.1,
                entry_price=1.5,
                take_profit=2.25,
                stop_loss=0.98,
                conviction_score=76,
                signal_reasons=["Breakdown"],
                panic_mode=False,
            )
            await db.close_live_alert(
                spy_row.id,
                exit_price=0.98,
                exit_spot=601.2,
                profit_loss=-0.52,
                profit_loss_pct=-34.7,
                profit_loss_contract=-52.0,
                exit_reason="STOP_LOSS",
                closed_at="2026-11-30T15:40:00Z",
            )

            await db.create_live_alert(
                trade_date="2026-11-28",
                triggered_at="2026-11-28T15:05:00Z",
                ticker="SPX",
                strategy="LONG_CALL",
                contract="SPX 5990 C",
                expiration="2026-11-28",
                strike=5990.0,
                delta=0.28,
                macro_regime="MEAN_REVERSION",
                sub_regime="POS_GEX + CALM_CONTANGO",
                ticker_price_at_alert=5980.0,
                entry_price=3.5,
                take_profit=5.25,
                stop_loss=2.28,
                conviction_score=78,
                signal_reasons=["Rebound"],
                panic_mode=False,
            )
        finally:
            await db.close()

    asyncio.run(_seed_history())

    settings = _make_settings(
        tmp_path,
        database_path=str(db_path),
        live_alert_tickers="SPX",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        dates_res = client.get("/api/live-alerts/history/dates")
        assert dates_res.status_code == 200
        dates_body = dates_res.json()
        assert dates_body["latest_date"] == "2026-11-30"
        assert dates_body["available_dates"] == ["2026-11-30", "2026-11-28"]

        spx_res = client.get("/api/live-alerts/history?date=2026-11-30&ticker=SPX")
        assert spx_res.status_code == 200
        spx_body = spx_res.json()
        assert spx_body["session_date"] == "2026-11-30"
        assert spx_body["ticker"] == "SPX"
        assert spx_body["summary"]["total_alerts"] == 1
        assert spx_body["summary"]["wins"] == 1
        assert spx_body["summary"]["net_pnl_contract"] == 200.0
        assert spx_body["alerts"][0]["contract"] == "SPX 6010 C"
        assert spx_body["alerts"][0]["exit_spot"] == 6014.5

        # Historical SPY rows remain queryable even when live_alert_tickers='SPX'
        spy_res = client.get("/api/live-alerts/history?date=2026-11-30&ticker=SPY")
        assert spy_res.status_code == 200
        spy_body = spy_res.json()
        assert spy_body["ticker"] == "SPY"
        assert spy_body["summary"]["total_alerts"] == 1
        assert spy_body["summary"]["losses"] == 1
        assert spy_body["summary"]["net_pnl_contract"] == -52.0
        assert spy_body["alerts"][0]["contract"] == "SPY 598 P"

        # Empty date returns empty list and zeroed summary
        empty_res = client.get("/api/live-alerts/history?date=2026-11-25&ticker=SPX")
        assert empty_res.status_code == 200
        empty_body = empty_res.json()
        assert empty_body["alerts"] == []
        assert empty_body["summary"]["total_alerts"] == 0

        # Malformed date returns HTTP 400
        bad_res = client.get("/api/live-alerts/history?date=2026-11-30T00:00:00&ticker=SPX")
        assert bad_res.status_code == 400


def test_live_alert_execution_modes_hybrid_pure1m_and_api_toggle(tmp_path: Path) -> None:
    async def _run() -> None:
        settings = _make_settings(
            tmp_path,
            long_otm_entry_start_et="10:05",
            long_otm_cooldown_tp_minutes=5,
            long_otm_take_profit_multiplier=1.50,
        )
        db = Database(settings.resolved_database_path)
        await db.init()
        blackouts = BlackoutConfigLoader(settings.resolved_blackouts_path)
        engine = LiveAlertEngine(
            settings=settings, db=db, blackouts=blackouts, candle_store=CandleStore()
        )
        await engine.start()
        try:
            assert engine.execution_mode == "HYBRID"
            assert engine.get_status().execution_mode == "HYBRID"

            trade_date_str = "2026-11-23"  # Monday
            start_cst = datetime(2026, 11, 23, 9, 5, 0, tzinfo=CENTRAL_TZ)

            # Seed 20 warmup minutes using non-trending flat oscillation (no entry yet)
            for i in range(21):
                for sec in (0, 30):
                    ts = (start_cst + timedelta(minutes=i, seconds=sec)).astimezone(timezone.utc)
                    spot_px = 5980.0 + (2.0 if i % 2 == 1 else 0.0) + (0.2 if sec else 0.0)
                    await engine.process_snapshot(
                        RawMarketSnapshot(
                            timestamp=ts,
                            ticker="SPX",
                            spot=spot_px,
                            vix=17.0,
                            vix1d=14.2,
                            chain=_build_bullish_chain(trade_date_str, spot_px, call_mid=4.0),
                            source="THETADATA",
                        ),
                        blackout_windows=[],
                        greeks_tier="all",
                    )
            assert await db.get_live_alerts(trade_date=trade_date_str) == []

            # Feed a strong bullish rally inside minute 21 (9:26 CST): must NOT fire mid-minute in HYBRID!
            for sec, spot_px in ((0, 5982.0), (15, 5983.5), (45, 5984.6)):
                ts = (start_cst + timedelta(minutes=21, seconds=sec)).astimezone(timezone.utc)
                await engine.process_snapshot(
                    RawMarketSnapshot(
                        timestamp=ts,
                        ticker="SPX",
                        spot=spot_px,
                        vix=17.0,
                        vix1d=13.5,
                        chain=_build_bullish_chain(trade_date_str, spot_px, call_mid=4.0),
                        source="THETADATA",
                    ),
                    blackout_windows=[],
                    greeks_tier="all",
                )
            assert await db.get_live_alerts(trade_date=trade_date_str) == []

            # Rollover tick into minute 22 closes minute 21 -> HYBRID entry triggers immediately!
            ts_open = (start_cst + timedelta(minutes=22, seconds=0)).astimezone(timezone.utc)
            await engine.process_snapshot(
                RawMarketSnapshot(
                    timestamp=ts_open,
                    ticker="SPX",
                    spot=5987.0,
                    vix=17.0,
                    vix1d=13.4,
                    chain=_build_bullish_chain(trade_date_str, 5987.0, call_mid=4.0),
                    source="THETADATA",
                ),
                blackout_windows=[],
                greeks_tier="all",
            )
            alerts = await db.get_live_alerts(trade_date=trade_date_str)
            assert len(alerts) == 1
            assert alerts[0].status == "OPEN"

            # Intra-minute +15s TP spike must exit immediately in HYBRID (capped at $6.00 TP)
            ts_tp = ts_open + timedelta(seconds=15)
            await engine.process_snapshot(
                RawMarketSnapshot(
                    timestamp=ts_tp,
                    ticker="SPX",
                    spot=5995.0,
                    vix=17.0,
                    vix1d=13.3,
                    chain=_build_bullish_chain(trade_date_str, 5995.0, call_mid=7.10),
                    source="THETADATA",
                ),
                blackout_windows=[],
                greeks_tier="all",
            )
            alerts = await db.get_live_alerts(trade_date=trade_date_str)
            assert alerts[0].status == "CLOSED"
            assert alerts[0].exit_reason == "TAKE_PROFIT"
            assert alerts[0].exit_price == 6.00

            # Switch to PURE_1M -> preserves counts & warmup, ignores mid-minute SL dip that recovers
            status_pure = await engine.set_execution_mode("PURE_1M")
            assert status_pure.execution_mode == "PURE_1M"

            # Advance past 5m win cooldown (expired at min 27 + 15s) cleanly above 5995.0 into minute 28 close
            for m in range(23, 29):
                for sec in (0, 30):
                    ts = (start_cst + timedelta(minutes=m, seconds=sec)).astimezone(timezone.utc)
                    spot_px = 5995.2 + (m - 23) * 0.8 + (0.5 if sec else 0.0)
                    await engine.process_snapshot(
                        RawMarketSnapshot(
                            timestamp=ts,
                            ticker="SPX",
                            spot=spot_px,
                            vix=17.0,
                            vix1d=13.2 - (m - 23) * 0.05,
                            chain=_build_bullish_chain(trade_date_str, spot_px, call_mid=4.0),
                            source="THETADATA",
                        ),
                        blackout_windows=[],
                        greeks_tier="all",
                    )
            alerts = sorted(await db.get_live_alerts(trade_date=trade_date_str), key=lambda a: a.id)
            assert len(alerts) == 2
            second_open = alerts[1]
            assert second_open.status == "OPEN"
            open_min_epoch = int(datetime.fromisoformat(second_open.triggered_at.replace("Z", "+00:00")).timestamp() // 60) * 60
            open_min_dt = datetime.fromtimestamp(open_min_epoch, tz=timezone.utc)

            # Intra-minute SL dip (+15s) followed by recovery (+45s) -> stays OPEN in PURE_1M
            await engine.process_snapshot(
                RawMarketSnapshot(
                    timestamp=open_min_dt + timedelta(seconds=15),
                    ticker="SPX",
                    spot=5982.0,
                    vix=17.0,
                    vix1d=13.1,
                    chain=_build_bullish_chain(trade_date_str, 5982.0, call_mid=2.20),
                    source="THETADATA",
                ),
                blackout_windows=[],
                greeks_tier="all",
            )
            await engine.process_snapshot(
                RawMarketSnapshot(
                    timestamp=open_min_dt + timedelta(seconds=45),
                    ticker="SPX",
                    spot=5988.0,
                    vix=17.0,
                    vix1d=12.9,
                    chain=_build_bullish_chain(trade_date_str, 5988.0, call_mid=4.20),
                    source="THETADATA",
                ),
                blackout_windows=[],
                greeks_tier="all",
            )
            mid_check = sorted(await db.get_live_alerts(trade_date=trade_date_str), key=lambda a: a.id)[1]
            assert mid_check.status == "OPEN"

            # Next minute close below SL triggers STOP_LOSS in PURE_1M
            await engine.process_snapshot(
                RawMarketSnapshot(
                    timestamp=open_min_dt + timedelta(minutes=1),
                    ticker="SPX",
                    spot=5981.0,
                    vix=17.0,
                    vix1d=13.4,
                    chain=_build_bullish_chain(trade_date_str, 5981.0, call_mid=2.20),
                    source="THETADATA",
                ),
                blackout_windows=[],
                greeks_tier="all",
            )
            final_second = sorted(await db.get_live_alerts(trade_date=trade_date_str), key=lambda a: a.id)[1]
            assert final_second.status == "CLOSED"
            assert final_second.exit_reason == "STOP_LOSS"
        finally:
            await engine.stop()
            await db.close()

    asyncio.run(_run())

    # REST endpoint & validation check
    app = create_app(_make_settings(tmp_path, database_path=str(tmp_path / "api_mode_test.db")))
    with TestClient(app) as client:
        snap = client.get("/api/live-alerts")
        assert snap.status_code == 200
        assert snap.json()["status"]["execution_mode"] == "HYBRID"

        for target_mode in ("PURE_1M", "LIVE_5S", "HYBRID"):
            res = client.post("/api/live-alerts/execution-mode", json={"mode": target_mode})
            assert res.status_code == 200
            assert res.json()["execution_mode"] == target_mode
            assert client.get("/api/live-alerts").json()["status"]["execution_mode"] == target_mode

        bad = client.post("/api/live-alerts/execution-mode", json={"mode": "INVALID_MODE"})
        assert bad.status_code == 422


def test_hybrid_closed_bar_scan_ignores_forming_tick_spot_leak(tmp_path: Path) -> None:
    """In HYBRID/PURE_1M, closed-bar entry scan must use completed.close, not the next forming tick's spot."""
    async def _run() -> None:
        settings = _make_settings(tmp_path, long_otm_entry_start_et="09:45")
        db = Database(settings.resolved_database_path)
        await db.init()
        blackouts = BlackoutConfigLoader(settings.resolved_blackouts_path)
        engine = LiveAlertEngine(
            settings=settings, db=db, blackouts=blackouts, candle_store=CandleStore()
        )
        await engine.start()
        try:
            trade_date_str = "2026-12-02"
            start_cst = datetime(2026, 12, 2, 9, 30, 0, tzinfo=CENTRAL_TZ)

            # Warm up 22 oscillating minutes around 5985.0 so TWAP ~ 5985.0
            for i in range(22):
                for sec, offset in ((0, -0.5 if i % 2 else 0.5), (50, 0.5 if i % 2 else -0.5)):
                    spot_px = 5985.0 + offset
                    ts = (start_cst + timedelta(minutes=i, seconds=sec)).astimezone(timezone.utc)
                    await engine.process_snapshot(
                        RawMarketSnapshot(
                            timestamp=ts,
                            ticker="SPX",
                            spot=spot_px,
                            vix=17.0,
                            vix1d=14.0,
                            chain=_build_bullish_chain(trade_date_str, spot_px, call_mid=4.0),
                            source="THETADATA",
                        ),
                        blackout_windows=[],
                        greeks_tier="all",
                    )

            # Bar 22 closes BELOW TWAP (5984.0 -> 5984.8, body +0.8, still < TWAP ~ 5985.0)
            for sec, spot_px in ((0, 5984.0), (50, 5984.8)):
                ts = (start_cst + timedelta(minutes=22, seconds=sec)).astimezone(timezone.utc)
                await engine.process_snapshot(
                    RawMarketSnapshot(
                        timestamp=ts,
                        ticker="SPX",
                        spot=spot_px,
                        vix=17.0,
                        vix1d=13.5,
                        chain=_build_bullish_chain(trade_date_str, spot_px, call_mid=4.0),
                        source="THETADATA",
                    ),
                    blackout_windows=[],
                    greeks_tier="all",
                )

            # Next minute's opening tick (bar 23 @ :04s) spikes to 5995.0 (> TWAP & EMA9/21),
            # but bar 22's close (5984.8) was BELOW TWAP -> must NOT leak snapshot.spot=5995 into bar 22's scan!
            rollover_ts = (start_cst + timedelta(minutes=23, seconds=4)).astimezone(timezone.utc)
            await engine.process_snapshot(
                RawMarketSnapshot(
                    timestamp=rollover_ts,
                    ticker="SPX",
                    spot=5995.0,
                    vix=17.0,
                    vix1d=13.0,
                    chain=_build_bullish_chain(trade_date_str, 5995.0, call_mid=4.0),
                    source="THETADATA",
                ),
                blackout_windows=[],
                greeks_tier="all",
            )
            assert await db.get_live_alerts(trade_date=trade_date_str) == []
        finally:
            await engine.stop()
            await db.close()

    asyncio.run(_run())


def test_live_alert_engine_iron_condor_default_two_tranche_lifecycle_and_api_toggle(tmp_path: Path) -> None:
    """Startup defaults to BOTH, IRON_CONDOR fires 2 tranches, rehydrates without duplicates, settles at 15:00 CST, and supports 3-way API toggle."""
    assert Settings(_env_file=None).live_alert_strategy_mode == "BOTH"

    def _ic_chain(exp_str: str) -> pl.DataFrame:
        return pl.DataFrame(
            {
                "expiration": [exp_str] * 4,
                "strike": [6850.0, 6860.0, 6940.0, 6950.0],
                "right": ["P", "P", "C", "C"],
                "bid": [0.75, 1.45, 1.30, 0.65],
                "ask": [0.85, 1.55, 1.40, 0.75],
                "mid": [0.80, 1.50, 1.35, 0.70],
                "delta": [-0.07, -0.13, 0.13, 0.06],
                "gamma": [0.002] * 4,
                "iv": [0.16] * 4,
                "open_interest": [1500.0, 2000.0, 2000.0, 1500.0],
            }
        )

    async def _run() -> None:
        settings = _make_settings(tmp_path, live_alert_strategy_mode="IRON_CONDOR")
        db = Database(settings.resolved_database_path)
        await db.init()
        blackouts = BlackoutConfigLoader(settings.resolved_blackouts_path)
        engine = LiveAlertEngine(
            settings=settings, db=db, blackouts=blackouts, candle_store=CandleStore()
        )
        await engine.start()
        trade_date_str = "2026-02-10"  # Non-FOMC Tuesday
        try:
            assert engine.strategy_mode == "IRON_CONDOR"
            assert engine.get_status().strategy_mode == "IRON_CONDOR"

            # 1. Morning window (09:45 CST) fires Morning Iron Condor immediately
            am_ts = datetime(2026, 2, 10, 9, 45, 5, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
            await engine.process_snapshot(
                RawMarketSnapshot(
                    timestamp=am_ts,
                    ticker="SPX",
                    spot=6900.0,
                    vix=18.0,
                    vix1d=14.0,
                    chain=_ic_chain(trade_date_str),
                    source="THETADATA",
                ),
                blackout_windows=[],
                greeks_tier="all",
            )
            rows = await db.get_live_alerts(trade_date=trade_date_str)
            assert len(rows) == 1
            assert rows[0].strategy == "IRON_CONDOR"
            assert rows[0].status == "OPEN"
            assert rows[0].entry_price == 1.35
            assert rows[0].contract == "SPX 6860/6850P · 6940/6950C"

            # 2. Restart engine from SQLite -> must rehydrate & NOT duplicate Morning tranche at 09:46 CST
            await engine.stop()
            engine = LiveAlertEngine(
                settings=settings, db=db, blackouts=blackouts, candle_store=CandleStore()
            )
            await engine.start()
            am2_ts = datetime(2026, 2, 10, 9, 46, 5, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
            await engine.process_snapshot(
                RawMarketSnapshot(
                    timestamp=am2_ts,
                    ticker="SPX",
                    spot=6901.0,
                    vix=18.0,
                    vix1d=14.0,
                    chain=_ic_chain(trade_date_str),
                    source="THETADATA",
                ),
                blackout_windows=[],
                greeks_tier="all",
            )
            assert len(await db.get_live_alerts(trade_date=trade_date_str)) == 1

            # 3. Afternoon window (12:45 CST) fires second tranche concurrently (both OPEN)
            pm_ts = datetime(2026, 2, 10, 12, 45, 5, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
            await engine.process_snapshot(
                RawMarketSnapshot(
                    timestamp=pm_ts,
                    ticker="SPX",
                    spot=6902.0,
                    vix=18.5,
                    vix1d=19.0,  # Afternoon allows non-crisis VIX1D < 30 even if inverted
                    chain=_ic_chain(trade_date_str),
                    source="THETADATA",
                ),
                blackout_windows=[],
                greeks_tier="all",
            )
            rows_pm = await db.get_live_alerts(trade_date=trade_date_str)
            assert len(rows_pm) == 2
            assert all(r.status == "OPEN" for r in rows_pm)

            # 4. 15:00 CST cash settlement closes BOTH tranches at partial put breach (spot=6857 -> payout=3.00)
            close_ts = datetime(2026, 2, 10, 15, 0, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
            await engine.process_snapshot(
                RawMarketSnapshot(
                    timestamp=close_ts,
                    ticker="SPX",
                    spot=6857.0,
                    vix=19.0,
                    vix1d=18.0,
                    chain=_ic_chain(trade_date_str),
                    source="THETADATA",
                ),
                blackout_windows=[],
                greeks_tier="all",
            )
            settled = await db.get_live_alerts(trade_date=trade_date_str)
            assert len(settled) == 2
            for row in settled:
                assert row.status == "CLOSED"
                assert row.exit_reason == "EXPIRATION"
                assert row.exit_price == 3.0
                # Credit 1.35 - 3.00 payout = -1.65 (-$165/ct), max_risk = 10.0 - 1.35 = 8.65 -> -19.1%
                assert row.profit_loss == -1.65
                assert row.profit_loss_contract == -165.0
                assert row.profit_loss_pct == -19.1
        finally:
            await engine.stop()
            await db.close()

    asyncio.run(_run())

    # REST API strategy-mode toggle test
    app = create_app(
        _make_settings(
            tmp_path,
            database_path=str(tmp_path / "api_strat_test.db"),
            live_alert_strategy_mode="IRON_CONDOR",
        )
    )
    with TestClient(app) as client:
        snap = client.get("/api/live-alerts")
        assert snap.status_code == 200
        assert snap.json()["status"]["strategy_mode"] == "IRON_CONDOR"

        for target in ("BOTH", "LONG_OTM", "IRON_CONDOR"):
            res = client.post("/api/live-alerts/strategy-mode", json={"mode": target})
            assert res.status_code == 200
            assert res.json()["strategy_mode"] == target
            assert client.get("/api/live-alerts").json()["status"]["strategy_mode"] == target

        bad = client.post("/api/live-alerts/strategy-mode", json={"mode": "INVALID"})
        assert bad.status_code == 422


def test_live_alert_engine_c6_sl30_default_pos_gex_and_uncapped_trailing_stop(tmp_path: Path) -> None:
    """Default C6-SL30 Long OTM live engine blocks Neg-GEX, leaves winners uncapped, and exits via +45%/20% trailing stop."""
    async def _run() -> None:
        settings = _make_settings(tmp_path, long_otm_entry_start_et="10:05")
        assert settings.long_otm_default_regime_mode == "POS_GEX_ONLY"
        assert settings.long_otm_take_profit_multiplier == 0.0
        assert settings.long_otm_stop_loss_multiplier == 0.70

        db = Database(settings.resolved_database_path)
        await db.init()
        blackouts = BlackoutConfigLoader(settings.resolved_blackouts_path)
        engine = LiveAlertEngine(
            settings=settings, db=db, blackouts=blackouts, candle_store=CandleStore()
        )
        await engine.start()
        try:
            trade_date_str = "2026-11-23"
            start_cst = datetime(2026, 11, 23, 9, 5, 0, tzinfo=CENTRAL_TZ)

            # 1. Negative-GEX chain (positive put gamma -> negative dealer GEX) MUST be blocked under default POS_GEX_ONLY
            def _neg_gex_chain(call_mid: float) -> pl.DataFrame:
                return _build_bullish_chain(trade_date_str, 5990.0, call_mid=call_mid).with_columns(
                    pl.when(pl.col("right") == "P")
                    .then(pl.col("gamma").abs())
                    .otherwise(pl.col("gamma"))
                    .alias("gamma")
                )

            for i in range(24):
                spot_px = round(5980.0 + i * 0.65, 2)
                for sec, px in ((0, round(spot_px - 0.8, 2)), (25, round(spot_px + 1.0, 2)), (50, spot_px)):
                    ts = (start_cst + timedelta(minutes=i, seconds=sec)).astimezone(timezone.utc)
                    await engine.process_snapshot(
                        RawMarketSnapshot(
                            timestamp=ts,
                            ticker="SPX",
                            spot=px,
                            vix=17.0,
                            vix1d=14.5 - i * 0.04,
                            chain=_neg_gex_chain(4.0),
                            source="THETADATA",
                        ),
                        blackout_windows=[],
                        greeks_tier="all",
                    )
            assert await db.get_live_alerts(trade_date=trade_date_str) == []

            # 2. Positive-GEX chain triggers uncapped C6-SL30 entry (take_profit=0.0, stop_loss=2.80)
            for i in range(24, 27):
                spot_px = round(5980.0 + i * 0.65, 2)
                for sec, px in ((0, round(spot_px - 0.8, 2)), (25, round(spot_px + 1.0, 2)), (50, spot_px)):
                    ts = (start_cst + timedelta(minutes=i, seconds=sec)).astimezone(timezone.utc)
                    await engine.process_snapshot(
                        RawMarketSnapshot(
                            timestamp=ts,
                            ticker="SPX",
                            spot=px,
                            vix=17.0,
                            vix1d=13.4 - (i - 24) * 0.04,
                            chain=_build_bullish_chain(trade_date_str, px, call_mid=4.0),
                            source="THETADATA",
                        ),
                        blackout_windows=[],
                        greeks_tier="all",
                    )
            alerts = await db.get_live_alerts(trade_date=trade_date_str)
            assert len(alerts) == 1
            opened = alerts[0]
            assert opened.status == "OPEN"
            assert opened.entry_price == 4.00
            assert opened.take_profit == 0.0
            assert opened.stop_loss == 2.80  # -30%

            open_dt = datetime.fromisoformat(opened.triggered_at.replace("Z", "+00:00"))
            # 3. +70% spike ($6.80) stays OPEN (uncapped!) and arms trail @ max(4.80, 6.80*0.80=5.44) = 5.44
            await engine.process_snapshot(
                RawMarketSnapshot(
                    timestamp=open_dt + timedelta(seconds=15),
                    ticker="SPX",
                    spot=6008.0,
                    vix=17.0,
                    vix1d=13.1,
                    chain=_build_bullish_chain(trade_date_str, 6008.0, call_mid=6.80),
                    source="THETADATA",
                ),
                blackout_windows=[],
                greeks_tier="all",
            )
            mid_alerts = await db.get_live_alerts(trade_date=trade_date_str)
            assert mid_alerts[0].status == "OPEN"

            # 4. Pullback to $5.35 (<= $5.44 trail stop) closes via TRAILING_STOP at $5.35 (+33.8%)
            await engine.process_snapshot(
                RawMarketSnapshot(
                    timestamp=open_dt + timedelta(seconds=30),
                    ticker="SPX",
                    spot=6002.0,
                    vix=17.0,
                    vix1d=13.2,
                    chain=_build_bullish_chain(trade_date_str, 6002.0, call_mid=5.35),
                    source="THETADATA",
                ),
                blackout_windows=[],
                greeks_tier="all",
            )
            closed_alerts = await db.get_live_alerts(trade_date=trade_date_str)
            assert closed_alerts[0].status == "CLOSED"
            assert closed_alerts[0].exit_reason == "TRAILING_STOP"
            assert closed_alerts[0].exit_price == 5.35
            assert closed_alerts[0].profit_loss == 1.35
            assert closed_alerts[0].profit_loss_contract == 135.0
        finally:
            await engine.stop()
            await db.close()

    asyncio.run(_run())


def test_live_alert_engine_both_mode_fires_iron_condor_and_long_otm_simultaneously(tmp_path: Path) -> None:
    """In default BOTH mode, 0DTE Iron Condor (09:45 CST) and Long OTM fire independently without blocking each other."""
    async def _run() -> None:
        settings = _make_settings(
            tmp_path,
            live_alert_strategy_mode="BOTH",
            long_otm_entry_start_et="10:05",
            ic_max_morning_eff_ratio=0.0,
        )
        db = Database(settings.resolved_database_path)
        await db.init()
        blackouts = BlackoutConfigLoader(settings.resolved_blackouts_path)
        engine = LiveAlertEngine(
            settings=settings, db=db, blackouts=blackouts, candle_store=CandleStore()
        )
        await engine.start()
        trade_date_str = "2026-02-10"  # Non-FOMC Tuesday
        try:
            assert engine.strategy_mode == "BOTH"
            start_cst = datetime(2026, 2, 10, 9, 20, 0, tzinfo=CENTRAL_TZ)

            def _combined_chain(spot: float) -> pl.DataFrame:
                # Includes both 10-wide 12Δ IC wings AND liquid 30Δ Long Call with POS_GEX
                return pl.DataFrame(
                    {
                        "expiration": [trade_date_str] * 6,
                        "strike": [5940.0, 5950.0, 6005.0, 6035.0, 6045.0, 6055.0],
                        "right": ["P", "P", "C", "C", "C", "C"],
                        "bid": [0.75, 1.45, 3.90, 1.30, 0.65, 0.30],
                        "ask": [0.85, 1.55, 4.10, 1.40, 0.75, 0.35],
                        "mid": [0.80, 1.50, 4.00, 1.35, 0.70, 0.32],
                        "delta": [-0.07, -0.13, 0.30, 0.13, 0.06, 0.03],
                        "gamma": [-0.020, -0.025, 0.004, 0.008, 0.004, 0.002],
                        "iv": [0.14, 0.14, 0.12, 0.12, 0.12, 0.12],
                        "open_interest": [12000.0, 15000.0, 1500.0, 6000.0, 4000.0, 2000.0],
                    }
                )

            # Warm up 26 minutes (09:20 .. 09:46 CST) so Long OTM fires AND 09:45 CST Iron Condor fires!
            for i in range(27):
                spot_px = round(5980.0 + i * 0.65, 2)
                for sec, px in ((0, round(spot_px - 0.8, 2)), (25, round(spot_px + 1.0, 2)), (50, spot_px)):
                    ts = (start_cst + timedelta(minutes=i, seconds=sec)).astimezone(timezone.utc)
                    await engine.process_snapshot(
                        RawMarketSnapshot(
                            timestamp=ts,
                            ticker="SPX",
                            spot=px,
                            vix=17.0,
                            vix1d=14.5 - i * 0.04,
                            chain=_combined_chain(px),
                            source="THETADATA",
                        ),
                        blackout_windows=[],
                        greeks_tier="all",
                    )

            rows = await db.get_live_alerts(trade_date=trade_date_str)
            strategies = {r.strategy for r in rows}
            assert "IRON_CONDOR" in strategies
            assert "LONG_CALL" in strategies
        finally:
            await engine.stop()
            await db.close()

    asyncio.run(_run())




