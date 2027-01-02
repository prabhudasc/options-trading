from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Optional, TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from app.iron_condor import IronCondorKillSwitchManager

import polars as pl
from fastapi import WebSocket

from app.alerts import AlertDispatcher
from app.config import Settings
from app.db import Database
from app.ingestion import CHAIN_SCHEMA, CandleStore, ThetaDataFeed
from app.live_ticks import LiveTickRecorder
from app.market_calendar import market_close_cst_minutes
from app.models import (
    AlertEvent,
    AlertStrategyMode,
    BacktestExitReason,
    BlackoutWindow,
    LiveAlertExecutionMode,
    LiveAlertRecord,
    LiveAlertsSummary,
    LiveFeedMode,
    LiveSessionStatus,
    LiveStrategyMode,
    LiveTickerTelemetry,
    RawMarketSnapshot,
    TrackedPosition,
)
from app.quant_engine import compute_gex_metrics, evaluate_volatility_regime
from app.strategy import (
    BlackoutConfigLoader,
    IntradayContextTracker,
    IntradaySignalSnapshot,
    check_time_blackout_breakers,
    compute_iron_condor_settlement,
    compute_kaufman_efficiency_ratio,
    evaluate_mechanical_exit,
    format_exit_alert_copy,
    format_iron_condor_alert_copy,
    format_ticket_alert_copy,
    is_calm_contango_regime,
    is_fomc_decision_date,
    is_long_otm_regime_allowed,
    is_month_end_trading_date,
    is_nfp_friday_date,
    is_panic_volatility,
    is_thursday_date,
    load_prior_day_high_low,
    parse_hhmm_minutes,
    parse_iron_condor_strikes,
    select_iron_condor,
    select_long_otm_option,
)

logger = logging.getLogger(__name__)

CENTRAL_TZ = ZoneInfo("America/Chicago")
SESSION_START_CST = time(8, 30, 0)
SESSION_END_CST = time(15, 0, 0)

_TRIGGER_TO_REASON: dict[str, BacktestExitReason] = {
    "EXIT_TAKE_PROFIT": "TAKE_PROFIT",
    "EXIT_STOP_LOSS": "STOP_LOSS",
    "EXIT_TRAILING_STOP": "TRAILING_STOP",
    "EXIT_TIME_STOP": "TIME_STOP",
}


def is_active_live_session(ts_utc: datetime) -> bool:
    """Return True iff timestamp falls inside active US NYSE/CBOE RTH (holiday & half-day aware)."""
    from app.market_calendar import is_us_trading_day, market_close_cst_minutes

    aware = ts_utc.replace(tzinfo=timezone.utc) if ts_utc.tzinfo is None else ts_utc.astimezone(timezone.utc)
    local = aware.astimezone(CENTRAL_TZ)
    if not is_us_trading_day(local.date()):
        return False
    close_mins = market_close_cst_minutes(local.date())
    cur_mins = local.hour * 60 + local.minute
    return (8 * 60 + 30) <= cur_mins < close_mins


def _parse_iso_epoch(ts_iso: str) -> float:
    try:
        dt = datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return float(dt.timestamp())
    except ValueError:
        return 0.0


def compute_live_alerts_summary(alerts: list[LiveAlertRecord]) -> LiveAlertsSummary:
    """Compute aggregate metrics for a set of live alert records (realized P&L from closed trades)."""
    open_count = sum(1 for a in alerts if a.status == "OPEN")
    closed = [a for a in alerts if a.status == "CLOSED" and a.profit_loss is not None]
    wins = sum(1 for a in closed if (a.profit_loss or 0.0) > 0.0)
    losses = sum(1 for a in closed if (a.profit_loss or 0.0) <= 0.0)
    net_pnl = round(sum(float(a.profit_loss or 0.0) for a in closed), 2)
    win_rate = round((wins / len(closed)) * 100.0, 1) if closed else 0.0
    return LiveAlertsSummary(
        total_alerts=len(alerts),
        open_alerts=open_count,
        closed_alerts=len(closed),
        wins=wins,
        losses=losses,
        win_rate_pct=win_rate,
        net_pnl=net_pnl,
        net_pnl_contract=round(net_pnl * 100.0, 2),
    )


class LiveAlertWebSocketHub:
    """Non-blocking WebSocket broadcaster for `/ws/live-alerts` clients."""

    def __init__(self, max_connections: int = 64) -> None:
        self._connections: set[WebSocket] = set()
        self._max_connections = max_connections

    @property
    def client_count(self) -> int:
        return len(self._connections)

    async def connect(self, websocket: WebSocket) -> None:
        if len(self._connections) >= self._max_connections:
            await websocket.close(code=1013, reason="Too many WebSocket connections")
            return
        await websocket.accept()
        self._connections.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.discard(websocket)

    async def broadcast_json(self, payload: dict[str, Any]) -> None:
        if not self._connections:
            return
        targets = list(self._connections)

        async def _send_one(ws: WebSocket) -> Optional[WebSocket]:
            try:
                await asyncio.wait_for(ws.send_json(payload), timeout=2.0)
                return None
            except Exception:
                try:
                    await ws.close(code=1011)
                except Exception:
                    pass
                return ws

        results = await asyncio.gather(*(_send_one(ws) for ws in targets))
        for dead in results:
            if dead is not None:
                self.disconnect(dead)


