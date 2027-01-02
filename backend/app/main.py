from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time as _time
from collections import deque
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
import polars as pl
from pydantic import BaseModel

from app.alerts import AlertDispatcher
from app.config import Settings, get_settings
from app.db import Database
from app.market_calendar import has_live_0dte_expiration, is_us_market_open, market_closed_reason
from app.ingestion import CandleStore, IngestionWorker
from app.iron_condor import (
    IronCondorKillSwitchManager,
    evaluate_iron_condor_readiness,
    list_iron_condor_dates,
    run_iron_condor_backtest,
)
from app.last10m import (
    Last10mKillSwitchManager,
    evaluate_last10m_live,
    list_predicted_close_dates,
    run_last10m_backtest,
    simulate_last10m_day,
)
from app.last5m import (
    LAST5M_BAR55_MINS,
    LAST5M_CUTOFF_SECS,
    LAST5M_MOC_BASE_MINS,
    LAST5M_PRE_DQUOTE_MINS,
    LAST5M_TRIGGER_MINS,
    LAST5M_TRIGGER_SECS,
    Last5mKillSwitchManager,
    build_last5m_signal,
    evaluate_last5m_live,
    format_last5m_alert_event,
    run_last5m_backtest,
    settle_last5m_signal,
    simulate_last5m_day,
)
from app.long_strangle import (
    BONUS_DEFAULT_MAX_SPREAD_PCT,
    BONUS_ENTRY_MINS,
    BONUS_WINDOW_END_MINS,
    PRIMARY_ENTRY_MINS,
    PRIMARY_WINDOW_END_MINS,
    LongStrangleKillSwitchManager,
    build_long_strangle_signal,
    compute_am_exhaust_ratio,
    compute_prior_day_mtd_return_pct,
    evaluate_long_strangle_live,
    format_long_strangle_alert_event,
    format_long_strangle_ratchet_event,
    is_bonus_iv_vix_blocked,
    is_bonus_neg_gex_up_month_blocked,
    is_december_year_end_date,
    is_fomc_month_end_date,
    is_month_end_trading_date,
    is_primary_am_exhaustion_blocked,
    is_primary_pos_gex_pin_blocked,
    is_quarter_end_date,
    list_long_strangle_dates,
    run_long_strangle_backtest,
    simulate_long_strangle_day,
    update_long_strangle_live_mtm,
)
from app.last30m import (
    LAST30M_HARD_CUTOFF_SECS,
    LAST30M_MAX_BC_MIDDAY_FADE_PCT,
    LAST30M_MAX_BC_VIX_RATIO,
    LAST30M_MAX_RUSH_15M_PTS,
    LAST30M_MAX_VIX_SURGE_30M,
    LAST30M_MIDDAY_ANCHOR_MIN_MINS,
    LAST30M_MIDDAY_ANCHOR_MINS,
    LAST30M_PRIME_END_SECS,
    LAST30M_PRIME_START_SECS,
    LAST30M_SETTLE_SECS,
    LAST30M_STRICT_DELTA_MAX,
    LAST30M_STRICT_DELTA_MIN,
    LAST30M_STRICT_ENTRY_TIME_CST,
    LAST30M_STRICT_WING_WIDTH,
    Last30mKillSwitchManager,
    _compute_min_limit_credit,
    _extract_0dte_chain_dict,
    compute_last30m_settled_pnl,
    evaluate_last30m_live,
    format_last30m_alert_event,
    list_last30m_simulation_dates,
    read_recorded_day_open,
    run_last30m_backtest,
    simulate_last30m_day,
)
from app.midday_butterfly import (
    BUTTERFLY_HARD_CUTOFF_SECS,
    BUTTERFLY_MIN_POS_GEX,
    BUTTERFLY_SETTLE_SECS,
    BUTTERFLY_STRICT_ENTRY_TIME_CST,
    BUTTERFLY_STRICT_WING_WIDTH,
    BUTTERFLY_WINDOW_START_SECS,
    MiddayButterflyKillSwitchManager,
    compute_butterfly_settled_pnl,
    compute_morning_range_metrics,
    evaluate_midday_butterfly_live,
    format_midday_butterfly_alert_event,
    list_butterfly_simulation_dates,
    run_midday_butterfly_backtest,
    simulate_midday_butterfly_day,
)
from app.midday_diagonal import (
    MiddayDiagonalLiveAlertTracker,
    _list_cached_dates as list_diagonal_cached_dates,
    evaluate_midday_diagonal_live,
    run_midday_diagonal_backtest,
    run_midday_diagonal_simulation,
)
from app.bwb_desk import (
    BwbLiveAlertTracker,
    evaluate_bwb_live,
    list_bwb_cached_dates,
    run_bwb_backtest,
    run_bwb_simulation,
)
from app.non_me_strangle import (
    NonMeStrangleKillSwitchManager,
    NonMeStrangleLiveAlertTracker,
    evaluate_non_me_strangle_live,
    list_non_me_strangle_dates,
    run_non_me_strangle_backtest,
    run_non_me_strangle_simulation,
)
from app.call_condor import (
    CallCondorLiveAlertTracker,
    evaluate_call_condor_live,
    list_call_condor_dates,
    run_call_condor_backtest,
    run_call_condor_simulation,
)
from app.calendar_desk import (
    CalendarDeskLiveAlertTracker,
    evaluate_calendar_desk_live,
    list_calendar_desk_dates,
    run_calendar_desk_backtest,
    run_calendar_desk_simulation,
)
from app.vertical_desk import (
    VerticalDeskKillSwitchManager,
    VerticalDeskLiveAlertTracker,
    evaluate_vertical_desk_live,
    list_vertical_desk_dates,
    run_vertical_desk_backtest,
    run_vertical_desk_simulation,
)
from app.opening_dip_fade import (
    DEFAULT_DIP_THRESHOLD_PCT,
    DEFAULT_TARGET_DELTA,
    DEFAULT_WIDTH_PTS,
    OpeningDipFadeKillSwitchManager,
    evaluate_opening_dip_fade_live,
    format_opening_dip_fade_alert_event,
    list_opening_dip_fade_dates,
    run_opening_dip_fade_backtest,
    simulate_opening_dip_fade_day,
)
from app.mid_morning_gex import (
    MidMorningGexKillSwitchManager,
    evaluate_mid_morning_gex_live,
    format_mid_morning_alert_event,
    get_live_dvix_3d,
    list_mid_morning_dates,
    run_mid_morning_gex_backtest,
    simulate_mid_morning_gex_day,
)
from app.convex_call_1dte import (
    ConvexCallConcurrencyManager,
    ConvexCallKillSwitchManager,
    ConvexCallLiveConfigManager,
    evaluate_convex_call_1dte_live,
    format_convex_call_alert_event,
    format_convex_call_exit_alert_event,
    get_live_down_3d_context,
    get_live_sma50_context,
    list_convex_call_dates,
    run_convex_call_1dte_backtest,
    simulate_convex_call_1dte_day,
)
from app.gap_up_trap import (
    GapUpTrapKillSwitchManager,
    evaluate_gap_up_trap_live,
    format_gap_up_trap_alert_event,
    get_prior_session_close,
    list_gap_up_trap_dates,
    run_gap_up_trap_backtest,
    simulate_gap_up_trap_day,
)
from app.overnight_fear_dip import (
    OvernightFearDipKillSwitchManager,
    evaluate_overnight_fear_dip_live,
    format_overnight_fear_dip_alert_event,
    get_prior_close_and_sma200,
    list_overnight_fear_dip_dates,
    run_overnight_fear_dip_backtest,
    simulate_overnight_fear_dip_day,
)
from app.opening_bell_scalp import (
    OpeningBellScalpConfigManager,
    OpeningBellScalpKillSwitchManager,
    OpeningBellScalpLiveTracker,
    get_prior_day_hl,
    list_opening_bell_dates,
    run_opening_bell_scalp_backtest,
    simulate_opening_bell_scalp_day,
)
from app.vwap_theta import (
    VwapThetaConfigManager,
    VwapThetaKillSwitchManager,
    VwapThetaLiveTracker,
    list_vwap_theta_dates,
    run_vwap_theta_backtest,
    simulate_vwap_theta_day,
)
from app.long_otm import (
    LongOtmConfigManager,
    LongOtmKillSwitchManager,
    LongOtmLiveTracker,
    list_long_otm_dates,
    run_long_otm_backtest as run_long_otm_desk_backtest,
    simulate_long_otm_day,
)
from app.execution.order_worker import AlpacaExecutionEngine, AlpacaMultiAccountManager
from app.gamma_flip import (
    SCALP_TIME_STOP_MINUTES,
    GammaFlipKillSwitchManager,
    GammaFlipLiveBarTracker,
    _extract_0dte_chain_full,
    _mark_option_bid,
    evaluate_gamma_flip_live,
    evaluate_scalp_exit_step,
    format_gamma_flip_alert_event,
    format_gamma_flip_exit_alert_event,
    list_gamma_flip_simulation_dates,
    load_gamma_flip_config,
    mark_live_option_bid_guarded,
    run_gamma_flip_backtest,
    save_gamma_flip_config,
    simulate_gamma_flip_day,
)
from app.wall_break import (
    WallBreakKillSwitchManager,
    WallBreakLiveBarTracker,
    evaluate_wall_break_live,
    format_wall_break_alert_event,
    list_wall_break_simulation_dates,
    run_wall_break_backtest,
    settle_wall_break_payout,
    simulate_wall_break_day,
)
from app.consolidated_alerts import build_consolidated_live_alerts
from app.eod_backfill import EodBackfillScheduler
from app.consolidated_replay import (
    list_consolidated_simulation_dates,
    run_consolidated_alerts_backtest,
    simulate_consolidated_alerts_day,
)
from app.crowded_flow import (
    CROWDED_FLOW_CUTOFF_SECS,
    CROWDED_FLOW_DEFAULT_OFI_THRESHOLD,
    CROWDED_FLOW_DEFAULT_OTM_PTS,
    CROWDED_FLOW_SETTLE_SECS,
    CROWDED_FLOW_WINDOW_START_SECS,
    CROWDED_FLOW_WING_WIDTH,
    CrowdedFlowLiveTracker,
    compute_crowded_flow_settled_pnl,
    evaluate_crowded_flow_live,
    fetch_and_cache_crowded_flow_day,
    format_crowded_flow_alert_event,
    list_crowded_flow_dates,
    run_crowded_flow_backtest,
    simulate_crowded_flow_day,
    sync_crowded_flow_dates,
)
from app.predicted_close import (
    POST_MOC_BAR50_MINS,
    POST_MOC_BASE_MINS,
    POST_MOC_CUTOFF_SECS,
    POST_MOC_TRIGGER_SECS,
    build_post_moc_signal,
    build_predicted_close_history,
    evaluate_post_moc_live_status,
    evaluate_predicted_close_day,
    format_post_moc_alert_event,
    read_recorded_spot_at_minute,
    settle_post_moc_signal,
)
from app.live_alerts import (
    CENTRAL_TZ,
    LiveAlertEngine,
    compute_live_alerts_summary,
)
from app.models import (
    AlertEvent,
    BlackoutWindow,
    CandleBar,
    ConsolidatedBacktestRequest,
    ConsolidatedBacktestResponse,
    ConsolidatedLiveAlertsResponse,
    ConsolidatedSimRequest,
    ConsolidatedSimResponse,
    CrowdedFlowBacktestRequest,
    CrowdedFlowBacktestResponse,
    CrowdedFlowLiveResponse,
    CrowdedFlowSimRequest,
    CrowdedFlowSimResponse,
    CrowdedFlowSyncRequest,
    CrowdedFlowSyncResponse,
    CrowdedFlowTriggeredAlert,
    GammaFlipKillSwitchState,
    GexHistoryResponse,
    PostMocSignal,
    PostMocTriggeredAlert,
    PredictedCloseDayResponse,
    PredictedCloseHistoryResponse,
    Last5mBacktestRequest,
    Last5mBacktestResponse,
    IronCondorBacktestRequest,
    IronCondorBacktestResponse,
    IronCondorKillSwitchState,
    IronCondorLiveReadiness,
    Last5mKillSwitchState,
    Last5mLiveResponse,
    Last5mSimRequest,
    Last5mSimResponse,
    Last5mTriggeredAlert,
    LongStrangleBacktestRequest,
    LongStrangleBacktestResponse,
    LongStrangleKillSwitchRearmRequest,
    LongStrangleKillSwitchStatus,
    LongStrangleLiveResponse,
    LongStrangleSimRequest,
    LongStrangleSimResponse,
    LongStrangleTriggeredAlert,
    Last10mBacktestRequest,
    Last10mBacktestResponse,
    Last10mKillSwitchState,
    Last10mLiveResponse,
    Last10mSimRequest,
    Last10mSimResponse,
    Last30mBacktestRequest,
    Last30mBacktestResponse,
    Last30mKillSwitchState,
    Last30mLiveResponse,
    Last30mSimRequest,
    Last30mSimResponse,
    Last30mTriggeredAlert,
    MiddayButterflyBacktestRequest,
    MiddayButterflyBacktestResponse,
    MiddayButterflyKillSwitchState,
    MiddayButterflyLiveResponse,
    MiddayButterflySimRequest,
    MiddayButterflySimResponse,
    MiddayButterflyTriggeredAlert,
    MiddayDiagonalBacktestRequest,
    MiddayDiagonalBacktestResponse,
    MiddayDiagonalLiveResponse,
    MiddayDiagonalSimRequest,
    MiddayDiagonalSimResponse,
    MiddayDiagonalTriggeredAlert,
    OpeningDipFadeBacktestRequest,
    OpeningDipFadeBacktestResponse,
    OpeningDipFadeKillSwitchState,
    OpeningDipFadeLiveResponse,
    OpeningDipFadeSimRequest,
    OpeningDipFadeSimResponse,
    OpeningDipFadeTriggeredAlert,
    MidMorningBacktestRequest,
    MidMorningBacktestResponse,
    MidMorningGexLiveResponse,
    GapUpTrapBacktestRequest,
    GapUpTrapBacktestResponse,
    GapUpTrapLiveResponse,
    GapUpTrapSimRequest,
    GapUpTrapSimResponse,
    GapUpTrapTriggeredAlert,
    OvernightFearDipBacktestRequest,
    OvernightFearDipBacktestResponse,
    OvernightFearDipLiveResponse,
    OvernightFearDipSimRequest,
    OvernightFearDipSimResponse,
    OvernightFearDipTriggeredAlert,
    OpeningBellScalpBacktestRequest,
    OpeningBellScalpBacktestResponse,
    OpeningBellScalpConfig,
    OpeningBellScalpConfigUpdate,
    OpeningBellScalpLiveResponse,
    OpeningBellScalpSimRequest,
    OpeningBellScalpSimResponse,
    OpeningScalpBracket,
    OpeningScalpDeltaTier,
    OpeningScalpInstrument,
    VwapThetaBacktestRequest,
    VwapThetaBacktestResponse,
    VwapThetaConfig,
    VwapThetaConfigUpdate,
    VwapThetaDeltaTier,
    VwapThetaExitMode,
    VwapThetaGuardrailMode,
    VwapThetaInstrument,
    VwapThetaLiveResponse,
    VwapThetaSimRequest,
    VwapThetaSimResponse,
    VwapThetaWidth,
    LongOtmDeskBacktestRequest,
    LongOtmDeskBacktestResponse,
    LongOtmConfig,
    LongOtmConfigUpdate,
    LongOtmGuardrailMode,
    LongOtmInstrument,
    LongOtmLiveResponse,
    LongOtmSimRequest,
    LongOtmSimResponse,
    ExecutionConfig,
    ExecutionAccountLane,
    ExecutionConfig,
    ExecutionConfigUpdate,
    ExecutionFlattenResponse,
    ExecutionIntentRecord,
    ExecutionMultiStatusResponse,
    ExecutionStatusResponse,
    SimpleKillSwitchStatus,
    MidMorningKillSwitchStatus,
    MidMorningSimRequest,
    MidMorningSimResponse,
    MidMorningTriggeredAlert,
    ConvexCallBacktestRequest,
    ConvexCallBacktestResponse,
    ConvexCallC1Variant,
    ConvexCallKillSwitchStatus,
    ConvexCallLiveConfig,
    ConvexCallLiveConfigUpdate,
    ConvexCallLiveResponse,
    ConvexCallSimRequest,
    ConvexCallSimResponse,
    ConvexCallTriggeredAlert,
    BwbBacktestRequest,
    BwbBacktestResponse,
    BwbLiveResponse,
    BwbSimRequest,
    BwbSimResponse,
    BwbTriggeredAlert,
    NonMeStrangleBacktestRequest,
    NonMeStrangleBacktestResponse,
    NonMeStrangleKillSwitchRearmRequest,
    NonMeStrangleKillSwitchState,
    NonMeStrangleLiveResponse,
    NonMeStranglePreset,
    NonMeStrangleSimRequest,
    NonMeStrangleSimResponse,
    NonMeStrangleTriggeredAlert,
    CallCondorBacktestRequest,
    CallCondorBacktestResponse,
    CallCondorLiveResponse,
    CallCondorSimRequest,
    CallCondorSimResponse,
    CallCondorTriggeredAlert,
    CalendarDeskBacktestRequest,
    CalendarDeskBacktestResponse,
    CalendarDeskLiveResponse,
    CalendarDeskSimRequest,
    CalendarDeskSimResponse,
    CalendarDeskTriggeredAlert,
    VerticalDeskBacktestRequest,
    VerticalDeskBacktestResponse,
    VerticalDeskKillSwitchRearmRequest,
    VerticalDeskKillSwitchStatus,
    VerticalDeskLiveResponse,
    VerticalDeskSimRequest,
    VerticalDeskSimResponse,
    VerticalDeskTriggeredAlert,
    GammaFlipBacktestRequest,
    GammaFlipBacktestResponse,
    GammaFlipConfig,
    GammaFlipDeltaTier,
    GammaFlipLiveResponse,
    GammaFlipSideMode,
    GammaFlipSimRequest,
    GammaFlipSimResponse,
    GammaFlipTriggeredAlert,
    WallBreakBacktestRequest,
    WallBreakBacktestResponse,
    WallBreakKillSwitchState,
    WallBreakLiveResponse,
    WallBreakSideMode,
    WallBreakSimRequest,
    WallBreakSimResponse,
    WallBreakTriggeredAlert,
    LiveAlertsHistoryDatesResponse,
    LiveAlertsHistoryResponse,
    LiveAlertsSnapshotResponse,
    LiveExecutionModeRequest,
    LiveFeedToggleRequest,
    LiveSessionStatus,
    LiveStrategyModeRequest,
    LongOtmBacktestRequest,
    LongOtmBacktestResponse,
    LongOtmRangeBacktestRequest,
    LongOtmTriggeredTicket,
    MarketStatePayload,
    MockScenario,
    OpeningBellScalpActiveTicket,
    RawMarketSnapshot,
    SimControlRequest,
    SimLiveAlertControlRequest,
    SimLiveAlertSessionInfo,
    SimLiveAlertStartRequest,
    SimRunDetail,
    SimRunRecord,
    SimStartRequest,
    TrackedPosition,
    VwapThetaTriggeredTicket,
)
from app.market_calendar import is_us_half_day, market_close_cst_minutes
from app.quant_engine import compute_gex_metrics, evaluate_volatility_regime, load_intraday_gex_history
from app.safety_utils import resolve_live_exit_bid
from app.simulation import (
    SimulationDataError,
    SimulationManager,
    ThetaDataHistoricalLoader,
)
from app.strategy import (
    BlackoutConfigLoader,
    IntradayContextTracker,
    check_circuit_breakers,
    check_time_blackout_breakers,
    compute_position_pnl,
    evaluate_mechanical_exit,
    format_exit_alert_copy,
    format_ticket_alert_copy,
    is_calm_contango_regime,
    is_long_option_strategy,
    is_long_otm_regime_allowed,
    load_prior_day_high_low,
    select_credit_spread,
    select_long_otm_option,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger("zero-dte-engine")


_SAFE_TICKER_RE = re.compile(r"^[A-Z0-9]{1,10}$")
_OVERNIGHT_CC1_SETTING_KEY = "overnight_convex_call_1dte_v1"
_OVERNIGHT_OFD_SETTING_KEY = "overnight_fear_dip_1dte_v1"
_ACTIVE_INTRADAY_TICKETS_KEY = "active_intraday_desk_tickets_v1"


def _validate_safe_ticker(ticker: str) -> str:
    clean = (ticker or "").strip().upper()
    if not _SAFE_TICKER_RE.match(clean):
        raise HTTPException(status_code=400, detail=f"Invalid ticker '{ticker}'. Must be 1-10 alphanumeric characters.")
    return clean


class WebSocketHub:
    """Non-blocking WebSocket broadcaster partitioned by ticker subscription."""

    def __init__(self, max_connections: int = 64) -> None:
        self._connections: dict[WebSocket, str] = {}
        self._max_connections = max_connections

    @property
    def client_count(self) -> int:
        return len(self._connections)

    async def connect(self, websocket: WebSocket, ticker: str) -> bool:
        if len(self._connections) >= self._max_connections:
            await websocket.close(code=1013, reason="Too many WebSocket connections")
            return False
        await websocket.accept()
        self._connections[websocket] = ticker.upper()
        return True

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.pop(websocket, None)

    async def broadcast(self, payload: MarketStatePayload) -> None:
        if not self._connections:
            return
        message = payload.model_dump_json()
        targets = [
            ws
            for ws, sub_ticker in list(self._connections.items())
            if sub_ticker == payload.ticker.upper()
        ]
        if not targets:
            return

        async def _send_one(ws: WebSocket) -> Optional[WebSocket]:
            try:
                await asyncio.wait_for(ws.send_text(message), timeout=2.0)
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


class EngineRuntime:
    """Coordinates decoupled ingestion, Polars quant evaluation, strategy, DB, webhooks, and WS."""

    def __init__(
        self,
        settings: Settings,
        sim_loader: Optional[ThetaDataHistoricalLoader] = None,
    ) -> None:
        self.settings = settings
        self.db = Database(settings.resolved_database_path)
        self.alerts = AlertDispatcher(settings, self.db)
        self.blackouts = BlackoutConfigLoader(settings.resolved_blackouts_path)
        self.candle_store = CandleStore()
        self.ws_hub = WebSocketHub()
        self._iron_condor_ks = IronCondorKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "iron_condor_kill_switch_state.json",
        )
        self.live_alerts = LiveAlertEngine(
            settings=settings,
            db=self.db,
            blackouts=self.blackouts,
            candle_store=self.candle_store,
            alert_dispatcher=self.alerts,
            ic_kill_switch=self._iron_condor_ks,
        )
        self.simulation = SimulationManager(
            settings=settings,
            db=self.db,
            blackouts=self.blackouts,
            loader=sim_loader,
        )

        self._snapshot_queue: asyncio.Queue[RawMarketSnapshot] = asyncio.Queue(maxsize=16)
        self.ingestion = IngestionWorker(settings, self.candle_store, self._snapshot_queue)

        self.latest_states: dict[str, MarketStatePayload] = {}
        self.latest_snapshots: dict[str, RawMarketSnapshot] = {}
        self.execution = AlpacaMultiAccountManager(
            settings=settings,
            db=self.db,
            get_latest_snapshot=lambda sym: self.latest_snapshots.get(sym.strip().upper()),
            fetch_xsp_snapshot=self._fetch_on_demand_xsp_snapshot,
            push_notify=self.alerts.send_execution_notification,
        )
        self.alerts.register_execution_listener(self.execution.on_alert_event)
        self._session_day_opens: dict[tuple[str, str], float] = {}
        self._last30m_ks = Last30mKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "last30m_kill_switch_state.json",
        )
        self._last30m_fired_by_date: dict[str, Last30mTriggeredAlert] = {}
        self._last30m_fired_dates_from_db: set[str] = set()
        self._midday_butterfly_ks = MiddayButterflyKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "midday_butterfly_kill_switch_state.json",
        )
        self._butterfly_fired_by_date: dict[str, MiddayButterflyTriggeredAlert] = {}
        self._butterfly_fired_dates_from_db: set[str] = set()
        self._diagonal_tracker = MiddayDiagonalLiveAlertTracker()
        self._diagonal_fired_by_date: dict[str, MiddayDiagonalTriggeredAlert] = {}
        self._bwb_tracker = BwbLiveAlertTracker()
        self._bwb_fired_by_date: dict[str, list[BwbTriggeredAlert]] = {}
        self._non_me_strangle_ks = NonMeStrangleKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "non_me_strangle_kill_switch_state.json",
        )
        self._non_me_strangle_tracker = NonMeStrangleLiveAlertTracker("RETAIL_CAP")
        self._non_me_strangle_fired_by_date: dict[str, list[NonMeStrangleTriggeredAlert]] = {}
        self._call_condor_tracker = CallCondorLiveAlertTracker()
        self._call_condor_fired_by_date: dict[str, list[CallCondorTriggeredAlert]] = {}
        self._calendar_desk_tracker = CalendarDeskLiveAlertTracker()
        self._calendar_desk_fired_by_date: dict[str, list[CalendarDeskTriggeredAlert]] = {}
        self._vertical_desk_ks = VerticalDeskKillSwitchManager(
            cache_dir=self.settings.resolved_cache_dir,
            state_path=self.settings.resolved_database_path.parent / "vertical_desk_kill_switch.json",
        )
        self._vertical_desk_tracker = VerticalDeskLiveAlertTracker(
            self.settings.resolved_cache_dir,
            kill_switch=self._vertical_desk_ks,
        )
        self._vertical_desk_fired_by_date: dict[str, list[VerticalDeskTriggeredAlert]] = {}
        self._opening_dip_fade_ks = OpeningDipFadeKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "opening_dip_fade_kill_switch_state.json",
        )
        self._opening_dip_fade_open_spot_by_date: dict[str, float] = {}
        self._opening_dip_fade_fired_by_date: dict[str, OpeningDipFadeTriggeredAlert] = {}
        self._opening_dip_fade_fired_dates_from_db: set[str] = set()
        self._opening_dip_fade_settled_dates: set[str] = set()
        self._mid_morning_gex_ks = MidMorningGexKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "mid_morning_gex_kill_switch_state.json",
        )
        self._mid_morning_gex_open_spot_by_date: dict[str, float] = {}
        self._mid_morning_gex_fired_by_date: dict[str, dict[str, MidMorningTriggeredAlert]] = {}
        self._mid_morning_gex_fired_keys_from_db: set[tuple[str, str]] = set()
        self._mid_morning_gex_settled_keys: set[tuple[str, str]] = set()
        self._convex_call_1dte_ks = ConvexCallKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "convex_call_1dte_kill_switch_state.json",
        )
        self._convex_call_1dte_conc = ConvexCallConcurrencyManager(
            state_path=self.settings.resolved_database_path.parent / "convex_call_1dte_state.json",
        )
        self._convex_call_1dte_cfg = ConvexCallLiveConfigManager(
            config_path=self.settings.resolved_database_path.parent / "convex_call_1dte_config.json",
        )
        self._convex_call_1dte_open_spot_by_date: dict[str, float] = {}
        self._convex_call_1dte_fired_by_date: dict[str, dict[str, ConvexCallTriggeredAlert]] = {}
        self._convex_call_1dte_fired_keys_from_db: set[tuple[str, str]] = set()
        self._convex_call_1dte_open_overnight: list[ConvexCallTriggeredAlert] = []
        self._convex_call_zero_bid_streaks: dict[str, int] = {}
        self._gap_up_trap_ks = GapUpTrapKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "gap_up_trap_kill_switch_state.json",
        )
        self._gap_up_trap_ib_spots_by_date: dict[str, list[float]] = {}
        self._gap_up_trap_fired_by_date: dict[str, GapUpTrapTriggeredAlert] = {}
        self._gap_up_trap_fired_dates_from_db: set[str] = set()
        self._gap_up_trap_settled_dates: set[str] = set()
        self._overnight_fear_dip_ks = OvernightFearDipKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "overnight_fear_dip_kill_switch_state.json",
        )
        self._overnight_fear_dip_fired_by_date: dict[str, OvernightFearDipTriggeredAlert] = {}
        self._overnight_fear_dip_last_exp: Optional[str] = None
        self._overnight_fear_dip_settled_dates: set[str] = set()
        self._opening_bell_scalp_cfg = OpeningBellScalpConfigManager(
            config_path=self.settings.resolved_database_path.parent / "opening_bell_scalp_config.json",
        )
        self._opening_bell_scalp_ks = OpeningBellScalpKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "opening_bell_scalp_kill_switch_state.json",
        )
        self._opening_bell_scalp_tracker = OpeningBellScalpLiveTracker()
        self._opening_bell_scalp_ks_recorded: set[str] = set()
        self._vwap_theta_cfg = VwapThetaConfigManager(
            config_path=self.settings.resolved_database_path.parent / "vwap_theta_config.json",
        )
        self._vwap_theta_ks = VwapThetaKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "vwap_theta_kill_switch_state.json",
        )
        self._vwap_theta_tracker = VwapThetaLiveTracker()
        self._vwap_theta_ks_recorded: set[str] = set()
        self._long_otm_cfg = LongOtmConfigManager(
            config_path=self.settings.resolved_database_path.parent / "long_otm_config.json",
        )
        self._long_otm_ks = LongOtmKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "long_otm_kill_switch_state.json",
        )
        self._long_otm_tracker = LongOtmLiveTracker(self.settings)
        self._long_otm_ks_recorded: set[str] = set()
        self._seeded_intraday_dates: set[str] = set()
        self._wall_break_ks = WallBreakKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "wall_break_kill_switch_state.json",
        )
        self._wall_break_bar_tracker = WallBreakLiveBarTracker()
        self._wall_break_fired_by_date: dict[str, WallBreakTriggeredAlert] = {}
        self._wall_break_fired_dates_from_db: set[str] = set()
        self._gamma_flip_config_path = self.settings.resolved_database_path.parent / "gamma_flip_config.json"
        self._gamma_flip_config: GammaFlipConfig = load_gamma_flip_config(self._gamma_flip_config_path)
        self._gamma_flip_ks = GammaFlipKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "gamma_flip_kill_switch_state.json",
        )
        self._gamma_flip_bar_tracker = GammaFlipLiveBarTracker()
        self._gamma_flip_fired_by_date: dict[str, GammaFlipTriggeredAlert] = {}
        self._gamma_flip_fired_dates_from_db: set[str] = set()
        self._gamma_flip_zero_bid_streaks: dict[str, int] = {}
        self._post_moc_1449_spot: dict[tuple[str, str], float] = {}
        self._post_moc_1450_spot: dict[tuple[str, str], float] = {}
        self._post_moc_ks = Last10mKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "last10m_kill_switch_state.json",
        )
        self._post_moc_fired_by_date: dict[str, PostMocTriggeredAlert] = {}
        self._post_moc_fired_dates_from_db: set[str] = set()
        self._crowded_flow_tracker = CrowdedFlowLiveTracker(self.settings.resolved_live_ticks_dir)
        self._crowded_flow_fired_by_date: dict[str, CrowdedFlowTriggeredAlert] = {}
        self._crowded_flow_fired_dates_from_db: set[str] = set()
        self._last5m_1454_spot: dict[tuple[str, str], float] = {}
        self._last5m_1455_close_spot: dict[tuple[str, str], float] = {}
        self._last5m_ks = Last5mKillSwitchManager(
            state_path=self.settings.resolved_database_path.parent / "last5m_kill_switch_state.json",
        )
        self._last5m_fired_by_date: dict[str, Last5mTriggeredAlert] = {}
        self._last5m_fired_dates_from_db: set[str] = set()
        self._long_strangle_fired_by_key: dict[tuple[str, str], LongStrangleTriggeredAlert] = {}
        self._long_strangle_fired_keys_from_db: set[tuple[str, str]] = set()
        self._long_strangle_mtd_cache: dict[tuple[str, str], Optional[float]] = {}
        self._long_strangle_ks = LongStrangleKillSwitchManager(
            cache_dir=self.settings.resolved_cache_dir,
            state_path=self.settings.resolved_database_path.parent / "long_strangle_kill_switch.json",
        )
        self._open_positions: dict[int, TrackedPosition] = {}
        self._positions_lock = asyncio.Lock()
        self._last_pruned_cst_date: str = ""
        self._emitted_ticket_keys: dict[str, str] = {}
        self._context_trackers: dict[str, IntradayContextTracker] = {}
        self._last_ctx_by_ticker: dict[str, IntradaySignalSnapshot] = {}
        self._last_ctx_bar_minute: dict[str, int] = {}
        self._pos_meta: dict[int, dict[str, float]] = {}
        self._otm_cooldown_until: dict[str, float] = {}
        self._otm_daily_counts: dict[tuple[str, str], int] = {}
        self._otm_consecutive_losses: dict[tuple[str, str], int] = {}
        self._eval_task: Optional[asyncio.Task[None]] = None
        self._prewarm_task: Optional[asyncio.Task[None]] = None
        self._seed_ks_task: Optional[asyncio.Task[None]] = None
        self._ws_tickets: dict[str, float] = {}
        self.eod_backfill = EodBackfillScheduler(
            self.settings,
            loader=self.simulation._loader,
            on_backfill_complete=self._schedule_challenge_prewarm,
        )

    async def start(self) -> None:
        await self.db.init()
        await self.alerts.start()

        # Rehydrate open paper positions from SQLite on startup
        for pos in await self.db.get_open_positions():
            self._open_positions[pos.id] = pos

        # Rehydrate persisted overnight 1DTE open positions (Convex Call 1DTE + Overnight Fear-Dip)
        try:
            raw_cc1 = await self.db.get_app_setting(_OVERNIGHT_CC1_SETTING_KEY)
            if raw_cc1:
                items = json.loads(raw_cc1)
                if isinstance(items, list):
                    self._convex_call_1dte_open_overnight = [
                        ConvexCallTriggeredAlert.model_validate(item) for item in items
                    ]
        except Exception as exc:
            logger.warning("Failed to restore overnight CONVEX_CALL_1DTE positions: %s", exc)
        try:
            raw_ofd = await self.db.get_app_setting(_OVERNIGHT_OFD_SETTING_KEY)
            if raw_ofd:
                items = json.loads(raw_ofd)
                if isinstance(items, dict):
                    for d_k, v_obj in items.items():
                        tr_restored = OvernightFearDipTriggeredAlert.model_validate(v_obj)
                        self._overnight_fear_dip_fired_by_date[str(d_k)] = tr_restored
                        if tr_restored.expiration:
                            self._overnight_fear_dip_last_exp = tr_restored.expiration
        except Exception as exc:
            logger.warning("Failed to restore overnight OVERNIGHT_FEAR_DIP positions: %s", exc)

        # Rehydrate persisted active intraday tickets (prevents mid-day restarts from orphaning stops/trails!)
        today_cst_start = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        try:
            raw_intra = await self.db.get_app_setting(_ACTIVE_INTRADAY_TICKETS_KEY)
            if raw_intra:
                blob = json.loads(raw_intra)
                if isinstance(blob, dict) and blob.get("session_date") == today_cst_start:
                    for item in blob.get("gamma_flip") or []:
                        gf_t = GammaFlipTriggeredAlert.model_validate(item)
                        self._gamma_flip_fired_by_date[gf_t.session_date] = gf_t
                        self._gamma_flip_fired_dates_from_db.add(gf_t.session_date)
                    for k_str, item in (blob.get("long_strangle_me") or {}).items():
                        ls_t = LongStrangleTriggeredAlert.model_validate(item)
                        self._long_strangle_fired_by_key[(ls_t.date, ls_t.tranche)] = ls_t
                        self._long_strangle_fired_keys_from_db.add((ls_t.date, ls_t.tranche))
                    vt_items = [VwapThetaTriggeredTicket.model_validate(x) for x in (blob.get("vwap_theta") or [])]
                    if vt_items:
                        self._vwap_theta_tracker.restore_tickets(vt_items)
                    if blob.get("long_otm"):
                        self._long_otm_tracker.restore_ticket(LongOtmTriggeredTicket.model_validate(blob["long_otm"]))
                    if blob.get("opening_bell_scalp"):
                        self._opening_bell_scalp_tracker.restore_ticket(
                            OpeningBellScalpActiveTicket.model_validate(blob["opening_bell_scalp"])
                        )
                    vd_items = [VerticalDeskTriggeredAlert.model_validate(x) for x in (blob.get("vertical_desk") or [])]
                    if vd_items:
                        self._vertical_desk_tracker.restore_triggered(vd_items)
                        self._vertical_desk_fired_by_date[today_cst_start] = vd_items
        except Exception as exc:
            logger.warning("Failed to restore persisted active intraday desk tickets: %s", exc)

        # Rehydrate any already-fired desk dates from SQLite (limit=400 covers active full-session days)
        for ev in await self.db.get_recent_alerts(limit=400):
            tag = ev.details.get("source_tag")
            s_date = str(ev.details.get("session_date") or "").strip()
            if tag == "LAST_30_MINS" and s_date:
                self._last30m_fired_dates_from_db.add(s_date)
            elif tag == "MIDDAY_BUTTERFLY" and s_date:
                self._butterfly_fired_dates_from_db.add(s_date)
            elif tag == "WALL_BREAK" and s_date:
                self._wall_break_fired_dates_from_db.add(s_date)
            elif tag == "GAMMA_FLIP" and s_date:
                self._gamma_flip_fired_dates_from_db.add(s_date)
            elif tag == "POST_MOC" and s_date:
                self._post_moc_fired_dates_from_db.add(s_date)
            elif tag == "CROWDED_FLOW" and s_date:
                self._crowded_flow_fired_dates_from_db.add(s_date)
            elif tag == "LAST_5_MINS" and s_date:
                self._last5m_fired_dates_from_db.add(s_date)
            elif tag == "LONG_STRANGLE_ME" and s_date:
                tr_k = str(ev.details.get("tranche") or "").strip()
                if tr_k:
                    self._long_strangle_fired_keys_from_db.add((s_date, tr_k))
            elif tag == "OPENING_DIP_FADE" and s_date:
                self._opening_dip_fade_fired_dates_from_db.add(s_date)
            elif tag == "MID_MORNING_GEX" and s_date:
                tr_k = str(ev.details.get("tranche") or "").strip()
                if tr_k:
                    self._mid_morning_gex_fired_keys_from_db.add((s_date, tr_k))
            elif tag == "GAP_UP_TRAP" and s_date:
                self._gap_up_trap_fired_dates_from_db.add(s_date)
            elif tag == "CONVEX_CALL_1DTE" and s_date and ev.event_type == "NEW_TICKET":
                tr_k = str(ev.details.get("tranche") or "").strip()
                if tr_k:
                    self._convex_call_1dte_fired_keys_from_db.add((s_date, tr_k))
            elif tag == "MIDDAY_DIAGONAL" and s_date:
                self._diagonal_tracker.mark_fired_from_db(s_date)
            elif tag == "BWB_DESK" and s_date:
                tr_k = str(ev.details.get("tranche") or "").strip()
                if tr_k:
                    self._bwb_tracker.mark_fired_from_db(s_date, tr_k)
            elif tag == "NON_ME_STRANGLE" and s_date:
                tr_k = str(ev.details.get("tranche") or "").strip()
                if tr_k:
                    self._non_me_strangle_tracker.mark_fired_from_db(s_date, tr_k)
            elif tag == "CALL_CONDOR_PIN" and s_date:
                tr_k = str(ev.details.get("tranche") or "").strip()
                if tr_k:
                    self._call_condor_tracker.mark_fired_from_db(s_date, tr_k)
            elif tag == "CALENDAR_DESK" and s_date:
                tr_k = str(ev.details.get("tranche") or "").strip()
                if tr_k:
                    self._calendar_desk_tracker.mark_fired_from_db(s_date, tr_k)
            elif tag == "VERTICAL_DESK" and s_date:
                tr_k = str(ev.details.get("tranche") or "").strip()
                if tr_k:
                    self._vertical_desk_tracker.mark_fired_from_db(s_date, tr_k)

        await self.live_alerts.start()
        await self.execution.start()
        self._eval_task = asyncio.create_task(self._evaluation_loop(), name="quant-evaluator")
        self.ingestion.start()
        self.eod_backfill.start()
        async def _seed_kill_switches_sequentially() -> None:
            cache_dir = self.settings.resolved_cache_dir
            for name, fn in (
                ("non-me-ks", self._non_me_strangle_ks.seed_from_backtest),
                ("midday-butterfly-ks", self._midday_butterfly_ks.seed_from_backtest),
                ("gamma-flip-ks", self._gamma_flip_ks.seed_from_backtest),
                ("wall-break-ks", self._wall_break_ks.seed_from_backtest),
            ):
                try:
                    await asyncio.to_thread(fn, cache_dir, "SPX")
                except Exception as exc:
                    logger.warning("Background kill-switch seed failed for %s: %s", name, exc)
                await asyncio.sleep(0.2)

        if not self.settings.skip_startup_ks_seed:
            self._seed_ks_task = asyncio.create_task(_seed_kill_switches_sequentially(), name="seed-kill-switches")
        else:
            logger.info("Skipping heavy startup Parquet kill-switch seeding (SKIP_STARTUP_KS_SEED=true)")

        if not self.settings.mock_mode:
            self._schedule_challenge_prewarm()

        logger.info("EngineRuntime started (mock_mode=%s)", self.settings.mock_mode)

    def _schedule_challenge_prewarm(self, _downloaded_dates: Optional[list[str]] = None) -> None:
        if self._prewarm_task is not None and not self._prewarm_task.done():
            return
        self._prewarm_task = asyncio.create_task(
            self._run_challenge_prewarm(),
            name="prewarm-3k-5k-historical",
        )

    async def _run_challenge_prewarm(self) -> None:
        from app.consolidated_replay import prewarm_challenge_historical_caches

        await asyncio.sleep(1.5)
        try:
            timings = await prewarm_challenge_historical_caches(
                cache_dir=self.settings.resolved_cache_dir,
                ticker="SPX",
                sim_manager=self.simulation,
                live_ticks_dir=self.settings.resolved_live_ticks_dir,
            )
            logger.info(
                "Pre-warmed Historical 3K & 5K Challenge caches (3K=%.2fs, 5K=%.2fs)",
                timings.get("3K", 0.0),
                timings.get("5K", 0.0),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Background 3K/5K historical cache pre-warm skipped: %s", exc)

    async def stop(self) -> None:
        # 1. Stop inbound snapshot ingestion & evaluation loop first so no new desk alerts emit during teardown
        await self.ingestion.stop()
        if self._eval_task is not None:
            self._eval_task.cancel()
            try:
                await self._eval_task
            except asyncio.CancelledError:
                pass
            self._eval_task = None
        # 2. Stop EOD backfill & background prewarm / KS seed tasks
        await self.eod_backfill.stop()
        if self._prewarm_task is not None:
            self._prewarm_task.cancel()
            try:
                await self._prewarm_task
            except (asyncio.CancelledError, Exception):
                pass
            self._prewarm_task = None
        if self._seed_ks_task is not None:
            self._seed_ks_task.cancel()
            try:
                await self._seed_ks_task
            except (asyncio.CancelledError, Exception):
                pass
            self._seed_ks_task = None
        # 3. Stop downstream alert/execution/simulation workers while SQLite DB is still open
        await self.live_alerts.stop()
        await self.execution.stop()
        await self.simulation.shutdown()
        await self.alerts.stop()
        # 4. Close SQLite DB last
        await self.db.close()
        logger.info("EngineRuntime stopped")

    def _prune_stale_session_dicts(self, today_cst: str) -> None:
        """Prune prior-day in-memory anchor/session dictionaries on CST date rollover."""
        if not today_cst or self._last_pruned_cst_date == today_cst:
            return
        self._last_pruned_cst_date = today_cst
        for d_tuple in (
            self._session_day_opens,
            self._post_moc_1449_spot,
            self._post_moc_1450_spot,
            self._last5m_1454_spot,
            self._last5m_1455_close_spot,
            self._otm_daily_counts,
            self._otm_consecutive_losses,
            self._long_strangle_mtd_cache,
        ):
            for k in [k for k in d_tuple if k[1] < today_cst]:
                d_tuple.pop(k, None)
        for d_str in (
            self._gap_up_trap_ib_spots_by_date,
            self._opening_dip_fade_open_spot_by_date,
            self._mid_morning_gex_open_spot_by_date,
            self._convex_call_1dte_open_spot_by_date,
            self._gamma_flip_zero_bid_streaks,
        ):
            for k in [k for k in d_str if k < today_cst]:
                d_str.pop(k, None)
        self._seeded_intraday_dates = {d for d in self._seeded_intraday_dates if d >= today_cst}

    async def _persist_overnight_1dte_state(self) -> None:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            cc1_json = json.dumps([p.model_dump() for p in self._convex_call_1dte_open_overnight])
            await self.db.set_app_setting(_OVERNIGHT_CC1_SETTING_KEY, cc1_json, now_iso)
        except Exception as exc:
            logger.warning("Failed to persist overnight CONVEX_CALL_1DTE positions: %s", exc)
        try:
            active_ofd = {
                d_k: tr.model_dump()
                for d_k, tr in self._overnight_fear_dip_fired_by_date.items()
                if not tr.settled
            }
            await self.db.set_app_setting(_OVERNIGHT_OFD_SETTING_KEY, json.dumps(active_ofd), now_iso)
        except Exception as exc:
            logger.warning("Failed to persist overnight OVERNIGHT_FEAR_DIP positions: %s", exc)

    async def _persist_intraday_desk_tickets(self, session_date: Optional[str] = None) -> None:
        """Persist active today's intraday desk tickets to SQLite so restarts never orphan stop/trail monitors."""
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        ds = session_date or now_utc.astimezone(CENTRAL_TZ).date().isoformat()
        try:
            obs_tk = self._opening_bell_scalp_tracker.get_ticket(ds)
            lotm_tk = self._long_otm_tracker.get_ticket(ds)
            payload = {
                "session_date": ds,
                "gamma_flip": [
                    t.model_dump()
                    for d_k, t in self._gamma_flip_fired_by_date.items()
                    if d_k == ds
                ],
                "long_strangle_me": {
                    f"{d_k}|{tr_k}": t.model_dump()
                    for (d_k, tr_k), t in self._long_strangle_fired_by_key.items()
                    if d_k == ds
                },
                "vwap_theta": [t.model_dump() for t in self._vwap_theta_tracker.get_tickets(ds)],
                "long_otm": lotm_tk.model_dump() if lotm_tk is not None else None,
                "opening_bell_scalp": obs_tk.model_dump() if obs_tk is not None else None,
                "vertical_desk": [t.model_dump() for t in self._vertical_desk_tracker.get_triggered_map(ds).values()],
            }
            await self.db.set_app_setting(_ACTIVE_INTRADAY_TICKETS_KEY, json.dumps(payload), now_iso)
        except Exception as exc:
            logger.warning("Failed to persist active intraday desk tickets: %s", exc)

    async def _fetch_on_demand_xsp_snapshot(self) -> Optional[RawMarketSnapshot]:
        """Fetch an on-demand live 0DTE XSP OPRA snapshot from ThetaData when XSP execution is toggled on."""
        live = self.ingestion.live_feed
        if live is not None:
            snaps = await live.next_snapshots(["XSP"])
            if snaps:
                self.latest_snapshots["XSP"] = snaps[0]
                return snaps[0]
        mock = self.ingestion.mock_feed
        if mock is not None:
            snaps = await mock.next_snapshots(["XSP"])
            if snaps:
                self.latest_snapshots["XSP"] = snaps[0]
                return snaps[0]
        return None

    async def _evaluation_loop(self) -> None:
        while True:
            snapshot = await self._snapshot_queue.get()
            try:
                await self._process_snapshot(snapshot)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Error processing snapshot for %s: %s", snapshot.ticker, exc)
            finally:
                self._snapshot_queue.task_done()

    async def _process_snapshot(self, snapshot: RawMarketSnapshot) -> None:
        ts_iso = snapshot.timestamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        snap_utc = (
            snapshot.timestamp.replace(tzinfo=timezone.utc)
            if snapshot.timestamp.tzinfo is None
            else snapshot.timestamp.astimezone(timezone.utc)
        )
        snap_epoch = float(snap_utc.timestamp())

        # 1. Vectorized Polars GEX + Expected Move + Regime + Intraday Greeks/Structure Tracker
        tracker = self._context_trackers.get(snapshot.ticker)
        if tracker is None:
            tracker = IntradayContextTracker(momentum_lookback=self.settings.momentum_lookback_bars)
            self._context_trackers[snapshot.ticker] = tracker

        candles = await asyncio.to_thread(self.candle_store.get_candles, snapshot.ticker, "1m")
        last_candle = candles[-1] if candles else None
        open_px = last_candle.open if last_candle is not None else snapshot.spot
        high_px = last_candle.high if last_candle is not None else snapshot.spot
        low_px = last_candle.low if last_candle is not None else snapshot.spot
        t_key = snapshot.ticker.upper()
        cur_bar_min = int(snap_epoch // 60)
        prev_ctx = self._last_ctx_by_ticker.get(t_key)
        if prev_ctx is None or self._last_ctx_bar_minute.get(t_key) != cur_bar_min:
            ctx = tracker.update(
                timestamp_utc=snap_utc,
                open_px=open_px,
                high_px=high_px,
                low_px=low_px,
                close_px=snapshot.spot,
                vix1d=snapshot.vix1d,
                chain=snapshot.chain,
            )
            self._last_ctx_by_ticker[t_key] = ctx
            self._last_ctx_bar_minute[t_key] = cur_bar_min
        else:
            ctx = prev_ctx

        gex_metrics = await asyncio.to_thread(compute_gex_metrics, snapshot.chain, snapshot.spot)
        regime = evaluate_volatility_regime(gex_metrics.net_gex, snapshot.vix, snapshot.vix1d)

        # 2. Hard Circuit Breakers (time/blackouts block all; TREND_VOLATILE blocks credit spreads)
        blackout_windows = await self.blackouts.get_windows()
        time_cb = check_time_blackout_breakers(
            timestamp_utc=snap_utc,
            blackout_windows=blackout_windows,
            simulated_et_override=snapshot.simulated_et_override,
            force_blackout_reason=snapshot.force_blackout_reason,
        )
        circuit_breaker = check_circuit_breakers(
            timestamp_utc=snap_utc,
            regime=regime,
            vix=snapshot.vix,
            vix1d=snapshot.vix1d,
            net_gex=gex_metrics.net_gex,
            blackout_windows=blackout_windows,
            simulated_et_override=snapshot.simulated_et_override,
            force_blackout_reason=snapshot.force_blackout_reason,
        )

        # 3. Mechanical Exit Monitor for active tracked positions of this ticker
        await self._evaluate_open_positions(snapshot, ts_iso, snap_epoch)

        # 4. Dual-Regime Strategy Selection (Tier 1):
        #    - When CALM_CONTANGO (VIX1D < VIX & VIX1D < 30), evaluate high-conviction OTM breakouts
        #      across both POS_GEX & NEG_GEX (max 1 open + cooldown + daily/loss halts).
        #    - In MEAN_REVERSION (POS_GEX + CALM_CONTANGO), fall back to 10-15 delta Credit Spreads
        #      whenever no high-conviction OTM breakout triggers.
        et_date_str = snap_utc.astimezone(ZoneInfo("America/New_York")).date().isoformat()
        cst_date_str = snap_utc.astimezone(CENTRAL_TZ).date().isoformat()
        live_market_open = True
        if snapshot.source == "THETADATA":
            closed_msg = market_closed_reason(snap_utc, grace_after_close_mins=5)
            if closed_msg is not None:
                live_market_open = False
            elif snapshot.ticker.upper() == "SPX" and not has_live_0dte_expiration(snapshot.chain, cst_date_str):
                # Defense-in-depth: unscheduled closure or stale prior-day chain
                live_market_open = False

        daily_key = (snapshot.ticker, et_date_str)
        active_ticket = None
        if not time_cb.active and live_market_open:
            if is_long_otm_regime_allowed(
                self.settings.long_otm_default_regime_mode,
                regime,
                gex_metrics.net_gex,
                snapshot.vix,
                snapshot.vix1d,
                self.settings.long_otm_panic_vix1d_threshold,
            ):
                has_open_otm = any(
                    p.status == "OPEN"
                    and p.ticker == snapshot.ticker
                    and is_long_option_strategy(p.strategy)
                    for p in self._open_positions.values()
                )
                in_cooldown = snap_epoch < self._otm_cooldown_until.get(snapshot.ticker, 0.0)
                daily_count = self._otm_daily_counts.get(daily_key, 0)
                consecutive_losses = self._otm_consecutive_losses.get(daily_key, 0)
                if (
                    not has_open_otm
                    and not in_cooldown
                    and daily_count < self.settings.long_otm_max_daily_trades
                    and consecutive_losses < self.settings.long_otm_max_consecutive_losses
                ):
                    prev_day_high, prev_day_low = await asyncio.to_thread(
                        load_prior_day_high_low,
                        self.settings.resolved_cache_dir,
                        snapshot.ticker,
                        snap_utc.astimezone(CENTRAL_TZ).date().isoformat(),
                    )
                    active_ticket = select_long_otm_option(
                        chain=snapshot.chain,
                        spot=snapshot.spot,
                        gex=gex_metrics,
                        momentum=ctx.momentum,
                        delta_min=self.settings.long_otm_delta_min,
                        delta_max=self.settings.long_otm_delta_max,
                        max_spread_ratio=self.settings.long_otm_max_spread_ratio,
                        take_profit_multiplier=self.settings.long_otm_take_profit_multiplier,
                        stop_loss_multiplier=self.settings.long_otm_stop_loss_multiplier,
                        context=ctx,
                        timestamp_utc=snap_utc,
                        ticker=snapshot.ticker,
                        min_conviction_score=self.settings.long_otm_min_conviction_score,
                        max_theta_15m_pct=self.settings.long_otm_max_theta_15m_pct,
                        max_mom_atr=self.settings.long_otm_max_mom_atr,
                        max_twap_em_ratio=self.settings.long_otm_max_twap_em_ratio,
                        entry_start_et=self.settings.long_otm_entry_start_et,
                        entry_cutoff_et=self.settings.long_otm_entry_cutoff_et,
                        min_warmup_bars=self.settings.long_otm_min_warmup_bars,
                        vix=snapshot.vix,
                        vix1d=snapshot.vix1d,
                        panic_vix1d_threshold=self.settings.long_otm_panic_vix1d_threshold,
                        panic_min_conviction_score=self.settings.long_otm_panic_min_conviction_score,
                        panic_stop_loss_multiplier=self.settings.long_otm_panic_stop_loss_multiplier,
                        require_level_conquest=self.settings.long_otm_require_level_conquest,
                        prev_day_high=prev_day_high,
                        prev_day_low=prev_day_low,
                        min_close_strength=self.settings.long_otm_min_close_strength,
                        min_ker15=self.settings.long_otm_min_ker15,
                        max_vix1d=self.settings.long_otm_max_vix1d,
                        min_norm_gamma_per_dollar=self.settings.long_otm_min_norm_gamma_per_dollar,
                    )

            if active_ticket is None and regime == "MEAN_REVERSION":
                active_ticket = select_credit_spread(
                    chain=snapshot.chain,
                    spot=snapshot.spot,
                    gex=gex_metrics,
                    spread_width=self.settings.spread_width_for(snapshot.ticker),
                    delta_min=self.settings.target_delta_min,
                    delta_max=self.settings.target_delta_max,
                    max_spread_ratio=self.settings.max_spread_liquidity_ratio,
                    take_profit_pct=self.settings.take_profit_pct,
                    stop_loss_multiplier=self.settings.stop_loss_multiplier,
                )

        # 5. Deduplicated ticket logging, paper position tracking, and alert dispatch
        if active_ticket is not None:
            ticket_key = (
                f"{snapshot.ticker}:{active_ticket.strategy}:{active_ticket.expiration}:"
                f"{active_ticket.short_strike}:{active_ticket.long_strike}"
            )
            if self._emitted_ticket_keys.get(snapshot.ticker) != ticket_key:
                self._emitted_ticket_keys[snapshot.ticker] = ticket_key
                await self.db.log_trade_ticket(
                    timestamp=ts_iso,
                    ticker=snapshot.ticker,
                    ticket=active_ticket,
                    spot=snapshot.spot,
                    vix=snapshot.vix,
                    vix1d=snapshot.vix1d,
                    net_gex=gex_metrics.net_gex,
                )

                # Auto-track open paper position if an identical open trade is not already active
                async with self._positions_lock:
                    has_same_open = any(
                        p.status == "OPEN"
                        and p.ticker == snapshot.ticker
                        and p.strategy == active_ticket.strategy
                        and p.expiration == active_ticket.expiration
                        and p.short_strike == active_ticket.short_strike
                        and p.long_strike == active_ticket.long_strike
                        for p in self._open_positions.values()
                    )
                    if not has_same_open:
                        pos = await self.db.create_position(snapshot.ticker, active_ticket, ts_iso)
                        self._open_positions[pos.id] = pos
                        self._pos_meta[pos.id] = {
                            "peak_mark": float(pos.entry_credit),
                            "opened_epoch": snap_epoch,
                        }
                        if is_long_option_strategy(active_ticket.strategy):
                            self._otm_daily_counts[daily_key] = self._otm_daily_counts.get(daily_key, 0) + 1

                alert_title, alert_msg, alert_details = format_ticket_alert_copy(active_ticket)
                await self.alerts.emit(
                    AlertEvent(
                        timestamp=ts_iso,
                        ticker=snapshot.ticker,
                        event_type="NEW_TICKET",
                        strategy=active_ticket.strategy,
                        title=alert_title,
                        message=alert_msg,
                        details=alert_details,
                    )
                )

        # 6. Assemble exact WebSocket JSON contract and fan-out asynchronously
        payload = MarketStatePayload(
            timestamp=ts_iso,
            ticker=snapshot.ticker,
            spot=round(snapshot.spot, 2),
            vix=round(snapshot.vix, 2),
            vix1d=round(snapshot.vix1d, 2),
            regime=regime,
            gex=gex_metrics,
            active_ticket=active_ticket,
            circuit_breaker=circuit_breaker,
        )
        self.latest_states[snapshot.ticker] = payload
        self.latest_snapshots[snapshot.ticker.upper()] = snapshot
        await self.ws_hub.broadcast(payload)

        # 7. Real-time ThetaData Live Alerts tracker (strictly non-mock snapshots on OPEN US market sessions)
        if snapshot.source == "THETADATA" and live_market_open:
            self._prune_stale_session_dicts(cst_date_str)
            try:
                await self._seed_new_desk_trackers_if_needed(snapshot, snap_utc)
            except Exception as exc:
                logger.exception("Desk tracker seeding failed for %s: %s", snapshot.ticker, exc)
            try:
                await self.live_alerts.process_snapshot(
                    snapshot,
                    blackout_windows=blackout_windows,
                    greeks_tier=self.ingestion.live_greeks_tier,
                    warmup_feed=self.ingestion.live_feed,
                )
            except Exception as exc:
                logger.exception("LiveAlertEngine evaluator failed for %s: %s", snapshot.ticker, exc)
            for _desk_name, _desk_fn in (
                ("OPENING_BELL_SCALP", self._evaluate_opening_bell_scalp_auto_alert),
                ("LONG_OTM", self._evaluate_long_otm_auto_alert),
                ("VWAP_THETA", self._evaluate_vwap_theta_auto_alert),
                ("OPENING_DIP_FADE", self._evaluate_opening_dip_fade_auto_alert),
                ("MID_MORNING_GEX", self._evaluate_mid_morning_gex_auto_alert),
                ("CONVEX_CALL_1DTE", self._evaluate_convex_call_1dte_auto_alert),
                ("GAP_UP_TRAP", self._evaluate_gap_up_trap_auto_alert),
                ("OVERNIGHT_FEAR_DIP", self._evaluate_overnight_fear_dip_auto_alert),
                ("GAMMA_FLIP", self._evaluate_gamma_flip_auto_alert),
                ("MIDDAY_BUTTERFLY", self._evaluate_midday_butterfly_auto_alert),
                ("MIDDAY_DIAGONAL", self._evaluate_midday_diagonal_auto_alert),
                ("BWB", self._evaluate_bwb_auto_alert),
                ("NON_ME_STRANGLE", self._evaluate_non_me_strangle_auto_alert),
                ("CALL_CONDOR", self._evaluate_call_condor_auto_alert),
                ("CALENDAR_DESK", self._evaluate_calendar_desk_auto_alert),
                ("VERTICAL_DESK", self._evaluate_vertical_desk_auto_alert),
                ("WALL_BREAK", self._evaluate_wall_break_auto_alert),
                ("LAST_30_MINS", self._evaluate_last30m_auto_alert),
                ("POST_MOC", self._evaluate_post_moc_auto_alert),
                ("CROWDED_FLOW", self._evaluate_crowded_flow_auto_alert),
                ("LAST_5_MINS", self._evaluate_last5m_auto_alert),
                ("LONG_STRANGLE_ME", self._evaluate_long_strangle_auto_alert),
            ):
                try:
                    await _desk_fn(snapshot, snap_utc)
                except Exception as exc:
                    logger.exception("Desk evaluator %s failed on %s: %s", _desk_name, snapshot.ticker, exc)

    async def _evaluate_opening_dip_fade_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        if snapshot.ticker.upper() != "SPX":
            return
        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.date().isoformat()
        cur_mins = dt_cst.hour * 60 + dt_cst.minute
        spot = float(snapshot.spot or 0.0)
        # Capture authentic 08:30–08:35 CST open only (midday restarts rely on _seed_new_desk_trackers_if_needed; fail-closed if absent)
        if spot > 0.0 and (8 * 60 + 30) <= cur_mins <= (8 * 60 + 35) and session_date not in self._convex_call_1dte_open_spot_by_date:
            self._convex_call_1dte_open_spot_by_date[session_date] = spot
        if spot > 0.0 and (8 * 60 + 30) <= cur_mins <= (8 * 60 + 35) and session_date not in self._opening_dip_fade_open_spot_by_date:
            self._opening_dip_fade_open_spot_by_date[session_date] = spot

        open_spot = self._opening_dip_fade_open_spot_by_date.get(session_date, spot)
        existing = self._opening_dip_fade_fired_by_date.get(session_date)

        # Cash-settle into rolling kill switch at >= session close (12:00 CST half-days, 15:00 CST normal)
        close_mins = market_close_cst_minutes(dt_cst.date())
        if existing is not None and cur_mins >= close_mins and session_date not in self._opening_dip_fade_settled_dates and spot > 0.0:
            c = existing.candidate
            settle_db = max(0.0, c.short_strike - spot) - max(0.0, c.long_strike - spot)
            cob_pnl = round((c.credit_cob - settle_db) * 100.0 - 2.60, 2)
            nat_pnl = round((c.credit_nat - settle_db) * 100.0 - 2.60, 2)
            existing.exit_reason = "CASH_SETTLE"
            existing.settled_cob_pnl = cob_pnl
            existing.settled_nat_pnl = nat_pnl
            self._opening_dip_fade_ks.record_trade(session_date, nat_pnl)
            self._opening_dip_fade_settled_dates.add(session_date)
            return

        if existing is not None or session_date in self._opening_dip_fade_fired_dates_from_db:
            return

        resp = await asyncio.to_thread(
            evaluate_opening_dip_fade_live,
            snapshot,
            open_spot,
            self._opening_dip_fade_ks.get_state(),
            None,
        )
        if resp.state == "ARMED" and resp.candidate is not None and not resp.kill_switch.active:
            triggered = OpeningDipFadeTriggeredAlert(
                session_date=session_date,
                triggered_at=snap_utc.isoformat(),
                triggered_time_cst=dt_cst.strftime("%H:%M:%S CST"),
                ticker=snapshot.ticker.upper(),
                open_spot=resp.open_spot,
                spot_at_trigger=resp.spot,
                ret_open_pct=resp.ret_open_pct,
                dip_threshold_pct=resp.dip_threshold_pct,
                net_gex=resp.net_gex,
                vix=resp.vix,
                candidate=resp.candidate,
                tp_frac=resp.tp_frac,
            )
            self._opening_dip_fade_fired_by_date[session_date] = triggered
            self._opening_dip_fade_fired_dates_from_db.add(session_date)
            ev = format_opening_dip_fade_alert_event(triggered)
            persisted = await self.alerts.emit(ev)
            triggered.alert_id = persisted.id or 0

    async def _evaluate_mid_morning_gex_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        if snapshot.ticker.upper() != "SPX":
            return
        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.date().isoformat()
        cur_mins = dt_cst.hour * 60 + dt_cst.minute
        spot = float(snapshot.spot or 0.0)
        # Capture authentic 08:30–08:35 CST open only (midday restarts rely on _seed_new_desk_trackers_if_needed; fail-closed if absent)
        if spot > 0.0 and (8 * 60 + 30) <= cur_mins <= (8 * 60 + 35) and session_date not in self._convex_call_1dte_open_spot_by_date:
            self._convex_call_1dte_open_spot_by_date[session_date] = spot
        if spot > 0.0 and (8 * 60 + 30) <= cur_mins <= (8 * 60 + 35) and session_date not in self._mid_morning_gex_open_spot_by_date:
            self._mid_morning_gex_open_spot_by_date[session_date] = spot

        open_spot = self._mid_morning_gex_open_spot_by_date.get(session_date, spot)
        fired_map = self._mid_morning_gex_fired_by_date.setdefault(session_date, {})

        # Cash-settle any fired tranche into its independent rolling 8-trade KS at >= session close
        close_mins = market_close_cst_minutes(dt_cst.date())
        if cur_mins >= close_mins and spot > 0.0 and fired_map:
            for tr_id, tr_alert in list(fired_map.items()):
                key = (session_date, tr_id)
                if key in self._mid_morning_gex_settled_keys:
                    continue
                c = tr_alert.candidate
                if c.option_type == "CALL":
                    settle_db = max(0.0, spot - c.short_strike) - max(0.0, spot - c.long_strike)
                else:
                    settle_db = max(0.0, c.short_strike - spot) - max(0.0, c.long_strike - spot)
                cob_pnl = round((c.credit_cob - settle_db) * 100.0 - 2.60, 2)
                nat_pnl = round((c.credit_nat - settle_db) * 100.0 - 2.60, 2)
                tr_alert.exit_reason = "CASH_SETTLE"
                tr_alert.settled_cob_pnl = cob_pnl
                tr_alert.settled_nat_pnl = nat_pnl
                self._mid_morning_gex_ks.record_trade(tr_alert.tranche, session_date, nat_pnl)
                self._mid_morning_gex_settled_keys.add(key)
            return

        if len(fired_map) >= 2:
            return

        dvix_3d = await asyncio.to_thread(
            get_live_dvix_3d,
            self.settings.resolved_cache_dir,
            session_date,
            "SPX",
        )
        resp = await asyncio.to_thread(
            evaluate_mid_morning_gex_live,
            snapshot,
            open_spot,
            dvix_3d,
            self._mid_morning_gex_ks.get_status(),
            fired_map,
        )
        for tv in resp.tranches:
            if tv.tranche in fired_map or (session_date, tv.tranche) in self._mid_morning_gex_fired_keys_from_db:
                continue
            if tv.state == "ARMED" and tv.candidate is not None and not tv.kill_switch.active:
                triggered = MidMorningTriggeredAlert(
                    tranche=tv.tranche,
                    session_date=session_date,
                    triggered_at=snap_utc.isoformat(),
                    triggered_time_cst=dt_cst.strftime("%H:%M:%S CST"),
                    ticker=snapshot.ticker.upper(),
                    open_spot=resp.open_spot,
                    spot_at_trigger=resp.spot,
                    ret_open_pct=resp.ret_open_pct,
                    dvix_3d=resp.dvix_3d,
                    net_gex=resp.net_gex,
                    vix=resp.vix,
                    candidate=tv.candidate,
                )
                fired_map[tv.tranche] = triggered
                self._mid_morning_gex_fired_keys_from_db.add((session_date, tv.tranche))
                ev = format_mid_morning_alert_event(triggered)
                persisted = await self.alerts.emit(ev)
                triggered.alert_id = persisted.id or 0

    async def _evaluate_gap_up_trap_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        if snapshot.ticker.upper() != "SPX":
            return
        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.date().isoformat()
        cur_mins = dt_cst.hour * 60 + dt_cst.minute
        spot = float(snapshot.spot or 0.0)
        if spot > 0.0 and (8 * 60 + 30) <= cur_mins <= (9 * 60 + 29):
            self._gap_up_trap_ib_spots_by_date.setdefault(session_date, []).append(spot)

        fired = self._gap_up_trap_fired_by_date.get(session_date)
        close_mins = market_close_cst_minutes(dt_cst.date())
        if cur_mins >= close_mins and spot > 0.0 and fired is not None and session_date not in self._gap_up_trap_settled_dates:
            c = fired.candidate
            intr = max(0.0, min(c.width_pts, spot - c.short_strike))
            fired.settled = True
            fired.settled_spot = round(spot, 2)
            fired.settled_nat_pnl = round((c.credit_nat - intr) * 100.0 - 2.60, 2)
            fired.settled_cob_pnl = round((c.credit_cob - intr) * 100.0 - 2.60, 2)
            self._gap_up_trap_ks.record_trade(session_date, fired.settled_nat_pnl)
            self._gap_up_trap_settled_dates.add(session_date)
            return

        if fired is not None or session_date in self._gap_up_trap_fired_dates_from_db or not (9 * 60 + 30 <= cur_mins <= 9 * 60 + 31):
            return

        prior_close = await asyncio.to_thread(get_prior_session_close, self.settings.resolved_cache_dir, session_date, "SPX")
        open_0830 = self._mid_morning_gex_open_spot_by_date.get(session_date)
        ib_list = self._gap_up_trap_ib_spots_by_date.get(session_date) or []
        ib_vwap = (sum(ib_list) / len(ib_list)) if ib_list else None

        resp = await asyncio.to_thread(
            evaluate_gap_up_trap_live,
            snapshot,
            prior_close,
            open_0830,
            ib_vwap,
            self._gap_up_trap_ks.get_status(),
            fired,
            10.0,
        )
        if resp.state == "ARMED" and resp.candidate is not None and not resp.kill_switch.active:
            triggered = GapUpTrapTriggeredAlert(
                session_date=session_date,
                ticker="SPX",
                triggered_at=snap_utc.isoformat(),
                triggered_time_cst=dt_cst.strftime("%H:%M:%S CST"),
                spot_at_trigger=resp.spot,
                gap_pct=resp.gap_pct or 0.0,
                ib_vwap=resp.ib_vwap or resp.spot,
                call_wall=resp.call_wall or resp.spot,
                candidate=resp.candidate,
            )
            self._gap_up_trap_fired_by_date[session_date] = triggered
            self._gap_up_trap_fired_dates_from_db.add(session_date)
            await self.alerts.emit(format_gap_up_trap_alert_event(triggered))

    async def _evaluate_overnight_fear_dip_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        if snapshot.ticker.upper() != "SPX":
            return
        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.date().isoformat()
        cur_mins = dt_cst.hour * 60 + dt_cst.minute
        spot = float(snapshot.spot or 0.0)

        # Settle any prior-session overnight position expiring today at >= session close (12:00 CST half-days, 15:00 CST normal)
        close_mins = market_close_cst_minutes(dt_cst.date())
        if cur_mins >= close_mins and spot > 0.0:
            settled_any = False
            for d_ent, tr in list(self._overnight_fear_dip_fired_by_date.items()):
                if tr.expiration == session_date and d_ent not in self._overnight_fear_dip_settled_dates:
                    c = tr.candidate
                    intr = max(0.0, min(c.width_pts, c.short_strike - spot))
                    tr.settled = True
                    tr.settled_spot = round(spot, 2)
                    tr.settled_nat_pnl = round((c.credit_nat - intr) * 100.0 - 2.60, 2)
                    tr.settled_cob_pnl = round((c.credit_cob - intr) * 100.0 - 2.60, 2)
                    self._overnight_fear_dip_ks.record_trade(d_ent, tr.settled_nat_pnl)
                    self._overnight_fear_dip_settled_dates.add(d_ent)
                    settled_any = True
            if settled_any:
                await self._persist_overnight_1dte_state()

        fired_today = self._overnight_fear_dip_fired_by_date.get(session_date)
        if fired_today is not None or is_us_half_day(dt_cst.date()) or not (14 * 60 + 50 <= cur_mins <= 14 * 60 + 51):
            return

        prior_close, sma200 = await asyncio.to_thread(
            get_prior_close_and_sma200, self.settings.resolved_cache_dir, session_date, "SPX"
        )
        resp = await asyncio.to_thread(
            evaluate_overnight_fear_dip_live,
            snapshot,
            prior_close,
            sma200,
            self._overnight_fear_dip_ks.get_status(),
            fired_today,
            self._overnight_fear_dip_last_exp,
        )
        if resp.state == "ARMED" and resp.candidate is not None and not resp.kill_switch.active:
            triggered = OvernightFearDipTriggeredAlert(
                session_date=session_date,
                expiration=resp.candidate.expiration,
                ticker="SPX",
                triggered_at=snap_utc.isoformat(),
                triggered_time_cst=dt_cst.strftime("%H:%M:%S CST"),
                spot_at_trigger=resp.spot,
                day_ret_pct=resp.day_ret_pct or 0.0,
                sma200=resp.sma200 or 0.0,
                vix=resp.vix,
                candidate=resp.candidate,
            )
            self._overnight_fear_dip_fired_by_date[session_date] = triggered
            self._overnight_fear_dip_last_exp = triggered.expiration
            await self._persist_overnight_1dte_state()
            await self.alerts.emit(format_overnight_fear_dip_alert_event(triggered))

    async def _evaluate_opening_bell_scalp_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        if snapshot.ticker.upper() != "SPX":
            return
        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.date().isoformat()
        cur_mins = dt_cst.hour * 60 + dt_cst.minute
        if not (8 * 60 + 30 <= cur_mins <= 9 * 60 + 5):
            return
        pdh, pdl = await asyncio.to_thread(get_prior_day_hl, self.settings.resolved_cache_dir, session_date, "SPX")
        resp, events = await asyncio.to_thread(
            self._opening_bell_scalp_tracker.evaluate_and_step,
            snapshot,
            pdh,
            pdl,
            self._opening_bell_scalp_cfg.get_config(),
            self._opening_bell_scalp_ks.get_status(),
            True,
        )
        for ev in events:
            await self.alerts.emit(ev)
        if events:
            await self._persist_intraday_desk_tickets(session_date)
        if (
            resp.active_ticket is not None
            and resp.active_ticket.status == "CLOSED"
            and resp.active_ticket.spx_net_pnl is not None
            and session_date not in self._opening_bell_scalp_ks_recorded
        ):
            self._opening_bell_scalp_ks.record_trade(session_date, resp.active_ticket.spx_net_pnl)
            self._opening_bell_scalp_ks_recorded.add(session_date)

    async def _evaluate_vwap_theta_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        if snapshot.ticker.upper() != "SPX":
            return
        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.date().isoformat()
        cur_mins = dt_cst.hour * 60 + dt_cst.minute
        if not (8 * 60 + 30 <= cur_mins <= 15 * 60 + 5):
            return
        gap_active = session_date in self._gap_up_trap_fired_by_date
        _, events, settled_ks = await asyncio.to_thread(
            self._vwap_theta_tracker.evaluate_and_step,
            snapshot,
            self._vwap_theta_cfg.get_config(),
            self._vwap_theta_ks.get_status(),
            gap_active,
            True,
        )
        for ev in events:
            await self.alerts.emit(ev)
        if events or settled_ks:
            await self._persist_intraday_desk_tickets(session_date)
        for tk_key, pnl_val in settled_ks:
            if tk_key not in self._vwap_theta_ks_recorded:
                self._vwap_theta_ks.record_trade(tk_key, pnl_val)
                self._vwap_theta_ks_recorded.add(tk_key)

    async def _evaluate_long_otm_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        if snapshot.ticker.upper() != "SPX":
            return
        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.date().isoformat()
        cur_mins = dt_cst.hour * 60 + dt_cst.minute
        if not (8 * 60 + 30 <= cur_mins <= 15 * 60 + 5):
            return
        prev_tk = self._long_otm_tracker.get_ticket(session_date)
        _, events, settled_ks = await asyncio.to_thread(
            self._long_otm_tracker.evaluate_and_step,
            snapshot,
            self._long_otm_cfg.get_config(),
            self._long_otm_ks.get_status(),
            True,
        )
        for ev in events:
            await self.alerts.emit(ev)
        cur_tk = self._long_otm_tracker.get_ticket(session_date)
        state_changed = bool(events or settled_ks) or (
            cur_tk is not None
            and prev_tk is not None
            and (
                cur_tk.stage1_armed != prev_tk.stage1_armed
                or cur_tk.stage2_armed != prev_tk.stage2_armed
                or abs(cur_tk.peak_mid_px - prev_tk.peak_mid_px) >= 0.25
            )
        )
        if state_changed:
            await self._persist_intraday_desk_tickets(session_date)
        for tk_key, pnl_val in settled_ks:
            if tk_key not in self._long_otm_ks_recorded:
                self._long_otm_ks.record_trade(tk_key, pnl_val)
                self._long_otm_ks_recorded.add(tk_key)

    async def _evaluate_convex_call_1dte_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        if snapshot.ticker.upper() != "SPX":
            return
        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.date().isoformat()
        cur_mins = dt_cst.hour * 60 + dt_cst.minute
        spot = float(snapshot.spot or 0.0)
        # Capture authentic 08:30–08:35 CST open only (midday restarts rely on _seed_new_desk_trackers_if_needed; fail-closed if absent)
        if spot > 0.0 and (8 * 60 + 30) <= cur_mins <= (8 * 60 + 35) and session_date not in self._convex_call_1dte_open_spot_by_date:
            self._convex_call_1dte_open_spot_by_date[session_date] = spot

        # 1. Manage any open 1DTE position whose expiration == today (Day T+1)
        close_mins = market_close_cst_minutes(dt_cst.date())
        remaining_open: list[ConvexCallTriggeredAlert] = []
        state_dirty = False
        for pos in self._convex_call_1dte_open_overnight:
            if pos.status != "OPEN":
                continue
            if pos.expiration != session_date:
                if pos.expiration > session_date:
                    remaining_open.append(pos)
                else:
                    state_dirty = True
                continue

            # Look up live 0DTE bid/ask for the held call strike with zero-bid glitch immunity
            raw_bid: Optional[float] = None
            raw_ask: Optional[float] = None
            if not snapshot.chain.is_empty():
                sub = snapshot.chain.filter(
                    (pl.col("expiration").cast(pl.Utf8) == session_date)
                    & (pl.col("strike") == pos.candidate.strike)
                    & pl.col("right").is_in(["C", "CALL"])
                )
                if not sub.is_empty():
                    raw_bid = float(sub["bid"][0] or 0.0)
                    raw_ask = float(sub["ask"][0] or 0.0)

            streak_key = f"{pos.session_date}:{pos.tranche}"
            live_bid, new_streak = resolve_live_exit_bid(
                raw_bid, raw_ask, self._convex_call_zero_bid_streaks.get(streak_key, 0)
            )
            self._convex_call_zero_bid_streaks[streak_key] = new_streak

            exited = False
            exit_val = 0.0
            exit_reason = ""
            tot_fee = 2.60

            if pos.tranche == "C1_VIX1D_INV" and cur_mins >= 9 * 60 + 30:
                if live_bid is not None:
                    exited = True
                    exit_val = live_bid
                    exit_reason = "MORN_0930_EXIT"
                elif cur_mins >= 9 * 60 + 40 and spot > 0.0:
                    exited = True
                    exit_val = max(0.0, spot - pos.candidate.strike)
                    exit_reason = "MORN_0930_EXIT"
            elif pos.tranche == "C2_DOWN3D_1030" and live_bid is not None:
                prev_peak = pos.peak_bid
                prev_armed = pos.trail_armed
                if live_bid > pos.peak_bid:
                    pos.peak_bid = live_bid
                if pos.peak_bid >= 2.0 * pos.candidate.ask:
                    pos.trail_armed = True
                if pos.peak_bid != prev_peak or pos.trail_armed != prev_armed:
                    state_dirty = True
                if pos.trail_armed and live_bid <= 0.60 * pos.peak_bid:
                    exited = True
                    exit_val = live_bid
                    exit_reason = "TRAIL_STOP_40PCT"

            if (not exited) and cur_mins >= close_mins and spot > 0.0:
                exited = True
                exit_val = max(0.0, spot - pos.candidate.strike)
                exit_reason = "CASH_SETTLE"
                tot_fee = 1.30

            if exited:
                state_dirty = True
                self._convex_call_zero_bid_streaks.pop(streak_key, None)
                nat_pnl = round((exit_val - pos.candidate.ask) * 100.0 - tot_fee, 2)
                mid_pnl = round((exit_val - pos.candidate.mid) * 100.0 - tot_fee, 2)
                pos.status = "SETTLED" if exit_reason == "CASH_SETTLE" else "EXITED"
                pos.exit_time_cst = dt_cst.strftime("%H:%M:%S CST")
                pos.exit_reason = exit_reason
                pos.settled_nat_pnl = nat_pnl
                pos.settled_mid_pnl = mid_pnl
                self._convex_call_1dte_ks.record_trade(pos.tranche, pos.session_date, nat_pnl)
                if exit_reason in ("MORN_0930_EXIT", "TRAIL_STOP_40PCT"):
                    exit_ev = format_convex_call_exit_alert_event(
                        entry_session_date=pos.session_date,
                        expiration=pos.expiration,
                        tranche=pos.tranche,
                        strike=pos.candidate.strike,
                        exit_reason=exit_reason,
                        exit_bid=exit_val,
                        entry_ask=pos.candidate.ask,
                        net_pnl_usd=nat_pnl,
                        ts_iso=snap_utc.isoformat(),
                        ticker=pos.ticker,
                    )
                    await self.alerts.emit(exit_ev)
            else:
                remaining_open.append(pos)
        if state_dirty or len(remaining_open) != len(self._convex_call_1dte_open_overnight):
            self._convex_call_1dte_open_overnight = remaining_open
            await self._persist_overnight_1dte_state()
        else:
            self._convex_call_1dte_open_overnight = remaining_open

        # 2. Evaluate new Day T entries (C2 @ 10:30, C1 @ 14:45)
        fired_map = self._convex_call_1dte_fired_by_date.setdefault(session_date, {})
        if len(fired_map) >= 2:
            return

        is_d3, rets3, dates3 = await asyncio.to_thread(
            get_live_down_3d_context,
            self.settings.resolved_cache_dir,
            session_date,
            "SPX",
        )
        sma50, _ = await asyncio.to_thread(
            get_live_sma50_context,
            self.settings.resolved_cache_dir,
            session_date,
            "SPX",
        )
        last_c1_exp, last_c2_exp = self._convex_call_1dte_conc.get_last_expirations()
        cfg_obj = self._convex_call_1dte_cfg.get_config()
        eval_kw = self._convex_call_1dte_cfg.to_eval_kwargs()
        resp = await asyncio.to_thread(
            evaluate_convex_call_1dte_live,
            snapshot,
            is_d3,
            rets3,
            dates3,
            self._convex_call_1dte_ks.get_status(),
            fired_map,
            day_open_spot=self._convex_call_1dte_open_spot_by_date.get(session_date),
            sma50=sma50,
            last_c1_expiration=last_c1_exp,
            last_c2_expiration=last_c2_exp,
            **eval_kw,
        )
        for tv in resp.tranches:
            if tv.tranche in fired_map or (session_date, tv.tranche) in self._convex_call_1dte_fired_keys_from_db:
                continue
            if tv.tranche == "C1_VIX1D_INV" and is_us_half_day(dt_cst.date()):
                continue
            if tv.state == "ARMED" and tv.candidate is not None:
                triggered = ConvexCallTriggeredAlert(
                    tranche=tv.tranche,
                    session_date=session_date,
                    expiration=tv.candidate.expiration,
                    triggered_at=snap_utc.isoformat(),
                    triggered_time_cst=dt_cst.strftime("%H:%M:%S CST"),
                    ticker=snapshot.ticker.upper(),
                    spot_at_trigger=resp.spot,
                    vix=resp.vix,
                    vix1d=resp.vix1d,
                    prior_3d_rets_pct=rets3,
                    candidate=tv.candidate,
                )
                fired_map[tv.tranche] = triggered
                self._convex_call_1dte_fired_keys_from_db.add((session_date, tv.tranche))
                self._convex_call_1dte_open_overnight.append(triggered)
                self._convex_call_1dte_conc.record_entry(tv.tranche, session_date, tv.candidate.expiration)
                await self._persist_overnight_1dte_state()
                ev = format_convex_call_alert_event(triggered, config_profile=cfg_obj.profile)
                persisted = await self.alerts.emit(ev)
                triggered.alert_id = persisted.id or 0

    async def _evaluate_midday_diagonal_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        if snapshot.ticker.upper() != "SPX":
            return
        resp, event = await asyncio.to_thread(
            self._diagonal_tracker.process_snapshot,
            snapshot,
            "LIVE_FEED",
            self.alerts.webhooks_configured,
        )
        if resp.triggered_alert is not None:
            self._diagonal_fired_by_date[resp.session_date] = resp.triggered_alert
        if event is not None:
            persisted = await self.alerts.emit(event)
            self._diagonal_tracker.mark_dispatched(persisted.id or 0, bool(persisted.webhook_sent or self.alerts.webhooks_configured))
            updated = self._diagonal_tracker.get_triggered_alert(resp.session_date)
            if updated is not None:
                self._diagonal_fired_by_date[resp.session_date] = updated

    async def _seed_new_desk_trackers_if_needed(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        """Seed authentic 08:30 CST open, VIX open, intraday closes & 14:00-14:30 range after a mid-day restart."""
        if snapshot.ticker.upper() != "SPX":
            return
        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        session_date = dt_cst.strftime("%Y-%m-%d")
        if session_date in self._seeded_intraday_dates:
            return

        live_feed = self.ingestion.live_feed
        if live_feed is None:
            return
        try:
            bars = await live_feed.get_intraday_ohlc_today("SPX", dt_cst.date())
            if not bars:
                return
            self._seeded_intraday_dates.add(session_date)
            open_px = 0.0
            minute_closes: list[float] = []
            hi_1400 = 0.0
            lo_1400 = 0.0
            for bar_ts, o_px, h_px, l_px, c_px in bars:
                b_utc = bar_ts.replace(tzinfo=timezone.utc) if bar_ts.tzinfo is None else bar_ts.astimezone(timezone.utc)
                b_cst = b_utc.astimezone(CENTRAL_TZ)
                if open_px <= 0.0 and o_px > 0.0:
                    open_px = float(o_px)
                if c_px > 0.0:
                    minute_closes.append(float(c_px))
                b_secs = b_cst.hour * 3600 + b_cst.minute * 60
                if 14 * 3600 <= b_secs <= 14 * 3600 + 30 * 60:
                    if h_px > 0.0 and (hi_1400 <= 0.0 or h_px > hi_1400):
                        hi_1400 = float(h_px)
                    if l_px > 0.0 and (lo_1400 <= 0.0 or l_px < lo_1400):
                        lo_1400 = float(l_px)

            open_vix = 0.0
            try:
                vix_bars = await live_feed.get_intraday_ohlc_today("VIX", dt_cst.date())
                if vix_bars and vix_bars[0][1] > 0.0:
                    open_vix = float(vix_bars[0][1])
            except Exception:
                open_vix = 0.0

            if open_px > 0.0:
                self._convex_call_1dte_open_spot_by_date.setdefault(session_date, open_px)
                self._opening_dip_fade_open_spot_by_date.setdefault(session_date, open_px)
                self._mid_morning_gex_open_spot_by_date.setdefault(session_date, open_px)
                self._diagonal_tracker.seed_intraday_context(session_date, open_px, open_vix, minute_closes)
                self._bwb_tracker.seed_intraday_context(session_date, open_px, open_vix, minute_closes)
                self._non_me_strangle_tracker.seed_intraday_context(session_date, open_px, hi_1400, lo_1400)
                self._call_condor_tracker.seed_intraday_context(session_date, hi_1400, lo_1400)
                self._calendar_desk_tracker.seed_intraday_context(session_date, open_px, open_vix, minute_closes)
                self._vertical_desk_tracker.seed_intraday_context(session_date, open_px, open_vix)
            # Seed prior session SPX close & VIX close into VWAP Theta tracker for live G1 Gap-Shock parity
            try:
                def _load_prev_spx_vix(cache_d: Path, ds: str) -> tuple[float, float]:
                    if not cache_d.exists():
                        return 0.0, 0.0
                    prior_dirs = sorted(
                        (
                            p
                            for p in cache_d.glob("SPX_*_1m")
                            if len(p.name.split("_")) >= 2 and p.name.split("_")[1] < ds and (p / "bars.parquet").exists()
                        ),
                        key=lambda p: p.name,
                    )
                    if not prior_dirs:
                        return 0.0, 0.0
                    bdf = pl.read_parquet(prior_dirs[-1] / "bars.parquet").sort("bar_epoch")
                    if bdf.is_empty():
                        return 0.0, 0.0
                    last_r = bdf.tail(1).row(0, named=True)
                    return float(last_r.get("close") or 0.0), float(last_r.get("vix") or 0.0)

                pc, pv = await asyncio.to_thread(_load_prev_spx_vix, self.settings.resolved_cache_dir, session_date)
                if pc > 0.0 and pv > 0.0:
                    self._vwap_theta_tracker.seed_prev_session(pc, pv)
            except Exception:
                pass
        except Exception as exc:
            logger.info("Intraday context seed skipped for %s: %s", session_date, exc)

    async def _evaluate_bwb_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        if snapshot.ticker.upper() != "SPX":
            return
        resp, events = await asyncio.to_thread(
            self._bwb_tracker.process_snapshot,
            snapshot,
            "LIVE_FEED",
            self.alerts.webhooks_configured,
        )
        for tid, ev in events:
            persisted = await self.alerts.emit(ev)
            self._bwb_tracker.mark_dispatched(tid, persisted.id or 0, bool(persisted.webhook_sent or self.alerts.webhooks_configured))
        fired_map = self._bwb_tracker.get_triggered_map(resp.session_date)
        if fired_map:
            self._bwb_fired_by_date[resp.session_date] = list(fired_map.values())

    async def _evaluate_non_me_strangle_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        if snapshot.ticker.upper() != "SPX":
            return
        resp, events = await asyncio.to_thread(
            self._non_me_strangle_tracker.process_snapshot,
            snapshot,
            self.settings.resolved_cache_dir,
            "LIVE_FEED",
            self.alerts.webhooks_configured,
            self._non_me_strangle_ks,
        )
        for tid, ev in events:
            persisted = await self.alerts.emit(ev)
            self._non_me_strangle_tracker.mark_dispatched(
                tid,
                persisted.id or 0,
                bool(persisted.webhook_sent or self.alerts.webhooks_configured),
            )
        fired_map = self._non_me_strangle_tracker.get_triggered_map(resp.session_date)
        if fired_map:
            self._non_me_strangle_fired_by_date[resp.session_date] = list(fired_map.values())

    async def _evaluate_call_condor_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        if snapshot.ticker.upper() != "SPX":
            return
        resp, events = await asyncio.to_thread(
            self._call_condor_tracker.process_snapshot,
            snapshot,
            self.settings.resolved_cache_dir,
            "LIVE_FEED",
            self.alerts.webhooks_configured,
        )
        for tid, ev in events:
            persisted = await self.alerts.emit(ev)
            self._call_condor_tracker.mark_dispatched(
                tid,
                persisted.id or 0,
                bool(persisted.webhook_sent or self.alerts.webhooks_configured),
            )
        fired_map = self._call_condor_tracker.get_triggered_map(resp.session_date)
        if fired_map:
            self._call_condor_fired_by_date[resp.session_date] = list(fired_map.values())

    async def _evaluate_calendar_desk_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        if snapshot.ticker.upper() != "SPX":
            return
        resp, events = await asyncio.to_thread(
            self._calendar_desk_tracker.process_snapshot,
            snapshot,
            "LIVE_FEED",
            self.alerts.webhooks_configured,
        )
        for tid, ev in events:
            persisted = await self.alerts.emit(ev)
            self._calendar_desk_tracker.mark_dispatched(
                tid,
                persisted.id or 0,
                bool(persisted.webhook_sent or self.alerts.webhooks_configured),
            )
        fired_map = self._calendar_desk_tracker.get_triggered_map(resp.session_date)
        if fired_map:
            self._calendar_desk_fired_by_date[resp.session_date] = list(fired_map.values())

    async def _evaluate_vertical_desk_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        if snapshot.ticker.upper() != "SPX":
            return
        resp, events = await asyncio.to_thread(
            self._vertical_desk_tracker.process_snapshot,
            snapshot,
            None,
            self.alerts.webhooks_configured,
        )
        for tid, ev in events:
            persisted = await self.alerts.emit(ev)
            self._vertical_desk_tracker.mark_dispatched(
                tid,
                persisted.id or 0,
                bool(persisted.webhook_sent or self.alerts.webhooks_configured),
            )
        fired_map = self._vertical_desk_tracker.get_triggered_map(resp.session_date)
        if fired_map:
            self._vertical_desk_fired_by_date[resp.session_date] = list(fired_map.values())
        if events:
            await self._persist_intraday_desk_tickets(resp.session_date)

    async def _resolve_session_morning_range(
        self,
        ticker: str,
        snap_utc: datetime,
        current_spot: float,
    ) -> tuple[Optional[float], Optional[float]]:
        """Resolve causal intraday morning range metrics (morning_range_pct, pos_in_morning_range) up to snap_utc."""
        t_upper = ticker.strip().upper()
        if current_spot <= 0.0:
            return None, None
        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        cst_date = dt_cst.date()
        live_feed = self.ingestion.live_feed
        if live_feed is not None:
            try:
                bars = await live_feed.get_intraday_ohlc_today(t_upper, cst_date)
                if bars:
                    morn_open = 0.0
                    morn_hi = 0.0
                    morn_lo = 1e18
                    snap_ep = int(snap_utc.timestamp())
                    for bar_ts, o_px, h_px, l_px, _c_px in bars:
                        b_utc = (
                            bar_ts.replace(tzinfo=timezone.utc)
                            if bar_ts.tzinfo is None
                            else bar_ts.astimezone(timezone.utc)
                        )
                        if int(b_utc.timestamp()) > snap_ep:
                            continue
                        if morn_open <= 0.0 and o_px > 0.0:
                            morn_open = float(o_px)
                        if h_px > morn_hi:
                            morn_hi = float(h_px)
                        if 0.0 < l_px < morn_lo:
                            morn_lo = float(l_px)
                    if morn_open > 0.0 and morn_hi > 0.0 and morn_lo < 1e17:
                        return compute_morning_range_metrics(
                            morning_open=morn_open,
                            morning_high=morn_hi,
                            morning_low=morn_lo,
                            spot=float(current_spot),
                        )
            except Exception as exc:
                logger.info("Intraday morning range lookup fallback for %s: %s", t_upper, exc)
        return None, None

    async def _resolve_session_day_open(
        self,
        ticker: str,
        snap_utc: datetime,
        fallback_spot: float,
    ) -> float:
        """Resolve authentic 08:30 CST RTH session open even after a mid-day server restart."""
        t_upper = ticker.strip().upper()
        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        cst_date = dt_cst.date()
        cst_date_str = cst_date.isoformat()
        cache_key = (t_upper, cst_date_str)

        cached = self._session_day_opens.get(cache_key)
        if cached is not None and cached > 0.0:
            return cached

        # 1. Preferred: Official 08:30 CST opening bar directly from ThetaData intraday OHLC
        live_feed = self.ingestion.live_feed
        if live_feed is not None:
            try:
                bars = await live_feed.get_intraday_ohlc_today(t_upper, cst_date)
                if bars and bars[0][1] > 0.0:
                    day_open = round(float(bars[0][1]), 2)
                    self._session_day_opens[cache_key] = day_open
                    return day_open
            except Exception as exc:
                logger.info("Intraday day_open lookup fallback for %s: %s", t_upper, exc)

        # 2. Fallback: Earliest tick recorded on disk for today's session
        rec_open = await asyncio.to_thread(
            read_recorded_day_open,
            t_upper,
            cst_date_str,
            self.settings.resolved_live_ticks_dir,
        )
        if rec_open is not None and rec_open > 0.0:
            self._session_day_opens[cache_key] = rec_open
            return rec_open

        # 3. Fallback: First 1m candle in memory for today's CST date
        candles = await asyncio.to_thread(self.candle_store.get_candles, t_upper, "1m")
        for c in candles:
            c_dt = datetime.fromtimestamp(c.time, tz=timezone.utc).astimezone(CENTRAL_TZ)
            if c_dt.date() == cst_date and c.open > 0.0:
                # Only cache permanently if candle is near 08:30 CST open
                if c_dt.hour == 8 and c_dt.minute <= 33:
                    self._session_day_opens[cache_key] = round(float(c.open), 2)
                return round(float(c.open), 2)

        return round(float(fallback_spot), 2)

    async def _resolve_last30m_pre_entry_context(
        self,
        ticker: str,
        snap_utc: datetime,
        current_spot: float,
        current_vix: float,
    ) -> tuple[Optional[float], Optional[float], Optional[float]]:
        """Resolve causal pre-entry (mom_15m, vix_chg_30m, spot_1130) up to snap_utc."""
        t_upper = ticker.strip().upper()
        if current_spot <= 0.0:
            return None, None, None
        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        cst_date = dt_cst.date()
        snap_ep = int(snap_utc.timestamp())
        past_midday = (dt_cst.hour * 60 + dt_cst.minute) >= LAST30M_MIDDAY_ANCHOR_MINS
        cut_15 = snap_ep - 15 * 60
        min_15 = cut_15 - 10 * 60
        cut_30 = snap_ep - 30 * 60
        min_30 = cut_30 - 15 * 60

        mom_15: Optional[float] = None
        vix_30: Optional[float] = None
        spot_1130: Optional[float] = None
        live_feed = self.ingestion.live_feed
        if live_feed is not None:
            try:
                spx_bars = await live_feed.get_intraday_ohlc_today(t_upper, cst_date)
                ref_spot: Optional[float] = None
                for bar_ts, _o, _h, _l, c_px in spx_bars:
                    b_utc = (
                        bar_ts.replace(tzinfo=timezone.utc)
                        if bar_ts.tzinfo is None
                        else bar_ts.astimezone(timezone.utc)
                    )
                    bar_close_ep = int(b_utc.timestamp()) + 60
                    if bar_close_ep > snap_ep or c_px <= 0.0:
                        continue
                    if min_15 <= bar_close_ep <= cut_15:
                        ref_spot = float(c_px)
                    if past_midday:
                        close_cst = datetime.fromtimestamp(bar_close_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                        close_bm = close_cst.hour * 60 + close_cst.minute
                        if LAST30M_MIDDAY_ANCHOR_MIN_MINS <= close_bm <= LAST30M_MIDDAY_ANCHOR_MINS:
                            spot_1130 = round(float(c_px), 2)
                if ref_spot is not None:
                    mom_15 = round(float(current_spot) - ref_spot, 2)
            except Exception as exc:
                logger.info("Intraday 15m/11:30 spot lookback fallback for %s: %s", t_upper, exc)

            if current_vix > 0.0:
                try:
                    vix_bars = await live_feed.get_intraday_ohlc_today("VIX", cst_date)
                    ref_vix: Optional[float] = None
                    for bar_ts, _o, _h, _l, c_px in vix_bars:
                        b_utc = (
                            bar_ts.replace(tzinfo=timezone.utc)
                            if bar_ts.tzinfo is None
                            else bar_ts.astimezone(timezone.utc)
                        )
                        bar_close_ep = int(b_utc.timestamp()) + 60
                        if min_30 <= bar_close_ep <= cut_30 and c_px > 0.0:
                            ref_vix = float(c_px)
                    if ref_vix is not None:
                        vix_30 = round(float(current_vix) - ref_vix, 2)
                except Exception as exc:
                    logger.info("Intraday 30m VIX lookback fallback for %s: %s", t_upper, exc)

        if (mom_15 is None or (past_midday and spot_1130 is None)) and not self.settings.mock_mode:
            candles = await asyncio.to_thread(self.candle_store.get_candles, t_upper, "1m")
            ref_spot = None
            ref_1130: Optional[float] = None
            for c in candles:
                bar_close_ep = int(c.time) + 60
                if bar_close_ep > snap_ep or c.close <= 0.0:
                    continue
                if min_15 <= bar_close_ep <= cut_15:
                    ref_spot = float(c.close)
                if past_midday:
                    close_cst = datetime.fromtimestamp(bar_close_ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
                    if close_cst.date() == cst_date:
                        close_bm = close_cst.hour * 60 + close_cst.minute
                        if LAST30M_MIDDAY_ANCHOR_MIN_MINS <= close_bm <= LAST30M_MIDDAY_ANCHOR_MINS:
                            ref_1130 = round(float(c.close), 2)
            if mom_15 is None and ref_spot is not None:
                mom_15 = round(float(current_spot) - ref_spot, 2)
            if spot_1130 is None and ref_1130 is not None:
                spot_1130 = ref_1130

        return mom_15, vix_30, spot_1130

    async def _evaluate_last30m_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
        *,
        wall_now_utc: Optional[datetime] = None,
    ) -> None:
        """Auto-fire 1x/day strict 10-Wide Strategy H alert (25–35Δ, prime 14:30–14:32, hard cutoff 14:33:00 CST, hold to 15:00 CST)."""
        t_upper = snapshot.ticker.strip().upper()
        if (
            t_upper != "SPX"
            or snapshot.source != "THETADATA"
            or snapshot.chain.is_empty()
            or snapshot.spot <= 0.0
        ):
            return

        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        cst_date_str = dt_cst.date().isoformat()
        cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

        # Update 15:00 CST settled P&L on today's triggered alert if already fired
        existing = self._last30m_fired_by_date.get(cst_date_str)
        if existing is not None:
            if cur_secs >= LAST30M_SETTLE_SECS and existing.settled_spot is None:
                settle_px = round(float(snapshot.spot), 2)
                existing.settled_spot = settle_px
                existing.settled_limit_pnl = compute_last30m_settled_pnl(existing.primary_10w, settle_px)
                self._last30m_ks.record_settled_trade(
                    trade_date=cst_date_str,
                    natural_pnl=float(existing.settled_limit_pnl or 0.0),
                    is_win=float(existing.settled_limit_pnl or 0.0) > 0.0,
                )
            return

        if cst_date_str in self._last30m_fired_dates_from_db:
            return

        # Strict second-level window matching Historical 1:1: 14:30:00–14:32:59 CST (hard cutoff 14:33:00 CST)
        if cur_secs < LAST30M_PRIME_START_SECS or cur_secs >= LAST30M_PRIME_END_SECS:
            return

        # Delayed-feed wall-clock guard: block late-arriving snapshots once live CST clock reaches 14:33:00 hard cutoff
        now_utc = (
            wall_now_utc
            if wall_now_utc is not None
            else (None if self.settings.mock_mode else datetime.now(timezone.utc))
        )
        if now_utc is not None:
            now_cst = now_utc.astimezone(CENTRAL_TZ)
            now_secs = now_cst.hour * 3600 + now_cst.minute * 60 + now_cst.second
            if now_cst.date() == dt_cst.date() and now_secs >= LAST30M_PRIME_END_SECS:
                logger.info(
                    "Blocked delayed Last 30 Mins snapshot (%s CST): live wall clock is %s CST (at/past 14:33:00 CST hard cutoff).",
                    dt_cst.strftime("%H:%M:%S"),
                    now_cst.strftime("%H:%M:%S"),
                )
                return

        day_open = await self._resolve_session_day_open(t_upper, snap_utc, snapshot.spot)
        mom_15m, vix_chg_30m, spot_1130 = await self._resolve_last30m_pre_entry_context(
            t_upper, snap_utc, snapshot.spot, snapshot.vix
        )
        live_res = await asyncio.to_thread(
            evaluate_last30m_live,
            ticker=t_upper,
            latest_snapshot=snapshot,
            day_open_override=day_open,
            live_ticks_dir=self.settings.resolved_live_ticks_dir,
            cache_dir=self.settings.resolved_cache_dir,
            wing_width=LAST30M_STRICT_WING_WIDTH,
            delta_min=LAST30M_STRICT_DELTA_MIN,
            delta_max=LAST30M_STRICT_DELTA_MAX,
            entry_time_cst=LAST30M_STRICT_ENTRY_TIME_CST,
            require_gex_alignment=True,
            require_day_direction=True,
            require_wall_intact=True,
            require_contango=False,
            anchor_to_wall=False,
            skip_month_end=True,
            require_rush_guard=True,
            require_min_credit=True,
            require_vix_surge_guard=True,
            require_bc_midday_trend=True,
            require_bc_vol_guard=True,
            mom_15m_override=mom_15m,
            vix_chg_30m_override=vix_chg_30m,
            spot_1130_override=spot_1130,
            include_alt_width=False,
            kill_switch_state=self._last30m_ks.get_state(),
            strict_missing_data=not self.settings.mock_mode,
        )
        rec = live_res.recommendation
        min_cr_req = _compute_min_limit_credit(LAST30M_STRICT_WING_WIDTH, rec.right if rec is not None else "C")
        bc_midday_blocked = (
            rec is not None
            and rec.right == "C"
            and live_res.bc_midday_ret_pct is not None
            and live_res.bc_midday_ret_pct <= LAST30M_MAX_BC_MIDDAY_FADE_PCT
        )
        bc_vol_blocked = (
            rec is not None
            and rec.right == "C"
            and live_res.vix > 0.0
            and live_res.vix1d > 0.0
            and (live_res.vix1d / live_res.vix) >= LAST30M_MAX_BC_VIX_RATIO
        )
        if (
            live_res.readiness != "ACTIONABLE"
            or rec is None
            or live_res.net_gex == 0.0
            or not live_res.active_wall_intact
            or live_res.is_month_end
            or (live_res.rush_15m_pts is not None and live_res.rush_15m_pts > LAST30M_MAX_RUSH_15M_PTS)
            or (live_res.vix_chg_30m is not None and live_res.vix_chg_30m > LAST30M_MAX_VIX_SURGE_30M)
            or bc_midday_blocked
            or bc_vol_blocked
            or rec.credit_limit < min_cr_req
            or abs(rec.wing_width - LAST30M_STRICT_WING_WIDTH) > 1e-6
            or not (LAST30M_STRICT_DELTA_MIN <= abs(rec.short_delta) <= LAST30M_STRICT_DELTA_MAX)
        ):
            return

        event = format_last30m_alert_event(live_res)
        persisted = await self.alerts.emit(event)
        triggered = Last30mTriggeredAlert(
            alert_id=persisted.id or 0,
            session_date=live_res.session_date,
            triggered_at=live_res.timestamp,
            triggered_time_cst=live_res.time_cst,
            ticker=live_res.ticker,
            strategy=rec.strategy,
            spot_at_trigger=live_res.spot,
            day_open=live_res.day_open,
            day_change_pts=live_res.day_change_pts,
            net_gex=live_res.net_gex,
            wall_level=rec.wall_level,
            wall_distance_pts=rec.wall_distance_pts,
            primary_10w=rec,
            alt_5w=None,
            webhook_dispatched=self.alerts.webhooks_configured,
        )
        self._last30m_fired_by_date[cst_date_str] = triggered
        self._last30m_fired_dates_from_db.add(cst_date_str)
        logger.info("Fired strict Last 30 Mins 10-Wide alert for %s at %s: %s", cst_date_str, live_res.time_cst, event.title)

    async def _evaluate_post_moc_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
        *,
        wall_now_utc: Optional[datetime] = None,
    ) -> None:
        """Auto-fire 1x/day 14:51 CST Post-MOC Imbalance Follow 10-Wide Credit Spread (|14:51 - 14:49| >= 3.5 pts)."""
        t_upper = snapshot.ticker.strip().upper()
        if (
            t_upper != "SPX"
            or snapshot.source != "THETADATA"
            or snapshot.chain.is_empty()
            or snapshot.spot <= 0.0
        ):
            return

        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        cst_date_str = dt_cst.date().isoformat()
        cur_mins = dt_cst.hour * 60 + dt_cst.minute
        cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

        # Lock exact 14:49:00 and 14:50:00 CST anchor spots (FIRST tick in each minute; never overwrite)
        if cur_mins == POST_MOC_BASE_MINS and (t_upper, cst_date_str) not in self._post_moc_1449_spot:
            self._post_moc_1449_spot[(t_upper, cst_date_str)] = round(float(snapshot.spot), 2)
        if cur_mins == POST_MOC_BAR50_MINS and (t_upper, cst_date_str) not in self._post_moc_1450_spot:
            self._post_moc_1450_spot[(t_upper, cst_date_str)] = round(float(snapshot.spot), 2)

        # Settle already-fired Post-MOC spread at 15:00 CST cash close
        existing = self._post_moc_fired_by_date.get(cst_date_str)
        if existing is not None:
            if cur_secs >= LAST30M_SETTLE_SECS and existing.signal.settled_limit_pnl is None:
                existing.signal = settle_post_moc_signal(existing.signal, float(snapshot.spot))
                nat_p = (
                    existing.signal.settled_natural_pnl
                    if existing.signal.settled_natural_pnl is not None
                    else (existing.signal.settled_limit_pnl or 0.0)
                )
                self._post_moc_ks.record_settled_trade(
                    trade_date=cst_date_str,
                    natural_pnl=float(nat_p),
                    is_win=float(nat_p) > 0.0,
                )
            return

        if cst_date_str in self._post_moc_fired_dates_from_db:
            return
        if self._post_moc_ks.is_blocked()[0]:
            return

        # Strict 14:51:00–14:53:59 CST trigger window (hard cutoff 14:54:00 CST)
        if cur_secs < POST_MOC_TRIGGER_SECS or cur_secs >= POST_MOC_CUTOFF_SECS:
            return

        # Delayed-feed wall-clock guard: block late-arriving snapshots after 14:54:00 CST live clock
        now_utc = (
            wall_now_utc
            if wall_now_utc is not None
            else datetime.now(timezone.utc)
        )
        wall_cst = now_utc.astimezone(CENTRAL_TZ)
        wall_secs = wall_cst.hour * 3600 + wall_cst.minute * 60 + wall_cst.second
        if wall_cst.date() != dt_cst.date() or wall_secs >= POST_MOC_CUTOFF_SECS:
            logger.info(
                "Blocked delayed Post-MOC alert for %s (snap=%s, wall=%s >= 14:54:00 CST)",
                cst_date_str,
                dt_cst.strftime("%H:%M:%S"),
                wall_cst.strftime("%H:%M:%S"),
            )
            return

        # Resolve 14:49 CST baseline spot (memory first, else JSONL tick file fallback)
        base_key = (t_upper, cst_date_str)
        spot_1449 = self._post_moc_1449_spot.get(base_key)
        if spot_1449 is None:
            spot_1449 = await asyncio.to_thread(
                read_recorded_spot_at_minute,
                t_upper,
                cst_date_str,
                POST_MOC_BASE_MINS,
                self.settings.resolved_live_ticks_dir,
            )
            if spot_1449 is not None:
                self._post_moc_1449_spot[base_key] = spot_1449
        if spot_1449 is None:
            return

        spot_1450 = self._post_moc_1450_spot.get(base_key)
        if spot_1450 is None:
            spot_1450 = await asyncio.to_thread(
                read_recorded_spot_at_minute,
                t_upper,
                cst_date_str,
                POST_MOC_BAR50_MINS,
                self.settings.resolved_live_ticks_dir,
            )
            if spot_1450 is not None:
                self._post_moc_1450_spot[base_key] = spot_1450

        day_open = await self._resolve_session_day_open(t_upper, snap_utc, float(snapshot.spot))

        exp_s, z_ch = _extract_0dte_chain_dict(snapshot.chain)
        triggered_cst = dt_cst.strftime("%H:%M:%S CST")
        sig = build_post_moc_signal(
            session_date=cst_date_str,
            ticker=t_upper,
            spot_1449=spot_1449,
            spot_1451=float(snapshot.spot),
            z_chain_1451=z_ch,
            expiration=exp_s or cst_date_str,
            triggered_time_cst=triggered_cst,
            actual_close=None,
            vix=float(snapshot.vix),
            vix1d=float(snapshot.vix1d),
            day_open=day_open,
            spot_1450=spot_1450,
        )
        if sig.status != "SIGNAL_FIRED":
            return
        # Bull Put demoted to Paper/Shadow Only — only Bear Call (89.7% WR, PF 4.37, t=+4.83) fires live
        if sig.direction == "BULL_PUT_SPREAD":
            return

        event = format_post_moc_alert_event(
            sig,
            ticker=t_upper,
            timestamp_iso=snap_utc.isoformat(),
        )
        persisted = await self.alerts.emit(event)
        triggered = PostMocTriggeredAlert(
            alert_id=persisted.id or 0,
            session_date=cst_date_str,
            triggered_at=snap_utc.isoformat(),
            triggered_time_cst=triggered_cst,
            ticker=t_upper,
            signal=sig,
            webhook_dispatched=self.alerts.webhooks_configured,
        )
        self._post_moc_fired_by_date[cst_date_str] = triggered
        self._post_moc_fired_dates_from_db.add(cst_date_str)
        await self.live_alerts.ws_hub.broadcast_json(
            {
                "type": "desk_alert_fired",
                "strategy_id": "POST_MOC",
                "session_date": cst_date_str,
                "ticker": t_upper,
                "triggered_time_cst": triggered_cst,
                "direction": sig.direction,
            }
        )
        logger.info("Fired 14:51 CST Post-MOC 10-Wide alert for %s at %s: %s", cst_date_str, triggered_cst, event.title)

    async def _evaluate_last5m_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
        *,
        wall_now_utc: Optional[datetime] = None,
    ) -> None:
        """Auto-fire 1x/day 14:56 CST Last 5 Mins d-Quote Follow 10-Wide +5pt OTM Credit Spread."""
        t_upper = snapshot.ticker.strip().upper()
        if (
            t_upper != "SPX"
            or snapshot.source != "THETADATA"
            or snapshot.chain.is_empty()
            or snapshot.spot <= 0.0
        ):
            return

        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        cst_date_str = dt_cst.date().isoformat()
        cur_mins = dt_cst.hour * 60 + dt_cst.minute
        cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second
        base_key = (t_upper, cst_date_str)

        # Capture 14:54 close (updated through 14:54:59) or first 14:55 tick fallback
        if cur_mins == LAST5M_PRE_DQUOTE_MINS:
            self._last5m_1454_spot[base_key] = round(float(snapshot.spot), 2)
        elif cur_mins == LAST5M_BAR55_MINS:
            if base_key not in self._last5m_1454_spot:
                self._last5m_1454_spot[base_key] = round(float(snapshot.spot), 2)
            # Lock the 14:55 d-Quote bar close (updated through 14:55:59) so mid-14:56 drift never fabricates a phantom d-Quote
            self._last5m_1455_close_spot[base_key] = round(float(snapshot.spot), 2)
        elif cur_mins == LAST5M_TRIGGER_MINS and base_key not in self._last5m_1455_close_spot:
            # Fallback if feed connected right at 14:56:00: lock first 14:56 tick once (never overwrite on later 14:56:xx ticks)
            self._last5m_1455_close_spot[base_key] = round(float(snapshot.spot), 2)

        # Settle already-fired Last 5 Mins spread at 15:00 CST cash close
        existing = self._last5m_fired_by_date.get(cst_date_str)
        if existing is not None:
            if cur_secs >= LAST30M_SETTLE_SECS and existing.signal.settled_limit_pnl is None:
                existing.signal = settle_last5m_signal(existing.signal, float(snapshot.spot))
                nat_p = (
                    existing.signal.settled_natural_pnl
                    if existing.signal.settled_natural_pnl is not None
                    else (existing.signal.settled_limit_pnl or 0.0)
                )
                self._last5m_ks.record_settled_trade(
                    trade_date=cst_date_str,
                    natural_pnl=float(nat_p),
                    is_win=float(nat_p) > 0.0,
                )
                await self.live_alerts.ws_hub.broadcast_json(
                    {
                        "type": "desk_alert_settled",
                        "strategy_id": "LAST_5_MINS",
                        "session_date": cst_date_str,
                        "ticker": t_upper,
                        "settled_spot": existing.signal.settled_spot,
                        "settled_limit_pnl": existing.signal.settled_limit_pnl,
                    }
                )
            return

        if cst_date_str in self._last5m_fired_dates_from_db:
            return
        if self._last5m_ks.is_blocked()[0]:
            return

        # Strict 14:56:00–14:57:59 CST trigger window (hard cutoff 14:58:00 CST)
        if cur_secs < LAST5M_TRIGGER_SECS or cur_secs >= LAST5M_CUTOFF_SECS:
            return

        now_utc = wall_now_utc if wall_now_utc is not None else datetime.now(timezone.utc)
        wall_cst = now_utc.astimezone(CENTRAL_TZ)
        wall_secs = wall_cst.hour * 3600 + wall_cst.minute * 60 + wall_cst.second
        if wall_cst.date() != dt_cst.date() or wall_secs >= LAST5M_CUTOFF_SECS:
            logger.info(
                "Blocked delayed Last 5 Mins alert for %s (snap=%s, wall=%s >= 14:58:00 CST)",
                cst_date_str,
                dt_cst.strftime("%H:%M:%S"),
                wall_cst.strftime("%H:%M:%S"),
            )
            return

        spot_1454 = self._last5m_1454_spot.get(base_key)
        if spot_1454 is None:
            spot_1454 = await asyncio.to_thread(
                read_recorded_spot_at_minute,
                t_upper,
                cst_date_str,
                LAST5M_BAR55_MINS,
                self.settings.resolved_live_ticks_dir,
            )
            if spot_1454 is not None:
                self._last5m_1454_spot[base_key] = spot_1454
        if spot_1454 is None:
            return

        spot_1449 = self._post_moc_1449_spot.get(base_key)
        if spot_1449 is None:
            spot_1449 = await asyncio.to_thread(
                read_recorded_spot_at_minute,
                t_upper,
                cst_date_str,
                LAST5M_MOC_BASE_MINS,
                self.settings.resolved_live_ticks_dir,
            )
            if spot_1449 is not None:
                self._post_moc_1449_spot[base_key] = spot_1449

        spot_1455_close = self._last5m_1455_close_spot.get(base_key)
        if spot_1455_close is None:
            spot_1455_close = await asyncio.to_thread(
                read_recorded_spot_at_minute,
                t_upper,
                cst_date_str,
                LAST5M_TRIGGER_MINS,
                self.settings.resolved_live_ticks_dir,
            )
            if spot_1455_close is not None:
                self._last5m_1455_close_spot[base_key] = spot_1455_close
        if spot_1455_close is None:
            spot_1455_close = round(float(snapshot.spot), 2)
            self._last5m_1455_close_spot[base_key] = spot_1455_close

        day_open = await self._resolve_session_day_open(t_upper, snap_utc, float(snapshot.spot))
        gex_now = await asyncio.to_thread(compute_gex_metrics, snapshot.chain, float(snapshot.spot))
        exp_s, z_ch = _extract_0dte_chain_dict(snapshot.chain)
        triggered_cst = dt_cst.strftime("%H:%M:%S CST")
        sig = build_last5m_signal(
            session_date=cst_date_str,
            ticker=t_upper,
            spot_1454=spot_1454,
            spot_1456=spot_1455_close,
            z_chain_1456=z_ch,
            expiration=exp_s or cst_date_str,
            triggered_time_cst=triggered_cst,
            spot_1449=spot_1449,
            day_open=day_open,
            net_gex=float(gex_now.net_gex),
            vix=float(snapshot.vix),
            vix1d=float(snapshot.vix1d),
        )
        if sig.status != "SIGNAL_FIRED":
            return

        event = format_last5m_alert_event(
            sig,
            ticker=t_upper,
            timestamp_iso=snap_utc.isoformat(),
        )
        persisted = await self.alerts.emit(event)
        triggered = Last5mTriggeredAlert(
            alert_id=persisted.id or 0,
            session_date=cst_date_str,
            triggered_at=snap_utc.isoformat(),
            triggered_time_cst=triggered_cst,
            ticker=t_upper,
            signal=sig,
            webhook_dispatched=self.alerts.webhooks_configured,
        )
        self._last5m_fired_by_date[cst_date_str] = triggered
        self._last5m_fired_dates_from_db.add(cst_date_str)
        await self.live_alerts.ws_hub.broadcast_json(
            {
                "type": "desk_alert_fired",
                "strategy_id": "LAST_5_MINS",
                "session_date": cst_date_str,
                "ticker": t_upper,
                "triggered_time_cst": triggered_cst,
                "direction": sig.direction,
            }
        )
        logger.info("Fired 14:56 CST Last 5 Mins d-Quote alert for %s at %s: %s", cst_date_str, triggered_cst, event.title)

    async def _resolve_long_strangle_mtd_pct(
        self,
        ticker: str,
        session_date_iso: str,
    ) -> Optional[float]:
        """Resolve strictly causal prior-day Month-to-Date SPX return (%) once per Month-End session."""
        t_upper = ticker.strip().upper() or "SPX"
        key = (t_upper, session_date_iso)
        if key in self._long_strangle_mtd_cache:
            return self._long_strangle_mtd_cache[key]

        val = await asyncio.to_thread(
            compute_prior_day_mtd_return_pct,
            self.settings.resolved_cache_dir,
            t_upper,
            session_date_iso,
        )
        if val is None and self.ingestion.live_feed is not None and is_month_end_trading_date(session_date_iso):
            try:
                sess_d = datetime.strptime(session_date_iso, "%Y-%m-%d").date()
                val = await self.ingestion.live_feed.get_prior_day_mtd_return_pct(t_upper, sess_d)
            except Exception as exc:
                logger.info("Live MTD return lookup failed for %s (%s): %s", t_upper, session_date_iso, exc)
        if val is not None or not is_month_end_trading_date(session_date_iso):
            self._long_strangle_mtd_cache[key] = val
        return val

    async def _evaluate_long_strangle_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
        *,
        wall_now_utc: Optional[datetime] = None,
    ) -> None:
        """Auto-fire Month-End Long Strangle live alerts (Plan 2B: Primary 10:30 + Bonus 14:45 + BE Ratchet)."""
        t_upper = snapshot.ticker.strip().upper()
        if (
            t_upper != "SPX"
            or snapshot.source != "THETADATA"
            or snapshot.chain.is_empty()
            or snapshot.spot <= 0.0
        ):
            return

        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        cst_date_str = dt_cst.date().isoformat()
        cur_mins = dt_cst.hour * 60 + dt_cst.minute
        now_cst_lbl = dt_cst.strftime("%H:%M:%S CST")

        # Update live MTM / BE_ARMED / BE_LOCK / TP_HIT / CASH_SETTLED for any already-open tranche today
        for tr_name in ("PRIMARY_1030", "BONUS_1445"):
            ex_tr = self._long_strangle_fired_by_key.get((cst_date_str, tr_name))
            if ex_tr is not None and ex_tr.signal.status == "OPEN":
                prev_status = ex_tr.signal.status
                prev_be_armed = ex_tr.signal.be_armed
                ex_tr.signal = await asyncio.to_thread(
                    update_long_strangle_live_mtm,
                    ex_tr.signal,
                    snapshot,
                    now_cst_lbl,
                    cur_mins,
                )
                # Alert on Breakeven Ratchet ARM (+75% MFE reached)
                if not prev_be_armed and ex_tr.signal.be_armed and ex_tr.signal.status == "OPEN":
                    await self._persist_intraday_desk_tickets(cst_date_str)
                    arm_ev = format_long_strangle_ratchet_event(
                        ex_tr, "BE_ARMED", snap_utc.isoformat(), now_cst_lbl, ticker=t_upper
                    )
                    await self.alerts.emit(arm_ev)
                    await self.live_alerts.ws_hub.broadcast_json(
                        {
                            "type": "desk_alert_updated",
                            "strategy_id": "LONG_STRANGLE_ME",
                            "session_date": cst_date_str,
                            "tranche": tr_name,
                            "status": ex_tr.signal.status,
                            "be_armed": True,
                            "be_floor_pts": ex_tr.signal.be_floor_pts,
                        }
                    )
                if ex_tr.signal.status != prev_status:
                    await self._persist_intraday_desk_tickets(cst_date_str)
                    if ex_tr.signal.settled_pnl_nat is not None:
                        s_ent = float(ex_tr.signal.spot_at_entry or 0.0)
                        real_mv = abs((float(snapshot.spot) - s_ent) / s_ent * 100.0) if s_ent > 0.0 else None
                        imp_mv = (float(ex_tr.signal.debit_natural) / s_ent * 100.0) if s_ent > 0.0 else None
                        await asyncio.to_thread(
                            self._long_strangle_ks.record_live_trade,
                            cst_date_str,
                            tr_name,  # type: ignore[arg-type]
                            float(ex_tr.signal.settled_pnl_nat),
                            realized_move_pct=real_mv,
                            implied_move_pct=imp_mv,
                        )
                    if ex_tr.signal.status in ("BE_LOCK", "TP_HIT"):
                        exit_ev = format_long_strangle_ratchet_event(
                            ex_tr,
                            ex_tr.signal.status,  # type: ignore[arg-type]
                            snap_utc.isoformat(),
                            now_cst_lbl,
                            ticker=t_upper,
                        )
                        await self.alerts.emit(exit_ev)
                    await self.live_alerts.ws_hub.broadcast_json(
                        {
                            "type": "desk_alert_settled",
                            "strategy_id": "LONG_STRANGLE_ME",
                            "session_date": cst_date_str,
                            "tranche": tr_name,
                            "status": ex_tr.signal.status,
                            "settled_pnl_nat": ex_tr.signal.settled_pnl_nat,
                        }
                    )

        if not is_month_end_trading_date(cst_date_str):
            return

        now_utc = wall_now_utc if wall_now_utc is not None else datetime.now(timezone.utc)
        wall_cst = now_utc.astimezone(CENTRAL_TZ)
        if wall_cst.date() != dt_cst.date():
            return

        is_qe = is_quarter_end_date(cst_date_str)
        is_dec_nye = is_december_year_end_date(cst_date_str)
        is_fomc_today = is_fomc_month_end_date(cst_date_str)
        if is_fomc_today:
            return

        mtd_ret_pct = await self._resolve_long_strangle_mtd_pct(t_upper, cst_date_str)
        day_open_ls = await self._resolve_session_day_open(t_upper, snap_utc, snapshot.spot)

        tranches_to_check: list[tuple[str, int, int]] = []
        if not is_dec_nye:
            tranches_to_check.append(("PRIMARY_1030", PRIMARY_ENTRY_MINS, PRIMARY_WINDOW_END_MINS))
        if not is_qe and not is_us_half_day(dt_cst.date()):
            tranches_to_check.append(("BONUS_1445", BONUS_ENTRY_MINS, BONUS_WINDOW_END_MINS))

        for tr_name, win_start, win_end in tranches_to_check:
            key = (cst_date_str, tr_name)
            if key in self._long_strangle_fired_by_key or key in self._long_strangle_fired_keys_from_db:
                continue
            if await asyncio.to_thread(self._long_strangle_ks.is_tranche_blocked, tr_name):  # type: ignore[arg-type]
                continue
            if not (win_start <= cur_mins <= win_end):
                continue
            wall_mins = wall_cst.hour * 60 + wall_cst.minute
            if wall_mins > win_end + 1:
                continue

            sig = await asyncio.to_thread(
                build_long_strangle_signal,
                snapshot=snapshot,
                session_date=cst_date_str,
                entry_time_cst=now_cst_lbl,
                tranche=tr_name,  # type: ignore[arg-type]
                mtd_ret_pct=mtd_ret_pct,
            )
            if sig is None:
                continue
            if tr_name == "PRIMARY_1030":
                if is_primary_am_exhaustion_blocked(
                    sig.spot_at_entry, day_open_ls, sig.implied_move_pct
                ):
                    am_r = compute_am_exhaust_ratio(sig.spot_at_entry, day_open_ls, sig.implied_move_pct) or 0.0
                    logger.info(
                        "Blocked Primary 10:30 Long Strangle on %s due to Morning Move Exhaustion (%.2fx Rem EM >= 1.90x)",
                        cst_date_str,
                        am_r,
                    )
                    continue
                if is_primary_pos_gex_pin_blocked(sig.net_gex_0dte_b, sig.spot_in_walls):
                    logger.info(
                        "Blocked Primary 10:30 Long Strangle on %s due to Dealer Positive-Gamma Wall Pin (GEX %+.2fB)",
                        cst_date_str,
                        sig.net_gex_0dte_b or 0.0,
                    )
                    continue
            if tr_name == "BONUS_1445":
                if sig.spread_pct > BONUS_DEFAULT_MAX_SPREAD_PCT:
                    logger.info(
                        "Blocked Bonus 14:45 Long Strangle on %s due to wide spread (%.2f%% > %.1f%%)",
                        cst_date_str,
                        sig.spread_pct,
                        BONUS_DEFAULT_MAX_SPREAD_PCT,
                    )
                    continue
                if is_bonus_iv_vix_blocked(sig.iv_to_vix):
                    logger.info(
                        "Blocked Bonus 14:45 Long Strangle on %s due to overpriced 0DTE IV (IV/VIX %.2fx > 1.80x)",
                        cst_date_str,
                        sig.iv_to_vix or 0.0,
                    )
                    continue
                if is_bonus_neg_gex_up_month_blocked(sig.net_gex_0dte_b, mtd_ret_pct):
                    logger.info(
                        "Blocked Bonus 14:45 Long Strangle on %s due to Neg-GEX Up-Month d-Quote guard (GEX %+.2fB, MTD %+.2f%%)",
                        cst_date_str,
                        sig.net_gex_0dte_b or 0.0,
                        mtd_ret_pct or 0.0,
                    )
                    continue

            triggered = LongStrangleTriggeredAlert(
                date=cst_date_str,
                tranche=tr_name,  # type: ignore[arg-type]
                fired_at_cst=now_cst_lbl,
                fired_at_iso=snap_utc.isoformat(),
                signal=sig,
            )
            event = format_long_strangle_alert_event(triggered, ticker=t_upper)
            await self.alerts.emit(event)
            self._long_strangle_fired_by_key[key] = triggered
            self._long_strangle_fired_keys_from_db.add(key)
            await self._persist_intraday_desk_tickets(cst_date_str)
            await self.live_alerts.ws_hub.broadcast_json(
                {
                    "type": "desk_alert_fired",
                    "strategy_id": "LONG_STRANGLE_ME",
                    "session_date": cst_date_str,
                    "ticker": t_upper,
                    "tranche": tr_name,
                    "triggered_time_cst": now_cst_lbl,
                }
            )
            logger.info("Fired Month-End Long Strangle (%s) for %s at %s", tr_name, cst_date_str, now_cst_lbl)

    async def _evaluate_crowded_flow_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
        *,
        wall_now_utc: Optional[datetime] = None,
    ) -> None:
        """Auto-fire 1x/day 11:30–14:15 CST Crowded-Flow Fade 10-Wide Credit Spread (15pt OTM, |aggr_ofi_15m| >= 2,500)."""
        t_upper = snapshot.ticker.strip().upper()
        if (
            t_upper != "SPX"
            or snapshot.source != "THETADATA"
            or snapshot.chain.is_empty()
            or snapshot.spot <= 0.0
        ):
            return

        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        cst_date_str = dt_cst.date().isoformat()
        cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

        # Poll incremental OPRA SPXW trade_quote prints every 15s during 11:00–14:20 CST
        spx_1m = await asyncio.to_thread(self.candle_store.get_candles, t_upper, "1m")
        minute_closes = {int(c.time) // 60 * 60: float(c.close) for c in spx_1m if c.close > 0.0}
        await asyncio.to_thread(
            self._crowded_flow_tracker.poll_if_due,
            snapshot,
            snap_utc,
            self.settings.thetadata_api_key,
            minute_closes=minute_closes,
        )

        # Settle already-fired Crowded-Flow Fade spread at 15:00 CST cash close
        existing = self._crowded_flow_fired_by_date.get(cst_date_str)
        if existing is not None:
            if cur_secs >= CROWDED_FLOW_SETTLE_SECS and existing.settled_spot is None:
                settle_px = round(float(snapshot.spot), 2)
                _, lim_p = compute_crowded_flow_settled_pnl(existing.primary, settle_px, use_natural=False)
                _, nat_p = compute_crowded_flow_settled_pnl(existing.primary, settle_px, use_natural=True)
                alt_p = None
                if existing.conservative_alt is not None:
                    _, alt_p = compute_crowded_flow_settled_pnl(existing.conservative_alt, settle_px, use_natural=False)
                existing.settled_spot = settle_px
                existing.settled_limit_pnl = lim_p
                existing.settled_natural_pnl = nat_p
                existing.alt_settled_limit_pnl = alt_p
                await self.live_alerts.ws_hub.broadcast_json(
                    {
                        "type": "desk_alert_settled",
                        "strategy_id": "CROWDED_FLOW",
                        "session_date": cst_date_str,
                        "ticker": t_upper,
                        "settled_spot": settle_px,
                        "settled_limit_pnl": lim_p,
                    }
                )
            return

        if cst_date_str in self._crowded_flow_fired_dates_from_db:
            return

        if cur_secs < CROWDED_FLOW_WINDOW_START_SECS or cur_secs >= CROWDED_FLOW_CUTOFF_SECS:
            return

        now_utc = wall_now_utc if wall_now_utc is not None else datetime.now(timezone.utc)
        wall_cst = now_utc.astimezone(CENTRAL_TZ)
        wall_secs = wall_cst.hour * 3600 + wall_cst.minute * 60 + wall_cst.second
        if wall_cst.date() != dt_cst.date() or wall_secs >= CROWDED_FLOW_CUTOFF_SECS:
            return

        live_res = await asyncio.to_thread(
            evaluate_crowded_flow_live,
            ticker=t_upper,
            latest_snapshot=snapshot,
            tracker=self._crowded_flow_tracker,
            ofi_threshold=CROWDED_FLOW_DEFAULT_OFI_THRESHOLD,
            otm_distance_pts=CROWDED_FLOW_DEFAULT_OTM_PTS,
            wing_width=CROWDED_FLOW_WING_WIDTH,
            webhooks_configured=self.alerts.webhooks_configured,
            now_utc=snap_utc,
        )
        rec = live_res.primary_recommendation
        if (
            live_res.readiness != "ACTIONABLE"
            or rec is None
            or abs(live_res.aggr_ofi_15m) < CROWDED_FLOW_DEFAULT_OFI_THRESHOLD
        ):
            return

        event = format_crowded_flow_alert_event(live_res)
        persisted = await self.alerts.emit(event)
        triggered = CrowdedFlowTriggeredAlert(
            alert_id=persisted.id or 0,
            session_date=cst_date_str,
            triggered_at=snap_utc.isoformat(),
            triggered_time_cst=live_res.time_cst,
            ticker=t_upper,
            direction=rec.direction,
            spot_at_trigger=live_res.spot,
            aggr_ofi_15m=live_res.aggr_ofi_15m,
            kyles_lambda=live_res.kyles_lambda,
            amihud=live_res.amihud,
            markout_1m=live_res.markout_1m,
            primary=rec,
            conservative_alt=live_res.conservative_alt_recommendation,
            webhook_dispatched=self.alerts.webhooks_configured,
        )
        self._crowded_flow_fired_by_date[cst_date_str] = triggered
        self._crowded_flow_fired_dates_from_db.add(cst_date_str)
        # Instant real-time WebSocket push to Consolidated Live Alerts (zero 3s poll wait)
        await self.live_alerts.ws_hub.broadcast_json(
            {
                "type": "desk_alert_fired",
                "strategy_id": "CROWDED_FLOW",
                "session_date": cst_date_str,
                "ticker": t_upper,
                "triggered_time_cst": live_res.time_cst,
                "direction": rec.direction,
                "aggr_ofi_15m": live_res.aggr_ofi_15m,
            }
        )
        logger.info("Fired Crowded-Flow Fade 10-Wide alert for %s at %s: %s", cst_date_str, live_res.time_cst, event.title)

    async def _evaluate_midday_butterfly_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
        *,
        wall_now_utc: Optional[datetime] = None,
    ) -> None:
        """Auto-fire 1x/day strict 20-Wide Midday Butterfly alert (12:00–12:15 CST, hard cutoff 12:15:00 CST, POS_GEX + Contango, hold 15:00)."""
        t_upper = snapshot.ticker.strip().upper()
        if (
            t_upper != "SPX"
            or snapshot.source != "THETADATA"
            or snapshot.chain.is_empty()
            or snapshot.spot <= 0.0
        ):
            return

        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        cst_date_str = dt_cst.date().isoformat()
        cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

        existing = self._butterfly_fired_by_date.get(cst_date_str)
        settle_secs = market_close_cst_minutes(dt_cst.date()) * 60
        if existing is not None:
            if cur_secs >= settle_secs and existing.settled_spot is None:
                settle_px = round(float(snapshot.spot), 2)
                existing.settled_spot = settle_px
                existing.settled_limit_pnl = compute_butterfly_settled_pnl(existing.primary_20w, settle_px)
                self._midday_butterfly_ks.record_settled_trade(
                    cst_date_str,
                    float(existing.settled_limit_pnl or 0.0),
                )
            return

        if cst_date_str in self._butterfly_fired_dates_from_db or is_us_half_day(dt_cst.date()):
            return

        # Strict second-level window matching Historical & Simulated 1:1: 12:00:00–12:14:59 CST (hard cutoff 12:15:00 CST)
        if cur_secs < BUTTERFLY_WINDOW_START_SECS or cur_secs >= BUTTERFLY_HARD_CUTOFF_SECS:
            return

        # Delayed-feed wall-clock guard: block late-arriving snapshots once live CST clock hits 12:15:00+
        now_utc = (
            wall_now_utc
            if wall_now_utc is not None
            else (None if self.settings.mock_mode else datetime.now(timezone.utc))
        )
        if now_utc is not None:
            now_cst = now_utc.astimezone(CENTRAL_TZ)
            now_secs = now_cst.hour * 3600 + now_cst.minute * 60 + now_cst.second
            if now_cst.date() == dt_cst.date() and now_secs >= BUTTERFLY_HARD_CUTOFF_SECS:
                logger.info(
                    "Blocked delayed Midday Butterfly snapshot (%s CST): live wall clock is %s CST (>= 12:15:00 hard cutoff).",
                    dt_cst.strftime("%H:%M:%S"),
                    now_cst.strftime("%H:%M:%S"),
                )
                return

        morn_rng_pct, pos_in_rng = await self._resolve_session_morning_range(t_upper, snap_utc, snapshot.spot)
        live_res = await asyncio.to_thread(
            evaluate_midday_butterfly_live,
            ticker=t_upper,
            latest_snapshot=snapshot,
            live_ticks_dir=self.settings.resolved_live_ticks_dir,
            cache_dir=self.settings.resolved_cache_dir,
            wing_width=BUTTERFLY_STRICT_WING_WIDTH,
            entry_time_cst=BUTTERFLY_STRICT_ENTRY_TIME_CST,
            require_pos_gex=True,
            require_contango=True,
            skip_wednesday=True,
            skip_thursday=True,
            skip_month_end=True,
            skip_extended_hod_rally=True,
            require_inside_0dte_walls=True,
            skip_steep_wing_smile=True,
            skip_low_vix_hod_creep=True,
            skip_overbought_low_vix=True,
            strict_missing_data=not self.settings.mock_mode,
            morning_range_pct=morn_rng_pct,
            pos_in_morning_range=pos_in_rng,
            include_alt_width=False,
            kill_switch_state=self._midday_butterfly_ks.get_state(),
        )
        rec = live_res.recommendation
        if (
            live_res.readiness != "ACTIONABLE"
            or rec is None
            or live_res.net_gex < BUTTERFLY_MIN_POS_GEX
            or not live_res.is_contango
            or live_res.is_wednesday
            or live_res.is_thursday
            or live_res.is_month_end
            or not live_res.is_inside_0dte_walls
            or live_res.is_steep_wing_smile
            or live_res.is_extended_hod_rally
            or live_res.is_low_vix_hod_creep
            or live_res.is_overbought_low_vix
            or abs(rec.wing_width - BUTTERFLY_STRICT_WING_WIDTH) > 1e-6
        ):
            return

        event = format_midday_butterfly_alert_event(live_res)
        persisted = await self.alerts.emit(event)
        triggered = MiddayButterflyTriggeredAlert(
            alert_id=persisted.id or 0,
            session_date=live_res.session_date,
            triggered_at=live_res.timestamp,
            triggered_time_cst=live_res.time_cst,
            ticker=live_res.ticker,
            spot_at_trigger=live_res.spot,
            net_gex=live_res.net_gex,
            vix=live_res.vix,
            vix1d=live_res.vix1d,
            primary_20w=rec,
            alt_15w=None,
            webhook_dispatched=self.alerts.webhooks_configured,
        )
        self._butterfly_fired_by_date[cst_date_str] = triggered
        self._butterfly_fired_dates_from_db.add(cst_date_str)
        logger.info("Fired strict Midday Butterfly 20-Wide alert for %s at %s: %s", cst_date_str, live_res.time_cst, event.title)

    async def _evaluate_wall_break_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        """Auto-fire 1x/day Dynamic NEG_GEX Wall-Break alert (15w primary + 10w alt) inside 12:30-14:30 CST."""
        t_upper = snapshot.ticker.strip().upper()
        if t_upper != "SPX" or snapshot.chain.is_empty() or snapshot.spot <= 0.0:
            return

        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        cst_date_str = dt_cst.date().isoformat()
        cur_mins = dt_cst.hour * 60 + dt_cst.minute

        # Track full-session 08:30-15:05 CST 1m completed bars, 11:30 EM, and Pack S stand-down latches
        if 510 <= cur_mins <= 905:
            gex_wb = await asyncio.to_thread(compute_gex_metrics, snapshot.chain, float(snapshot.spot), 1)
            await asyncio.to_thread(
                self._wall_break_bar_tracker.seed_from_recorded_ticks,
                t_upper,
                cst_date_str,
                self.settings.resolved_live_ticks_dir,
                self.settings.resolved_cache_dir,
            )
            await asyncio.to_thread(
                self._wall_break_bar_tracker.update_snapshot,
                snapshot,
                snap_utc,
                net_gex=gex_wb.net_gex,
                call_wall=gex_wb.call_wall,
                put_wall=gex_wb.put_wall,
                expected_move=gex_wb.expected_move,
            )

        existing = self._wall_break_fired_by_date.get(cst_date_str)
        close_mins_wb = market_close_cst_minutes(dt_cst.date())
        if existing is not None:
            if cur_mins >= close_mins_wb and existing.settled_spot is None:
                settle_px = round(float(snapshot.spot), 2)
                existing.settled_spot = settle_px
                pay = settle_wall_break_payout(existing.primary_15w, settle_px)
                existing.settled_limit_pnl = round(
                    (pay - existing.primary_15w.debit_limit) * 100.0 - 2.60,
                    2,
                )
                wb_nat_pnl = round((pay - existing.primary_15w.debit_natural) * 100.0 - 2.60, 2)
                self._wall_break_ks.record_settled_trade(cst_date_str, wb_nat_pnl, wb_nat_pnl > 0.0)
            return

        if cst_date_str in self._wall_break_fired_dates_from_db or is_us_half_day(dt_cst.date()):
            return

        # Prime 12:30-14:30 CST Dynamic Wall-Break trigger window
        if cur_mins < 750 or cur_mins > 870:
            return

        live_res = await asyncio.to_thread(
            evaluate_wall_break_live,
            ticker=t_upper,
            latest_snapshot=snapshot,
            live_ticks_dir=self.settings.resolved_live_ticks_dir,
            cache_dir=self.settings.resolved_cache_dir,
            wing_width=15.0,
            window_start_cst="12:30",
            window_end_cst="14:30",
            side_mode="BOTH",
            require_neg_gex=True,
            require_contango=True,
            require_liquidity_guard=True,
            require_sniper_pack=True,
            max_debit_pct=0.50,
            bar_tracker=self._wall_break_bar_tracker,
            kill_switch_state=self._wall_break_ks.get_state(),
        )
        if live_res.readiness != "ACTIONABLE" or live_res.recommendation is None:
            return

        event = format_wall_break_alert_event(live_res)
        persisted = await self.alerts.emit(event)
        triggered = WallBreakTriggeredAlert(
            alert_id=persisted.id or 0,
            session_date=live_res.session_date,
            triggered_at=live_res.timestamp,
            triggered_time_cst=live_res.time_cst,
            ticker=live_res.ticker,
            direction=live_res.recommendation.strategy,
            spot_at_trigger=live_res.spot,
            wall_level=live_res.recommendation.wall_level,
            net_gex=live_res.net_gex,
            vix=live_res.vix,
            vix1d=live_res.vix1d,
            primary_15w=live_res.recommendation,
            alt_10w=live_res.alt_width_recommendation,
            webhook_dispatched=self.alerts.webhooks_configured,
        )
        self._wall_break_fired_by_date[cst_date_str] = triggered
        self._wall_break_fired_dates_from_db.add(cst_date_str)
        logger.info("Fired NEG_GEX Wall-Break alert for %s: %s", cst_date_str, event.title)

    async def _evaluate_gamma_flip_auto_alert(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
    ) -> None:
        """Maintain causal 1m Gamma-Flip warmup and auto-fire 1x/day Gmail/Discord/Telegram alert."""
        t_upper = snapshot.ticker.strip().upper()
        if t_upper != "SPX" or snapshot.chain.is_empty() or snapshot.spot <= 0.0:
            return

        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        cst_date_str = dt_cst.date().isoformat()
        cur_mins = dt_cst.hour * 60 + dt_cst.minute

        # Always keep live 1m bar warmup fresh during RTH (08:30-15:05 CST)
        if 510 <= cur_mins <= 905:
            gex_now = await asyncio.to_thread(compute_gex_metrics, snapshot.chain, float(snapshot.spot), 1)
            await asyncio.to_thread(
                self._gamma_flip_bar_tracker.seed_from_recorded_ticks,
                t_upper,
                cst_date_str,
                self.settings.resolved_live_ticks_dir,
            )
            await asyncio.to_thread(
                self._gamma_flip_bar_tracker.update_snapshot,
                snapshot,
                snap_utc,
                net_gex=gex_now.net_gex,
                call_wall=gex_now.call_wall,
                put_wall=gex_now.put_wall,
                gamma_flip=gex_now.gamma_flip,
                expected_move=gex_now.expected_move,
            )

        existing = self._gamma_flip_fired_by_date.get(cst_date_str)
        if existing is not None:
            if existing.status == "OPEN":
                _, z_chain = await asyncio.to_thread(
                    _extract_0dte_chain_full, snapshot.chain, existing.primary.expiration
                )
                spot_now = round(float(snapshot.spot), 2)
                eff_bid, next_streak = mark_live_option_bid_guarded(
                    existing.primary,
                    z_chain,
                    self._gamma_flip_zero_bid_streaks.get(cst_date_str, 0),
                )
                self._gamma_flip_zero_bid_streaks[cst_date_str] = next_streak
                quote_valid_for_price_exit = eff_bid is not None
                cur_bid = (
                    eff_bid
                    if eff_bid is not None
                    else float(existing.current_bid if existing.current_bid is not None else existing.primary.ask)
                )
                try:
                    entry_dt = datetime.fromisoformat(existing.triggered_at.replace("Z", "+00:00"))
                    mins_held = max(0, int((snap_utc - entry_dt).total_seconds() // 60))
                except Exception:
                    mins_held = existing.minutes_held

                prev_peak = float(existing.peak_bid if existing.peak_bid is not None else existing.primary.ask)
                prev_armed = bool(existing.trail_armed)
                gf_eod_mins = market_close_cst_minutes(dt_cst.date()) - 15
                new_peak, new_armed, new_stop, exit_reason = evaluate_scalp_exit_step(
                    entry_ask=existing.primary.ask,
                    current_bid=cur_bid,
                    prev_peak_bid=prev_peak,
                    prev_trail_armed=prev_armed,
                    minutes_held=mins_held,
                    cur_mins_cst=cur_mins,
                    eod_flatten_mins=gf_eod_mins,
                    quote_valid_for_price_exit=quote_valid_for_price_exit,
                )
                rt_fee = 2.60
                nat_pnl = round((cur_bid - existing.primary.ask) * 100.0 - rt_fee, 2)
                lim_pnl = round((cur_bid - existing.primary.limit_entry) * 100.0 - rt_fee, 2)
                roi_pct = round((nat_pnl / max(existing.primary.ask * 100.0, 1.0)) * 100.0, 1)

                existing.current_bid = cur_bid
                existing.peak_bid = new_peak
                existing.trail_armed = new_armed
                existing.active_stop_price = new_stop
                existing.unrealized_pnl = nat_pnl
                existing.unrealized_roi_pct = roi_pct
                existing.minutes_held = mins_held
                existing.minutes_remaining = max(0, SCALP_TIME_STOP_MINUTES - mins_held)

                if exit_reason is not None:
                    self._gamma_flip_zero_bid_streaks.pop(cst_date_str, None)
                    existing.status = "CLOSED"
                    existing.minutes_remaining = 0
                    existing.exit_time_cst = dt_cst.strftime("%H:%M:%S CST")
                    existing.exit_spot = spot_now
                    existing.exit_bid = cur_bid
                    existing.exit_reason = exit_reason
                    existing.exit_natural_pnl = nat_pnl
                    existing.exit_limit_pnl = lim_pnl
                    existing.exit_roi_pct = roi_pct
                    self._gamma_flip_ks.record_settled_trade(cst_date_str, nat_pnl, nat_pnl > 0.0)
                    await self._persist_intraday_desk_tickets(cst_date_str)

                    exit_event = format_gamma_flip_exit_alert_event(
                        existing,
                        exit_timestamp=snap_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    )
                    persisted_exit = await self.alerts.emit(exit_event)
                    existing.exit_alert_id = persisted_exit.id or 0
                    existing.exit_webhook_dispatched = self.alerts.webhooks_configured
                    logger.info(
                        "Closed Dealer Gamma-Flip Core Scalp for %s [%s]: %s",
                        cst_date_str,
                        exit_reason,
                        exit_event.title,
                    )
                elif new_armed != prev_armed or abs(new_peak - prev_peak) >= 0.25:
                    await self._persist_intraday_desk_tickets(cst_date_str)
            return

        if cst_date_str in self._gamma_flip_fired_dates_from_db:
            return

        cfg = self._gamma_flip_config
        if not cfg.auto_alert_enabled:
            return

        try:
            sh, sm = cfg.window_start_cst.split(":", 1)
            eh, em = cfg.window_end_cst.split(":", 1)
            win_start_m = int(sh) * 60 + int(sm)
            win_end_m = int(eh) * 60 + int(em)
        except Exception:
            win_start_m, win_end_m = 535, 660

        if cur_mins < win_start_m or cur_mins > win_end_m + 1:
            return

        live_res = await asyncio.to_thread(
            evaluate_gamma_flip_live,
            ticker=t_upper,
            latest_snapshot=snapshot,
            live_ticks_dir=self.settings.resolved_live_ticks_dir,
            cache_dir=self.settings.resolved_cache_dir,
            bar_tracker=self._gamma_flip_bar_tracker,
            window_start_cst=cfg.window_start_cst,
            window_end_cst=cfg.window_end_cst,
            min_vix=cfg.min_vix,
            delta_tier=cfg.delta_tier,
            max_entry_ask=cfg.max_entry_ask,
            side_mode=cfg.side_mode,
            max_spread_pct=cfg.max_spread_pct,
            require_vix_gate=cfg.require_vix_gate,
            require_liquidity_guard=cfg.require_liquidity_guard,
            require_fresh_flip=cfg.require_fresh_flip,
            require_strong_close=cfg.require_strong_close,
            require_wall_room=cfg.require_wall_room,
            skip_fomc=cfg.skip_fomc,
            require_active_open=cfg.require_active_open,
            require_pos_gex_iv_guard=cfg.require_pos_gex_iv_guard,
            require_range_extreme=cfg.require_range_extreme,
            require_below_50dma=cfg.require_below_50dma,
            auto_alert_enabled=cfg.auto_alert_enabled,
            kill_switch_state=self._gamma_flip_ks.get_state(),
        )
        if live_res.readiness != "ACTIONABLE" or live_res.recommendation is None:
            return

        event = format_gamma_flip_alert_event(live_res)
        persisted = await self.alerts.emit(event)
        triggered = GammaFlipTriggeredAlert(
            alert_id=persisted.id or 0,
            session_date=live_res.session_date,
            triggered_at=live_res.timestamp,
            triggered_time_cst=live_res.time_cst,
            ticker=live_res.ticker,
            direction=live_res.recommendation.strategy,
            spot_at_trigger=live_res.spot,
            gamma_flip_level=live_res.gamma_flip,
            net_gex=live_res.net_gex,
            vix=live_res.vix,
            ema9=live_res.ema9,
            atr14=live_res.atr14,
            mom5=live_res.mom5,
            primary=live_res.recommendation,
            alt_tier=live_res.alt_tier_recommendation,
            webhook_dispatched=self.alerts.webhooks_configured,
            status="OPEN",
            current_bid=live_res.recommendation.bid,
            peak_bid=live_res.recommendation.ask,
            trail_armed=False,
            active_stop_price=live_res.recommendation.stop_loss_price,
            unrealized_pnl=round((live_res.recommendation.bid - live_res.recommendation.ask) * 100.0 - 2.60, 2),
            unrealized_roi_pct=round(
                ((live_res.recommendation.bid - live_res.recommendation.ask) * 100.0 - 2.60)
                / max(live_res.recommendation.ask * 100.0, 1.0)
                * 100.0,
                1,
            ),
            minutes_held=0,
            minutes_remaining=SCALP_TIME_STOP_MINUTES,
        )
        self._gamma_flip_fired_by_date[cst_date_str] = triggered
        self._gamma_flip_fired_dates_from_db.add(cst_date_str)
        await self._persist_intraday_desk_tickets(cst_date_str)
        logger.info("Fired Dealer Gamma-Flip Cross alert for %s: %s", cst_date_str, event.title)

    async def _evaluate_open_positions(
        self,
        snapshot: RawMarketSnapshot,
        ts_iso: str,
        snap_epoch: float,
    ) -> None:
        alerts_to_emit: list[AlertEvent] = []
        async with self._positions_lock:
            ticker_positions = [
                pos
                for pos in list(self._open_positions.values())
                if pos.status == "OPEN" and pos.ticker == snapshot.ticker
            ]
            for pos in ticker_positions:
                meta = self._pos_meta.setdefault(
                    pos.id,
                    {"peak_mark": float(pos.current_mark), "opened_epoch": snap_epoch},
                )
                held_minutes = max(0.0, (snap_epoch - meta["opened_epoch"]) / 60.0)
                current_mark, trigger = evaluate_mechanical_exit(
                    pos,
                    snapshot.chain,
                    peak_mark=meta["peak_mark"],
                    held_minutes=held_minutes,
                    trailing_arm_multiplier=self.settings.long_otm_trailing_arm_multiplier,
                    trailing_pullback_pct=self.settings.long_otm_trailing_pullback_pct,
                    trailing_floor_multiplier=self.settings.long_otm_trailing_floor_multiplier,
                    trailing_stage2_arm_multiplier=self.settings.long_otm_trailing_stage2_arm_multiplier,
                    trailing_stage2_pullback_pct=self.settings.long_otm_trailing_stage2_pullback_pct,
                    time_stop_minutes=self.settings.long_otm_time_stop_minutes,
                )
                meta["peak_mark"] = max(meta["peak_mark"], current_mark)
                unrealized_pnl, pnl_pct = compute_position_pnl(pos, current_mark)

                if trigger in ("EXIT_TAKE_PROFIT", "EXIT_STOP_LOSS", "EXIT_TRAILING_STOP", "EXIT_TIME_STOP"):
                    fill_mark = (
                        min(current_mark, pos.take_profit)
                        if is_long_option_strategy(pos.strategy)
                        and trigger == "EXIT_TAKE_PROFIT"
                        and pos.take_profit > 0.0
                        else current_mark
                    )
                    exit_pnl, exit_pct = compute_position_pnl(pos, fill_mark)
                    is_win_exit = trigger in ("EXIT_TAKE_PROFIT", "EXIT_TRAILING_STOP") and exit_pnl >= 0
                    new_status = "CLOSED_TP" if is_win_exit else "CLOSED_SL"
                    alert_event_type = "EXIT_TAKE_PROFIT" if trigger in ("EXIT_TAKE_PROFIT", "EXIT_TRAILING_STOP") else "EXIT_STOP_LOSS"
                    await self.db.update_position_mark(
                        pos.id, fill_mark, exit_pnl, exit_pct, status=new_status, closed_at=ts_iso
                    )
                    self._open_positions.pop(pos.id, None)
                    self._pos_meta.pop(pos.id, None)
                    if is_long_option_strategy(pos.strategy):
                        cd_mins = (
                            self.settings.long_otm_cooldown_tp_minutes
                            if exit_pnl >= 0
                            else self.settings.long_otm_cooldown_sl_minutes
                        )
                        self._otm_cooldown_until[pos.ticker] = snap_epoch + cd_mins * 60.0
                        et_date_str = (
                            datetime.fromtimestamp(snap_epoch, tz=timezone.utc)
                            .astimezone(ZoneInfo("America/New_York"))
                            .date()
                            .isoformat()
                        )
                        loss_key = (pos.ticker, et_date_str)
                        if exit_pnl < 0:
                            self._otm_consecutive_losses[loss_key] = (
                                self._otm_consecutive_losses.get(loss_key, 0) + 1
                            )
                        else:
                            self._otm_consecutive_losses[loss_key] = 0

                    exit_title, exit_msg, exit_details = format_exit_alert_copy(
                        pos, trigger, fill_mark, exit_pnl, exit_pct
                    )
                    exit_details["position_id"] = pos.id
                    alerts_to_emit.append(
                        AlertEvent(
                            timestamp=ts_iso,
                            ticker=pos.ticker,
                            event_type=alert_event_type,
                            strategy=pos.strategy,
                            title=exit_title,
                            message=exit_msg,
                            details=exit_details,
                        )
                    )
                else:
                    updated = pos.model_copy(
                        update={
                            "current_mark": current_mark,
                            "unrealized_pnl": unrealized_pnl,
                            "pnl_pct_of_max": pnl_pct,
                        }
                    )
                    self._open_positions[pos.id] = updated
                    await self.db.update_position_mark(pos.id, current_mark, unrealized_pnl, pnl_pct)
        for ev_out in alerts_to_emit:
            await self.alerts.emit(ev_out)

    async def manual_close_position(self, position_id: int) -> TrackedPosition:
        async with self._positions_lock:
            pos = self._open_positions.get(position_id) or await self.db.get_position_by_id(position_id)
            if pos is None:
                raise HTTPException(status_code=404, detail="Position not found")
            if pos.status != "OPEN":
                return pos

            ts_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            await self.db.update_position_mark(
                pos.id,
                pos.current_mark,
                pos.unrealized_pnl,
                pos.pnl_pct_of_max,
                status="CLOSED_MANUAL",
                closed_at=ts_iso,
            )
            self._open_positions.pop(pos.id, None)
            self._pos_meta.pop(pos.id, None)
            closed = pos.model_copy(update={"status": "CLOSED_MANUAL", "closed_at": ts_iso})
        await self.alerts.emit(
            AlertEvent(
                timestamp=ts_iso,
                ticker=pos.ticker,
                event_type="MANUAL_CLOSE",
                strategy=pos.strategy,
                title="Position Closed Manually",
                message=(
                    f"Manually closed {pos.short_strike}/{pos.long_strike} "
                    f"@ ${pos.current_mark:.2f} (P&L ${pos.unrealized_pnl:+.2f})"
                ),
                details={
                    "position_id": pos.id,
                    "entry_credit": f"${pos.entry_credit:.2f}",
                    "exit_mark": f"${pos.current_mark:.2f}",
                },
            )
        )
        return closed


class MockScenarioRequest(BaseModel):
    scenario: MockScenario


def create_app(
    settings: Optional[Settings] = None,
    sim_loader: Optional[ThetaDataHistoricalLoader] = None,
) -> FastAPI:
    cfg = settings or get_settings()
    runtime = EngineRuntime(cfg, sim_loader=sim_loader)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        is_loopback = (cfg.api_host or "").strip().lower() in ("127.0.0.1", "localhost", "::1")
        if (cfg.require_api_auth or (not cfg.mock_mode and not is_loopback)) and not cfg.api_auth_key.strip():
            raise RuntimeError(
                "REQUIRE_API_AUTH=true or non-loopback live mode requires API_AUTH_KEY to be set in environment / backend/.env."
            )
        app.state.runtime = runtime
        await runtime.start()
        try:
            yield
        finally:
            await runtime.stop()

    app = FastAPI(
        title="0DTE & 1DTE SPX/SPY Quantitative Options Engine",
        version="1.0.0",
        lifespan=lifespan,
    )

    _allowed_origins = {o.rstrip("/") for o in cfg.cors_origin_list}
    _api_auth_secret = cfg.api_auth_key.strip()

    # Register auth/CSRF middleware BEFORE CORSMiddleware so CORSMiddleware wraps outermost
    # (ensures 401/403 error responses still include Access-Control-Allow-Origin headers).
    @app.middleware("http")
    async def auth_and_csrf_middleware(request: Request, call_next):
        method = request.method.upper()
        path = request.url.path
        if method == "OPTIONS" or path == "/api/health":
            return await call_next(request)

        # Block cross-origin simple-POST CSRF on all mutating HTTP verbs
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            origin = (request.headers.get("origin") or "").strip().rstrip("/")
            if origin and origin not in _allowed_origins:
                return JSONResponse(
                    status_code=403,
                    content={"detail": f"Cross-origin {method} request from '{origin}' is blocked."},
                )

        if _api_auth_secret and path.startswith("/api/"):
            auth_hdr = (request.headers.get("authorization") or "").strip()
            token = auth_hdr[7:].strip() if auth_hdr.startswith("Bearer ") else ""
            if not token or not secrets.compare_digest(token, _api_auth_secret):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Missing or invalid Authorization Bearer API key."},
                )

        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _verify_ws_auth(websocket: WebSocket, rt: EngineRuntime) -> bool:
        origin = (websocket.headers.get("origin") or "").strip().rstrip("/")
        if origin and origin not in _allowed_origins:
            return False
        if not _api_auth_secret:
            return True
        auth_hdr = (websocket.headers.get("authorization") or "").strip()
        if auth_hdr.startswith("Bearer "):
            tok = auth_hdr[7:].strip()
            if tok and secrets.compare_digest(tok, _api_auth_secret):
                return True
        ticket = (websocket.query_params.get("ticket") or "").strip()
        if ticket:
            now_m = _time.monotonic()
            exp = rt._ws_tickets.pop(ticket, None)
            if exp is not None and exp >= now_m:
                return True
        return False

    @app.post("/api/auth/ws-ticket")
    async def mint_ws_ticket() -> dict:
        rt: EngineRuntime = app.state.runtime
        if not _api_auth_secret:
            return {"ticket": "", "expires_in": 0}
        now_m = _time.monotonic()
        # Prune expired tickets
        for k, exp in list(rt._ws_tickets.items()):
            if exp < now_m:
                rt._ws_tickets.pop(k, None)
        ticket = secrets.token_urlsafe(24)
        rt._ws_tickets[ticket] = now_m + 60.0
        return {"ticket": ticket, "expires_in": 60}

    @app.get("/api/health")
    async def health() -> dict:
        rt: EngineRuntime = app.state.runtime
        return {
            "status": "ok",
            "mock_mode": rt.settings.mock_mode,
            "mock_scenario": rt.ingestion.mock_feed.scenario if rt.ingestion.mock_feed else None,
            "tickers": rt.settings.ticker_list,
            "ws_clients": rt.ws_hub.client_count,
            "webhooks_configured": rt.alerts.webhooks_configured,
            "eod_backfill": await asyncio.to_thread(rt.eod_backfill.get_status),
        }

    @app.get("/api/system/eod-backfill/status")
    async def get_eod_backfill_status() -> dict:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt.eod_backfill.get_status)

    @app.post("/api/system/eod-backfill/run")
    async def run_eod_backfill_now() -> dict:
        rt: EngineRuntime = app.state.runtime
        res = await rt.eod_backfill.run_backfill_once()
        return res.to_dict()

    @app.get("/api/state/{ticker}", response_model=MarketStatePayload)
    async def get_market_state(ticker: str) -> MarketStatePayload:
        rt: EngineRuntime = app.state.runtime
        state = rt.latest_states.get(ticker.upper())
        if state is None:
            raise HTTPException(status_code=503, detail=f"No market state available yet for {ticker.upper()}")
        return state

    @app.get("/api/candles/{ticker}", response_model=list[CandleBar])
    async def get_candles(
        ticker: str,
        interval: str = Query(default="1m", pattern="^(1m|5m)$"),
    ) -> list[CandleBar]:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt.candle_store.get_candles, ticker.upper(), interval)

    @app.get("/api/gex/history", response_model=GexHistoryResponse)
    async def get_gex_history(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
        date_str: Optional[str] = Query(default=None, alias="date"),
    ) -> GexHistoryResponse:
        rt: EngineRuntime = app.state.runtime
        cleaned = (date_str or "").strip()
        if cleaned:
            if len(cleaned) != 10:
                raise HTTPException(status_code=400, detail="Invalid date format. Expected YYYY-MM-DD.")
            try:
                date.fromisoformat(cleaned)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid date format. Expected YYYY-MM-DD.") from exc
        return await asyncio.to_thread(
            load_intraday_gex_history,
            ticker,
            cleaned or None,
            rt.settings.resolved_live_ticks_dir,
            rt.settings.resolved_cache_dir,
        )

    @app.get("/api/last30m/live", response_model=Last30mLiveResponse)
    async def get_last30m_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> Last30mLiveResponse:
        """Strictly evaluate locked Strategy H Live Last 30 Mins criteria (10-Wide, 25–35Δ, 14:30–14:32 prime, 14:33:00 CST hard cutoff)."""
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper()
        snap = rt.latest_snapshots.get(t_upper)
        day_open_override: Optional[float] = None
        mom_15m_override: Optional[float] = None
        vix_chg_30m_override: Optional[float] = None
        spot_1130_override: Optional[float] = None
        if snap is not None:
            snap_utc = (
                snap.timestamp.replace(tzinfo=timezone.utc)
                if snap.timestamp.tzinfo is None
                else snap.timestamp.astimezone(timezone.utc)
            )
            day_open_override = await rt._resolve_session_day_open(t_upper, snap_utc, snap.spot)
            mom_15m_override, vix_chg_30m_override, spot_1130_override = await rt._resolve_last30m_pre_entry_context(
                t_upper, snap_utc, snap.spot, snap.vix
            )

        res = await asyncio.to_thread(
            evaluate_last30m_live,
            ticker=t_upper,
            latest_snapshot=snap,
            day_open_override=day_open_override,
            live_ticks_dir=rt.settings.resolved_live_ticks_dir,
            cache_dir=rt.settings.resolved_cache_dir,
            wing_width=LAST30M_STRICT_WING_WIDTH,
            delta_min=LAST30M_STRICT_DELTA_MIN,
            delta_max=LAST30M_STRICT_DELTA_MAX,
            entry_time_cst=LAST30M_STRICT_ENTRY_TIME_CST,
            require_gex_alignment=True,
            require_day_direction=True,
            require_wall_intact=True,
            require_contango=False,
            anchor_to_wall=False,
            skip_month_end=True,
            require_rush_guard=True,
            require_min_credit=True,
            require_vix_surge_guard=True,
            require_bc_midday_trend=True,
            require_bc_vol_guard=True,
            mom_15m_override=mom_15m_override,
            vix_chg_30m_override=vix_chg_30m_override,
            spot_1130_override=spot_1130_override,
            include_alt_width=False,
            kill_switch_state=rt._last30m_ks.get_state(),
        )
        triggered = rt._last30m_fired_by_date.get(res.session_date)
        return res.model_copy(
            update={
                "triggered_alert": triggered,
                "webhooks_configured": rt.alerts.webhooks_configured,
            }
        )

    @app.get("/api/last30m/kill-switch", response_model=Last30mKillSwitchState)
    async def get_last30m_kill_switch() -> Last30mKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return rt._last30m_ks.get_state()

    @app.post("/api/last30m/kill-switch/rearm", response_model=Last30mKillSwitchState)
    async def post_last30m_kill_switch_rearm() -> Last30mKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._last30m_ks.rearm)

    @app.post("/api/last30m/kill-switch/stand-down", response_model=Last30mKillSwitchState)
    async def post_last30m_kill_switch_stand_down() -> Last30mKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._last30m_ks.set_manual_override, True, "Manual operator STAND_DOWN")

    @app.post("/api/last30m/kill-switch/rehydrate", response_model=Last30mKillSwitchState)
    async def post_last30m_kill_switch_rehydrate() -> Last30mKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(
            rt._last30m_ks.rehydrate_from_backtest,
            rt.settings.resolved_cache_dir,
            "SPX",
        )

    @app.post("/api/last30m/backtest", response_model=Last30mBacktestResponse)
    async def post_last30m_backtest(req: Last30mBacktestRequest) -> Last30mBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                run_last30m_backtest,
                req,
                rt.settings.resolved_cache_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/last30m/simulate/dates")
    async def get_last30m_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        dates = await asyncio.to_thread(
            list_last30m_simulation_dates,
            ticker,
            rt.settings.resolved_live_ticks_dir,
            rt.settings.resolved_cache_dir,
        )
        return {
            "ticker": ticker.strip().upper() or "SPX",
            "available_dates": dates,
            "latest_date": dates[0] if dates else None,
        }

    @app.post("/api/last30m/simulate", response_model=Last30mSimResponse)
    async def post_last30m_simulate(req: Last30mSimRequest) -> Last30mSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                simulate_last30m_day,
                req,
                live_ticks_dir=rt.settings.resolved_live_ticks_dir,
                cache_dir=rt.settings.resolved_cache_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/midday-butterfly/live", response_model=MiddayButterflyLiveResponse)
    async def get_midday_butterfly_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> MiddayButterflyLiveResponse:
        """Strictly evaluate locked Midday Butterfly playbook (20-Wide ATM, POS_GEX + Contango, 12:00–12:15 CST, hold 15:00)."""
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper()
        snap = rt.latest_snapshots.get(t_upper)
        morn_rng_pct: Optional[float] = None
        pos_in_rng: Optional[float] = None
        if snap is not None and snap.spot > 0.0:
            snap_utc = (
                snap.timestamp.replace(tzinfo=timezone.utc)
                if snap.timestamp.tzinfo is None
                else snap.timestamp.astimezone(timezone.utc)
            )
            morn_rng_pct, pos_in_rng = await rt._resolve_session_morning_range(t_upper, snap_utc, snap.spot)
        ks_state = rt._midday_butterfly_ks.get_state()
        if ks_state.trades_in_window == 0:
            await asyncio.to_thread(rt._midday_butterfly_ks.seed_from_backtest, rt.settings.resolved_cache_dir, t_upper)
            ks_state = rt._midday_butterfly_ks.get_state()
        res = await asyncio.to_thread(
            evaluate_midday_butterfly_live,
            ticker=t_upper,
            latest_snapshot=snap,
            live_ticks_dir=rt.settings.resolved_live_ticks_dir,
            cache_dir=rt.settings.resolved_cache_dir,
            wing_width=BUTTERFLY_STRICT_WING_WIDTH,
            entry_time_cst=BUTTERFLY_STRICT_ENTRY_TIME_CST,
            require_pos_gex=True,
            require_contango=True,
            skip_wednesday=True,
            skip_thursday=True,
            skip_month_end=True,
            skip_extended_hod_rally=True,
            require_inside_0dte_walls=True,
            skip_steep_wing_smile=True,
            skip_low_vix_hod_creep=True,
            skip_overbought_low_vix=True,
            strict_missing_data=not rt.settings.mock_mode,
            morning_range_pct=morn_rng_pct,
            pos_in_morning_range=pos_in_rng,
            include_alt_width=False,
            kill_switch_state=ks_state,
        )
        triggered = rt._butterfly_fired_by_date.get(res.session_date)
        return res.model_copy(
            update={
                "triggered_alert": triggered,
                "webhooks_configured": rt.alerts.webhooks_configured,
            }
        )

    @app.post("/api/midday-butterfly/kill-switch/rearm", response_model=MiddayButterflyKillSwitchState)
    async def post_midday_butterfly_kill_switch_rearm() -> MiddayButterflyKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._midday_butterfly_ks.rearm)

    @app.post("/api/midday-butterfly/backtest", response_model=MiddayButterflyBacktestResponse)
    async def post_midday_butterfly_backtest(
        req: MiddayButterflyBacktestRequest,
    ) -> MiddayButterflyBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                run_midday_butterfly_backtest,
                req,
                rt.settings.resolved_cache_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/midday-butterfly/simulate/dates")
    async def get_midday_butterfly_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        dates = await asyncio.to_thread(
            list_butterfly_simulation_dates,
            ticker,
            rt.settings.resolved_live_ticks_dir,
            rt.settings.resolved_cache_dir,
        )
        return {
            "ticker": ticker.strip().upper() or "SPX",
            "available_dates": dates,
            "latest_date": dates[0] if dates else None,
        }

    @app.post("/api/midday-butterfly/simulate", response_model=MiddayButterflySimResponse)
    async def post_midday_butterfly_simulate(
        req: MiddayButterflySimRequest,
    ) -> MiddayButterflySimResponse:
        """Strictly replay the locked 20-Wide 12:00–12:15 CST POS_GEX + Contango Midday Butterfly playbook."""
        rt: EngineRuntime = app.state.runtime
        locked_req = req.model_copy(
            update={
                "wing_width": BUTTERFLY_STRICT_WING_WIDTH,
                "entry_time_cst": BUTTERFLY_STRICT_ENTRY_TIME_CST,
                "require_pos_gex": True,
                "require_contango": True,
                "skip_wednesday": True,
                "skip_thursday": True,
                "skip_month_end": True,
                "skip_extended_hod_rally": True,
                "require_inside_0dte_walls": True,
                "skip_steep_wing_smile": True,
                "skip_low_vix_hod_creep": True,
                "skip_overbought_low_vix": True,
            }
        )
        try:
            return await asyncio.to_thread(
                simulate_midday_butterfly_day,
                locked_req,
                live_ticks_dir=rt.settings.resolved_live_ticks_dir,
                cache_dir=rt.settings.resolved_cache_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/midday-diagonal/live", response_model=MiddayDiagonalLiveResponse)
    async def get_midday_diagonal_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> MiddayDiagonalLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        if snap is None:
            raise HTTPException(status_code=503, detail=f"Awaiting live 0DTE/1DTE snapshot for {t_upper}.")
        open_px, open_vix, twap = rt._diagonal_tracker.get_session_context()
        dt_cst = (
            snap.timestamp.replace(tzinfo=timezone.utc) if snap.timestamp.tzinfo is None else snap.timestamp
        ).astimezone(CENTRAL_TZ)
        today_cst = dt_cst.strftime("%Y-%m-%d")
        fired = rt._diagonal_fired_by_date.get(today_cst) or rt._diagonal_tracker.get_triggered_alert(today_cst)
        return await asyncio.to_thread(
            evaluate_midday_diagonal_live,
            snap,
            source="LIVE_FEED",
            open_price=open_px,
            open_vix=open_vix,
            twap=twap,
            triggered_alert=fired,
            webhooks_configured=rt.alerts.webhooks_configured,
        )

    @app.post("/api/midday-diagonal/backtest", response_model=MiddayDiagonalBacktestResponse)
    async def post_midday_diagonal_backtest(
        req: MiddayDiagonalBacktestRequest,
    ) -> MiddayDiagonalBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                run_midday_diagonal_backtest,
                req,
                rt.settings.resolved_cache_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/midday-diagonal/simulate/dates")
    async def get_midday_diagonal_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        rows = await asyncio.to_thread(list_diagonal_cached_dates, rt.settings.resolved_cache_dir, t_upper)
        dates = [d for d, _ in reversed(rows)]
        return {
            "ticker": t_upper,
            "available_dates": dates,
            "latest_date": dates[0] if dates else None,
        }

    @app.post("/api/midday-diagonal/simulate", response_model=MiddayDiagonalSimResponse)
    async def post_midday_diagonal_simulate(
        req: MiddayDiagonalSimRequest,
    ) -> MiddayDiagonalSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                run_midday_diagonal_simulation,
                req,
                rt.settings.resolved_cache_dir,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/bwb/live", response_model=BwbLiveResponse)
    async def get_bwb_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> BwbLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        if snap is None:
            raise HTTPException(status_code=503, detail=f"Awaiting live SPX 0DTE chain for {t_upper}.")
        open_px, open_vix, rv_intra = rt._bwb_tracker.get_context()
        dt_cst = (
            snap.timestamp.replace(tzinfo=timezone.utc) if snap.timestamp.tzinfo is None else snap.timestamp
        ).astimezone(CENTRAL_TZ)
        today_cst = dt_cst.strftime("%Y-%m-%d")
        fired_map = rt._bwb_tracker.get_triggered_map(today_cst)
        return await asyncio.to_thread(
            evaluate_bwb_live,
            snap,
            source="LIVE_FEED",
            open_price=open_px,
            open_vix=open_vix,
            rv_intra=rv_intra,
            triggered_by_tranche=fired_map,
            webhooks_configured=rt.alerts.webhooks_configured,
        )

    @app.post("/api/bwb/backtest", response_model=BwbBacktestResponse)
    async def post_bwb_backtest(req: BwbBacktestRequest) -> BwbBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_bwb_backtest, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/bwb/simulate/dates")
    async def get_bwb_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        rows = await asyncio.to_thread(list_bwb_cached_dates, rt.settings.resolved_cache_dir, t_upper)
        dates = [d for d, _ in reversed(rows)]
        return {"ticker": t_upper, "available_dates": dates, "latest_date": dates[0] if dates else None}

    @app.post("/api/bwb/simulate", response_model=BwbSimResponse)
    async def post_bwb_simulate(req: BwbSimRequest) -> BwbSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_bwb_simulation, req, rt.settings.resolved_cache_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/non-me-strangle/live", response_model=NonMeStrangleLiveResponse)
    async def get_non_me_strangle_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
        preset: NonMeStranglePreset = Query(default="RETAIL_CAP"),
    ) -> NonMeStrangleLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        if snap is None:
            raise HTTPException(status_code=503, detail=f"Awaiting live SPX 0DTE/1DTE chain for {t_upper}.")
        open_px, pre30 = rt._non_me_strangle_tracker.get_context()
        dt_cst = (
            snap.timestamp.replace(tzinfo=timezone.utc) if snap.timestamp.tzinfo is None else snap.timestamp
        ).astimezone(CENTRAL_TZ)
        today_cst = dt_cst.strftime("%Y-%m-%d")
        fired_map = rt._non_me_strangle_tracker.get_triggered_map(today_cst) if preset == "RETAIL_CAP" else {}
        ks_state = rt._non_me_strangle_ks.get_state(preset)
        if all(tr.trades_in_window == 0 for tr in ks_state.tranches):
            await asyncio.to_thread(rt._non_me_strangle_ks.seed_from_backtest, rt.settings.resolved_cache_dir, t_upper)
            ks_state = rt._non_me_strangle_ks.get_state(preset)
        return await asyncio.to_thread(
            evaluate_non_me_strangle_live,
            snap,
            rt.settings.resolved_cache_dir,
            preset=preset,
            open_price=open_px,
            pre30m_range_pts=pre30,
            triggered_by_tranche=fired_map,
            webhooks_configured=rt.alerts.webhooks_configured,
            source="LIVE_FEED",
            kill_switch_state=ks_state,
        )

    @app.post("/api/non-me-strangle/kill-switch/rearm", response_model=NonMeStrangleKillSwitchState)
    async def post_non_me_strangle_kill_switch_rearm(
        req: NonMeStrangleKillSwitchRearmRequest,
    ) -> NonMeStrangleKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._non_me_strangle_ks.rearm, req.preset, req.tranche)

    @app.post("/api/non-me-strangle/backtest", response_model=NonMeStrangleBacktestResponse)
    async def post_non_me_strangle_backtest(req: NonMeStrangleBacktestRequest) -> NonMeStrangleBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_non_me_strangle_backtest, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/non-me-strangle/simulate/dates")
    async def get_non_me_strangle_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        dates = await asyncio.to_thread(list_non_me_strangle_dates, rt.settings.resolved_cache_dir, t_upper)
        rev = list(reversed(dates))
        return {"ticker": t_upper, "available_dates": rev, "latest_date": rev[0] if rev else None}

    @app.post("/api/non-me-strangle/simulate", response_model=NonMeStrangleSimResponse)
    async def post_non_me_strangle_simulate(req: NonMeStrangleSimRequest) -> NonMeStrangleSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_non_me_strangle_simulation, req, rt.settings.resolved_cache_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/call-condor/live", response_model=CallCondorLiveResponse)
    async def get_call_condor_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> CallCondorLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        if snap is None:
            raise HTTPException(status_code=503, detail=f"Awaiting live SPX 0DTE/1DTE chain for {t_upper}.")
        pre30 = rt._call_condor_tracker.get_pre30m_range()
        dt_cst = (
            snap.timestamp.replace(tzinfo=timezone.utc) if snap.timestamp.tzinfo is None else snap.timestamp
        ).astimezone(CENTRAL_TZ)
        today_cst = dt_cst.strftime("%Y-%m-%d")
        return await asyncio.to_thread(
            evaluate_call_condor_live,
            snap,
            rt.settings.resolved_cache_dir,
            pre30m_range_pts=pre30,
            triggered_by_tranche=rt._call_condor_tracker.get_triggered_map(today_cst),
            webhooks_configured=rt.alerts.webhooks_configured,
            source="LIVE_FEED",
        )

    @app.post("/api/call-condor/backtest", response_model=CallCondorBacktestResponse)
    async def post_call_condor_backtest(req: CallCondorBacktestRequest) -> CallCondorBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_call_condor_backtest, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/call-condor/simulate/dates")
    async def get_call_condor_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        dates = await asyncio.to_thread(list_call_condor_dates, rt.settings.resolved_cache_dir, t_upper)
        rev = list(reversed(dates))
        return {"ticker": t_upper, "available_dates": rev, "latest_date": rev[0] if rev else None}

    @app.post("/api/call-condor/simulate", response_model=CallCondorSimResponse)
    async def post_call_condor_simulate(req: CallCondorSimRequest) -> CallCondorSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_call_condor_simulation, req, rt.settings.resolved_cache_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/opening-dip-fade/live", response_model=OpeningDipFadeLiveResponse)
    async def get_opening_dip_fade_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
        dip_threshold_pct: float = Query(default=DEFAULT_DIP_THRESHOLD_PCT, ge=-1.0, le=-0.05),
        width_pts: float = Query(default=DEFAULT_WIDTH_PTS, ge=5.0, le=25.0),
        target_delta: float = Query(default=DEFAULT_TARGET_DELTA, ge=0.10, le=0.40),
        tp_frac: Optional[float] = Query(default=None, ge=0.10, le=0.90),
    ) -> OpeningDipFadeLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        if snap is None:
            raise HTTPException(status_code=503, detail=f"Awaiting live SPX 0DTE chain for {t_upper}.")
        dt_cst = (
            snap.timestamp.replace(tzinfo=timezone.utc) if snap.timestamp.tzinfo is None else snap.timestamp
        ).astimezone(CENTRAL_TZ)
        today_cst = dt_cst.strftime("%Y-%m-%d")
        open_spot = rt._opening_dip_fade_open_spot_by_date.get(today_cst, float(snap.spot or 0.0))
        return await asyncio.to_thread(
            evaluate_opening_dip_fade_live,
            snap,
            open_spot,
            rt._opening_dip_fade_ks.get_state(),
            rt._opening_dip_fade_fired_by_date.get(today_cst),
            dip_threshold_pct,
            width_pts,
            target_delta,
            tp_frac,
        )

    @app.post("/api/opening-dip-fade/kill-switch/reset", response_model=OpeningDipFadeKillSwitchState)
    async def post_opening_dip_fade_ks_reset() -> OpeningDipFadeKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._opening_dip_fade_ks.reset)

    @app.post("/api/opening-dip-fade/backtest", response_model=OpeningDipFadeBacktestResponse)
    async def post_opening_dip_fade_backtest(
        req: OpeningDipFadeBacktestRequest,
    ) -> OpeningDipFadeBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_opening_dip_fade_backtest, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/opening-dip-fade/simulate/dates")
    async def get_opening_dip_fade_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        dates = await asyncio.to_thread(list_opening_dip_fade_dates, t_upper, rt.settings.resolved_cache_dir)
        rev = list(reversed(dates))
        return {"ticker": t_upper, "available_dates": rev, "latest_date": rev[0] if rev else None}

    @app.post("/api/opening-dip-fade/simulate", response_model=OpeningDipFadeSimResponse)
    async def post_opening_dip_fade_simulate(req: OpeningDipFadeSimRequest) -> OpeningDipFadeSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(simulate_opening_dip_fade_day, req, rt.settings.resolved_cache_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/mid-morning-gex/live", response_model=MidMorningGexLiveResponse)
    async def get_mid_morning_gex_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
        m1_dip_threshold_pct: float = Query(default=-0.20, ge=-1.0, le=-0.05),
        m1_target_delta: float = Query(default=0.25, ge=0.12, le=0.35),
        m2_dvix3d_threshold: float = Query(default=-2.0, ge=-8.0, le=-0.5),
        m2_target_delta: float = Query(default=0.25, ge=0.12, le=0.35),
        width_pts: float = Query(default=10.0, ge=5.0, le=20.0),
    ) -> MidMorningGexLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        if snap is None:
            raise HTTPException(status_code=503, detail=f"Awaiting live SPX 0DTE chain for {t_upper}.")
        dt_cst = (
            snap.timestamp.replace(tzinfo=timezone.utc) if snap.timestamp.tzinfo is None else snap.timestamp
        ).astimezone(CENTRAL_TZ)
        today_cst = dt_cst.strftime("%Y-%m-%d")
        open_spot = rt._mid_morning_gex_open_spot_by_date.get(today_cst, float(snap.spot or 0.0))
        dvix_3d = await asyncio.to_thread(get_live_dvix_3d, rt.settings.resolved_cache_dir, today_cst, t_upper)
        return await asyncio.to_thread(
            evaluate_mid_morning_gex_live,
            snap,
            open_spot,
            dvix_3d,
            rt._mid_morning_gex_ks.get_status(),
            rt._mid_morning_gex_fired_by_date.get(today_cst, {}),
            m1_dip_threshold_pct,
            m1_target_delta,
            m2_dvix3d_threshold,
            m2_target_delta,
            width_pts,
        )

    @app.post("/api/mid-morning-gex/kill-switch/reset", response_model=MidMorningKillSwitchStatus)
    async def post_mid_morning_gex_ks_reset(
        target: str = Query(default="ALL", min_length=1, max_length=32),
    ) -> MidMorningKillSwitchStatus:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._mid_morning_gex_ks.reset, target)

    @app.post("/api/mid-morning-gex/backtest", response_model=MidMorningBacktestResponse)
    async def post_mid_morning_gex_backtest(
        req: MidMorningBacktestRequest,
    ) -> MidMorningBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_mid_morning_gex_backtest, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/mid-morning-gex/simulate/dates")
    async def get_mid_morning_gex_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        dates = await asyncio.to_thread(list_mid_morning_dates, t_upper, rt.settings.resolved_cache_dir)
        rev = list(reversed(dates))
        return {"ticker": t_upper, "available_dates": rev, "latest_date": rev[0] if rev else None}

    @app.post("/api/mid-morning-gex/simulate", response_model=MidMorningSimResponse)
    async def post_mid_morning_gex_simulate(req: MidMorningSimRequest) -> MidMorningSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(simulate_mid_morning_gex_day, req, rt.settings.resolved_cache_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # --- Gap-Up Trap (09:30 CST) Endpoints ---
    @app.get("/api/gap-up-trap/live", response_model=GapUpTrapLiveResponse)
    async def get_gap_up_trap_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
        width_pts: float = Query(default=10.0, ge=5.0, le=20.0),
    ) -> GapUpTrapLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        if snap is None:
            raise HTTPException(status_code=503, detail=f"Awaiting live SPX 0DTE chain for {t_upper}.")
        dt_cst = (
            snap.timestamp.replace(tzinfo=timezone.utc) if snap.timestamp.tzinfo is None else snap.timestamp
        ).astimezone(CENTRAL_TZ)
        today_cst = dt_cst.strftime("%Y-%m-%d")
        prior_close = await asyncio.to_thread(get_prior_session_close, rt.settings.resolved_cache_dir, today_cst, t_upper)
        open_0830 = rt._mid_morning_gex_open_spot_by_date.get(today_cst)
        ib_list = rt._gap_up_trap_ib_spots_by_date.get(today_cst) or []
        ib_vwap = (sum(ib_list) / len(ib_list)) if ib_list else None
        return await asyncio.to_thread(
            evaluate_gap_up_trap_live,
            snap,
            prior_close,
            open_0830,
            ib_vwap,
            rt._gap_up_trap_ks.get_status(),
            rt._gap_up_trap_fired_by_date.get(today_cst),
            width_pts,
        )

    @app.post("/api/gap-up-trap/kill-switch/reset", response_model=SimpleKillSwitchStatus)
    async def post_gap_up_trap_ks_reset() -> SimpleKillSwitchStatus:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._gap_up_trap_ks.reset)

    @app.post("/api/gap-up-trap/backtest", response_model=GapUpTrapBacktestResponse)
    async def post_gap_up_trap_backtest(req: GapUpTrapBacktestRequest) -> GapUpTrapBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_gap_up_trap_backtest, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (FileNotFoundError, LookupError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/gap-up-trap/simulate/dates")
    async def get_gap_up_trap_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        dates = await asyncio.to_thread(list_gap_up_trap_dates, t_upper, rt.settings.resolved_cache_dir)
        rev = list(reversed(dates))
        return {"ticker": t_upper, "available_dates": rev, "latest_date": rev[0] if rev else None}

    @app.post("/api/gap-up-trap/simulate", response_model=GapUpTrapSimResponse)
    async def post_gap_up_trap_simulate(req: GapUpTrapSimRequest) -> GapUpTrapSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(simulate_gap_up_trap_day, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (FileNotFoundError, LookupError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # --- Overnight Fear-Dip 1DTE (14:50 CST) Endpoints ---
    @app.get("/api/overnight-fear-dip/live", response_model=OvernightFearDipLiveResponse)
    async def get_overnight_fear_dip_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
        width_pts: float = Query(default=10.0, ge=5.0, le=20.0),
    ) -> OvernightFearDipLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        if snap is None:
            raise HTTPException(status_code=503, detail=f"Awaiting live SPX 1DTE chain for {t_upper}.")
        dt_cst = (
            snap.timestamp.replace(tzinfo=timezone.utc) if snap.timestamp.tzinfo is None else snap.timestamp
        ).astimezone(CENTRAL_TZ)
        today_cst = dt_cst.strftime("%Y-%m-%d")
        prior_close, sma200 = await asyncio.to_thread(
            get_prior_close_and_sma200, rt.settings.resolved_cache_dir, today_cst, t_upper
        )
        return await asyncio.to_thread(
            evaluate_overnight_fear_dip_live,
            snap,
            prior_close,
            sma200,
            rt._overnight_fear_dip_ks.get_status(),
            rt._overnight_fear_dip_fired_by_date.get(today_cst),
            rt._overnight_fear_dip_last_exp,
            width_pts,
        )

    @app.post("/api/overnight-fear-dip/kill-switch/reset", response_model=SimpleKillSwitchStatus)
    async def post_overnight_fear_dip_ks_reset() -> SimpleKillSwitchStatus:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._overnight_fear_dip_ks.reset)

    @app.post("/api/overnight-fear-dip/backtest", response_model=OvernightFearDipBacktestResponse)
    async def post_overnight_fear_dip_backtest(
        req: OvernightFearDipBacktestRequest,
    ) -> OvernightFearDipBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_overnight_fear_dip_backtest, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (FileNotFoundError, LookupError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/overnight-fear-dip/simulate/dates")
    async def get_overnight_fear_dip_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        dates = await asyncio.to_thread(list_overnight_fear_dip_dates, t_upper, rt.settings.resolved_cache_dir)
        rev = list(reversed(dates))
        return {"ticker": t_upper, "available_dates": rev, "latest_date": rev[0] if rev else None}

    @app.post("/api/overnight-fear-dip/simulate", response_model=OvernightFearDipSimResponse)
    async def post_overnight_fear_dip_simulate(req: OvernightFearDipSimRequest) -> OvernightFearDipSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(simulate_overnight_fear_dip_day, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (FileNotFoundError, LookupError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # --- 08:30 Opening Scalp (08:32–08:59 CST) Endpoints ---
    @app.get("/api/opening-bell-scalp/config", response_model=OpeningBellScalpConfig)
    async def get_opening_bell_scalp_config() -> OpeningBellScalpConfig:
        rt: EngineRuntime = app.state.runtime
        return rt._opening_bell_scalp_cfg.get_config()

    @app.post("/api/opening-bell-scalp/config", response_model=OpeningBellScalpConfig)
    async def post_opening_bell_scalp_config(upd: OpeningBellScalpConfigUpdate) -> OpeningBellScalpConfig:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._opening_bell_scalp_cfg.update_config, upd)

    @app.get("/api/opening-bell-scalp/live", response_model=OpeningBellScalpLiveResponse)
    async def get_opening_bell_scalp_live(
        instrument: Optional[OpeningScalpInstrument] = Query(default=None),
        bracket: Optional[OpeningScalpBracket] = Query(default=None),
        delta_tier: Optional[int] = Query(default=None),
    ) -> OpeningBellScalpLiveResponse:
        rt: EngineRuntime = app.state.runtime
        snap = rt.latest_snapshots.get("SPX")
        if snap is None:
            raise HTTPException(status_code=503, detail="Awaiting live SPX 0DTE opening chain.")
        dt_val: Optional[OpeningScalpDeltaTier] = delta_tier if delta_tier in (50, 45, 35) else None  # type: ignore[assignment]
        dt_cst = (
            snap.timestamp.replace(tzinfo=timezone.utc) if snap.timestamp.tzinfo is None else snap.timestamp
        ).astimezone(CENTRAL_TZ)
        today_cst = dt_cst.strftime("%Y-%m-%d")
        pdh, pdl = await asyncio.to_thread(get_prior_day_hl, rt.settings.resolved_cache_dir, today_cst, "SPX")
        resp, _ = await asyncio.to_thread(
            rt._opening_bell_scalp_tracker.evaluate_and_step,
            snap,
            pdh,
            pdl,
            rt._opening_bell_scalp_cfg.get_config(),
            rt._opening_bell_scalp_ks.get_status(),
            False,
            instrument,
            bracket,
            dt_val,
        )
        return resp

    @app.post("/api/opening-bell-scalp/kill-switch/reset", response_model=SimpleKillSwitchStatus)
    async def post_opening_bell_scalp_ks_reset() -> SimpleKillSwitchStatus:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._opening_bell_scalp_ks.reset)

    @app.post("/api/opening-bell-scalp/backtest", response_model=OpeningBellScalpBacktestResponse)
    async def post_opening_bell_scalp_backtest(
        req: OpeningBellScalpBacktestRequest,
    ) -> OpeningBellScalpBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_opening_bell_scalp_backtest, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (FileNotFoundError, LookupError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/opening-bell-scalp/simulate/dates")
    async def get_opening_bell_scalp_sim_dates() -> dict:
        rt: EngineRuntime = app.state.runtime
        dates = await asyncio.to_thread(list_opening_bell_dates, rt.settings.resolved_cache_dir, "SPX")
        rev = list(reversed(dates))
        return {"ticker": "SPX", "available_dates": rev, "latest_date": rev[0] if rev else None}

    @app.post("/api/opening-bell-scalp/simulate", response_model=OpeningBellScalpSimResponse)
    async def post_opening_bell_scalp_simulate(
        req: OpeningBellScalpSimRequest,
    ) -> OpeningBellScalpSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(simulate_opening_bell_scalp_day, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (FileNotFoundError, LookupError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # --- VWAP Theta Desk (09:35 Post-IB VWAP + 13:00 Afternoon Bull Put) Endpoints ---
    @app.get("/api/vwap-theta/config", response_model=VwapThetaConfig)
    async def get_vwap_theta_config() -> VwapThetaConfig:
        rt: EngineRuntime = app.state.runtime
        return rt._vwap_theta_cfg.get_config()

    @app.post("/api/vwap-theta/config", response_model=VwapThetaConfig)
    async def post_vwap_theta_config(upd: VwapThetaConfigUpdate) -> VwapThetaConfig:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._vwap_theta_cfg.update_config, upd)

    @app.get("/api/vwap-theta/live", response_model=VwapThetaLiveResponse)
    async def get_vwap_theta_live(
        instrument: Optional[VwapThetaInstrument] = Query(default=None),
        width_pts: Optional[int] = Query(default=None),
        delta_tier: Optional[int] = Query(default=None),
        guardrail_mode: Optional[str] = Query(default=None),
        exit_mode: Optional[str] = Query(default=None),
    ) -> VwapThetaLiveResponse:
        rt: EngineRuntime = app.state.runtime
        snap = rt.latest_snapshots.get("SPX")
        if snap is None:
            raise HTTPException(status_code=503, detail="Awaiting live SPX 0DTE chain.")
        w_val: Optional[VwapThetaWidth] = width_pts if width_pts in (10, 15, 20) else None  # type: ignore[assignment]
        dt_val: Optional[VwapThetaDeltaTier] = delta_tier if delta_tier in (12, 15) else None  # type: ignore[assignment]
        gm_val: Optional[VwapThetaGuardrailMode] = (
            guardrail_mode if guardrail_mode in ("CORE", "STRICT_SNIPER", "UNFILTERED") else None  # type: ignore[assignment]
        )
        em_val: Optional[VwapThetaExitMode] = (
            exit_mode if exit_mode in ("CASH_SETTLE", "DEEP_BREACH_8PT", "THESIS_DEATH_STOP") else None  # type: ignore[assignment]
        )
        dt_cst = (
            snap.timestamp.replace(tzinfo=timezone.utc) if snap.timestamp.tzinfo is None else snap.timestamp
        ).astimezone(CENTRAL_TZ)
        today_cst = dt_cst.strftime("%Y-%m-%d")
        gap_active = today_cst in rt._gap_up_trap_fired_by_date
        resp, _, _ = await asyncio.to_thread(
            rt._vwap_theta_tracker.evaluate_and_step,
            snap,
            rt._vwap_theta_cfg.get_config(),
            rt._vwap_theta_ks.get_status(),
            gap_active,
            False,
            instrument,
            w_val,
            dt_val,
            gm_val,
            em_val,
        )
        return resp

    @app.post("/api/vwap-theta/kill-switch/reset", response_model=SimpleKillSwitchStatus)
    async def post_vwap_theta_ks_reset() -> SimpleKillSwitchStatus:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._vwap_theta_ks.reset)

    @app.post("/api/vwap-theta/backtest", response_model=VwapThetaBacktestResponse)
    async def post_vwap_theta_backtest(req: VwapThetaBacktestRequest) -> VwapThetaBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_vwap_theta_backtest, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (FileNotFoundError, LookupError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/vwap-theta/simulate/dates")
    async def get_vwap_theta_sim_dates() -> dict:
        rt: EngineRuntime = app.state.runtime
        dates = await asyncio.to_thread(list_vwap_theta_dates, rt.settings.resolved_cache_dir, "SPX")
        rev = list(reversed(dates))
        return {"ticker": "SPX", "available_dates": rev, "latest_date": rev[0] if rev else None}

    @app.post("/api/vwap-theta/simulate", response_model=VwapThetaSimResponse)
    async def post_vwap_theta_simulate(req: VwapThetaSimRequest) -> VwapThetaSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(simulate_vwap_theta_day, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (FileNotFoundError, LookupError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # --- Standalone Long OTM Desk (09:00–11:00 CST Pack L-Balanced Level-Conquest) Endpoints ---
    @app.get("/api/long-otm/config", response_model=LongOtmConfig)
    async def get_long_otm_config() -> LongOtmConfig:
        rt: EngineRuntime = app.state.runtime
        return rt._long_otm_cfg.get_config()

    @app.post("/api/long-otm/config", response_model=LongOtmConfig)
    async def post_long_otm_config(upd: LongOtmConfigUpdate) -> LongOtmConfig:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._long_otm_cfg.update_config, upd)

    @app.get("/api/long-otm/live", response_model=LongOtmLiveResponse)
    async def get_long_otm_live(
        instrument: Optional[LongOtmInstrument] = Query(default=None),
        guardrail_mode: Optional[str] = Query(default=None),
    ) -> LongOtmLiveResponse:
        rt: EngineRuntime = app.state.runtime
        snap = rt.latest_snapshots.get("SPX")
        if snap is None:
            raise HTTPException(status_code=503, detail="Awaiting live SPX 0DTE chain.")
        gm_val: Optional[LongOtmGuardrailMode] = (
            guardrail_mode if guardrail_mode in ("PACK_L_BALANCED", "STRICT_SNIPER", "UNFILTERED") else None  # type: ignore[assignment]
        )
        resp, _, _ = await asyncio.to_thread(
            rt._long_otm_tracker.evaluate_and_step,
            snap,
            rt._long_otm_cfg.get_config(),
            rt._long_otm_ks.get_status(),
            False,
            instrument,
            gm_val,
        )
        return resp

    @app.post("/api/long-otm/kill-switch/reset", response_model=SimpleKillSwitchStatus)
    async def post_long_otm_ks_reset() -> SimpleKillSwitchStatus:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._long_otm_ks.reset)

    @app.post("/api/long-otm/backtest", response_model=LongOtmDeskBacktestResponse)
    async def post_long_otm_backtest(req: LongOtmDeskBacktestRequest) -> LongOtmDeskBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_long_otm_desk_backtest, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (FileNotFoundError, LookupError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/long-otm/simulate/dates")
    async def get_long_otm_sim_dates() -> dict:
        rt: EngineRuntime = app.state.runtime
        dates = await asyncio.to_thread(list_long_otm_dates, rt.settings.resolved_cache_dir, "SPX")
        rev = list(reversed(dates))
        return {"ticker": "SPX", "available_dates": rev, "latest_date": rev[0] if rev else None}

    @app.post("/api/long-otm/simulate", response_model=LongOtmSimResponse)
    async def post_long_otm_simulate(req: LongOtmSimRequest) -> LongOtmSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(simulate_long_otm_day, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (FileNotFoundError, LookupError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # --- Decoupled Alpaca Dual-Lane (5K + 3K) Execution Engine Endpoints ($0/mo Basic Tier + ThetaData OPRA) ---
    @app.get("/api/execution/multi-status", response_model=ExecutionMultiStatusResponse)
    async def get_alpaca_execution_multi_status() -> ExecutionMultiStatusResponse:
        rt: EngineRuntime = app.state.runtime
        return await rt.execution.get_multi_status()

    @app.get("/api/execution/status", response_model=ExecutionStatusResponse)
    async def get_alpaca_execution_status(
        lane: ExecutionAccountLane = Query(default="5K"),
    ) -> ExecutionStatusResponse:
        rt: EngineRuntime = app.state.runtime
        return await rt.execution.get_status(lane)

    @app.put("/api/execution/config", response_model=ExecutionConfig)
    async def put_alpaca_execution_config(
        upd: ExecutionConfigUpdate,
        lane: ExecutionAccountLane = Query(default="5K"),
    ) -> ExecutionConfig:
        rt: EngineRuntime = app.state.runtime
        try:
            return await rt.execution.update_config(upd, lane)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/execution/approvals/{intent_id}/approve", response_model=ExecutionIntentRecord)
    async def post_alpaca_execution_approve(
        intent_id: str,
        lane: ExecutionAccountLane = Query(default="5K"),
    ) -> ExecutionIntentRecord:
        rt: EngineRuntime = app.state.runtime
        try:
            return await rt.execution.approve_intent(intent_id, lane)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/execution/approvals/{intent_id}/reject", response_model=ExecutionIntentRecord)
    async def post_alpaca_execution_reject(
        intent_id: str,
        lane: ExecutionAccountLane = Query(default="5K"),
    ) -> ExecutionIntentRecord:
        rt: EngineRuntime = app.state.runtime
        try:
            return await rt.execution.reject_intent(intent_id, lane)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/execution/structures/{structure_id}/close", response_model=Optional[ExecutionIntentRecord])
    async def post_alpaca_execution_close_structure(
        structure_id: str,
        lane: ExecutionAccountLane = Query(default="5K"),
    ) -> Optional[ExecutionIntentRecord]:
        rt: EngineRuntime = app.state.runtime
        try:
            return await rt.execution.close_structure(
                structure_id,
                reason="MANUAL_UI_CLOSE",
                urgent_marketable=True,
                account_lane=lane,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/execution/flatten-all", response_model=ExecutionFlattenResponse)
    async def post_alpaca_execution_flatten_all(
        lane: Optional[str] = Query(default=None, description="5K, 3K, or omit/ALL to flatten both lanes"),
    ) -> ExecutionFlattenResponse:
        rt: EngineRuntime = app.state.runtime
        return await rt.execution.flatten_all(lane)

    @app.post("/api/execution/circuit-breaker/reset", response_model=ExecutionStatusResponse)
    async def post_alpaca_execution_reset_cb(
        lane: ExecutionAccountLane = Query(default="5K"),
    ) -> ExecutionStatusResponse:
        rt: EngineRuntime = app.state.runtime
        rt.execution.reset_circuit_breaker(lane)
        return await rt.execution.get_status(lane)

    @app.post("/api/execution/ledger/reset", response_model=ExecutionStatusResponse)
    async def post_alpaca_execution_reset_ledger(
        lane: ExecutionAccountLane = Query(default="5K"),
    ) -> ExecutionStatusResponse:
        rt: EngineRuntime = app.state.runtime
        await rt.execution.reset_challenge_ledger(lane)
        return await rt.execution.get_status(lane)

    @app.post("/api/execution/readiness/check", response_model=ExecutionStatusResponse)
    async def post_alpaca_execution_readiness_check(
        lane: ExecutionAccountLane = Query(default="5K"),
    ) -> ExecutionStatusResponse:
        rt: EngineRuntime = app.state.runtime
        await rt.execution.lane(lane).run_premarket_readiness_check(notify_on_failure=False)
        return await rt.execution.get_status(lane)

    @app.get("/api/convex-call-1dte/config", response_model=ConvexCallLiveConfig)
    async def get_convex_call_1dte_config() -> ConvexCallLiveConfig:
        rt: EngineRuntime = app.state.runtime
        return rt._convex_call_1dte_cfg.get_config()

    @app.put("/api/convex-call-1dte/config", response_model=ConvexCallLiveConfig)
    async def put_convex_call_1dte_config(
        payload: ConvexCallLiveConfigUpdate,
    ) -> ConvexCallLiveConfig:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._convex_call_1dte_cfg.update_config, payload)

    @app.get("/api/convex-call-1dte/live", response_model=ConvexCallLiveResponse)
    async def get_convex_call_1dte_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
        c1_variant: Optional[ConvexCallC1Variant] = Query(default=None),
    ) -> ConvexCallLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        if snap is None:
            raise HTTPException(status_code=503, detail=f"Awaiting live SPX 1DTE chain for {t_upper}.")
        dt_cst = (
            snap.timestamp.replace(tzinfo=timezone.utc) if snap.timestamp.tzinfo is None else snap.timestamp
        ).astimezone(CENTRAL_TZ)
        today_cst = dt_cst.strftime("%Y-%m-%d")
        is_d3, rets3, dates3 = await asyncio.to_thread(
            get_live_down_3d_context, rt.settings.resolved_cache_dir, today_cst, t_upper
        )
        sma50, _ = await asyncio.to_thread(
            get_live_sma50_context, rt.settings.resolved_cache_dir, today_cst, t_upper
        )
        last_c1_exp, last_c2_exp = rt._convex_call_1dte_conc.get_last_expirations()
        eval_kw = rt._convex_call_1dte_cfg.to_eval_kwargs()
        if c1_variant is not None:
            eval_kw["c1_variant"] = c1_variant
        return await asyncio.to_thread(
            evaluate_convex_call_1dte_live,
            snap,
            is_d3,
            rets3,
            dates3,
            rt._convex_call_1dte_ks.get_status(),
            rt._convex_call_1dte_fired_by_date.get(today_cst, {}),
            day_open_spot=rt._convex_call_1dte_open_spot_by_date.get(today_cst),
            sma50=sma50,
            last_c1_expiration=last_c1_exp,
            last_c2_expiration=last_c2_exp,
            **eval_kw,
        )

    @app.post("/api/convex-call-1dte/kill-switch/reset", response_model=ConvexCallKillSwitchStatus)
    async def post_convex_call_1dte_ks_reset(
        target: str = Query(default="ALL", min_length=1, max_length=32),
    ) -> ConvexCallKillSwitchStatus:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._convex_call_1dte_ks.reset, target)

    @app.post("/api/convex-call-1dte/backtest", response_model=ConvexCallBacktestResponse)
    async def post_convex_call_1dte_backtest(
        req: ConvexCallBacktestRequest,
    ) -> ConvexCallBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_convex_call_1dte_backtest, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/convex-call-1dte/simulate/dates")
    async def get_convex_call_1dte_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        dates = await asyncio.to_thread(list_convex_call_dates, t_upper, rt.settings.resolved_cache_dir)
        rev = list(reversed(dates))
        return {"ticker": t_upper, "available_dates": rev, "latest_date": rev[0] if rev else None}

    @app.post("/api/convex-call-1dte/simulate", response_model=ConvexCallSimResponse)
    async def post_convex_call_1dte_simulate(req: ConvexCallSimRequest) -> ConvexCallSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(simulate_convex_call_1dte_day, req, rt.settings.resolved_cache_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/calendar-desk/live", response_model=CalendarDeskLiveResponse)
    async def get_calendar_desk_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> CalendarDeskLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        if snap is None:
            raise HTTPException(status_code=503, detail=f"Awaiting live SPX 0DTE/1DTE chain for {t_upper}.")
        open_px, open_vix, rv_intra = rt._calendar_desk_tracker.get_context()
        dt_cst = (
            snap.timestamp.replace(tzinfo=timezone.utc) if snap.timestamp.tzinfo is None else snap.timestamp
        ).astimezone(CENTRAL_TZ)
        today_cst = dt_cst.strftime("%Y-%m-%d")
        return await asyncio.to_thread(
            evaluate_calendar_desk_live,
            snap,
            open_price=open_px,
            open_vix=open_vix,
            rv_intra=rv_intra,
            triggered_by_tranche=rt._calendar_desk_tracker.get_triggered_map(today_cst),
            webhooks_configured=rt.alerts.webhooks_configured,
            source="LIVE_FEED",
        )

    @app.post("/api/calendar-desk/backtest", response_model=CalendarDeskBacktestResponse)
    async def post_calendar_desk_backtest(req: CalendarDeskBacktestRequest) -> CalendarDeskBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_calendar_desk_backtest, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/calendar-desk/simulate/dates")
    async def get_calendar_desk_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        dates = await asyncio.to_thread(list_calendar_desk_dates, rt.settings.resolved_cache_dir, t_upper)
        rev = list(reversed(dates))
        return {"ticker": t_upper, "available_dates": rev, "latest_date": rev[0] if rev else None}

    @app.post("/api/calendar-desk/simulate", response_model=CalendarDeskSimResponse)
    async def post_calendar_desk_simulate(req: CalendarDeskSimRequest) -> CalendarDeskSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_calendar_desk_simulation, req, rt.settings.resolved_cache_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/vertical-desk/live", response_model=VerticalDeskLiveResponse)
    async def get_vertical_desk_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> VerticalDeskLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        if snap is None:
            raise HTTPException(status_code=503, detail=f"Awaiting live SPX 0DTE chain for {t_upper}.")
        open_px, open_vix = rt._vertical_desk_tracker.get_context()
        dt_cst = (
            snap.timestamp.replace(tzinfo=timezone.utc) if snap.timestamp.tzinfo is None else snap.timestamp
        ).astimezone(CENTRAL_TZ)
        today_cst = dt_cst.strftime("%Y-%m-%d")
        v_ks = await asyncio.to_thread(rt._vertical_desk_ks.evaluate)
        return await asyncio.to_thread(
            evaluate_vertical_desk_live,
            snap,
            open_price=open_px,
            open_vix=open_vix,
            cache_dir=rt.settings.resolved_cache_dir,
            triggered_by_tranche=rt._vertical_desk_tracker.get_triggered_map(today_cst),
            kill_switch_status=v_ks,
            webhooks_configured=rt.alerts.webhooks_configured,
        )

    @app.post("/api/vertical-desk/kill-switch/rearm", response_model=VerticalDeskKillSwitchStatus)
    async def post_vertical_desk_kill_switch_rearm(
        req: VerticalDeskKillSwitchRearmRequest,
    ) -> VerticalDeskKillSwitchStatus:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._vertical_desk_ks.rearm, req.target)

    @app.post("/api/vertical-desk/backtest", response_model=VerticalDeskBacktestResponse)
    async def post_vertical_desk_backtest(req: VerticalDeskBacktestRequest) -> VerticalDeskBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_vertical_desk_backtest, req, rt.settings.resolved_cache_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/vertical-desk/simulate/dates")
    async def get_vertical_desk_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        dates = await asyncio.to_thread(list_vertical_desk_dates, t_upper, rt.settings.resolved_cache_dir)
        return {"ticker": t_upper, "available_dates": dates, "latest_date": dates[0] if dates else None}

    @app.post("/api/vertical-desk/simulate", response_model=VerticalDeskSimResponse)
    async def post_vertical_desk_simulate(req: VerticalDeskSimRequest) -> VerticalDeskSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(run_vertical_desk_simulation, req, rt.settings.resolved_cache_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/wall-break/live", response_model=WallBreakLiveResponse)
    async def get_wall_break_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
        wing_width: float = Query(default=15.0, ge=5.0, le=35.0),
        window_start_cst: str = Query(default="12:30", pattern=r"^\d{2}:\d{2}$"),
        window_end_cst: str = Query(default="14:30", pattern=r"^\d{2}:\d{2}$"),
        side_mode: WallBreakSideMode = Query(default="BOTH"),
        require_neg_gex: bool = Query(default=True),
        require_contango: bool = Query(default=True),
        require_liquidity_guard: bool = Query(default=True),
        require_sniper_pack: bool = Query(default=True),
        require_fresh_break: bool = Query(default=False),
        max_debit_pct: float = Query(default=0.50, ge=0.20, le=0.85),
        max_spread_cost: float = Query(default=0.60, ge=0.10, le=5.0),
    ) -> WallBreakLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper()
        snap = rt.latest_snapshots.get(t_upper)
        ks_state = rt._wall_break_ks.get_state()
        if ks_state.trades_in_window == 0:
            await asyncio.to_thread(rt._wall_break_ks.seed_from_backtest, rt.settings.resolved_cache_dir, t_upper)
            ks_state = rt._wall_break_ks.get_state()
        res = await asyncio.to_thread(
            evaluate_wall_break_live,
            ticker=t_upper,
            latest_snapshot=snap,
            live_ticks_dir=rt.settings.resolved_live_ticks_dir,
            cache_dir=rt.settings.resolved_cache_dir,
            wing_width=wing_width,
            window_start_cst=window_start_cst,
            window_end_cst=window_end_cst,
            side_mode=side_mode,
            require_neg_gex=require_neg_gex,
            require_contango=require_contango,
            require_liquidity_guard=require_liquidity_guard,
            require_sniper_pack=require_sniper_pack,
            require_fresh_break=require_fresh_break,
            max_debit_pct=max_debit_pct,
            max_spread_cost=max_spread_cost,
            bar_tracker=rt._wall_break_bar_tracker,
            kill_switch_state=ks_state,
        )
        triggered = rt._wall_break_fired_by_date.get(res.session_date)
        return res.model_copy(
            update={
                "triggered_alert": triggered,
                "webhooks_configured": rt.alerts.webhooks_configured,
            }
        )

    @app.post("/api/wall-break/kill-switch/rearm", response_model=WallBreakKillSwitchState)
    async def post_wall_break_kill_switch_rearm() -> WallBreakKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._wall_break_ks.rearm)

    @app.post("/api/wall-break/backtest", response_model=WallBreakBacktestResponse)
    async def post_wall_break_backtest(req: WallBreakBacktestRequest) -> WallBreakBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                run_wall_break_backtest,
                req,
                rt.settings.resolved_cache_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/wall-break/simulate/dates")
    async def get_wall_break_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        dates = await asyncio.to_thread(
            list_wall_break_simulation_dates,
            ticker,
            rt.settings.resolved_live_ticks_dir,
            rt.settings.resolved_cache_dir,
        )
        return {
            "ticker": ticker.strip().upper() or "SPX",
            "available_dates": dates,
            "latest_date": dates[0] if dates else None,
        }

    @app.post("/api/wall-break/simulate", response_model=WallBreakSimResponse)
    async def post_wall_break_simulate(req: WallBreakSimRequest) -> WallBreakSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                simulate_wall_break_day,
                req,
                live_ticks_dir=rt.settings.resolved_live_ticks_dir,
                cache_dir=rt.settings.resolved_cache_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/gamma-flip/config", response_model=GammaFlipConfig)
    async def get_gamma_flip_config() -> GammaFlipConfig:
        rt: EngineRuntime = app.state.runtime
        return rt._gamma_flip_config

    @app.post("/api/gamma-flip/config", response_model=GammaFlipConfig)
    async def post_gamma_flip_config(cfg: GammaFlipConfig) -> GammaFlipConfig:
        rt: EngineRuntime = app.state.runtime
        saved = await asyncio.to_thread(save_gamma_flip_config, rt._gamma_flip_config_path, cfg)
        rt._gamma_flip_config = saved
        return saved

    @app.get("/api/gamma-flip/live", response_model=GammaFlipLiveResponse)
    async def get_gamma_flip_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
        window_start_cst: Optional[str] = Query(default=None, pattern=r"^\d{2}:\d{2}$"),
        window_end_cst: Optional[str] = Query(default=None, pattern=r"^\d{2}:\d{2}$"),
        min_vix: Optional[float] = Query(default=None, ge=0.0, le=80.0),
        delta_tier: Optional[GammaFlipDeltaTier] = Query(default=None),
        max_entry_ask: Optional[float] = Query(default=None, ge=2.0, le=100.0),
        use_saved_cap: bool = Query(default=True),
        side_mode: Optional[GammaFlipSideMode] = Query(default=None),
        max_spread_pct: Optional[float] = Query(default=None, ge=0.02, le=0.35),
        require_vix_gate: Optional[bool] = Query(default=None),
        require_liquidity_guard: Optional[bool] = Query(default=None),
        require_fresh_flip: Optional[bool] = Query(default=None),
        require_strong_close: Optional[bool] = Query(default=None),
        require_wall_room: Optional[bool] = Query(default=None),
        skip_fomc: Optional[bool] = Query(default=None),
        require_active_open: Optional[bool] = Query(default=None),
        require_pos_gex_iv_guard: Optional[bool] = Query(default=None),
        require_range_extreme: Optional[bool] = Query(default=None),
        require_below_50dma: Optional[bool] = Query(default=None),
    ) -> GammaFlipLiveResponse:
        rt: EngineRuntime = app.state.runtime
        cfg = rt._gamma_flip_config
        t_upper = ticker.strip().upper()
        snap = rt.latest_snapshots.get(t_upper)
        eff_cap = cfg.max_entry_ask if (max_entry_ask is None and use_saved_cap) else max_entry_ask
        ks_state = rt._gamma_flip_ks.get_state()
        if ks_state.trades_in_window == 0:
            await asyncio.to_thread(rt._gamma_flip_ks.seed_from_backtest, rt.settings.resolved_cache_dir, t_upper)
            ks_state = rt._gamma_flip_ks.get_state()
        res = await asyncio.to_thread(
            evaluate_gamma_flip_live,
            ticker=t_upper,
            latest_snapshot=snap,
            live_ticks_dir=rt.settings.resolved_live_ticks_dir,
            cache_dir=rt.settings.resolved_cache_dir,
            bar_tracker=rt._gamma_flip_bar_tracker,
            window_start_cst=window_start_cst or cfg.window_start_cst,
            window_end_cst=window_end_cst or cfg.window_end_cst,
            min_vix=cfg.min_vix if min_vix is None else min_vix,
            delta_tier=delta_tier or cfg.delta_tier,
            max_entry_ask=eff_cap,
            side_mode=side_mode or cfg.side_mode,
            max_spread_pct=cfg.max_spread_pct if max_spread_pct is None else max_spread_pct,
            require_vix_gate=cfg.require_vix_gate if require_vix_gate is None else require_vix_gate,
            require_liquidity_guard=(
                cfg.require_liquidity_guard if require_liquidity_guard is None else require_liquidity_guard
            ),
            require_fresh_flip=cfg.require_fresh_flip if require_fresh_flip is None else require_fresh_flip,
            require_strong_close=cfg.require_strong_close if require_strong_close is None else require_strong_close,
            require_wall_room=cfg.require_wall_room if require_wall_room is None else require_wall_room,
            skip_fomc=cfg.skip_fomc if skip_fomc is None else skip_fomc,
            require_active_open=cfg.require_active_open if require_active_open is None else require_active_open,
            require_pos_gex_iv_guard=(
                cfg.require_pos_gex_iv_guard if require_pos_gex_iv_guard is None else require_pos_gex_iv_guard
            ),
            require_range_extreme=(
                cfg.require_range_extreme if require_range_extreme is None else require_range_extreme
            ),
            require_below_50dma=(
                cfg.require_below_50dma if require_below_50dma is None else require_below_50dma
            ),
            auto_alert_enabled=cfg.auto_alert_enabled,
            kill_switch_state=ks_state,
        )
        triggered = rt._gamma_flip_fired_by_date.get(res.session_date)
        return res.model_copy(
            update={
                "triggered_alert": triggered,
                "webhooks_configured": rt.alerts.webhooks_configured,
                "auto_alert_enabled": cfg.auto_alert_enabled,
            }
        )

    @app.post("/api/gamma-flip/kill-switch/rearm", response_model=GammaFlipKillSwitchState)
    async def post_gamma_flip_kill_switch_rearm() -> GammaFlipKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._gamma_flip_ks.rearm)

    @app.post("/api/gamma-flip/backtest", response_model=GammaFlipBacktestResponse)
    async def post_gamma_flip_backtest(req: GammaFlipBacktestRequest) -> GammaFlipBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                run_gamma_flip_backtest,
                req,
                rt.settings.resolved_cache_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/gamma-flip/simulate/dates")
    async def get_gamma_flip_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        dates = await asyncio.to_thread(
            list_gamma_flip_simulation_dates,
            ticker,
            rt.settings.resolved_live_ticks_dir,
            rt.settings.resolved_cache_dir,
        )
        return {
            "ticker": ticker.strip().upper() or "SPX",
            "available_dates": dates,
            "latest_date": dates[0] if dates else None,
        }

    @app.post("/api/gamma-flip/simulate", response_model=GammaFlipSimResponse)
    async def post_gamma_flip_simulate(req: GammaFlipSimRequest) -> GammaFlipSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                simulate_gamma_flip_day,
                req,
                live_ticks_dir=rt.settings.resolved_live_ticks_dir,
                cache_dir=rt.settings.resolved_cache_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/tickets")
    async def get_tickets(limit: int = Query(default=50, ge=1, le=200)) -> list[dict]:
        rt: EngineRuntime = app.state.runtime
        return await rt.db.get_recent_tickets(limit=limit)

    @app.get("/api/positions", response_model=list[TrackedPosition])
    async def get_positions(limit: int = Query(default=50, ge=1, le=200)) -> list[TrackedPosition]:
        rt: EngineRuntime = app.state.runtime
        return await rt.db.get_positions(limit=limit)

    @app.post("/api/positions/{position_id}/close", response_model=TrackedPosition)
    async def close_position(position_id: int) -> TrackedPosition:
        rt: EngineRuntime = app.state.runtime
        return await rt.manual_close_position(position_id)

    @app.get("/api/alerts", response_model=list[AlertEvent])
    async def get_alerts(limit: int = Query(default=100, ge=1, le=500)) -> list[AlertEvent]:
        rt: EngineRuntime = app.state.runtime
        return await rt.db.get_recent_alerts(limit=limit)

    @app.get("/api/alerts/email-config")
    async def get_alert_email_config() -> dict:
        rt: EngineRuntime = app.state.runtime
        recipients = rt.settings.gmail_recipients
        return {
            "gmail_configured": rt.settings.gmail_configured,
            "gmail_alert_scope": rt.alerts.gmail_alert_scope,
            "three_k_alerts_mail": rt.alerts.three_k_alerts_mail,
            "five_k_alerts_mail": rt.alerts.five_k_alerts_mail,
            "consolidated_alerts_mail": rt.alerts.consolidated_alerts_mail,
            "recipients_count": len(recipients),
            "recipient_hint": recipients[0] if recipients else "",
        }

    @app.put("/api/alerts/email-config")
    async def update_alert_email_config(payload: dict) -> dict:
        rt: EngineRuntime = app.state.runtime
        try:
            if (
                "three_k_alerts_mail" in payload
                or "five_k_alerts_mail" in payload
                or "consolidated_alerts_mail" in payload
            ):
                tk_on = bool(
                    payload.get("three_k_alerts_mail", rt.alerts.three_k_alerts_mail)
                )
                fk_on = bool(
                    payload.get("five_k_alerts_mail", rt.alerts.five_k_alerts_mail)
                )
                cons_on = bool(
                    payload.get("consolidated_alerts_mail", rt.alerts.consolidated_alerts_mail)
                )
                updated = await rt.alerts.set_email_toggles(tk_on, cons_on, fk_on)
            else:
                raw_scope = str(payload.get("gmail_alert_scope") or "").strip().upper()
                updated = await rt.alerts.set_gmail_alert_scope(raw_scope)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        recipients = rt.settings.gmail_recipients
        return {
            "ok": True,
            "gmail_configured": rt.settings.gmail_configured,
            "gmail_alert_scope": updated,
            "three_k_alerts_mail": rt.alerts.three_k_alerts_mail,
            "five_k_alerts_mail": rt.alerts.five_k_alerts_mail,
            "consolidated_alerts_mail": rt.alerts.consolidated_alerts_mail,
            "recipients_count": len(recipients),
            "recipient_hint": recipients[0] if recipients else "",
        }

    @app.get("/api/mobile/settings")
    async def get_mobile_settings() -> dict:
        rt: EngineRuntime = app.state.runtime
        tokens = await rt.alerts.list_push_tokens()
        return {
            "mobile_push_enabled": rt.alerts.mobile_push_enabled,
            "registered_devices": len(tokens),
            "devices": [
                {
                    "platform": t["platform"],
                    "device_name": t["device_name"],
                    "updated_at": t["updated_at"],
                    "token_hint": f"{t['token'][:22]}...{t['token'][-6:]}" if len(t["token"]) > 30 else t["token"],
                }
                for t in tokens
            ],
            "gmail_alert_scope": rt.alerts.gmail_alert_scope,
            "three_k_alerts_mail": rt.alerts.three_k_alerts_mail,
            "five_k_alerts_mail": rt.alerts.five_k_alerts_mail,
            "consolidated_alerts_mail": rt.alerts.consolidated_alerts_mail,
        }

    @app.put("/api/mobile/settings")
    async def update_mobile_settings(payload: dict) -> dict:
        rt: EngineRuntime = app.state.runtime
        if "mobile_push_enabled" in payload:
            await rt.alerts.set_mobile_push_enabled(bool(payload["mobile_push_enabled"]))
        tokens = await rt.alerts.list_push_tokens()
        return {
            "ok": True,
            "mobile_push_enabled": rt.alerts.mobile_push_enabled,
            "registered_devices": len(tokens),
        }

    @app.post("/api/mobile/push-token")
    async def register_mobile_push_token(payload: dict) -> dict:
        rt: EngineRuntime = app.state.runtime
        token = str(payload.get("token") or "").strip()
        platform = str(payload.get("platform") or "unknown").strip()
        device_name = str(payload.get("device_name") or "").strip()
        try:
            return await rt.alerts.register_push_token(token, platform=platform, device_name=device_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/mobile/push-token")
    async def unregister_mobile_push_token(
        request: Request,
        token: Optional[str] = Query(default=None),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        tok = (token or "").strip()
        if not tok:
            try:
                body = await request.json()
                if isinstance(body, dict):
                    tok = str(body.get("token") or "").strip()
            except Exception:
                tok = ""
        if not tok:
            raise HTTPException(status_code=400, detail="token is required")
        return await rt.alerts.unregister_push_token(tok)

    @app.post("/api/mobile/push-token/unregister")
    async def unregister_mobile_push_token_post(payload: dict) -> dict:
        rt: EngineRuntime = app.state.runtime
        tok = str(payload.get("token") or "").strip()
        if not tok:
            raise HTTPException(status_code=400, detail="token is required")
        return await rt.alerts.unregister_push_token(tok)

    @app.post("/api/mobile/test-push")
    async def send_test_mobile_push() -> dict:
        rt: EngineRuntime = app.state.runtime
        ok, message = await rt.alerts.send_test_mobile_push()
        if not ok:
            raise HTTPException(status_code=400, detail=message)
        return {"ok": True, "message": message}

    @app.get("/api/system/kill-switches")
    async def get_all_kill_switches() -> dict:
        """Aggregate live kill-switch status across all KS-protected desks in one call."""
        rt: EngineRuntime = app.state.runtime

        def _collect() -> list[dict]:
            rows: list[dict] = []

            def _add(
                desk_id: str,
                label: str,
                href: str,
                active: bool,
                detail: str,
                rank_3k: Optional[int] = None,
                rank_5k: Optional[int] = None,
            ):
                rows.append(
                    {
                        "desk_id": desk_id,
                        "label": label,
                        "href": href,
                        "active": bool(active),
                        "detail": detail,
                        "rank_3k": rank_3k,
                        "rank_5k": rank_5k,
                    }
                )

            try:
                vk = rt._vertical_desk_ks.evaluate()
                _add(
                    "VERTICAL_DESK",
                    "Vertical Spread Desk",
                    "/vertical-desk",
                    bool(vk.desk_tripped or vk.any_tripped),
                    vk.desk_reason if vk.desk_tripped else ("Tranche tripped" if vk.any_tripped else "All active tranches OK"),
                    rank_3k=1,
                    rank_5k=3,
                )
            except Exception:
                pass

            def _single_ks_fields(obj: object, fallback_ok: str) -> tuple[bool, str]:
                status_val = str(getattr(obj, "status", "") or "").upper()
                is_tripped = bool(
                    status_val == "STAND_DOWN"
                    or getattr(obj, "active", False)
                    or getattr(obj, "tripped", False)
                )
                reason = getattr(obj, "tripped_reason", None) or getattr(obj, "reason", None)
                if reason:
                    return is_tripped, str(reason)
                n_tr = int(getattr(obj, "trades_in_window", getattr(obj, "rolling_trades", 0)) or 0)
                wr = float(getattr(obj, "rolling_win_rate_pct", getattr(obj, "rolling_wr_pct", 0.0)) or 0.0)
                if n_tr > 0:
                    return is_tripped, f"Rolling {n_tr}t · WR {wr:.0f}%"
                return is_tripped, fallback_ok

            try:
                mb = rt._midday_butterfly_ks.get_state()
                mb_active, mb_detail = _single_ks_fields(mb, "Rolling window OK")
                _add(
                    "MIDDAY_BUTTERFLY",
                    "Midday Butterfly",
                    "/midday-butterfly",
                    mb_active,
                    mb_detail,
                    rank_3k=2,
                    rank_5k=1,
                )
            except Exception:
                pass

            try:
                wb = rt._wall_break_ks.get_state()
                wb_active, wb_detail = _single_ks_fields(wb, "Rolling window OK")
                _add(
                    "WALL_BREAK",
                    "Wall-Break Debit",
                    "/wall-break",
                    wb_active,
                    wb_detail,
                    rank_3k=3,
                    rank_5k=4,
                )
            except Exception:
                pass

            try:
                ls = rt._long_strangle_ks.evaluate()
                _add(
                    "LONG_STRANGLE_ME",
                    "Long Strangles (ME)",
                    "/long-strangles",
                    bool(getattr(ls, "any_tripped", False)),
                    "Tranche tripped" if getattr(ls, "any_tripped", False) else "All tranches OK",
                    rank_3k=6,
                    rank_5k=2,
                )
            except Exception:
                pass

            try:
                gf = rt._gamma_flip_ks.get_state()
                gf_active, gf_detail = _single_ks_fields(gf, "Rolling window OK")
                _add(
                    "GAMMA_FLIP",
                    "Gamma-Flip Cross",
                    "/gamma-flip",
                    gf_active,
                    gf_detail,
                    rank_3k=5,
                )
            except Exception:
                pass

            try:
                odf = rt._opening_dip_fade_ks.get_state()
                _add(
                    "OPENING_DIP_FADE",
                    "Opening Dip Fade",
                    "/opening-dip-fade",
                    bool(odf.active),
                    odf.reason or f"Rolling {odf.rolling_trades}/{odf.window_size}t · ${odf.rolling_natural_pnl:+,.0f} · {odf.rolling_wr_pct:.0f}% WR",
                )
            except Exception:
                pass

            try:
                mm = rt._mid_morning_gex_ks.get_status()
                mm_detail = (
                    f"M1: {'TRIPPED' if mm.m1.active else f'{mm.m1.rolling_trades}/{mm.m1.window_size}t ${mm.m1.rolling_natural_pnl:+,.0f}'} · "
                    f"M2: {'TRIPPED' if mm.m2.active else f'{mm.m2.rolling_trades}/{mm.m2.window_size}t ${mm.m2.rolling_natural_pnl:+,.0f}'}"
                )
                _add(
                    "MID_MORNING_GEX",
                    "Mid-Morning GEX",
                    "/mid-morning-gex",
                    bool(mm.any_tripped),
                    mm_detail,
                    rank_5k=6,
                )
            except Exception:
                pass

            try:
                cc1 = rt._convex_call_1dte_ks.get_status()
                cc1_detail = (
                    f"C1: {'TRIPPED' if cc1.c1.active else f'{cc1.c1.rolling_trades}/{cc1.c1.window_size}t ${cc1.c1.rolling_natural_pnl:+,.0f}'} · "
                    f"C2: {'TRIPPED' if cc1.c2.active else f'{cc1.c2.rolling_trades}/{cc1.c2.window_size}t ${cc1.c2.rolling_natural_pnl:+,.0f}'}"
                )
                _add(
                    "CONVEX_CALL_1DTE",
                    "1DTE Convex Calls ($25K+ SPX / XSP)",
                    "/convex-call-1dte",
                    bool(cc1.any_tripped),
                    cc1_detail,
                )
            except Exception:
                pass

            try:
                gut = rt._gap_up_trap_ks.get_status()
                _add(
                    "GAP_UP_TRAP",
                    "Gap-Up Trap (09:30)",
                    "/gap-up-trap",
                    bool(gut.active),
                    gut.reason or f"{gut.rolling_trades}/{gut.window_size}t ${gut.rolling_natural_pnl:+,.0f} ({gut.rolling_wr_pct:.1f}% WR)",
                )
            except Exception:
                pass

            try:
                obs = rt._opening_bell_scalp_ks.get_status()
                _add(
                    "OPENING_BELL_SCALP",
                    "08:30 Opening Scalp (08:32–08:59)",
                    "/opening-bell-scalp",
                    bool(obs.active),
                    obs.reason or f"{obs.rolling_trades}/{obs.window_size}t ${obs.rolling_natural_pnl:+,.0f} ({obs.rolling_wr_pct:.1f}% WR)",
                )
            except Exception:
                pass

            try:
                vt = rt._vwap_theta_ks.get_status()
                _add(
                    "VWAP_THETA",
                    "VWAP Theta Desk (09:35 & 13:00)",
                    "/vwap-theta",
                    bool(vt.active),
                    vt.reason or f"{vt.rolling_trades}/{vt.window_size}t ${vt.rolling_natural_pnl:+,.0f} ({vt.rolling_wr_pct:.1f}% WR)",
                )
            except Exception:
                pass

            try:
                ofd = rt._overnight_fear_dip_ks.get_status()
                _add(
                    "OVERNIGHT_FEAR_DIP",
                    "Overnight Fear-Dip 1DTE (14:50)",
                    "/overnight-fear-dip",
                    bool(ofd.active),
                    ofd.reason or f"{ofd.rolling_trades}/{ofd.window_size}t ${ofd.rolling_natural_pnl:+,.0f} ({ofd.rolling_wr_pct:.1f}% WR)",
                )
            except Exception:
                pass

            try:
                lotm_ks = rt._long_otm_ks.get_status()
                _add(
                    "LONG_OTM",
                    "Long OTM (Pack L-Balanced)",
                    "/long-otm",
                    bool(lotm_ks.active),
                    lotm_ks.reason or f"{lotm_ks.rolling_trades}/{lotm_ks.window_size}t ${lotm_ks.rolling_natural_pnl:+,.0f} ({lotm_ks.rolling_wr_pct:.1f}% WR)",
                )
            except Exception:
                pass

            try:
                nms = rt._non_me_strangle_ks.get_state("RETAIL_CAP")
                nms_status = str(getattr(nms, "overall_status", "ARMED") or "ARMED").upper()
                nms_active = nms_status in ("STAND_DOWN", "PARTIAL_STAND_DOWN") or bool(
                    getattr(nms, "any_tripped", False) or getattr(nms, "active", False)
                )
                _add(
                    "NON_ME_STRANGLE",
                    "Long Strangles (Non-ME)",
                    "/non-me-strangles",
                    nms_active,
                    getattr(nms, "summary", None) or (f"Status: {nms_status}" if nms_active else "Rolling window OK"),
                )
            except Exception:
                pass

            try:
                l30 = rt._last30m_ks.get_state()
                l30_active, l30_detail = _single_ks_fields(l30, "Kill switch armed & OK")
                _add(
                    "LAST_30_MINS",
                    "Last 30 Mins",
                    "/last-30-mins",
                    l30_active,
                    l30_detail,
                    rank_3k=4,
                    rank_5k=5,
                )
            except Exception:
                pass

            try:
                pm = rt._post_moc_ks.get_state()
                pm_active, pm_detail = _single_ks_fields(pm, "Rolling window OK")
                _add(
                    "POST_MOC",
                    "Last 10 Mins (Post-MOC)",
                    "/last-10-mins",
                    pm_active,
                    pm_detail,
                )
            except Exception:
                pass

            try:
                l5 = rt._last5m_ks.get_state()
                l5_active, l5_detail = _single_ks_fields(l5, "Rolling window OK")
                _add(
                    "LAST_5_MINS",
                    "Last 5 Mins (d-Quote)",
                    "/last-5-mins",
                    l5_active,
                    l5_detail,
                )
            except Exception:
                pass

            try:
                ic = rt._iron_condor_ks.get_state()
                ic_active, ic_detail = _single_ks_fields(ic, "Rolling window OK")
                _add(
                    "IRON_CONDOR",
                    "Iron Condor",
                    "/iron-condor",
                    ic_active,
                    ic_detail,
                )
            except Exception:
                pass

            return rows

        items = await asyncio.to_thread(_collect)
        return {
            "total": len(items),
            "tripped_count": sum(1 for x in items if x["active"]),
            "items": items,
        }

    @app.post("/api/system/kill-switches/{desk_id}/reset")
    async def reset_system_kill_switch(desk_id: str) -> dict:
        """Reset/rearm a specific desk's edge-decay kill switch."""
        rt: EngineRuntime = app.state.runtime
        did = desk_id.strip().upper()
        if did == "VERTICAL_DESK":
            await asyncio.to_thread(rt._vertical_desk_ks.rearm, "ALL")
        elif did == "MIDDAY_BUTTERFLY":
            await asyncio.to_thread(rt._midday_butterfly_ks.rearm)
        elif did == "WALL_BREAK":
            await asyncio.to_thread(rt._wall_break_ks.rearm)
        elif did == "LONG_STRANGLE_ME":
            await asyncio.to_thread(rt._long_strangle_ks.rearm, "ALL")
        elif did == "GAMMA_FLIP":
            await asyncio.to_thread(rt._gamma_flip_ks.rearm)
        elif did == "OPENING_DIP_FADE":
            await asyncio.to_thread(rt._opening_dip_fade_ks.reset)
        elif did == "MID_MORNING_GEX":
            await asyncio.to_thread(rt._mid_morning_gex_ks.reset, "ALL")
        elif did == "CONVEX_CALL_1DTE":
            await asyncio.to_thread(rt._convex_call_1dte_ks.reset, "ALL")
        elif did == "GAP_UP_TRAP":
            await asyncio.to_thread(rt._gap_up_trap_ks.reset)
        elif did == "OVERNIGHT_FEAR_DIP":
            await asyncio.to_thread(rt._overnight_fear_dip_ks.reset)
        elif did == "OPENING_BELL_SCALP":
            await asyncio.to_thread(rt._opening_bell_scalp_ks.reset)
        elif did == "VWAP_THETA":
            await asyncio.to_thread(rt._vwap_theta_ks.reset)
        elif did == "LONG_OTM":
            await asyncio.to_thread(rt._long_otm_ks.reset)
        elif did == "NON_ME_STRANGLE":
            await asyncio.to_thread(rt._non_me_strangle_ks.rearm, "RETAIL_CAP", "ALL")
        elif did == "LAST_30_MINS":
            await asyncio.to_thread(rt._last30m_ks.rearm)
        elif did == "POST_MOC":
            await asyncio.to_thread(rt._post_moc_ks.rearm)
        elif did == "LAST_5_MINS":
            await asyncio.to_thread(rt._last5m_ks.rearm)
        elif did == "IRON_CONDOR":
            await asyncio.to_thread(rt._iron_condor_ks.reset)
        else:
            raise HTTPException(status_code=404, detail=f"Unknown kill-switch desk_id '{desk_id}'")
        return {"ok": True, "desk_id": did}

    @app.post("/api/alerts/test-email")
    async def send_test_alert_email() -> dict:
        rt: EngineRuntime = app.state.runtime
        ok, message = await rt.alerts.send_test_email()
        if not ok:
            raise HTTPException(status_code=400, detail=message)
        return {"ok": True, "message": message}

    @app.get("/api/predicted-close", response_model=PredictedCloseDayResponse)
    async def get_predicted_close_day(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
        date_str: Optional[str] = Query(default=None, alias="date"),
    ) -> PredictedCloseDayResponse:
        """Read-only 14:45–15:00 CST Dealer GEX Predicted Close Price vs. Actual Close + 14:51 Post-MOC signal."""
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        target_d = (date_str or "").strip() or datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        try:
            return await asyncio.to_thread(
                evaluate_predicted_close_day,
                ticker=t_upper,
                date_str=date_str,
                latest_snapshot=snap,
                live_ticks_dir=rt.settings.resolved_live_ticks_dir,
                cache_dir=rt.settings.resolved_cache_dir,
                triggered_post_moc=rt._post_moc_fired_by_date.get(target_d),
                spot_1449_override=rt._post_moc_1449_spot.get((t_upper, target_d)),
                spot_1450_override=rt._post_moc_1450_spot.get((t_upper, target_d)),
                day_open_override=rt._session_day_opens.get((t_upper, target_d)),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (FileNotFoundError, LookupError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/predicted-close/history", response_model=PredictedCloseHistoryResponse)
    async def get_predicted_close_history(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
        range_key: str = Query(default="3M", alias="range"),
    ) -> PredictedCloseHistoryResponse:
        """Multi-day 14:45 CST Predicted Close accuracy scorecard (1M / 3M / 6M / 1Y)."""
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        return await asyncio.to_thread(
            build_predicted_close_history,
            ticker=t_upper,
            range_key=range_key,
            cache_dir=rt.settings.resolved_cache_dir,
            live_ticks_dir=rt.settings.resolved_live_ticks_dir,
        )

    @app.get("/api/crowded-flow/live", response_model=CrowdedFlowLiveResponse)
    async def get_crowded_flow_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
        ofi_threshold: float = Query(default=CROWDED_FLOW_DEFAULT_OFI_THRESHOLD, ge=500.0, le=15000.0),
        otm_distance_pts: float = Query(default=CROWDED_FLOW_DEFAULT_OTM_PTS, ge=5.0, le=50.0),
    ) -> CrowdedFlowLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        today_cst = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        return await asyncio.to_thread(
            evaluate_crowded_flow_live,
            ticker=t_upper,
            latest_snapshot=snap,
            tracker=rt._crowded_flow_tracker,
            triggered_alert=rt._crowded_flow_fired_by_date.get(today_cst),
            ofi_threshold=ofi_threshold,
            otm_distance_pts=otm_distance_pts,
            wing_width=CROWDED_FLOW_WING_WIDTH,
            webhooks_configured=rt.alerts.webhooks_configured,
        )

    @app.post("/api/crowded-flow/backtest", response_model=CrowdedFlowBacktestResponse)
    async def post_crowded_flow_backtest(req: CrowdedFlowBacktestRequest) -> CrowdedFlowBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(
            run_crowded_flow_backtest,
            req,
            cache_dir=rt.settings.resolved_cache_dir,
            live_ticks_dir=rt.settings.resolved_live_ticks_dir,
        )

    @app.get("/api/crowded-flow/simulate/dates")
    async def get_crowded_flow_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        cached, all_dates = await asyncio.to_thread(
            list_crowded_flow_dates,
            t_upper,
            rt.settings.resolved_cache_dir,
            live_ticks_dir=rt.settings.resolved_live_ticks_dir,
        )
        return {
            "ticker": t_upper,
            "cached_dates": cached,
            "available_dates": all_dates,
            "latest_date": cached[0] if cached else (all_dates[0] if all_dates else None),
        }

    @app.post("/api/crowded-flow/simulate", response_model=CrowdedFlowSimResponse)
    async def post_crowded_flow_simulate(req: CrowdedFlowSimRequest) -> CrowdedFlowSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                simulate_crowded_flow_day,
                req,
                cache_dir=rt.settings.resolved_cache_dir,
                api_key=rt.settings.thetadata_api_key,
                live_ticks_dir=rt.settings.resolved_live_ticks_dir,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/crowded-flow/sync", response_model=CrowdedFlowSyncResponse)
    async def post_crowded_flow_sync(req: CrowdedFlowSyncRequest) -> CrowdedFlowSyncResponse:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(
            sync_crowded_flow_dates,
            req,
            cache_dir=rt.settings.resolved_cache_dir,
            api_key=rt.settings.thetadata_api_key,
        )

    @app.get("/api/last10m/live", response_model=Last10mLiveResponse)
    async def get_last10m_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> Last10mLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        now_utc = datetime.now(timezone.utc)
        today_cst = now_utc.astimezone(CENTRAL_TZ).date().isoformat()
        spot_1449 = rt._post_moc_1449_spot.get((t_upper, today_cst))
        spot_1450 = rt._post_moc_1450_spot.get((t_upper, today_cst))
        day_open = (
            await rt._resolve_session_day_open(t_upper, now_utc, float(snap.spot))
            if snap is not None
            else rt._session_day_opens.get((t_upper, today_cst))
        )
        return evaluate_last10m_live(
            ticker=t_upper,
            latest_snapshot=snap,
            spot_1449=spot_1449,
            spot_1450=spot_1450,
            day_open=day_open,
            triggered_post_moc=rt._post_moc_fired_by_date.get(today_cst),
            webhooks_configured=rt.alerts.webhooks_configured,
            now_utc=now_utc,
            kill_switch_state=rt._post_moc_ks.get_state(),
        )

    @app.get("/api/last10m/kill-switch", response_model=Last10mKillSwitchState)
    async def get_last10m_kill_switch() -> Last10mKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return rt._post_moc_ks.get_state()

    @app.post("/api/last10m/kill-switch/rearm", response_model=Last10mKillSwitchState)
    async def post_last10m_kill_switch_rearm() -> Last10mKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._post_moc_ks.rearm)

    @app.post("/api/last10m/kill-switch/stand-down", response_model=Last10mKillSwitchState)
    async def post_last10m_kill_switch_stand_down() -> Last10mKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._post_moc_ks.set_manual_override, True, "Manual operator STAND_DOWN")

    @app.post("/api/last10m/kill-switch/rehydrate", response_model=Last10mKillSwitchState)
    async def post_last10m_kill_switch_rehydrate() -> Last10mKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(
            rt._post_moc_ks.rehydrate_from_backtest,
            rt.settings.resolved_cache_dir,
            "SPX",
        )

    @app.get("/api/last10m/simulate/dates")
    async def get_last10m_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        dates = await asyncio.to_thread(
            list_predicted_close_dates,
            t_upper,
            cache_dir=rt.settings.resolved_cache_dir,
            live_ticks_dir=rt.settings.resolved_live_ticks_dir,
        )
        return {
            "ticker": t_upper,
            "available_dates": dates,
            "latest_date": dates[0] if dates else None,
        }

    @app.post("/api/last10m/simulate", response_model=Last10mSimResponse)
    async def post_last10m_simulate(req: Last10mSimRequest) -> Last10mSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                simulate_last10m_day,
                req,
                cache_dir=rt.settings.resolved_cache_dir,
                live_ticks_dir=rt.settings.resolved_live_ticks_dir,
            )
        except LookupError as exc:
            if not req.fetch_if_missing:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            try:
                await rt.simulation.ensure_day_cached(req.ticker, req.date, "1m")
            except SimulationDataError as fetch_exc:
                raise HTTPException(status_code=fetch_exc.status_code, detail=fetch_exc.message) from fetch_exc
            try:
                return await asyncio.to_thread(
                    simulate_last10m_day,
                    req,
                    cache_dir=rt.settings.resolved_cache_dir,
                    live_ticks_dir=rt.settings.resolved_live_ticks_dir,
                )
            except LookupError as retry_exc:
                raise HTTPException(status_code=404, detail=str(retry_exc)) from retry_exc
            except ValueError as retry_val:
                raise HTTPException(status_code=400, detail=str(retry_val)) from retry_val
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/last10m/backtest", response_model=Last10mBacktestResponse)
    async def post_last10m_backtest(req: Last10mBacktestRequest) -> Last10mBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                run_last10m_backtest,
                req,
                cache_dir=rt.settings.resolved_cache_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/last5m/live", response_model=Last5mLiveResponse)
    async def get_last5m_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> Last5mLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        now_utc = datetime.now(timezone.utc)
        today_cst = now_utc.astimezone(CENTRAL_TZ).date().isoformat()
        day_open_v = rt._session_day_opens.get((t_upper, today_cst))
        if day_open_v is None and snap is not None and snap.spot > 0.0:
            snap_u = snap.timestamp if snap.timestamp.tzinfo is not None else snap.timestamp.replace(tzinfo=timezone.utc)
            day_open_v = await rt._resolve_session_day_open(t_upper, snap_u, float(snap.spot))
        st_l5 = rt.latest_states.get(t_upper)
        return evaluate_last5m_live(
            ticker=t_upper,
            latest_snapshot=snap,
            spot_1449=rt._post_moc_1449_spot.get((t_upper, today_cst)),
            spot_1454=rt._last5m_1454_spot.get((t_upper, today_cst)),
            spot_1455_close=rt._last5m_1455_close_spot.get((t_upper, today_cst)),
            day_open=day_open_v,
            net_gex=st_l5.gex.net_gex if st_l5 is not None else None,
            triggered_last5m=rt._last5m_fired_by_date.get(today_cst),
            webhooks_configured=rt.alerts.webhooks_configured,
            now_utc=now_utc,
            kill_switch_state=rt._last5m_ks.get_state(),
        )

    @app.get("/api/last5m/kill-switch", response_model=Last5mKillSwitchState)
    async def get_last5m_kill_switch() -> Last5mKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return rt._last5m_ks.get_state()

    @app.post("/api/last5m/kill-switch/rearm", response_model=Last5mKillSwitchState)
    async def post_last5m_kill_switch_rearm() -> Last5mKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._last5m_ks.rearm)

    @app.post("/api/last5m/kill-switch/stand-down", response_model=Last5mKillSwitchState)
    async def post_last5m_kill_switch_stand_down() -> Last5mKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._last5m_ks.set_manual_override, True, "Manual operator STAND_DOWN")

    @app.post("/api/last5m/kill-switch/rehydrate", response_model=Last5mKillSwitchState)
    async def post_last5m_kill_switch_rehydrate() -> Last5mKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(
            rt._last5m_ks.rehydrate_from_backtest,
            rt.settings.resolved_cache_dir,
            "SPX",
        )

    @app.get("/api/last5m/simulate/dates")
    async def get_last5m_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        dates = await asyncio.to_thread(
            list_predicted_close_dates,
            t_upper,
            cache_dir=rt.settings.resolved_cache_dir,
            live_ticks_dir=rt.settings.resolved_live_ticks_dir,
        )
        return {
            "ticker": t_upper,
            "available_dates": dates,
            "latest_date": dates[0] if dates else None,
        }

    @app.post("/api/last5m/simulate", response_model=Last5mSimResponse)
    async def post_last5m_simulate(req: Last5mSimRequest) -> Last5mSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                simulate_last5m_day,
                req,
                cache_dir=rt.settings.resolved_cache_dir,
                live_ticks_dir=rt.settings.resolved_live_ticks_dir,
            )
        except LookupError as exc:
            if not req.fetch_if_missing:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            try:
                await rt.simulation.ensure_day_cached(req.ticker, req.date, "1m")
            except SimulationDataError as fetch_exc:
                raise HTTPException(status_code=fetch_exc.status_code, detail=fetch_exc.message) from fetch_exc
            try:
                return await asyncio.to_thread(
                    simulate_last5m_day,
                    req,
                    cache_dir=rt.settings.resolved_cache_dir,
                    live_ticks_dir=rt.settings.resolved_live_ticks_dir,
                )
            except LookupError as retry_exc:
                raise HTTPException(status_code=404, detail=str(retry_exc)) from retry_exc
            except ValueError as retry_val:
                raise HTTPException(status_code=400, detail=str(retry_val)) from retry_val
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/last5m/backtest", response_model=Last5mBacktestResponse)
    async def post_last5m_backtest(req: Last5mBacktestRequest) -> Last5mBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                run_last5m_backtest,
                req,
                cache_dir=rt.settings.resolved_cache_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/long-strangles/live", response_model=LongStrangleLiveResponse)
    async def get_long_strangles_live(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> LongStrangleLiveResponse:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        snap = rt.latest_snapshots.get(t_upper)
        now_utc = datetime.now(timezone.utc)
        today_cst = now_utc.astimezone(CENTRAL_TZ).date().isoformat()
        data_src = "LIVE_FEED" if snap is not None else "EMPTY"
        mtd_ret_pct = await rt._resolve_long_strangle_mtd_pct(t_upper, today_cst)
        ls_day_open: Optional[float] = None
        if snap is not None:
            s_utc = (
                snap.timestamp.replace(tzinfo=timezone.utc)
                if snap.timestamp.tzinfo is None
                else snap.timestamp.astimezone(timezone.utc)
            )
            ls_day_open = await rt._resolve_session_day_open(t_upper, s_utc, snap.spot)
        ks_status = await asyncio.to_thread(rt._long_strangle_ks.evaluate)
        return evaluate_long_strangle_live(
            ticker=t_upper,
            snapshot=snap,
            data_source=data_src,  # type: ignore[arg-type]
            now_utc=now_utc,
            fired_primary=rt._long_strangle_fired_by_key.get((today_cst, "PRIMARY_1030")),
            fired_bonus=rt._long_strangle_fired_by_key.get((today_cst, "BONUS_1445")),
            mtd_ret_pct=mtd_ret_pct,
            day_open=ls_day_open,
            kill_switch_status=ks_status,
        )

    @app.post("/api/long-strangles/kill-switch/rearm", response_model=LongStrangleKillSwitchStatus)
    async def post_long_strangles_kill_switch_rearm(
        req: LongStrangleKillSwitchRearmRequest,
    ) -> LongStrangleKillSwitchStatus:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._long_strangle_ks.rearm, req.target)

    @app.get("/api/long-strangles/dates")
    async def get_long_strangles_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper() or "SPX"
        all_dates, me_dates = await asyncio.to_thread(
            list_long_strangle_dates,
            rt.settings.resolved_cache_dir,
            t_upper,
        )
        me_desc = list(reversed(me_dates))
        all_desc = list(reversed(all_dates))
        return {
            "ticker": t_upper,
            "month_end_dates": me_desc,
            "available_dates": all_desc,
            "latest_month_end_date": me_desc[0] if me_desc else (all_desc[0] if all_desc else None),
        }

    @app.post("/api/long-strangles/simulate", response_model=LongStrangleSimResponse)
    async def post_long_strangles_simulate(req: LongStrangleSimRequest) -> LongStrangleSimResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                simulate_long_strangle_day,
                req,
                cache_dir=rt.settings.resolved_cache_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/long-strangles/backtest", response_model=LongStrangleBacktestResponse)
    async def post_long_strangles_backtest(req: LongStrangleBacktestRequest) -> LongStrangleBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                run_long_strangle_backtest,
                req,
                cache_dir=rt.settings.resolved_cache_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/iron-condor/readiness", response_model=IronCondorLiveReadiness)
    async def get_iron_condor_readiness(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> IronCondorLiveReadiness:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper()
        now_utc = datetime.now(timezone.utc)
        today_cst = now_utc.astimezone(CENTRAL_TZ).date().isoformat()
        raw = rt.latest_snapshots.get(t_upper)
        state = rt.latest_states.get(t_upper)
        spot = float(raw.spot) if raw is not None else (float(state.spot) if state is not None else 0.0)
        vix = float(raw.vix) if raw is not None else (float(state.vix) if state is not None else 0.0)
        vix1d = float(raw.vix1d) if raw is not None else (float(state.vix1d) if state is not None else 0.0)
        chain = raw.chain if raw is not None else None
        closes = rt.live_alerts.get_ic_morning_closes(t_upper, today_cst)
        morning_ref_range = rt.live_alerts.get_ic_morning_ref_range(t_upper, today_cst)
        open_vix = rt.live_alerts.get_ic_open_vix(t_upper, today_cst)
        return evaluate_iron_condor_readiness(
            now_utc=now_utc,
            ticker=t_upper,
            spot=spot,
            vix=vix,
            vix1d=vix1d,
            chain=chain,
            intraday_closes=closes,
            settings=rt.settings,
            morning_ref_range=morning_ref_range,
            open_vix=open_vix,
            kill_switch=rt._iron_condor_ks.get_state(),
        )

    @app.get("/api/iron-condor/kill-switch", response_model=IronCondorKillSwitchState)
    async def get_iron_condor_kill_switch() -> IronCondorKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return rt._iron_condor_ks.get_state()

    @app.post("/api/iron-condor/kill-switch/rearm", response_model=IronCondorKillSwitchState)
    async def post_iron_condor_kill_switch_rearm() -> IronCondorKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._iron_condor_ks.rearm)

    @app.post("/api/iron-condor/kill-switch/stand-down", response_model=IronCondorKillSwitchState)
    async def post_iron_condor_kill_switch_stand_down() -> IronCondorKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(rt._iron_condor_ks.set_manual_override, True, "Manual operator STAND_DOWN")

    @app.post("/api/iron-condor/kill-switch/rehydrate", response_model=IronCondorKillSwitchState)
    async def post_iron_condor_kill_switch_rehydrate() -> IronCondorKillSwitchState:
        rt: EngineRuntime = app.state.runtime
        return await asyncio.to_thread(
            rt._iron_condor_ks.rehydrate_from_backtest,
            rt.settings.resolved_cache_dir,
            "SPX",
        )

    @app.get("/api/iron-condor/dates")
    async def get_iron_condor_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        t_upper = ticker.strip().upper()
        dates = await asyncio.to_thread(
            list_iron_condor_dates,
            rt.settings.resolved_cache_dir,
            t_upper,
        )
        return {
            "ticker": t_upper,
            "available_dates": dates,
            "latest_date": dates[-1] if dates else None,
            "earliest_date": dates[0] if dates else None,
        }

    @app.post("/api/iron-condor/backtest", response_model=IronCondorBacktestResponse)
    async def post_iron_condor_backtest(req: IronCondorBacktestRequest) -> IronCondorBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await asyncio.to_thread(
                run_iron_condor_backtest,
                rt.settings.resolved_cache_dir,
                req,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/consolidated-live-alerts", response_model=ConsolidatedLiveAlertsResponse)
    async def get_consolidated_live_alerts(
        ticker: str = Query(default="ALL", min_length=1, max_length=12),
    ) -> ConsolidatedLiveAlertsResponse:
        """Read-only consolidated feed merging today's gate-passed alerts + 5-desk readiness."""
        rt: EngineRuntime = app.state.runtime
        now_utc = datetime.now(timezone.utc)
        today_cst = now_utc.astimezone(CENTRAL_TZ).date().isoformat()
        tf = ticker.strip().upper() or "ALL"

        # 1. Read today's Live Alerts (/live-alerts) + recent SQLite AlertEvents
        allowed = rt.live_alerts.allowed_tickers
        live_rows = [
            a
            for a in await rt.db.get_live_alerts(trade_date=today_cst)
            if a.ticker.upper() in allowed
        ]
        recent_db_alerts = await rt.db.get_recent_alerts(limit=120)

        # 2. Evaluate the 5 specialized SPX desks read-only in parallel when a live snapshot is present
        #    (skip disk-heavy Parquet cache fallbacks on 3s standby/after-hours polling)
        snap = rt.latest_snapshots.get("SPX")
        l30_live: Optional[Last30mLiveResponse] = None
        mb_live: Optional[MiddayButterflyLiveResponse] = None
        wb_live: Optional[WallBreakLiveResponse] = None
        gf_live: Optional[GammaFlipLiveResponse] = None
        pm_live: Optional[PostMocSignal] = None
        cf_live: Optional[CrowdedFlowLiveResponse] = None
        l5_live: Optional[Last5mLiveResponse] = None
        ls_fired_today = [
            tr
            for (d_k, _), tr in rt._long_strangle_fired_by_key.items()
            if d_k == today_cst
        ]
        ls_data_src = "LIVE_FEED" if snap is not None else "EMPTY"
        ls_mtd_ret_pct = await rt._resolve_long_strangle_mtd_pct("SPX", today_cst)
        ls_open_cons: Optional[float] = None
        if snap is not None:
            s_utc_c = (
                snap.timestamp.replace(tzinfo=timezone.utc)
                if snap.timestamp.tzinfo is None
                else snap.timestamp.astimezone(timezone.utc)
            )
            ls_open_cons = await rt._resolve_session_day_open("SPX", s_utc_c, snap.spot)
        ls_ks_status = await asyncio.to_thread(rt._long_strangle_ks.evaluate)
        ls_live = evaluate_long_strangle_live(
            ticker="SPX",
            snapshot=snap,
            data_source=ls_data_src,  # type: ignore[arg-type]
            now_utc=now_utc,
            fired_primary=rt._long_strangle_fired_by_key.get((today_cst, "PRIMARY_1030")),
            fired_bonus=rt._long_strangle_fired_by_key.get((today_cst, "BONUS_1445")),
            mtd_ret_pct=ls_mtd_ret_pct,
            day_open=ls_open_cons,
            kill_switch_status=ls_ks_status,
        )
        if snap is not None:
            snap_utc = (
                snap.timestamp.replace(tzinfo=timezone.utc)
                if snap.timestamp.tzinfo is None
                else snap.timestamp.astimezone(timezone.utc)
            )
            day_open_override = await rt._resolve_session_day_open("SPX", snap_utc, snap.spot)
            l30_mom_15m, l30_vix_chg_30m, l30_spot_1130 = await rt._resolve_last30m_pre_entry_context(
                "SPX", snap_utc, snap.spot, snap.vix
            )
            bfly_morn_rng_pct, bfly_pos_in_rng = await rt._resolve_session_morning_range("SPX", snap_utc, snap.spot)

            cfg = rt._gamma_flip_config
            results = await asyncio.gather(
                asyncio.to_thread(
                    evaluate_last30m_live,
                    ticker="SPX",
                    latest_snapshot=snap,
                    day_open_override=day_open_override,
                    live_ticks_dir=rt.settings.resolved_live_ticks_dir,
                    cache_dir=rt.settings.resolved_cache_dir,
                    wing_width=LAST30M_STRICT_WING_WIDTH,
                    delta_min=LAST30M_STRICT_DELTA_MIN,
                    delta_max=LAST30M_STRICT_DELTA_MAX,
                    entry_time_cst=LAST30M_STRICT_ENTRY_TIME_CST,
                    require_gex_alignment=True,
                    require_day_direction=True,
                    require_wall_intact=True,
                    require_contango=False,
                    anchor_to_wall=False,
                    skip_month_end=True,
                    require_rush_guard=True,
                    require_min_credit=True,
                    require_vix_surge_guard=True,
                    require_bc_midday_trend=True,
                    require_bc_vol_guard=True,
                    mom_15m_override=l30_mom_15m,
                    vix_chg_30m_override=l30_vix_chg_30m,
                    spot_1130_override=l30_spot_1130,
                    include_alt_width=False,
                    kill_switch_state=rt._last30m_ks.get_state(),
                ),
                asyncio.to_thread(
                    evaluate_midday_butterfly_live,
                    ticker="SPX",
                    latest_snapshot=snap,
                    live_ticks_dir=rt.settings.resolved_live_ticks_dir,
                    cache_dir=rt.settings.resolved_cache_dir,
                    wing_width=BUTTERFLY_STRICT_WING_WIDTH,
                    entry_time_cst=BUTTERFLY_STRICT_ENTRY_TIME_CST,
                    require_pos_gex=True,
                    require_contango=True,
                    skip_wednesday=True,
                    skip_thursday=True,
                    skip_month_end=True,
                    skip_extended_hod_rally=True,
                    require_inside_0dte_walls=True,
                    skip_steep_wing_smile=True,
                    skip_low_vix_hod_creep=True,
                    skip_overbought_low_vix=True,
                    morning_range_pct=bfly_morn_rng_pct,
                    pos_in_morning_range=bfly_pos_in_rng,
                    include_alt_width=False,
                    kill_switch_state=rt._midday_butterfly_ks.get_state(),
                ),
                asyncio.to_thread(
                    evaluate_wall_break_live,
                    ticker="SPX",
                    latest_snapshot=snap,
                    live_ticks_dir=rt.settings.resolved_live_ticks_dir,
                    cache_dir=rt.settings.resolved_cache_dir,
                    bar_tracker=rt._wall_break_bar_tracker,
                    kill_switch_state=rt._wall_break_ks.get_state(),
                ),
                asyncio.to_thread(
                    evaluate_gamma_flip_live,
                    ticker="SPX",
                    latest_snapshot=snap,
                    live_ticks_dir=rt.settings.resolved_live_ticks_dir,
                    cache_dir=rt.settings.resolved_cache_dir,
                    bar_tracker=rt._gamma_flip_bar_tracker,
                    window_start_cst=cfg.window_start_cst,
                    window_end_cst=cfg.window_end_cst,
                    min_vix=cfg.min_vix,
                    delta_tier=cfg.delta_tier,
                    max_entry_ask=cfg.max_entry_ask,
                    side_mode=cfg.side_mode,
                    max_spread_pct=cfg.max_spread_pct,
                    require_vix_gate=cfg.require_vix_gate,
                    require_liquidity_guard=cfg.require_liquidity_guard,
                    require_fresh_flip=cfg.require_fresh_flip,
                    require_strong_close=cfg.require_strong_close,
                    require_wall_room=cfg.require_wall_room,
                    skip_fomc=cfg.skip_fomc,
                    require_active_open=cfg.require_active_open,
                    require_pos_gex_iv_guard=cfg.require_pos_gex_iv_guard,
                    require_range_extreme=cfg.require_range_extreme,
                    require_below_50dma=cfg.require_below_50dma,
                    auto_alert_enabled=cfg.auto_alert_enabled,
                    kill_switch_state=rt._gamma_flip_ks.get_state(),
                ),
                return_exceptions=True,
            )

            l30_live = results[0] if isinstance(results[0], Last30mLiveResponse) else None
            mb_live = results[1] if isinstance(results[1], MiddayButterflyLiveResponse) else None
            wb_live = results[2] if isinstance(results[2], WallBreakLiveResponse) else None
            gf_live = results[3] if isinstance(results[3], GammaFlipLiveResponse) else None
            pm_live = evaluate_post_moc_live_status(
                ticker="SPX",
                latest_snapshot=snap,
                spot_1449=rt._post_moc_1449_spot.get(("SPX", today_cst)),
                spot_1450=rt._post_moc_1450_spot.get(("SPX", today_cst)),
                day_open=day_open_override,
                triggered_post_moc=rt._post_moc_fired_by_date.get(today_cst),
            )
            cf_live = await asyncio.to_thread(
                evaluate_crowded_flow_live,
                ticker="SPX",
                latest_snapshot=snap,
                tracker=rt._crowded_flow_tracker,
                triggered_alert=rt._crowded_flow_fired_by_date.get(today_cst),
                webhooks_configured=rt.alerts.webhooks_configured,
                now_utc=snap_utc,
            )
            st_spx = rt.latest_states.get("SPX")
            l5_day_open = rt._session_day_opens.get(("SPX", today_cst))
            if l5_day_open is None and snap.spot > 0.0:
                l5_day_open = await rt._resolve_session_day_open("SPX", snap_utc, float(snap.spot))
            l5_live = evaluate_last5m_live(
                ticker="SPX",
                latest_snapshot=snap,
                spot_1449=rt._post_moc_1449_spot.get(("SPX", today_cst)),
                spot_1454=rt._last5m_1454_spot.get(("SPX", today_cst)),
                spot_1455_close=rt._last5m_1455_close_spot.get(("SPX", today_cst)),
                day_open=l5_day_open,
                net_gex=st_spx.gex.net_gex if st_spx is not None else None,
                triggered_last5m=rt._last5m_fired_by_date.get(today_cst),
                webhooks_configured=rt.alerts.webhooks_configured,
                now_utc=snap_utc,
                kill_switch_state=rt._last5m_ks.get_state(),
            )

        # Derive top-level market telemetry from latest live state / desk evaluation
        st = rt.latest_states.get("SPX")
        spot_v = st.spot if st is not None else (mb_live.spot if mb_live is not None else 0.0)
        net_gex_v = st.gex.net_gex if st is not None else (mb_live.net_gex if mb_live is not None else 0.0)
        vix_v = st.vix if st is not None else (mb_live.vix if mb_live is not None else 0.0)
        vix1d_v = st.vix1d if st is not None else (mb_live.vix1d if mb_live is not None else 0.0)

        md_live: Optional[MiddayDiagonalLiveResponse] = None
        if snap is not None:
            md_open_px, md_open_vix, md_twap = rt._diagonal_tracker.get_session_context()
            try:
                md_live = await asyncio.to_thread(
                    evaluate_midday_diagonal_live,
                    snap,
                    source="LIVE_FEED",
                    open_price=md_open_px,
                    open_vix=md_open_vix,
                    twap=md_twap,
                    triggered_alert=rt._diagonal_fired_by_date.get(today_cst),
                    webhooks_configured=rt.alerts.webhooks_configured,
                )
            except Exception:
                md_live = None

        bwb_live: Optional[BwbLiveResponse] = None
        if snap is not None:
            b_open, b_ovix, b_rv = rt._bwb_tracker.get_context()
            try:
                bwb_live = await asyncio.to_thread(
                    evaluate_bwb_live,
                    snap,
                    source="LIVE_FEED",
                    open_price=b_open,
                    open_vix=b_ovix,
                    rv_intra=b_rv,
                    triggered_by_tranche=rt._bwb_tracker.get_triggered_map(today_cst),
                    webhooks_configured=rt.alerts.webhooks_configured,
                )
            except Exception:
                bwb_live = None

        nms_live: Optional[NonMeStrangleLiveResponse] = None
        if snap is not None:
            nms_open, nms_pre30 = rt._non_me_strangle_tracker.get_context()
            nms_ks = rt._non_me_strangle_ks.get_state("RETAIL_CAP")
            try:
                nms_live = await asyncio.to_thread(
                    evaluate_non_me_strangle_live,
                    snap,
                    rt.settings.resolved_cache_dir,
                    preset="RETAIL_CAP",
                    open_price=nms_open,
                    pre30m_range_pts=nms_pre30,
                    triggered_by_tranche=rt._non_me_strangle_tracker.get_triggered_map(today_cst),
                    webhooks_configured=rt.alerts.webhooks_configured,
                    source="LIVE_FEED",
                    kill_switch_state=nms_ks,
                )
            except Exception:
                nms_live = None

        cc_live: Optional[CallCondorLiveResponse] = None
        if snap is not None:
            try:
                cc_live = await asyncio.to_thread(
                    evaluate_call_condor_live,
                    snap,
                    rt.settings.resolved_cache_dir,
                    pre30m_range_pts=rt._call_condor_tracker.get_pre30m_range(),
                    triggered_by_tranche=rt._call_condor_tracker.get_triggered_map(today_cst),
                    webhooks_configured=rt.alerts.webhooks_configured,
                    source="LIVE_FEED",
                )
            except Exception:
                cc_live = None

        cal_live: Optional[CalendarDeskLiveResponse] = None
        if snap is not None:
            c_open, c_ovix, c_rv = rt._calendar_desk_tracker.get_context()
            try:
                cal_live = await asyncio.to_thread(
                    evaluate_calendar_desk_live,
                    snap,
                    open_price=c_open,
                    open_vix=c_ovix,
                    rv_intra=c_rv,
                    triggered_by_tranche=rt._calendar_desk_tracker.get_triggered_map(today_cst),
                    webhooks_configured=rt.alerts.webhooks_configured,
                    source="LIVE_FEED",
                )
            except Exception:
                cal_live = None

        vert_live: Optional[VerticalDeskLiveResponse] = None
        if snap is not None:
            v_open, v_ovix = rt._vertical_desk_tracker.get_context()
            try:
                vert_ks = await asyncio.to_thread(rt._vertical_desk_ks.evaluate)
                vert_live = await asyncio.to_thread(
                    evaluate_vertical_desk_live,
                    snap,
                    open_price=v_open,
                    open_vix=v_ovix,
                    cache_dir=rt.settings.resolved_cache_dir,
                    triggered_by_tranche=rt._vertical_desk_tracker.get_triggered_map(today_cst),
                    kill_switch_status=vert_ks,
                    webhooks_configured=rt.alerts.webhooks_configured,
                )
            except Exception:
                vert_live = None

        odf_live: Optional[OpeningDipFadeLiveResponse] = None
        if snap is not None:
            try:
                odf_open = rt._opening_dip_fade_open_spot_by_date.get(today_cst, float(snap.spot or 0.0))
                odf_live = await asyncio.to_thread(
                    evaluate_opening_dip_fade_live,
                    snap,
                    odf_open,
                    rt._opening_dip_fade_ks.get_state(),
                    rt._opening_dip_fade_fired_by_date.get(today_cst),
                )
            except Exception:
                odf_live = None

        mm_live: Optional[MidMorningGexLiveResponse] = None
        if snap is not None:
            try:
                mm_open = rt._mid_morning_gex_open_spot_by_date.get(today_cst, float(snap.spot or 0.0))
                mm_dvix = await asyncio.to_thread(get_live_dvix_3d, rt.settings.resolved_cache_dir, today_cst, "SPX")
                mm_live = await asyncio.to_thread(
                    evaluate_mid_morning_gex_live,
                    snap,
                    mm_open,
                    mm_dvix,
                    rt._mid_morning_gex_ks.get_status(),
                    rt._mid_morning_gex_fired_by_date.get(today_cst, {}),
                )
            except Exception:
                mm_live = None

        cc1_live: Optional[ConvexCallLiveResponse] = None
        if snap is not None:
            try:
                is_d3, rets3, dates3 = await asyncio.to_thread(
                    get_live_down_3d_context, rt.settings.resolved_cache_dir, today_cst, "SPX"
                )
                sma50, _ = await asyncio.to_thread(
                    get_live_sma50_context, rt.settings.resolved_cache_dir, today_cst, "SPX"
                )
                last_c1_exp, last_c2_exp = rt._convex_call_1dte_conc.get_last_expirations()
                cc1_eval_kw = rt._convex_call_1dte_cfg.to_eval_kwargs()
                cc1_live = await asyncio.to_thread(
                    evaluate_convex_call_1dte_live,
                    snap,
                    is_d3,
                    rets3,
                    dates3,
                    rt._convex_call_1dte_ks.get_status(),
                    rt._convex_call_1dte_fired_by_date.get(today_cst, {}),
                    day_open_spot=rt._convex_call_1dte_open_spot_by_date.get(today_cst),
                    sma50=sma50,
                    last_c1_expiration=last_c1_exp,
                    last_c2_expiration=last_c2_exp,
                    **cc1_eval_kw,
                )
            except Exception:
                cc1_live = None

        gap_live: Optional[GapUpTrapLiveResponse] = None
        ofd_live: Optional[OvernightFearDipLiveResponse] = None
        obs_live: Optional[OpeningBellScalpLiveResponse] = None
        vt_live: Optional[VwapThetaLiveResponse] = None
        lotm_live: Optional[LongOtmLiveResponse] = None
        if snap is not None:
            try:
                lotm_live, _, _ = await asyncio.to_thread(
                    rt._long_otm_tracker.evaluate_and_step,
                    snap,
                    rt._long_otm_cfg.get_config(),
                    rt._long_otm_ks.get_status(),
                    False,
                )
            except Exception:
                lotm_live = None
            try:
                vt_live, _, _ = await asyncio.to_thread(
                    rt._vwap_theta_tracker.evaluate_and_step,
                    snap,
                    rt._vwap_theta_cfg.get_config(),
                    rt._vwap_theta_ks.get_status(),
                    today_cst in rt._gap_up_trap_fired_by_date,
                    False,
                )
            except Exception:
                vt_live = None
            try:
                obs_pdh, obs_pdl = await asyncio.to_thread(
                    get_prior_day_hl, rt.settings.resolved_cache_dir, today_cst, "SPX"
                )
                obs_live, _ = await asyncio.to_thread(
                    rt._opening_bell_scalp_tracker.evaluate_and_step,
                    snap,
                    obs_pdh,
                    obs_pdl,
                    rt._opening_bell_scalp_cfg.get_config(),
                    rt._opening_bell_scalp_ks.get_status(),
                    False,
                )
            except Exception:
                obs_live = None
            try:
                g_pc = await asyncio.to_thread(get_prior_session_close, rt.settings.resolved_cache_dir, today_cst, "SPX")
                g_open = rt._mid_morning_gex_open_spot_by_date.get(today_cst)
                g_ib = rt._gap_up_trap_ib_spots_by_date.get(today_cst) or []
                g_vwap = (sum(g_ib) / len(g_ib)) if g_ib else None
                gap_live = await asyncio.to_thread(
                    evaluate_gap_up_trap_live,
                    snap,
                    g_pc,
                    g_open,
                    g_vwap,
                    rt._gap_up_trap_ks.get_status(),
                    rt._gap_up_trap_fired_by_date.get(today_cst),
                )
            except Exception:
                gap_live = None
            try:
                o_pc, o_sma = await asyncio.to_thread(
                    get_prior_close_and_sma200, rt.settings.resolved_cache_dir, today_cst, "SPX"
                )
                ofd_live = await asyncio.to_thread(
                    evaluate_overnight_fear_dip_live,
                    snap,
                    o_pc,
                    o_sma,
                    rt._overnight_fear_dip_ks.get_status(),
                    rt._overnight_fear_dip_fired_by_date.get(today_cst),
                    rt._overnight_fear_dip_last_exp,
                )
            except Exception:
                ofd_live = None

        return build_consolidated_live_alerts(
            session_date=today_cst,
            now_utc=now_utc,
            ticker_filter=tf,
            spot=spot_v,
            net_gex=net_gex_v,
            vix=vix_v,
            vix1d=vix1d_v,
            is_live_feed=snap is not None,
            live_session_status=rt.live_alerts.get_status(),
            live_alert_rows=live_rows,
            last30m_live=l30_live,
            last30m_fired=rt._last30m_fired_by_date.get(today_cst),
            butterfly_live=mb_live,
            butterfly_fired=rt._butterfly_fired_by_date.get(today_cst),
            diagonal_live=md_live,
            diagonal_fired=rt._diagonal_fired_by_date.get(today_cst),
            bwb_live=bwb_live,
            bwb_fired=rt._bwb_fired_by_date.get(today_cst, []),
            wall_break_live=wb_live,
            wall_break_fired=rt._wall_break_fired_by_date.get(today_cst),
            gamma_flip_live=gf_live,
            gamma_flip_fired=rt._gamma_flip_fired_by_date.get(today_cst),
            post_moc_live=pm_live,
            post_moc_fired=rt._post_moc_fired_by_date.get(today_cst),
            post_moc_kill_switch=rt._post_moc_ks.get_state(),
            crowded_flow_live=cf_live,
            crowded_flow_fired=rt._crowded_flow_fired_by_date.get(today_cst),
            last5m_live=l5_live,
            last5m_fired=rt._last5m_fired_by_date.get(today_cst),
            long_strangle_live=ls_live,
            long_strangle_fired=ls_fired_today,
            non_me_strangle_live=nms_live,
            non_me_strangle_fired=rt._non_me_strangle_fired_by_date.get(today_cst, []),
            call_condor_live=cc_live,
            call_condor_fired=rt._call_condor_fired_by_date.get(today_cst, []),
            calendar_desk_live=cal_live,
            calendar_desk_fired=rt._calendar_desk_fired_by_date.get(today_cst, []),
            vertical_desk_live=vert_live,
            vertical_desk_fired=rt._vertical_desk_fired_by_date.get(today_cst, []),
            opening_dip_fade_live=odf_live,
            opening_dip_fade_fired=rt._opening_dip_fade_fired_by_date.get(today_cst),
            mid_morning_gex_live=mm_live,
            mid_morning_gex_fired=list(rt._mid_morning_gex_fired_by_date.get(today_cst, {}).values()),
            convex_call_1dte_live=cc1_live,
            convex_call_1dte_fired=list(rt._convex_call_1dte_fired_by_date.get(today_cst, {}).values()),
            gap_up_trap_live=gap_live,
            gap_up_trap_fired=rt._gap_up_trap_fired_by_date.get(today_cst),
            overnight_fear_dip_live=ofd_live,
            overnight_fear_dip_fired=rt._overnight_fear_dip_fired_by_date.get(today_cst),
            opening_bell_scalp_live=obs_live,
            opening_bell_scalp_ticket=rt._opening_bell_scalp_tracker.get_ticket(today_cst),
            vwap_theta_live=vt_live,
            vwap_theta_tickets=rt._vwap_theta_tracker.get_tickets(today_cst),
            long_otm_live=lotm_live,
            long_otm_ticket=rt._long_otm_tracker.get_ticket(today_cst),
            ic_kill_switch=rt._iron_condor_ks.get_state(),
            recent_db_alerts=recent_db_alerts,
        )

    @app.post("/api/consolidated-alerts/backtest", response_model=ConsolidatedBacktestResponse)
    async def post_consolidated_alerts_backtest(
        req: ConsolidatedBacktestRequest,
    ) -> ConsolidatedBacktestResponse:
        """Aggregate historical alerts across all 10 live desks using locked Live production rules (read-only, zero emails)."""
        rt: EngineRuntime = app.state.runtime
        try:
            return await run_consolidated_alerts_backtest(
                req,
                cache_dir=rt.settings.resolved_cache_dir,
                sim_manager=rt.simulation,
                live_ticks_dir=rt.settings.resolved_live_ticks_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/consolidated-alerts/simulate/dates")
    async def get_consolidated_alerts_sim_dates(
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> dict:
        rt: EngineRuntime = app.state.runtime
        dates = await asyncio.to_thread(
            list_consolidated_simulation_dates,
            ticker,
            rt.settings.resolved_live_ticks_dir,
            rt.settings.resolved_cache_dir,
        )
        return {
            "ticker": ticker.strip().upper() or "SPX",
            "available_dates": dates,
            "latest_date": dates[0] if dates else None,
        }

    @app.post("/api/consolidated-alerts/simulate", response_model=ConsolidatedSimResponse)
    async def post_consolidated_alerts_simulate(
        req: ConsolidatedSimRequest,
    ) -> ConsolidatedSimResponse:
        """Simulate all 10 live strategy desks chronologically (08:30-15:00 CST) for a trading date.

        Proactively fetches ThetaData 1m Parquet whenever SPX_{date}_1m is missing (even if live ticks exist)
        so all 10 desks simulate 1:1 with Historical; if ThetaData is unavailable yet, falls back to SQLite alerts.
        """
        rt: EngineRuntime = app.state.runtime
        t_upper = _validate_safe_ticker(req.ticker or "SPX")
        target_date = req.date.strip()
        try:
            date.fromisoformat(target_date)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid date: {target_date}") from exc

        cache_root = rt.settings.resolved_cache_dir.resolve()
        day_dir = (cache_root / f"{t_upper}_{target_date}_1m").resolve()
        if not day_dir.is_relative_to(cache_root):
            raise HTTPException(status_code=400, detail="Invalid ticker/date path")
        has_parquet = (day_dir / "bars.parquet").exists() and (day_dir / "chains.parquet").exists()
        if not has_parquet and req.fetch_if_missing:
            try:
                await rt.simulation.ensure_day_cached(t_upper, target_date, "1m")
                from app.cache_manifest import invalidate_cache_manifest

                invalidate_cache_manifest()
            except SimulationDataError as fetch_exc:
                has_live_ticks = (
                    rt.settings.resolved_live_ticks_dir / f"{t_upper}_{target_date}_ticks.jsonl"
                ).exists()
                if not has_live_ticks:
                    raise HTTPException(status_code=fetch_exc.status_code, detail=fetch_exc.message) from fetch_exc

        # Also sync Crowded-Flow OPRA trade_quote micro cache for target_date when missing so Crowded-Flow simulates 1:1
        wants_cf = req.strategies is None or "CROWDED_FLOW" in req.strategies
        cf_micro_path = (
            rt.settings.resolved_cache_dir
            / ".crowded_flow_index_v1"
            / f"{t_upper}_{target_date}_micro.parquet"
        )
        if (
            req.fetch_if_missing
            and wants_cf
            and not cf_micro_path.exists()
            and (day_dir / "bars.parquet").exists()
            and (day_dir / "chains.parquet").exists()
            and rt.settings.thetadata_api_key.strip()
        ):
            try:
                await asyncio.to_thread(
                    fetch_and_cache_crowded_flow_day,
                    t_upper,
                    target_date,
                    cache_dir=rt.settings.resolved_cache_dir,
                    api_key=rt.settings.thetadata_api_key,
                )
            except Exception as cf_exc:
                logger.warning("Crowded-Flow micro auto-sync skipped for %s %s: %s", t_upper, target_date, cf_exc)

        try:
            return await simulate_consolidated_alerts_day(
                req,
                cache_dir=rt.settings.resolved_cache_dir,
                live_ticks_dir=rt.settings.resolved_live_ticks_dir,
                sim_manager=rt.simulation,
                db=rt.db,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/live-alerts", response_model=LiveAlertsSnapshotResponse)
    async def get_live_alerts(
        date_str: Optional[str] = Query(default=None, alias="date"),
        ticker: Optional[str] = Query(default=None),
    ) -> LiveAlertsSnapshotResponse:
        rt: EngineRuntime = app.state.runtime
        today_cst = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        session_date = (date_str or "").strip() or today_cst
        allowed = rt.live_alerts.allowed_tickers
        alerts = [
            a
            for a in await rt.db.get_live_alerts(trade_date=session_date, ticker=ticker)
            if a.ticker.upper() in allowed
        ]
        db_dates = await rt.db.get_live_alert_dates()
        available_dates = [today_cst, *[d for d in db_dates if d != today_cst]]
        if session_date not in available_dates:
            available_dates.append(session_date)
        return LiveAlertsSnapshotResponse(
            session_date=session_date,
            available_dates=available_dates,
            status=rt.live_alerts.get_status(),
            summary=compute_live_alerts_summary(alerts),
            alerts=alerts,
        )

    @app.get("/api/live-alerts/history/dates", response_model=LiveAlertsHistoryDatesResponse)
    async def get_live_alerts_history_dates() -> LiveAlertsHistoryDatesResponse:
        rt: EngineRuntime = app.state.runtime
        db_dates = await rt.db.get_live_alert_dates(limit=365)
        return LiveAlertsHistoryDatesResponse(
            available_dates=db_dates,
            latest_date=db_dates[0] if db_dates else None,
        )

    @app.get("/api/live-alerts/history", response_model=LiveAlertsHistoryResponse)
    async def get_live_alerts_history(
        date_str: Optional[str] = Query(default=None, alias="date"),
        ticker: str = Query(default="SPX", min_length=1, max_length=12),
    ) -> LiveAlertsHistoryResponse:
        rt: EngineRuntime = app.state.runtime
        today_cst = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        db_dates = await rt.db.get_live_alert_dates(limit=365)

        cleaned_date = (date_str or "").strip()
        if cleaned_date:
            if len(cleaned_date) != 10:
                raise HTTPException(
                    status_code=400,
                    detail="Invalid date format. Expected YYYY-MM-DD.",
                )
            try:
                date.fromisoformat(cleaned_date)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail="Invalid date format. Expected YYYY-MM-DD.",
                ) from exc
            session_date = cleaned_date
        else:
            session_date = db_dates[0] if db_dates else today_cst

        norm_ticker = ticker.strip().upper()
        if not norm_ticker:
            raise HTTPException(status_code=400, detail="Ticker symbol is required.")

        alerts = await rt.db.get_live_alerts(
            trade_date=session_date,
            ticker=norm_ticker,
            limit=500,
        )
        return LiveAlertsHistoryResponse(
            session_date=session_date,
            ticker=norm_ticker,
            available_dates=db_dates,
            summary=compute_live_alerts_summary(alerts),
            alerts=alerts,
        )

    @app.post("/api/live-alerts/feed", response_model=LiveSessionStatus)
    async def toggle_live_alerts_feed(req: LiveFeedToggleRequest) -> LiveSessionStatus:
        rt: EngineRuntime = app.state.runtime
        return await rt.live_alerts.set_on_demand_feed(req.enabled)

    @app.post("/api/live-alerts/execution-mode", response_model=LiveSessionStatus)
    async def set_live_alerts_execution_mode(req: LiveExecutionModeRequest) -> LiveSessionStatus:
        rt: EngineRuntime = app.state.runtime
        return await rt.live_alerts.set_execution_mode(req.mode)

    @app.post("/api/live-alerts/strategy-mode", response_model=LiveSessionStatus)
    async def set_live_alerts_strategy_mode(req: LiveStrategyModeRequest) -> LiveSessionStatus:
        rt: EngineRuntime = app.state.runtime
        return await rt.live_alerts.set_strategy_mode(req.mode)

    @app.websocket("/ws/live-alerts")
    async def live_alerts_ws(websocket: WebSocket) -> None:
        rt: EngineRuntime = app.state.runtime
        if not _verify_ws_auth(websocket, rt):
            await websocket.close(code=1008, reason="Unauthorized")
            return
        await rt.live_alerts.ws_hub.connect(websocket)
        try:
            today_cst = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
            allowed = rt.live_alerts.allowed_tickers
            today_alerts = [
                a
                for a in await rt.db.get_live_alerts(trade_date=today_cst)
                if a.ticker.upper() in allowed
            ]
            db_dates = await rt.db.get_live_alert_dates()
            available_dates = [today_cst, *[d for d in db_dates if d != today_cst]]
            await websocket.send_json(
                {
                    "type": "snapshot",
                    "session_date": today_cst,
                    "available_dates": available_dates,
                    "status": rt.live_alerts.get_status().model_dump(),
                    "alerts": [a.model_dump() for a in today_alerts],
                }
            )
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            rt.live_alerts.ws_hub.disconnect(websocket)
        except Exception:
            rt.live_alerts.ws_hub.disconnect(websocket)

    @app.post("/api/simulated-live-alerts/start", response_model=SimLiveAlertSessionInfo)
    async def start_simulated_live_alerts(req: SimLiveAlertStartRequest) -> SimLiveAlertSessionInfo:
        rt: EngineRuntime = app.state.runtime
        try:
            return await rt.simulation.start_live_alert_replay(
                ticker=req.ticker,
                date_str=req.date,
                speed=req.speed,
                resolution=req.resolution,
                strategy_mode=req.strategy_mode,
            )
        except SimulationDataError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    @app.post(
        "/api/simulated-live-alerts/{session_id}/control",
        response_model=SimLiveAlertSessionInfo,
    )
    async def control_simulated_live_alerts(
        session_id: str,
        req: SimLiveAlertControlRequest,
    ) -> SimLiveAlertSessionInfo:
        rt: EngineRuntime = app.state.runtime
        updated = await rt.simulation.control_live_alert_replay(
            session_id,
            action=req.action,
            speed=req.speed,
        )
        if updated is None:
            raise HTTPException(
                status_code=404,
                detail=f"Simulated Live Alerts session '{session_id}' not found.",
            )
        return updated

    @app.websocket("/ws/simulated-live-alerts/{session_id}")
    async def simulated_live_alerts_ws(websocket: WebSocket, session_id: str) -> None:
        rt: EngineRuntime = app.state.runtime
        if not _verify_ws_auth(websocket, rt):
            await websocket.close(code=1008, reason="Unauthorized")
            return
        session = rt.simulation.get_live_alert_session(session_id)
        await websocket.accept()
        if session is None:
            await websocket.close(
                code=1008,
                reason=f"Simulated Live Alerts session '{session_id}' is not active",
            )
            return

        session.add_subscriber(websocket)
        try:
            initial_frame = session.latest_frame or session.build_snapshot_frame("snapshot")
            await websocket.send_text(initial_frame.model_dump_json())
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            session.remove_subscriber(websocket)
        except Exception:
            session.remove_subscriber(websocket)

    @app.get("/api/blackouts", response_model=list[BlackoutWindow])
    async def get_blackouts() -> list[BlackoutWindow]:
        rt: EngineRuntime = app.state.runtime
        return await rt.blackouts.get_windows()

    @app.get("/api/config")
    async def get_public_config() -> dict:
        """Return strictly non-secret engine and risk parameters for UI display."""
        rt: EngineRuntime = app.state.runtime
        s = rt.settings
        return {
            "mock_mode": s.mock_mode,
            "poll_interval_seconds": s.poll_interval_seconds,
            "mock_tick_interval_seconds": s.mock_tick_interval_seconds,
            "tickers": s.ticker_list,
            "spx_spread_width": s.spx_spread_width,
            "spy_spread_width": s.spy_spread_width,
            "target_delta_min": s.target_delta_min,
            "target_delta_max": s.target_delta_max,
            "max_spread_liquidity_ratio": s.max_spread_liquidity_ratio,
            "take_profit_pct": s.take_profit_pct,
            "stop_loss_multiplier": s.stop_loss_multiplier,
            "long_otm_require_level_conquest": s.long_otm_require_level_conquest,
            "long_otm_default_regime_mode": s.long_otm_default_regime_mode,
            "long_otm_delta_min": s.long_otm_delta_min,
            "long_otm_delta_max": s.long_otm_delta_max,
            "long_otm_max_mom_atr": s.long_otm_max_mom_atr,
            "long_otm_max_twap_em_ratio": s.long_otm_max_twap_em_ratio,
            "long_otm_entry_cutoff_et": s.long_otm_entry_cutoff_et,
            "long_otm_take_profit_multiplier": s.long_otm_take_profit_multiplier,
            "long_otm_stop_loss_multiplier": s.long_otm_stop_loss_multiplier,
            "long_otm_trailing_arm_multiplier": s.long_otm_trailing_arm_multiplier,
            "long_otm_trailing_pullback_pct": s.long_otm_trailing_pullback_pct,
            "long_otm_trailing_floor_multiplier": s.long_otm_trailing_floor_multiplier,
            "long_otm_trailing_stage2_arm_multiplier": s.long_otm_trailing_stage2_arm_multiplier,
            "long_otm_trailing_stage2_pullback_pct": s.long_otm_trailing_stage2_pullback_pct,
            "live_alert_strategy_mode": s.live_alert_strategy_mode,
            "ic_wing_width": s.ic_wing_width,
            "opening_lockout_et": "08:30–09:00 AM CST",
            "thetadata_configured": bool(s.thetadata_api_key.strip()),
            "discord_configured": bool(s.discord_webhook_url),
            "telegram_configured": bool(s.telegram_bot_token and s.telegram_chat_id),
            "gmail_configured": s.gmail_configured,
            "gmail_alert_scope": rt.alerts.gmail_alert_scope,
        }

    # ==========================================================================
    # Historical Simulation Endpoints (Strictly ThetaData, Isolated SQLite)
    # ==========================================================================

    @app.post("/api/simulation/start", response_model=SimRunRecord)
    async def start_simulation(req: SimStartRequest) -> SimRunRecord:
        rt: EngineRuntime = app.state.runtime
        try:
            return await rt.simulation.start_run(
                ticker=req.ticker,
                date_str=req.date,
                interval=req.interval,
                speed=req.speed,
            )
        except SimulationDataError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    @app.post("/api/backtest/long-otm", response_model=LongOtmBacktestResponse)
    async def run_long_otm_backtest(req: LongOtmBacktestRequest) -> LongOtmBacktestResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            return await rt.simulation.run_long_otm_backtest(
                ticker=req.ticker,
                date_str=req.date,
                interval=req.interval,
                regime_mode=req.regime_mode,
                execution_mode=req.execution_mode,
                strategy_mode=req.strategy_mode,
            )
        except SimulationDataError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    @app.post("/api/backtest/long-otm/range-stream")
    async def stream_long_otm_range_backtest(req: LongOtmRangeBacktestRequest) -> StreamingResponse:
        rt: EngineRuntime = app.state.runtime
        try:
            t_upper, weekdays = rt.simulation.validate_range_request(
                ticker=req.ticker,
                start_date_str=req.start_date,
                end_date_str=req.end_date,
            )
        except SimulationDataError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

        async def _ndjson_stream():
            async for event in rt.simulation.stream_long_otm_range_backtest(
                ticker=t_upper,
                dates=weekdays,
                interval=req.interval,
                regime_mode=req.regime_mode,
                execution_mode=req.execution_mode,
                strategy_mode=req.strategy_mode,
            ):
                yield json.dumps(event) + "\n"

        return StreamingResponse(
            _ndjson_stream(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-cache"},
        )

    @app.post("/api/simulation/{run_id}/control", response_model=SimRunRecord)
    async def control_simulation(run_id: int, req: SimControlRequest) -> SimRunRecord:
        rt: EngineRuntime = app.state.runtime
        updated = await rt.simulation.control_run(run_id, action=req.action, speed=req.speed)
        if updated is None:
            raise HTTPException(
                status_code=404,
                detail=f"Simulation run {run_id} is not active in memory. Start a new replay to control playback.",
            )
        return updated

    @app.get("/api/simulation/runs", response_model=list[SimRunRecord])
    async def list_simulation_runs(limit: int = Query(default=20, ge=1, le=100)) -> list[SimRunRecord]:
        rt: EngineRuntime = app.state.runtime
        return await rt.db.list_sim_runs(limit=limit)

    @app.get("/api/simulation/runs/{run_id}", response_model=SimRunDetail)
    async def get_simulation_run_detail(run_id: int) -> SimRunDetail:
        rt: EngineRuntime = app.state.runtime
        detail = await rt.simulation.get_run_detail(run_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Simulation run {run_id} not found")
        return detail

    @app.websocket("/ws/simulation/{run_id}")
    async def simulation_ws(websocket: WebSocket, run_id: int) -> None:
        rt: EngineRuntime = app.state.runtime
        if not _verify_ws_auth(websocket, rt):
            await websocket.close(code=1008, reason="Unauthorized")
            return
        session = rt.simulation.get_session(run_id)
        await websocket.accept()
        if session is None:
            await websocket.close(code=1008, reason=f"Simulation run {run_id} is not active")
            return

        session.add_subscriber(websocket)
        try:
            if session.latest_frame is not None:
                await websocket.send_text(session.latest_frame.model_dump_json())

            while True:
                # Keep socket open until client disconnects
                await websocket.receive_text()
        except WebSocketDisconnect:
            session.remove_subscriber(websocket)
        except Exception:
            session.remove_subscriber(websocket)

    @app.post("/api/mock/scenario")
    async def set_mock_scenario(req: MockScenarioRequest) -> dict:
        rt: EngineRuntime = app.state.runtime
        if not rt.settings.mock_mode or rt.ingestion.mock_feed is None:
            raise HTTPException(status_code=400, detail="Mock scenarios are only available when MOCK_MODE=true")
        rt.ingestion.mock_feed.set_scenario(req.scenario)
        return {"scenario": req.scenario}

    @app.websocket("/ws/market-state")
    async def market_state_ws(
        websocket: WebSocket,
        ticker: str = Query(default="SPX"),
    ) -> None:
        rt: EngineRuntime = app.state.runtime
        if not _verify_ws_auth(websocket, rt):
            await websocket.close(code=1008, reason="Unauthorized")
            return
        sub_ticker = ticker.upper()
        connected = await rt.ws_hub.connect(websocket, sub_ticker)
        if not connected:
            return
        try:
            # Hydrate immediately with latest snapshot if already available
            latest = rt.latest_states.get(sub_ticker)
            if latest is not None:
                await websocket.send_text(latest.model_dump_json())

            # Keep socket alive and allow optional client ping/ticker switch messages
            while True:
                msg = await websocket.receive_text()
                if msg.strip().upper() in ("SPX", "SPY"):
                    sub_ticker = msg.strip().upper()
                    rt.ws_hub._connections[websocket] = sub_ticker
                    latest = rt.latest_states.get(sub_ticker)
                    if latest is not None:
                        await websocket.send_text(latest.model_dump_json())
        except WebSocketDisconnect:
            rt.ws_hub.disconnect(websocket)
        except Exception:
            rt.ws_hub.disconnect(websocket)

    return app


app = create_app()