class LiveAlertEngine:
    """Real-time ThetaData OTM Call/Put alert engine scoped to 08:30 AM – 03:00 PM CST."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        blackouts: BlackoutConfigLoader,
        candle_store: CandleStore,
        alert_dispatcher: Optional[AlertDispatcher] = None,
        on_demand_feed_factory: Optional[Callable[[], ThetaDataFeed]] = None,
        ic_kill_switch: Optional["IronCondorKillSwitchManager"] = None,
    ) -> None:
        self._settings = settings
        self._db = db
        self._blackouts = blackouts
        self._candle_store = candle_store
        self._alerts = alert_dispatcher
        self._on_demand_feed_factory = on_demand_feed_factory
        self._ic_kill_switch = ic_kill_switch

        self.ws_hub = LiveAlertWebSocketHub()

        self._live_candle_store = CandleStore()
        self._tick_recorder = LiveTickRecorder(settings.resolved_live_ticks_dir)
        self._context_trackers: dict[str, IntradayContextTracker] = {}
        self._last_bar_minute: dict[str, int] = {}
        self._last_ctx: dict[str, IntradaySignalSnapshot] = {}
        self._forming_bar_minute: dict[str, int] = {}
        self._forming_vix1d: dict[str, float] = {}
        self._forming_chain: dict[str, pl.DataFrame] = {}
        self._forming_ts: dict[str, datetime] = {}
        self._warmup_seeded: set[tuple[str, str]] = set()
        self._execution_mode: LiveAlertExecutionMode = settings.live_alert_execution_mode
        self._strategy_mode: LiveStrategyMode = settings.live_alert_strategy_mode

        self._open_alerts: dict[int, LiveAlertRecord] = {}
        self._open_meta: dict[int, dict[str, Any]] = {}
        self._ic_tranches_fired: set[tuple[str, str, str]] = set()
        self._ic_morning_closes: dict[tuple[str, str], dict[int, float]] = {}
        self._ic_morning_ref_range: dict[tuple[str, str], tuple[float, float]] = {}
        self._ic_open_vix: dict[tuple[str, str], float] = {}
        self._cooldown_until: dict[str, float] = {}
        self._daily_counts: dict[tuple[str, str], int] = {}
        self._consecutive_losses: dict[tuple[str, str], int] = {}

        self._ticker_telemetry: dict[str, LiveTickerTelemetry] = {}
        self._last_poll_at: Optional[str] = None
        self._last_error: Optional[str] = None

        self._on_demand_enabled: bool = False
        self._on_demand_task: Optional[asyncio.Task[None]] = None
        self._eod_task: Optional[asyncio.Task[None]] = None

    def get_ic_morning_closes(self, ticker: str, trade_date_cst: str) -> list[float]:
        """Return ordered 1m closes collected up to 09:45 CST for Kaufman Efficiency Ratio."""
        key = (ticker.strip().upper(), trade_date_cst)
        by_min = self._ic_morning_closes.get(key)
        if by_min:
            return [by_min[m] for m in sorted(by_min.keys())]
        # Fallback to candle_store bars for today <= 09:45 CST
        bars = self._candle_store.get_candles(ticker.strip().upper(), "1m")
        closes: list[float] = []
        morning_end = parse_hhmm_minutes(self._settings.ic_morning_entry_cst, 585)
        for b in bars:
            dt_cst = datetime.fromtimestamp(b.time, tz=timezone.utc).astimezone(CENTRAL_TZ)
            if dt_cst.date().isoformat() != trade_date_cst:
                continue
            mins = dt_cst.hour * 60 + dt_cst.minute
            if 8 * 60 + 30 <= mins <= morning_end:
                if not closes:
                    closes.append(float(b.open))
                closes.append(float(b.close))
        return closes

    def get_ic_morning_ref_range(self, ticker: str, trade_date_cst: str) -> Optional[tuple[float, float]]:
        """Return (put_short, call_short) 09:45 10-15d reference range for the afternoon breach guard."""
        t_upper = ticker.strip().upper()
        ref = self._ic_morning_ref_range.get((t_upper, trade_date_cst))
        if ref is not None:
            return ref
        for alert in self._open_alerts.values():
            if (
                alert.ticker == t_upper
                and alert.trade_date == trade_date_cst
                and alert.strategy == "IRON_CONDOR"
                and self._infer_ic_tranche(alert) == "MORNING"
            ):
                strikes = self._open_meta.get(alert.id, {}).get("ic_strikes") or parse_iron_condor_strikes(
                    alert.contract
                )
                if strikes is not None:
                    return (float(strikes[0]), float(strikes[2]))
        return None

    def get_ic_open_vix(self, ticker: str, trade_date_cst: str) -> Optional[float]:
        """Return first recorded 30-day VIX at/after 08:30 CST for the afternoon VIX surge guard."""
        return self._ic_open_vix.get((ticker.strip().upper(), trade_date_cst))

    @property
    def allowed_tickers(self) -> set[str]:
        return set(self._settings.live_alert_ticker_list)

    @property
    def execution_mode(self) -> LiveAlertExecutionMode:
        return self._execution_mode

    @property
    def strategy_mode(self) -> LiveStrategyMode:
        return self._strategy_mode

    @staticmethod
    def _infer_ic_tranche(row: LiveAlertRecord) -> str:
        for reason in row.signal_reasons:
            if "Morning" in reason:
                return "MORNING"
            if "Afternoon" in reason:
                return "AFTERNOON"
        ep = _parse_iso_epoch(row.triggered_at)
        if ep > 0.0:
            local_h = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ).hour
            return "MORNING" if local_h < 12 else "AFTERNOON"
        return "MORNING"

    async def start(self) -> None:
        """Rehydrate open live alerts & today's risk counters from SQLite and start EOD watchdog."""
        allowed = self.allowed_tickers
        open_rows = await self._db.get_open_live_alerts()
        self._open_alerts.clear()
        self._open_meta.clear()
        self._ic_tranches_fired.clear()
        for row in open_rows:
            if row.ticker.upper() not in allowed:
                continue
            self._open_alerts[row.id] = row
            meta: dict[str, Any] = {
                "peak_mark": float(row.entry_price),
                "last_mark": float(row.entry_price),
                "last_spot": float(row.ticker_price_at_alert),
                "opened_epoch": _parse_iso_epoch(row.triggered_at),
            }
            if row.strategy == "IRON_CONDOR":
                strikes = parse_iron_condor_strikes(row.contract)
                if strikes is not None:
                    meta["ic_strikes"] = strikes
                self._ic_tranches_fired.add(
                    (row.ticker.upper(), row.trade_date, self._infer_ic_tranche(row))
                )
            self._open_meta[row.id] = meta

        today_cst = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        todays_rows = await self._db.get_live_alerts(trade_date=today_cst, limit=500)
        self._daily_counts.clear()
        self._consecutive_losses.clear()
        for row in sorted(todays_rows, key=lambda r: r.id):
            if row.ticker.upper() not in allowed:
                continue
            t_upper = row.ticker.upper()
            if row.strategy == "IRON_CONDOR":
                self._ic_tranches_fired.add((t_upper, row.trade_date, self._infer_ic_tranche(row)))
                continue
            key = (t_upper, row.trade_date)
            self._daily_counts[key] = self._daily_counts.get(key, 0) + 1
            if row.status == "CLOSED" and row.profit_loss is not None:
                if row.profit_loss < 0.0:
                    self._consecutive_losses[key] = self._consecutive_losses.get(key, 0) + 1
                else:
                    self._consecutive_losses[key] = 0

        if self._eod_task is None or self._eod_task.done():
            self._eod_task = asyncio.create_task(self._eod_watchdog_loop(), name="live-alerts-eod-watchdog")

    async def stop(self) -> None:
        self._on_demand_enabled = False
        for task in (self._on_demand_task, self._eod_task):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._on_demand_task = None
        self._eod_task = None

    def get_feed_mode(self) -> LiveFeedMode:
        if not self._settings.mock_mode:
            return "THETADATA_AUTO"
        if self._on_demand_enabled:
            return "THETADATA_ON_DEMAND"
        return "MOCK_STANDBY"

    def get_status(self, now_utc: Optional[datetime] = None) -> LiveSessionStatus:
        ref_utc = now_utc or datetime.now(timezone.utc)
        aware = ref_utc.replace(tzinfo=timezone.utc) if ref_utc.tzinfo is None else ref_utc.astimezone(timezone.utc)
        local = aware.astimezone(CENTRAL_TZ)
        feed_mode = self.get_feed_mode()
        return LiveSessionStatus(
            active=is_active_live_session(aware),
            session_date=local.date().isoformat(),
            session_window="08:30 AM – 03:00 PM CST",
            current_time_cst=local.strftime("%H:%M:%S CST"),
            feed_mode=feed_mode,
            feed_active=feed_mode in ("THETADATA_AUTO", "THETADATA_ON_DEMAND"),
            execution_mode=self._execution_mode,
            strategy_mode=self._strategy_mode,
            monitored_tickers=self._settings.live_alert_ticker_list,
            last_poll_at=self._last_poll_at,
            last_error=self._last_error,
            tickers={
                k: v for k, v in self._ticker_telemetry.items() if k in self.allowed_tickers
            },
        )

    async def set_on_demand_feed(self, enabled: bool) -> LiveSessionStatus:
        """Start or stop on-demand real ThetaData polling when running in MOCK_MODE=true."""
        if not self._settings.mock_mode:
            status = self.get_status()
            await self.ws_hub.broadcast_json({"type": "status", "status": status.model_dump()})
            return status

        if enabled:
            self._on_demand_enabled = True
            self._last_error = None
            if self._on_demand_task is None or self._on_demand_task.done():
                self._on_demand_task = asyncio.create_task(
                    self._on_demand_poll_loop(),
                    name="live-alerts-thetadata-ondemand",
                )
        else:
            self._on_demand_enabled = False
            if self._on_demand_task is not None:
                self._on_demand_task.cancel()
                try:
                    await self._on_demand_task
                except asyncio.CancelledError:
                    pass
                self._on_demand_task = None

        status = self.get_status()
        await self.ws_hub.broadcast_json({"type": "status", "status": status.model_dump()})
        return status

    async def set_execution_mode(self, mode: LiveAlertExecutionMode) -> LiveSessionStatus:
        """Switch Live Alerts execution cadence (HYBRID, PURE_1M, LIVE_5S) without resetting session state."""
        self._execution_mode = mode
        logger.info("Live Alerts execution mode set to %s", mode)
        status = self.get_status()
        await self.ws_hub.broadcast_json({"type": "status", "status": status.model_dump()})
        return status

    async def set_strategy_mode(self, mode: LiveStrategyMode) -> LiveSessionStatus:
        """Switch Live Alerts strategy engine (BOTH, IRON_CONDOR, or LONG_OTM) without resetting session state."""
        self._strategy_mode = mode
        logger.info("Live Alerts strategy mode set to %s", mode)
        status = self.get_status()
        await self.ws_hub.broadcast_json({"type": "status", "status": status.model_dump()})
        return status

    async def _eod_watchdog_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(15.0)
                await self.close_expired_session_alerts(datetime.now(timezone.utc))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("LiveAlerts EOD watchdog error: %s", exc)

    async def _on_demand_poll_loop(self) -> None:
        feed = (
            self._on_demand_feed_factory()
            if self._on_demand_feed_factory is not None
            else ThetaDataFeed(self._settings, self._live_candle_store)
        )
        tickers = self._settings.live_alert_ticker_list
        logger.info("Started on-demand ThetaData Live Alerts poll loop for %s", tickers)

        try:
            while self._on_demand_enabled:
                now_utc = datetime.now(timezone.utc)
                local_cst = now_utc.astimezone(CENTRAL_TZ)
                if is_active_live_session(now_utc):
                    try:
                        for sym in tickers:
                            await self._ensure_warmup_seeded(sym, local_cst.date(), feed)
                        snapshots = await feed.next_snapshots(tickers)
                        for snap in snapshots:
                            await self.process_snapshot(
                                snap,
                                greeks_tier=feed.greeks_tier,
                            )
                        sleep_for = self._settings.poll_interval_seconds
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        self._last_error = str(exc)
                        logger.warning("Live Alerts on-demand ThetaData poll error: %s", exc)
                        await self.ws_hub.broadcast_json(
                            {"type": "status", "status": self.get_status(datetime.now(timezone.utc)).model_dump()}
                        )
                        sleep_for = max(5.0, self._settings.poll_interval_seconds)
                else:
                    await self.close_expired_session_alerts(now_utc)
                    sleep_for = 5.0

                await asyncio.sleep(sleep_for)
        except asyncio.CancelledError:
            raise

    async def _ensure_warmup_seeded(
        self,
        ticker: str,
        trade_date_cst: date,
        feed: Optional[ThetaDataFeed],
    ) -> None:
        t_upper = ticker.upper()
        date_key = (t_upper, trade_date_cst.isoformat())
        if date_key in self._warmup_seeded:
            return

        tracker = self._context_trackers.get(t_upper)
        if tracker is None:
            tracker = IntradayContextTracker(momentum_lookback=self._settings.momentum_lookback_bars)
            self._context_trackers[t_upper] = tracker

        if tracker._bar_count >= self._settings.long_otm_min_warmup_bars:
            self._warmup_seeded.add(date_key)
            return
        if feed is None:
            return

        bars = await feed.get_intraday_ohlc_today(t_upper, trade_date_cst)
        if not bars:
            return
        self._warmup_seeded.add(date_key)
        if len(self._warmup_seeded) > 32:
            for old_k in sorted(self._warmup_seeded, key=lambda x: x[1])[:-16]:
                self._warmup_seeded.discard(old_k)

        empty_chain = pl.DataFrame(schema=CHAIN_SCHEMA)
        current_bar_min = int(datetime.now(timezone.utc).timestamp() // 60)
        last_ctx: Optional[IntradaySignalSnapshot] = None
        last_bar_min: Optional[int] = None
        for dt_utc, open_px, high_px, low_px, close_px in bars:
            bar_min = int(dt_utc.timestamp() // 60)
            if bar_min >= current_bar_min:
                continue
            close_utc = dt_utc + timedelta(minutes=1)
            last_ctx = tracker.update(
                timestamp_utc=close_utc,
                open_px=open_px,
                high_px=high_px,
                low_px=low_px,
                close_px=close_px,
                vix1d=0.0,
                chain=empty_chain,
            )
            last_bar_min = bar_min
            self._live_candle_store.seed_bar(
                t_upper, int(dt_utc.timestamp()), open_px, high_px, low_px, close_px
            )
        if last_ctx is not None and last_bar_min is not None:
            self._last_ctx[t_upper] = last_ctx
            self._last_bar_minute[t_upper] = last_bar_min

    @staticmethod
    def _build_temp_position(alert: LiveAlertRecord, last_mark: float) -> TrackedPosition:
        return TrackedPosition(
            id=alert.id,
            ticker=alert.ticker,
            strategy=alert.strategy,
            expiration=alert.expiration,
            short_strike=alert.strike,
            long_strike=alert.strike,
            short_delta=alert.delta,
            entry_credit=alert.entry_price,
            max_risk=alert.entry_price,
            take_profit=alert.take_profit,
            stop_loss=alert.stop_loss,
            current_mark=last_mark,
            unrealized_pnl=0.0,
            pnl_pct_of_max=0.0,
            status="OPEN",
            opened_at=alert.triggered_at,
            closed_at=None,
        )

    async def _finalize_alert_exit(
        self,
        alert: LiveAlertRecord,
        *,
        fill_price: float,
        exit_spot: float,
        exit_reason: BacktestExitReason,
        closed_utc: datetime,
    ) -> LiveAlertRecord:
        exit_px = round(max(0.0, fill_price), 2)
        if alert.strategy == "IRON_CONDOR":
            pnl = round(alert.entry_price - exit_px, 2)
            max_risk = max(0.01, round(alert.stop_loss - alert.entry_price, 2))
            pnl_pct = round((pnl / max_risk) * 100.0, 1)
        else:
            pnl = round(exit_px - alert.entry_price, 2)
            pnl_pct = round((pnl / alert.entry_price) * 100.0, 1) if alert.entry_price > 0 else 0.0
        pnl_contract = round(pnl * 100.0, 2)
        closed_iso = closed_utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        snap_epoch = float(closed_utc.astimezone(timezone.utc).timestamp())

        closed_row = await self._db.close_live_alert(
            alert.id,
            exit_price=exit_px,
            exit_spot=exit_spot,
            profit_loss=pnl,
            profit_loss_pct=pnl_pct,
            profit_loss_contract=pnl_contract,
            exit_reason=exit_reason,
            closed_at=closed_iso,
        )

        self._open_alerts.pop(alert.id, None)
        self._open_meta.pop(alert.id, None)

        if alert.strategy == "IRON_CONDOR":
            if self._ic_kill_switch is not None:
                self._ic_kill_switch.record_settled_trade(
                    trade_date=alert.trade_date,
                    tranche=self._infer_ic_tranche(alert),
                    natural_pnl=pnl_contract,
                    is_win=(pnl_contract > 0.0),
                )
        else:
            cd_mins = (
                self._settings.long_otm_cooldown_tp_minutes
                if pnl >= 0.0
                else self._settings.long_otm_cooldown_sl_minutes
            )
            self._cooldown_until[alert.ticker.upper()] = snap_epoch + cd_mins * 60.0
            loss_key = (alert.ticker.upper(), alert.trade_date)
            if pnl < 0.0:
                self._consecutive_losses[loss_key] = self._consecutive_losses.get(loss_key, 0) + 1
            else:
                self._consecutive_losses[loss_key] = 0

        if self._alerts is not None and exit_reason not in ("EOD_CLOSE", "EXPIRATION"):
            trigger_map = {
                "TAKE_PROFIT": "EXIT_TAKE_PROFIT",
                "STOP_LOSS": "EXIT_STOP_LOSS",
                "TRAILING_STOP": "EXIT_TRAILING_STOP",
                "TIME_STOP": "EXIT_TIME_STOP",
            }
            trig = trigger_map.get(exit_reason, "EXIT_STOP_LOSS")
            temp_pos = self._build_temp_position(alert, exit_px)
            exit_title, exit_msg, exit_details = format_exit_alert_copy(
                temp_pos, trig, exit_px, pnl, pnl_pct  # type: ignore[arg-type]
            )
            exit_details["live_alert_id"] = closed_row.id
            await self._alerts.emit(
                AlertEvent(
                    timestamp=closed_iso,
                    ticker=closed_row.ticker,
                    event_type="EXIT_TAKE_PROFIT" if exit_reason in ("TAKE_PROFIT", "TRAILING_STOP") else "EXIT_STOP_LOSS",
                    strategy=closed_row.strategy,
                    title=exit_title,
                    message=exit_msg,
                    details=exit_details,
                )
            )

        await self.ws_hub.broadcast_json(
            {
                "type": "alert_updated",
                "alert": closed_row.model_dump(),
                "status": self.get_status(closed_utc).model_dump(),
            }
        )
        return closed_row

    async def close_expired_session_alerts(self, now_utc: datetime) -> list[LiveAlertRecord]:
        """Close any OPEN live alerts whose CST trading session (08:30–15:00 CST) has ended."""
        aware = now_utc.replace(tzinfo=timezone.utc) if now_utc.tzinfo is None else now_utc.astimezone(timezone.utc)
        local_cst = aware.astimezone(CENTRAL_TZ)
        local_date_str = local_cst.date().isoformat()
        local_mins = local_cst.hour * 60 + local_cst.minute
        close_mins = market_close_cst_minutes(local_cst.date())

        closed_items: list[LiveAlertRecord] = []
        for alert in list(self._open_alerts.values()):
            expired = (alert.trade_date < local_date_str) or (
                alert.trade_date == local_date_str and local_mins >= close_mins
            )
            if not expired:
                continue
            meta = self._open_meta.get(alert.id, {})
            last_spot = float(meta.get("last_spot", alert.ticker_price_at_alert))
            if alert.strategy == "IRON_CONDOR":
                strikes = meta.get("ic_strikes") or parse_iron_condor_strikes(alert.contract)
                fill_px = (
                    compute_iron_condor_settlement(
                        strikes[0], strikes[1], strikes[2], strikes[3], last_spot
                    )
                    if strikes is not None
                    else 0.0
                )
                reason: BacktestExitReason = "EXPIRATION"
            else:
                fill_px = float(meta.get("last_mark", alert.entry_price))
                reason = "EOD_CLOSE"
            closed_row = await self._finalize_alert_exit(
                alert,
                fill_price=fill_px,
                exit_spot=last_spot,
                exit_reason=reason,
                closed_utc=aware,
            )
            closed_items.append(closed_row)
        return closed_items

    async def process_snapshot(
        self,
        snapshot: RawMarketSnapshot,
        blackout_windows: Optional[list[BlackoutWindow]] = None,
        greeks_tier: Optional[str] = None,
        warmup_feed: Optional[ThetaDataFeed] = None,
    ) -> None:
        """Process a live ThetaData snapshot for Live Alerts (ignores MOCK snapshots)."""
        if snapshot.source != "THETADATA":
            return
        if snapshot.ticker.upper() not in self.allowed_tickers:
            return

        snap_utc = (
            snapshot.timestamp.replace(tzinfo=timezone.utc)
            if snapshot.timestamp.tzinfo is None
            else snapshot.timestamp.astimezone(timezone.utc)
        )
        ts_iso = snap_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        snap_epoch = float(snap_utc.timestamp())
        local_cst = snap_utc.astimezone(CENTRAL_TZ)
        trade_date_cst = local_cst.date().isoformat()
        t_upper = snapshot.ticker.upper()

        self._last_poll_at = ts_iso
        self._last_error = None

        session_active = is_active_live_session(snap_utc)
        if session_active:
            try:
                active_contracts: list[tuple[str, float, str]] = []
                for a in self._open_alerts.values():
                    if a.ticker != t_upper or a.status != "OPEN":
                        continue
                    if a.strategy == "IRON_CONDOR":
                        meta = self._open_meta.get(a.id, {})
                        strikes = meta.get("ic_strikes") or parse_iron_condor_strikes(a.contract)
                        if strikes is not None:
                            active_contracts.extend(
                                [
                                    (a.expiration, float(strikes[0]), "P"),
                                    (a.expiration, float(strikes[1]), "P"),
                                    (a.expiration, float(strikes[2]), "C"),
                                    (a.expiration, float(strikes[3]), "C"),
                                ]
                            )
                    else:
                        active_contracts.append(
                            (a.expiration, float(a.strike), "C" if a.strategy == "LONG_CALL" else "P")
                        )
                await asyncio.to_thread(
                    self._tick_recorder.record_snapshot,
                    ticker=t_upper,
                    trade_date_cst=trade_date_cst,
                    snap_utc=snap_utc,
                    spot=snapshot.spot,
                    vix=snapshot.vix,
                    vix1d=snapshot.vix1d,
                    chain=snapshot.chain,
                    active_contracts=active_contracts,
                )
            except Exception as exc:
                logger.debug("Live tick recorder skipped snapshot: %s", exc)
        if warmup_feed is not None and session_active:
            await self._ensure_warmup_seeded(t_upper, local_cst.date(), warmup_feed)

        tracker = self._context_trackers.get(t_upper)
        if tracker is None:
            tracker = IntradayContextTracker(momentum_lookback=self._settings.momentum_lookback_bars)
            self._context_trackers[t_upper] = tracker

        ctx: Optional[IntradaySignalSnapshot] = self._last_ctx.get(t_upper)
        bar_closed = False
        closed_bar_spot: Optional[float] = None
        mode = self._execution_mode
        if session_active:
            self._live_candle_store.update_tick(t_upper, snap_utc, snapshot.spot)
            bar_min = int(snap_epoch // 60)

            if mode == "LIVE_5S":
                if self._last_bar_minute.get(t_upper) != bar_min or ctx is None:
                    candles = self._live_candle_store.get_candles(t_upper, interval="1m")
                    if not candles:
                        candles = self._candle_store.get_candles(t_upper, interval="1m")
                    last_candle = candles[-1] if candles else None
                    open_px = last_candle.open if last_candle is not None else snapshot.spot
                    high_px = last_candle.high if last_candle is not None else snapshot.spot
                    low_px = last_candle.low if last_candle is not None else snapshot.spot
                    if len(candles) >= 2 and open_px == round(float(snapshot.spot), 2):
                        open_px = candles[-2].close
                        high_px = max(high_px, open_px)
                        low_px = min(low_px, open_px)
                    ctx = tracker.update(
                        timestamp_utc=snap_utc,
                        open_px=open_px,
                        high_px=high_px,
                        low_px=low_px,
                        close_px=snapshot.spot,
                        vix1d=snapshot.vix1d,
                        chain=snapshot.chain,
                    )
                    self._last_ctx[t_upper] = ctx
                    self._last_bar_minute[t_upper] = bar_min
                bar_closed = True
            else:
                prev_forming = self._forming_bar_minute.get(t_upper)
                if prev_forming is not None and bar_min > prev_forming:
                    candles = self._live_candle_store.get_candles(t_upper, interval="1m")
                    target_bucket = prev_forming * 60
                    completed = next((c for c in reversed(candles) if c.time == target_bucket), None)
                    if completed is None:
                        fallback_candles = self._candle_store.get_candles(t_upper, interval="1m")
                        completed = next((c for c in reversed(fallback_candles) if c.time == target_bucket), None)
                    if completed is not None and self._last_bar_minute.get(t_upper) != prev_forming:
                        pdh_live, pdl_live = await asyncio.to_thread(
                            load_prior_day_high_low,
                            self._settings.resolved_cache_dir,
                            t_upper,
                            trade_date_cst,
                        )
                        ctx = tracker.update(
                            timestamp_utc=snap_utc,
                            open_px=completed.open,
                            high_px=completed.high,
                            low_px=completed.low,
                            close_px=completed.close,
                            vix1d=snapshot.vix1d,
                            chain=snapshot.chain,
                            prev_day_high=pdh_live,
                            prev_day_low=pdl_live,
                        )
                        self._last_ctx[t_upper] = ctx
                        self._last_bar_minute[t_upper] = prev_forming
                        closed_bar_spot = completed.close
                        bar_closed = True

            # Always keep forming-bar buffer synchronized so mid-session mode switches are seamless
            self._forming_bar_minute[t_upper] = bar_min
            self._forming_vix1d[t_upper] = snapshot.vix1d
            self._forming_chain[t_upper] = snapshot.chain
            self._forming_ts[t_upper] = snap_utc

        allow_mechanical_exits = True if mode in ("HYBRID", "LIVE_5S") else bar_closed
        allow_entry_scan = (
            bar_closed
            if self._settings.long_otm_require_level_conquest
            else (True if mode == "LIVE_5S" else bar_closed)
        )

        # Prune prior-day in-memory caches on session date rollover
        if self._warmup_seeded and any(d < trade_date_cst for _, d in self._warmup_seeded):
            self._warmup_seeded = {k for k in self._warmup_seeded if k[1] >= trade_date_cst}
            self._ic_tranches_fired = {k for k in self._ic_tranches_fired if k[1] >= trade_date_cst}
            self._ic_morning_closes = {k: v for k, v in self._ic_morning_closes.items() if k[1] >= trade_date_cst}
            self._ic_morning_ref_range = {k: v for k, v in self._ic_morning_ref_range.items() if k[1] >= trade_date_cst}
            self._ic_open_vix = {k: v for k, v in self._ic_open_vix.items() if k[1] >= trade_date_cst}
            self._daily_counts = {k: v for k, v in self._daily_counts.items() if k[1] >= trade_date_cst}
            self._consecutive_losses = {k: v for k, v in self._consecutive_losses.items() if k[1] >= trade_date_cst}

        warmup_bars = tracker._bar_count
        gex_metrics = await asyncio.to_thread(compute_gex_metrics, snapshot.chain, snapshot.spot)
        macro_regime = evaluate_volatility_regime(gex_metrics.net_gex, snapshot.vix, snapshot.vix1d)
        entry_panic = is_panic_volatility(
            snapshot.vix,
            snapshot.vix1d,
            self._settings.long_otm_panic_vix1d_threshold,
        )
        sub_regime = (
            f"{'NEG_GEX' if gex_metrics.net_gex < 0.0 else 'POS_GEX'} + "
            f"{'PANIC_VOL' if entry_panic else 'CALM_CONTANGO'}"
        )

        self._ticker_telemetry[t_upper] = LiveTickerTelemetry(
            ticker=t_upper,
            spot=round(snapshot.spot, 2),
            vix=round(snapshot.vix, 2),
            vix1d=round(snapshot.vix1d, 2),
            net_gex=round(gex_metrics.net_gex, 2),
            macro_regime=macro_regime,
            sub_regime=sub_regime,
            warmup_bars=warmup_bars,
            warmup_ready=warmup_bars >= self._settings.long_otm_min_warmup_bars,
            greeks_tier=greeks_tier,
            updated_at=ts_iso,
        )

        emitted_alert_event = False

        # 1. Reprice & evaluate exits for any OPEN live alerts on this ticker
        open_for_ticker = [a for a in list(self._open_alerts.values()) if a.ticker == t_upper]
        for alert in open_for_ticker:
            meta = self._open_meta.setdefault(
                alert.id,
                {
                    "peak_mark": float(alert.entry_price),
                    "last_mark": float(alert.entry_price),
                    "last_spot": float(alert.ticker_price_at_alert),
                    "opened_epoch": _parse_iso_epoch(alert.triggered_at) or snap_epoch,
                },
            )
            local_mins_now = local_cst.hour * 60 + local_cst.minute
            close_mins_now = market_close_cst_minutes(local_cst.date())
            session_ended = (trade_date_cst > alert.trade_date) or (
                trade_date_cst == alert.trade_date and local_mins_now >= close_mins_now
            )
            if alert.strategy == "IRON_CONDOR":
                meta["last_spot"] = snapshot.spot
                if session_ended:
                    strikes = meta.get("ic_strikes") or parse_iron_condor_strikes(alert.contract)
                    payout = (
                        compute_iron_condor_settlement(
                            strikes[0], strikes[1], strikes[2], strikes[3], snapshot.spot
                        )
                        if strikes is not None
                        else 0.0
                    )
                    await self._finalize_alert_exit(
                        alert,
                        fill_price=payout,
                        exit_spot=snapshot.spot,
                        exit_reason="EXPIRATION",
                        closed_utc=snap_utc,
                    )
                    emitted_alert_event = True
                continue

            if not (allow_mechanical_exits or session_ended):
                continue

            held_minutes = max(0.0, (snap_epoch - float(meta["opened_epoch"])) / 60.0)
            temp_pos = self._build_temp_position(alert, float(meta["last_mark"]))
            current_mark, trigger = evaluate_mechanical_exit(
                temp_pos,
                snapshot.chain,
                peak_mark=float(meta["peak_mark"]),
                held_minutes=held_minutes,
                trailing_arm_multiplier=self._settings.long_otm_trailing_arm_multiplier,
                trailing_pullback_pct=self._settings.long_otm_trailing_pullback_pct,
                trailing_floor_multiplier=self._settings.long_otm_trailing_floor_multiplier,
                trailing_stage2_arm_multiplier=self._settings.long_otm_trailing_stage2_arm_multiplier,
                trailing_stage2_pullback_pct=self._settings.long_otm_trailing_stage2_pullback_pct,
                time_stop_minutes=self._settings.long_otm_time_stop_minutes,
            )
            meta["peak_mark"] = max(float(meta["peak_mark"]), current_mark)
            meta["last_mark"] = current_mark
            meta["last_spot"] = snapshot.spot

            if trigger in _TRIGGER_TO_REASON or session_ended:
                exit_reason: BacktestExitReason = (
                    _TRIGGER_TO_REASON[trigger] if trigger in _TRIGGER_TO_REASON else "EOD_CLOSE"
                )
                fill_price = (
                    min(current_mark, alert.take_profit)
                    if exit_reason == "TAKE_PROFIT" and alert.take_profit > 0.0
                    else current_mark
                )
                await self._finalize_alert_exit(
                    alert,
                    fill_price=fill_price,
                    exit_spot=snapshot.spot,
                    exit_reason=exit_reason,
                    closed_utc=snap_utc,
                )
                emitted_alert_event = True

        # 2a. Scan for 0DTE Iron Condor tranches (09:45 + 12:45 CST) when IRON_CONDOR or BOTH is active
        if session_active:
            mins_cst_live = local_cst.hour * 60 + local_cst.minute
            morning_min_live = parse_hhmm_minutes(self._settings.ic_morning_entry_cst, 585)
            window_mins_live = max(1, int(self._settings.ic_entry_window_minutes))
            if mins_cst_live >= 8 * 60 + 30 and snapshot.vix > 0.0:
                self._ic_open_vix.setdefault((t_upper, trade_date_cst), float(snapshot.vix))
            if 8 * 60 + 30 <= mins_cst_live <= morning_min_live:
                m_map = self._ic_morning_closes.setdefault((t_upper, trade_date_cst), {})
                m_map[mins_cst_live] = float(snapshot.spot)
            if (
                (t_upper, trade_date_cst) not in self._ic_morning_ref_range
                and morning_min_live <= mins_cst_live < (morning_min_live + window_mins_live)
            ):
                ref_setup = select_iron_condor(
                    chain=snapshot.chain,
                    spot=snapshot.spot,
                    ticker=t_upper,
                    tranche="MORNING",
                    wing_width=self._settings.ic_wing_width,
                    delta_min=self._settings.ic_morning_delta_min,
                    delta_max=self._settings.ic_morning_delta_max,
                    min_side_credit=self._settings.ic_min_side_credit,
                    min_short_dist_pct=0.0,
                    entry_label=self._settings.ic_morning_entry_cst,
                )
                if ref_setup is not None:
                    self._ic_morning_ref_range[(t_upper, trade_date_cst)] = (
                        float(ref_setup.put_short_strike),
                        float(ref_setup.call_short_strike),
                    )

        if session_active and self._strategy_mode in ("IRON_CONDOR", "BOTH"):
            mins_cst = local_cst.hour * 60 + local_cst.minute
            morning_min = parse_hhmm_minutes(self._settings.ic_morning_entry_cst, 585)
            afternoon_min = parse_hhmm_minutes(self._settings.ic_afternoon_entry_cst, 765)
            window_mins = max(1, int(self._settings.ic_entry_window_minutes))

            in_morning = (
                (t_upper, trade_date_cst, "MORNING") not in self._ic_tranches_fired
                and morning_min <= mins_cst < (morning_min + window_mins)
            )
            in_afternoon = (
                (t_upper, trade_date_cst, "AFTERNOON") not in self._ic_tranches_fired
                and afternoon_min <= mins_cst < (afternoon_min + window_mins)
            )
            calendar_blocked = (
                is_fomc_decision_date(trade_date_cst)
                or (self._settings.ic_skip_thursday and is_thursday_date(trade_date_cst))
                or (self._settings.ic_skip_month_end and is_month_end_trading_date(trade_date_cst))
            )
            ks_blocked = (
                self._ic_kill_switch.is_blocked()[0]
                if self._ic_kill_switch is not None
                else False
            )
            if (in_morning or in_afternoon) and not calendar_blocked and not ks_blocked:
                windows = blackout_windows if blackout_windows is not None else await self._blackouts.get_windows()
                time_cb = check_time_blackout_breakers(
                    timestamp_utc=snap_utc,
                    blackout_windows=windows,
                    simulated_et_override=snapshot.simulated_et_override,
                    force_blackout_reason=snapshot.force_blackout_reason,
                )
                if not time_cb.active:
                    morning_eff = compute_kaufman_efficiency_ratio(
                        self.get_ic_morning_closes(t_upper, trade_date_cst)
                    )
                    morning_ref_range = self.get_ic_morning_ref_range(t_upper, trade_date_cst)
                    open_vix = self.get_ic_open_vix(t_upper, trade_date_cst)
                    for tranche_name, active, d_min, d_max, entry_lbl in (
                        (
                            "MORNING",
                            in_morning,
                            self._settings.ic_morning_delta_min,
                            self._settings.ic_morning_delta_max,
                            self._settings.ic_morning_entry_cst,
                        ),
                        (
                            "AFTERNOON",
                            in_afternoon,
                            self._settings.ic_afternoon_delta_min,
                            self._settings.ic_afternoon_delta_max,
                            self._settings.ic_afternoon_entry_cst,
                        ),
                    ):
                        if not active:
                            continue
                        if tranche_name == "MORNING":
                            if self._settings.ic_skip_nfp_morning and is_nfp_friday_date(trade_date_cst):
                                continue
                            if (
                                self._settings.ic_max_morning_eff_ratio > 0.0
                                and morning_eff > self._settings.ic_max_morning_eff_ratio
                            ):
                                continue
                            contango_ok = (
                                (snapshot.vix > 0.0 and snapshot.vix1d > 0.0 and snapshot.vix1d < snapshot.vix)
                                if self._settings.ic_require_contango
                                else True
                            )
                            regime_ok = contango_ok and (0.0 < snapshot.vix1d < 26.0)
                        else:
                            if (
                                self._settings.ic_afternoon_skip_morning_breach
                                and morning_ref_range is not None
                                and (snapshot.spot <= morning_ref_range[0] or snapshot.spot >= morning_ref_range[1])
                            ):
                                continue
                            if (
                                self._settings.ic_afternoon_max_vix_chg > 0.0
                                and open_vix is not None
                                and open_vix > 0.0
                                and (snapshot.vix - open_vix) > self._settings.ic_afternoon_max_vix_chg
                            ):
                                continue
                            contango_ok = (
                                (snapshot.vix > 0.0 and snapshot.vix1d > 0.0 and snapshot.vix1d < snapshot.vix)
                                if self._settings.ic_require_contango
                                else True
                            )
                            regime_ok = contango_ok and (0.0 < snapshot.vix1d < self._settings.long_otm_panic_vix1d_threshold)
                        if not regime_ok:
                            continue

                        setup = select_iron_condor(
                            chain=snapshot.chain,
                            spot=snapshot.spot,
                            ticker=t_upper,
                            tranche=tranche_name,  # type: ignore[arg-type]
                            wing_width=self._settings.ic_wing_width,
                            delta_min=d_min,
                            delta_max=d_max,
                            min_side_credit=self._settings.ic_min_side_credit,
                            min_short_dist_pct=(
                                self._settings.ic_min_short_dist_pct if tranche_name == "MORNING" else 0.0
                            ),
                            entry_label=entry_lbl,
                        )
                        if setup is None:
                            continue

                        created = await self._db.create_live_alert(
                            trade_date=trade_date_cst,
                            triggered_at=ts_iso,
                            ticker=t_upper,
                            strategy="IRON_CONDOR",
                            contract=setup.contract,
                            expiration=setup.expiration,
                            strike=setup.put_short_strike,
                            delta=setup.put_short_delta,
                            macro_regime=macro_regime,
                            sub_regime=sub_regime,
                            ticker_price_at_alert=snapshot.spot,
                            entry_price=setup.total_credit_mid,
                            take_profit=0.0,
                            stop_loss=setup.wing_width,
                            conviction_score=None,
                            signal_reasons=setup.signal_reasons,
                            panic_mode=entry_panic,
                        )
                        self._open_alerts[created.id] = created
                        self._open_meta[created.id] = {
                            "peak_mark": float(created.entry_price),
                            "last_mark": float(created.entry_price),
                            "last_spot": float(created.ticker_price_at_alert),
                            "opened_epoch": snap_epoch,
                            "ic_strikes": (
                                setup.put_short_strike,
                                setup.put_long_strike,
                                setup.call_short_strike,
                                setup.call_long_strike,
                            ),
                        }
                        self._ic_tranches_fired.add((t_upper, trade_date_cst, tranche_name))

                        if self._alerts is not None:
                            alert_title, alert_msg, alert_details = format_iron_condor_alert_copy(setup)
                            alert_details["live_alert_id"] = created.id
                            alert_details["spot"] = round(snapshot.spot, 2)
                            alert_details["macro_regime"] = macro_regime
                            alert_details["sub_regime"] = sub_regime
                            await self._alerts.emit(
                                AlertEvent(
                                    timestamp=ts_iso,
                                    ticker=t_upper,
                                    event_type="NEW_TICKET",
                                    strategy="IRON_CONDOR",
                                    title=alert_title,
                                    message=alert_msg,
                                    details=alert_details,
                                )
                            )

                        await self.ws_hub.broadcast_json(
                            {
                                "type": "alert_created",
                                "alert": created.model_dump(),
                                "status": self.get_status(snap_utc).model_dump(),
                            }
                        )
                        emitted_alert_event = True
        # 2b. Scan for Long OTM Call/Put entries independently when LONG_OTM or BOTH is active
        if (
            session_active
            and ctx is not None
            and allow_entry_scan
            and self._strategy_mode in ("LONG_OTM", "BOTH")
        ):
            windows = blackout_windows if blackout_windows is not None else await self._blackouts.get_windows()
            time_cb = check_time_blackout_breakers(
                timestamp_utc=snap_utc,
                blackout_windows=windows,
                simulated_et_override=snapshot.simulated_et_override,
                force_blackout_reason=snapshot.force_blackout_reason,
            )
            has_open = any(
                a.ticker == t_upper
                and a.status == "OPEN"
                and a.strategy in ("LONG_CALL", "LONG_PUT")
                for a in self._open_alerts.values()
            )
            in_cooldown = snap_epoch < self._cooldown_until.get(t_upper, 0.0)
            daily_key = (t_upper, trade_date_cst)
            daily_count = self._daily_counts.get(daily_key, 0)
            consecutive_losses = self._consecutive_losses.get(daily_key, 0)

            entry_spot = (
                closed_bar_spot
                if (mode != "LIVE_5S" and closed_bar_spot is not None)
                else snapshot.spot
            )
            entry_gex = (
                await asyncio.to_thread(compute_gex_metrics, snapshot.chain, entry_spot)
                if entry_spot != snapshot.spot
                else gex_metrics
            )

            if (
                not time_cb.active
                and not has_open
                and not in_cooldown
                and daily_count < self._settings.long_otm_max_daily_trades
                and consecutive_losses < self._settings.long_otm_max_consecutive_losses
                and is_long_otm_regime_allowed(
                    self._settings.long_otm_default_regime_mode,
                    macro_regime,
                    entry_gex.net_gex,
                    snapshot.vix,
                    snapshot.vix1d,
                    self._settings.long_otm_panic_vix1d_threshold,
                )
            ):
                prev_day_high, prev_day_low = await asyncio.to_thread(
                    load_prior_day_high_low,
                    self._settings.resolved_cache_dir,
                    t_upper,
                    trade_date_cst,
                )
                ticket = select_long_otm_option(
                    chain=snapshot.chain,
                    spot=entry_spot,
                    gex=entry_gex,
                    momentum=ctx.momentum,
                    delta_min=self._settings.long_otm_delta_min,
                    delta_max=self._settings.long_otm_delta_max,
                    max_spread_ratio=self._settings.long_otm_max_spread_ratio,
                    take_profit_multiplier=self._settings.long_otm_take_profit_multiplier,
                    stop_loss_multiplier=self._settings.long_otm_stop_loss_multiplier,
                    context=ctx,
                    timestamp_utc=snap_utc,
                    ticker=t_upper,
                    min_conviction_score=self._settings.long_otm_min_conviction_score,
                    max_theta_15m_pct=self._settings.long_otm_max_theta_15m_pct,
                    max_mom_atr=self._settings.long_otm_max_mom_atr,
                    max_twap_em_ratio=self._settings.long_otm_max_twap_em_ratio,
                    entry_start_et=self._settings.long_otm_entry_start_et,
                    entry_cutoff_et=self._settings.long_otm_entry_cutoff_et,
                    min_warmup_bars=self._settings.long_otm_min_warmup_bars,
                    vix=snapshot.vix,
                    vix1d=snapshot.vix1d,
                    panic_vix1d_threshold=self._settings.long_otm_panic_vix1d_threshold,
                    panic_min_conviction_score=self._settings.long_otm_panic_min_conviction_score,
                    panic_stop_loss_multiplier=self._settings.long_otm_panic_stop_loss_multiplier,
                    require_level_conquest=self._settings.long_otm_require_level_conquest,
                    prev_day_high=prev_day_high,
                    prev_day_low=prev_day_low,
                    min_close_strength=self._settings.long_otm_min_close_strength,
                    min_ker15=self._settings.long_otm_min_ker15,
                    max_vix1d=self._settings.long_otm_max_vix1d,
                    min_norm_gamma_per_dollar=self._settings.long_otm_min_norm_gamma_per_dollar,
                )
                if ticket is not None and ticket.strategy in ("LONG_CALL", "LONG_PUT"):
                    opt_letter = "C" if ticket.strategy == "LONG_CALL" else "P"
                    contract = f"{t_upper} {ticket.long_strike:g} {opt_letter}"
                    created = await self._db.create_live_alert(
                        trade_date=trade_date_cst,
                        triggered_at=ts_iso,
                        ticker=t_upper,
                        strategy=ticket.strategy,
                        contract=contract,
                        expiration=ticket.expiration,
                        strike=ticket.long_strike,
                        delta=ticket.short_delta,
                        macro_regime=macro_regime,
                        sub_regime=sub_regime,
                        ticker_price_at_alert=snapshot.spot,
                        entry_price=ticket.max_risk,
                        take_profit=ticket.take_profit,
                        stop_loss=ticket.stop_loss,
                        conviction_score=ticket.conviction_score,
                        signal_reasons=ticket.signal_reasons,
                        panic_mode=ticket.panic_mode,
                    )
                    self._open_alerts[created.id] = created
                    self._open_meta[created.id] = {
                        "peak_mark": float(created.entry_price),
                        "last_mark": float(created.entry_price),
                        "last_spot": float(created.ticker_price_at_alert),
                        "opened_epoch": snap_epoch,
                    }
                    self._daily_counts[daily_key] = daily_count + 1

                    if self._alerts is not None:
                        alert_title, alert_msg, alert_details = format_ticket_alert_copy(
                            ticket,
                            trailing_arm_multiplier=self._settings.long_otm_trailing_arm_multiplier,
                        )
                        alert_details["live_alert_id"] = created.id
                        await self._alerts.emit(
                            AlertEvent(
                                timestamp=ts_iso,
                                ticker=t_upper,
                                event_type="NEW_TICKET",
                                strategy=ticket.strategy,
                                title=alert_title,
                                message=alert_msg,
                                details=alert_details,
                            )
                        )

                    await self.ws_hub.broadcast_json(
                        {
                            "type": "alert_created",
                            "alert": created.model_dump(),
                            "status": self.get_status(snap_utc).model_dump(),
                        }
                    )
                    emitted_alert_event = True

        if not emitted_alert_event:
            await self.ws_hub.broadcast_json(
                {
                    "type": "status",
                    "status": self.get_status(snap_utc).model_dump(),
                }
            )
