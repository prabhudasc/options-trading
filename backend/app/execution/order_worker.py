"""In-process async Alpaca Execution Engine & Dual-Lane (5K + 3K) Supervisor.

Production-hardened capabilities:
- Dual-lane parallel execution (`5K` Challenge + `3K` Challenge accounts sharing 1 ThetaData OPRA feed).
- Monotonic terminal-status order state machine + idempotent fill ledger (eliminates fast-fill WebSocket vs REST duplicate structures).
- Exact 1:1 5K/3K tranche parity (`VERTICAL_DESK V1` excluded; `3K` restricted to `LONG_STRANGLE_ME 14:45` Bonus) & ignores advisory `BE_ARMED` alerts.
- Dynamic `60%` Challenge Ledger deployed-capital cap (`starting_capital_usd + realized_pnl`) + `15s` OPRA quote freshness gate.
- Resting `+200%` (`3.0x`) Take-Profit limit order on Alpaca for `LONG_STRANGLE_ME PRIMARY_1030` with safe cancel-and-confirm before `BE_LOCK` / manual close.
- 3-round escalating urgent-exit retry loop (`1..3` Cboe ticks past Natural Bid/Ask) + `08:25 CST` failure-only pre-market readiness check.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional
from zoneinfo import ZoneInfo

from app.config import Settings
from app.db import Database
from app.execution.alpaca_client import (
    AlpacaApiError,
    AlpacaEnv,
    AlpacaTradingClient,
    build_alpaca_order_request,
    cboe_tick_size,
    round_cboe_tick,
)
from app.execution.intent_builder import (
    FIVE_K_PRESET_DESKS,
    THREE_K_PRESET_DESKS,
    build_available_desk_rules,
    build_close_intent_for_structure,
    build_entry_intent,
    build_resting_tp_legs_and_price,
    compute_max_leg_quote_age_seconds,
    compute_structure_max_risk_usd,
    default_config_for_lane,
    extract_alert_tranche_key,
    is_preset_tranche_excluded,
    price_legs_from_snapshot,
    resolve_desk_settings,
)
from app.execution.risk_gate import evaluate_pre_trade_risk
from app.market_calendar import is_us_half_day, is_us_trading_day
from app.models import (
    AlertEvent,
    AlpacaAccountSnapshot,
    ExecutionAccountLane,
    ExecutionConfig,
    ExecutionConfigUpdate,
    ExecutionFlattenResponse,
    ExecutionIntentRecord,
    ExecutionMultiStatusResponse,
    ExecutionOrderRecord,
    ExecutionOrderRole,
    ExecutionStatusResponse,
    ExecutionStructureRecord,
    RawMarketSnapshot,
)

logger = logging.getLogger(__name__)
CENTRAL_TZ = ZoneInfo("America/Chicago")

LEGACY_EXEC_CONFIG_SETTING_KEY = "alpaca_execution_config_v1"
_TERMINAL_ORDER_STATUSES = frozenset({"FILLED", "CANCELED", "EXPIRED", "REJECTED"})

SnapshotProvider = Callable[[str], Optional[RawMarketSnapshot]]
OnDemandXspFetcher = Callable[[], Awaitable[Optional[RawMarketSnapshot]]]
PushNotifyCallback = Callable[[str, str, dict[str, Any]], Awaitable[None]]


def _config_setting_key(lane: ExecutionAccountLane) -> str:
    return f"alpaca_execution_config_{lane.lower()}_v2"


def _halt_setting_key(lane: ExecutionAccountLane) -> str:
    return f"alpaca_execution_halt_{lane.lower()}_v1"


class AlpacaExecutionEngine:
    """Decoupled ThetaData-Signal -> Alpaca-Execution Supervisor for a single Challenge lane (`5K` or `3K`)."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        *,
        account_lane: ExecutionAccountLane = "5K",
        get_latest_snapshot: SnapshotProvider,
        fetch_xsp_snapshot: Optional[OnDemandXspFetcher] = None,
        push_notify: Optional[PushNotifyCallback] = None,
        alpaca_client: Optional[AlpacaTradingClient] = None,
    ) -> None:
        self._settings = settings
        self._db = db
        self._account_lane: ExecutionAccountLane = account_lane
        self._get_latest_snapshot = get_latest_snapshot
        self._fetch_xsp_snapshot = fetch_xsp_snapshot
        self._push_notify = push_notify
        self._alpaca = alpaca_client or AlpacaTradingClient(
            settings,
            on_trade_update=self.handle_alpaca_trade_update,
            on_reconnect=self._on_ws_reconnect,
            account_lane=account_lane,
        )

        self._config: ExecutionConfig = default_config_for_lane(account_lane)
        self._daily_halt_tripped = False
        self._daily_halt_reason: Optional[str] = None
        self._daily_halt_date: str = ""

        self._pending_approvals: dict[str, ExecutionIntentRecord] = {}
        self._intents_by_id: dict[str, ExecutionIntentRecord] = {}
        self._active_orders: dict[str, ExecutionOrderRecord] = {}
        self._alpaca_id_to_client_id: dict[str, str] = {}
        self._open_structures: dict[str, ExecutionStructureRecord] = {}
        self._processed_open_intents: set[str] = set()
        self._filled_order_tokens: set[str] = set()
        self._order_state_lock = asyncio.Lock()
        self._entry_lock = asyncio.Lock()
        self._close_locks: dict[str, asyncio.Lock] = {}
        self._close_attempts: dict[str, int] = {}
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._last_pruned_date: str = ""

        self._last_readiness_date: str = ""
        self._last_readiness_at: Optional[str] = None
        self._last_readiness_ok: bool = True
        self._last_readiness_detail: str = ""
        self._last_intraday_reconcile_mono: float = 0.0

        self._cached_xsp_snap: Optional[RawMarketSnapshot] = None
        self._cached_xsp_mono: float = 0.0
        self._walk_tasks: set[asyncio.Task[None]] = set()
        self._walked_order_ids: set[str] = set()
        self._bg_task: Optional[asyncio.Task[None]] = None
        self._running = False
        self._stopped = False

    @property
    def account_lane(self) -> ExecutionAccountLane:
        return self._account_lane

    @property
    def alpaca(self) -> AlpacaTradingClient:
        return self._alpaca

    @property
    def config(self) -> ExecutionConfig:
        return self._config

    def _today_cst(self) -> str:
        return datetime.now(timezone.utc).astimezone(CENTRAL_TZ).strftime("%Y-%m-%d")

    def _now_iso(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _canonical_open_key(self, session_date: str, source_tag: str, tranche_key: str) -> str:
        return f"{self._account_lane}:{session_date}:{source_tag}:{tranche_key}:OPEN"

    async def start(self) -> None:
        self._running = True
        self._stopped = False
        await self._load_persisted_state()
        await self._alpaca.start()
        await self.reconcile_on_startup()
        self._bg_task = asyncio.create_task(
            self._housekeeping_loop(),
            name=f"alpaca-exec-housekeeping-{self._account_lane.lower()}",
        )

    async def stop(self) -> None:
        self._running = False
        self._stopped = True
        if self._bg_task is not None:
            self._bg_task.cancel()
            try:
                await self._bg_task
            except asyncio.CancelledError:
                pass
            self._bg_task = None
        for t in list(self._walk_tasks):
            t.cancel()
        for t in list(self._walk_tasks):
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        for t in list(self._bg_tasks):
            t.cancel()
        for t in list(self._bg_tasks):
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        self._bg_tasks.clear()
        self._walk_tasks.clear()
        self._walked_order_ids.clear()
        await self._alpaca.stop()

    async def _persist_halt_state(self) -> None:
        payload = json.dumps(
            {
                "tripped": self._daily_halt_tripped,
                "date": self._daily_halt_date,
                "reason": self._daily_halt_reason,
            }
        )
        await self._db.set_app_setting(_halt_setting_key(self._account_lane), payload, self._now_iso())

    async def _trip_lane_halt(
        self,
        reason: str,
        *,
        title: str,
        event_code: str,
        extra: Optional[dict[str, Any]] = None,
    ) -> None:
        """Fail closed by tripping & persisting this lane's halt flag and dispatching a CRITICAL alert."""
        self._daily_halt_tripped = True
        self._daily_halt_date = self._today_cst()
        self._daily_halt_reason = reason
        await self._persist_halt_state()
        payload: dict[str, Any] = {"event": event_code, "reason": reason}
        if extra:
            payload.update(extra)
        await self._notify(title, reason, payload)

    def _clear_expired_daily_halt_if_needed(self, today_cst: str) -> bool:
        """Auto-clear circuit breaker whenever the CST session date rolls over."""
        if self._daily_halt_tripped and self._daily_halt_date and self._daily_halt_date != today_cst:
            self._daily_halt_tripped = False
            self._daily_halt_reason = None
            self._daily_halt_date = ""
            return True
        return False

    async def _deduplicate_legacy_structures_on_startup(self) -> None:
        """Remove any phantom duplicate structure rows created by the pre-v2 WSS/REST fast-fill race."""
        all_structs = await self._db.list_execution_structures(
            account_lane=self._account_lane,
            limit=500,
        )
        by_entry_oid: dict[str, list[ExecutionStructureRecord]] = {}
        for st in all_structs:
            if st.entry_order_id:
                by_entry_oid.setdefault(st.entry_order_id, []).append(st)

        for entry_oid, group in by_entry_oid.items():
            if len(group) <= 1:
                continue
            # Prefer specific tranche_key (e.g. PRIMARY_1030) over fallback "PRIMARY"
            ranked = sorted(
                group,
                key=lambda s: (0 if s.tranche_key != "PRIMARY" else 1, s.opened_at),
            )
            keeper = ranked[0]
            for dup in ranked[1:]:
                logger.warning(
                    "Removing duplicate phantom execution structure %s (shares entry_order_id=%s with %s)",
                    dup.structure_id,
                    entry_oid,
                    keeper.structure_id,
                )
                await self._db.delete_execution_structure(dup.structure_id)

    async def _load_persisted_state(self) -> None:
        cfg_key = _config_setting_key(self._account_lane)
        raw_cfg = await self._db.get_app_setting(cfg_key)
        if not raw_cfg and self._account_lane == "5K":
            # Seamless migration from single-account v1 key
            raw_cfg = await self._db.get_app_setting(LEGACY_EXEC_CONFIG_SETTING_KEY)
        if raw_cfg:
            try:
                loaded = ExecutionConfig.model_validate_json(raw_cfg)
                self._config = loaded.model_copy(update={"account_lane": self._account_lane})
            except Exception as exc:
                logger.warning("Failed to parse persisted %s ExecutionConfig: %s", self._account_lane, exc)

        await self._deduplicate_legacy_structures_on_startup()

        today = self._today_cst()
        raw_halt = await self._db.get_app_setting(_halt_setting_key(self._account_lane))
        if raw_halt:
            try:
                hd = json.loads(raw_halt)
                if bool(hd.get("tripped")) and str(hd.get("date") or "") == today:
                    self._daily_halt_tripped = True
                    self._daily_halt_date = today
                    self._daily_halt_reason = str(hd.get("reason") or "Daily loss circuit breaker active.")
            except Exception as halt_exc:
                logger.warning(
                    "Failed to parse persisted halt state (lane=%s): %s",
                    self._account_lane,
                    halt_exc,
                )

        open_structs = await self._db.list_execution_structures(
            only_open=True,
            account_lane=self._account_lane,
            limit=100,
        )
        for st in open_structs:
            self._open_structures[st.structure_id] = st
            self._processed_open_intents.add(
                self._canonical_open_key(st.session_date, st.source_tag, st.tranche_key)
            )
            if st.entry_order_id:
                self._filled_order_tokens.add(st.entry_order_id)

        intents = await self._db.list_execution_intents(
            limit=150,
            account_lane=self._account_lane,
        )
        now_iso = self._now_iso()
        for it in intents:
            self._intents_by_id[it.intent_id] = it
            if (
                it.session_date == today
                and it.action == "OPEN"
                and it.verdict in ("PASSED", "APPROVED", "SHADOW_FILLED", "SUBMITTED", "PENDING_APPROVAL")
            ):
                self._processed_open_intents.add(it.intent_id)
                self._processed_open_intents.add(
                    self._canonical_open_key(it.session_date, it.source_tag, it.tranche_key)
                )
            if it.verdict == "PENDING_APPROVAL" and it.expires_at and it.expires_at > now_iso:
                self._pending_approvals[it.intent_id] = it

        orders = await self._db.list_execution_orders(
            limit=120,
            account_lane=self._account_lane,
        )
        for od in orders:
            self._active_orders[od.client_order_id] = od
            if od.alpaca_order_id:
                self._alpaca_id_to_client_id[od.alpaca_order_id] = od.client_order_id
            if od.status == "FILLED":
                self._filled_order_tokens.add(od.client_order_id)
                if od.alpaca_order_id:
                    self._filled_order_tokens.add(od.alpaca_order_id)

    async def update_config(self, upd: ExecutionConfigUpdate) -> ExecutionConfig:
        patch = upd.model_dump(exclude_unset=True)
        if "preset" in patch and "enabled_desks" not in patch:
            if patch["preset"] == "FIVE_K_CHALLENGE":
                patch["enabled_desks"] = list(FIVE_K_PRESET_DESKS)
            elif patch["preset"] == "THREE_K_CHALLENGE":
                patch["enabled_desks"] = list(THREE_K_PRESET_DESKS)

        now_iso = self._now_iso()
        patch["updated_at"] = now_iso
        patch["account_lane"] = self._account_lane
        merged = ExecutionConfig.model_validate({**self._config.model_dump(), **patch})

        if merged.mode == "PAPER" and not self._alpaca.is_configured("PAPER"):
            key_lbl = "ALPACA_3K_PAPER_API_KEY" if self._account_lane == "3K" else "ALPACA_5K_PAPER_API_KEY (or ALPACA_PAPER_API_KEY)"
            raise ValueError(
                f"Cannot switch {self._account_lane} lane to PAPER mode: {key_lbl} / SECRET_KEY missing in backend/.env."
            )
        if merged.mode == "LIVE" and not self._alpaca.is_configured("LIVE"):
            key_lbl = "ALPACA_3K_LIVE_API_KEY" if self._account_lane == "3K" else "ALPACA_5K_LIVE_API_KEY (or ALPACA_LIVE_API_KEY)"
            raise ValueError(
                f"Cannot switch {self._account_lane} lane to LIVE mode: {key_lbl} / SECRET_KEY missing in backend/.env."
            )

        self._config = merged
        if self._config.mode == "OFF" and self._pending_approvals:
            for iid, pend in list(self._pending_approvals.items()):
                self._pending_approvals.pop(iid, None)
                cancelled_pend = pend.model_copy(
                    update={
                        "verdict": "EXPIRED_APPROVAL",
                        "verdict_detail": "Cleared automatically when execution mode switched to OFF.",
                    }
                )
                self._intents_by_id[iid] = cancelled_pend
                await self._db.upsert_execution_intent(cancelled_pend)
        await self._db.set_app_setting(_config_setting_key(self._account_lane), self._config.model_dump_json(), now_iso)
        return self._config

    def reset_circuit_breaker(self) -> None:
        self._daily_halt_tripped = False
        self._daily_halt_reason = None
        self._daily_halt_date = ""
        if self._running:
            task = asyncio.create_task(self._persist_halt_state())
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)

    async def reset_challenge_ledger(self) -> ExecutionConfig:
        """Reset cumulative Challenge Ledger baseline to `starting_capital_usd` from right now forward."""
        now_iso = self._now_iso()
        self._config = self._config.model_copy(
            update={"ledger_reset_at": now_iso, "updated_at": now_iso}
        )
        await self._db.set_app_setting(
            _config_setting_key(self._account_lane),
            self._config.model_dump_json(),
            now_iso,
        )
        return self._config

    async def _on_ws_reconnect(self, env: AlpacaEnv) -> None:
        """Reconcile open orders & positions after a WebSocket disconnect/reconnect."""
        logger.info("Alpaca %s (%s) WS reconnected; running REST reconciliation.", self._account_lane, env)
        await self.reconcile_on_startup()
        await self.reconcile_intraday_broker_positions()

    def _prune_stale_memory_caches(self, today_cst: str) -> None:
        """Prune prior-day terminal orders/intents from RAM on date rollover (SQLite retains full history)."""
        if self._last_pruned_date == today_cst:
            return
        self._last_pruned_date = today_cst
        open_entry_oids = {s.entry_order_id for s in self._open_structures.values() if s.entry_order_id}
        open_tp_oids = {s.resting_tp_order_id for s in self._open_structures.values() if s.resting_tp_order_id}
        keep_cids = open_entry_oids | open_tp_oids

        for cid, od in list(self._active_orders.items()):
            if (
                od.session_date
                and od.session_date < today_cst
                and od.status in _TERMINAL_ORDER_STATUSES | {"REPLACED"}
                and cid not in keep_cids
            ):
                self._active_orders.pop(cid, None)
                if od.alpaca_order_id:
                    self._alpaca_id_to_client_id.pop(od.alpaca_order_id, None)

        for iid, it in list(self._intents_by_id.items()):
            if it.session_date and it.session_date < today_cst and iid not in self._pending_approvals:
                self._intents_by_id.pop(iid, None)

        if len(self._processed_open_intents) > 500:
            self._processed_open_intents = {
                k for k in self._processed_open_intents if today_cst in k
            }
        if len(self._filled_order_tokens) > 500:
            self._filled_order_tokens = {
                t for t in self._filled_order_tokens if t in self._active_orders or t in keep_cids
            }

    def _order_belongs_to_lane(self, client_order_id: str) -> bool:
        cid = client_order_id.lower()
        lane_tag = f"zdte_{self._account_lane.lower()}_"
        if cid.startswith(lane_tag):
            return True
        # Legacy pre-v2 orders (`zdte_2026...`) belong strictly to 5K lane
        if self._account_lane == "5K" and cid.startswith("zdte_") and not cid.startswith("zdte_3k_"):
            return True
        return False

    async def reconcile_on_startup(self) -> None:
        """Passive crash-recovery: sync open `zdte_*` orders, re-link resting TP orders, & resume in-flight walks."""
        for env_name in ("PAPER", "LIVE"):
            env: AlpacaEnv = env_name  # type: ignore[assignment]
            if not self._alpaca.is_configured(env):
                continue
            try:
                open_orders = await self._alpaca.list_open_orders(env)
                open_ids: set[str] = set()
                for bo in open_orders:
                    cid = str(bo.get("client_order_id") or "")
                    aid = str(bo.get("id") or "")
                    if not (aid and self._order_belongs_to_lane(cid)):
                        continue
                    open_ids.add(cid)
                    self._alpaca_id_to_client_id[aid] = cid

                    od_existing = self._active_orders.get(cid)
                    if od_existing is not None:
                        # Re-link resting TP order onto its open structure, or resume price-walk for non-resting orders
                        if od_existing.order_role == "RESTING_TP" or "_tp" in cid.lower():
                            if od_existing.structure_id and od_existing.structure_id in self._open_structures:
                                st = self._open_structures[od_existing.structure_id]
                                self._open_structures[st.structure_id] = st.model_copy(
                                    update={
                                        "resting_tp_order_id": cid,
                                        "resting_tp_alpaca_id": aid,
                                    }
                                )
                        else:
                            intent = self._intents_by_id.get(od_existing.intent_id)
                            self._spawn_price_walk_if_needed(env, cid, intent)

                # Reconcile any active orders that filled or cancelled while backend was restarting
                for cid, od in list(self._active_orders.items()):
                    if od.env != env or od.status in _TERMINAL_ORDER_STATUSES or od.status == "REPLACED":
                        continue
                    if od.alpaca_order_id and cid not in open_ids:
                        try:
                            remote = await self._alpaca.get_order(env, od.alpaca_order_id)
                            await self._apply_remote_order_state(
                                od,
                                remote,
                                intent=self._intents_by_id.get(od.intent_id),
                            )
                        except Exception as rec_exc:
                            logger.warning(
                                "Startup reconcile get_order failed (lane=%s cid=%s aid=%s): %s",
                                self._account_lane,
                                cid,
                                od.alpaca_order_id,
                                rec_exc,
                            )
                logger.info(
                    "Alpaca %s (%s) startup reconciliation complete (%d open zdte orders, %d tracked structures)",
                    self._account_lane,
                    env,
                    len(open_ids),
                    len(self._open_structures),
                )
            except Exception as exc:
                logger.warning("Alpaca %s (%s) startup reconciliation skipped: %s", self._account_lane, env, exc)

    def _spawn_price_walk_if_needed(
        self,
        env: AlpacaEnv,
        client_order_id: str,
        intent: Optional[ExecutionIntentRecord],
        *,
        ttl_override_seconds: Optional[float] = None,
    ) -> None:
        if client_order_id in self._walked_order_ids:
            return
        od = self._active_orders.get(client_order_id)
        if od is None or od.order_role == "RESTING_TP" or od.status in _TERMINAL_ORDER_STATUSES:
            return
        self._walked_order_ids.add(client_order_id)
        task = asyncio.create_task(
            self._run_smart_price_walk(
                env,
                client_order_id,
                intent,
                ttl_override_seconds=ttl_override_seconds,
            ),
            name=f"walk-{self._account_lane.lower()}-{client_order_id}",
        )
        self._walk_tasks.add(task)

        def _cleanup(t: asyncio.Task[None]) -> None:
            self._walk_tasks.discard(t)
            self._walked_order_ids.discard(client_order_id)

        task.add_done_callback(_cleanup)

    async def _get_xsp_snapshot_cached(self) -> Optional[RawMarketSnapshot]:
        snap = self._get_latest_snapshot("XSP")
        if snap is not None:
            return snap
        now_m = time.monotonic()
        if self._cached_xsp_snap is not None and (now_m - self._cached_xsp_mono) < 4.0:
            return self._cached_xsp_snap
        if self._fetch_xsp_snapshot is not None:
            try:
                fetched = await self._fetch_xsp_snapshot()
                if fetched is not None:
                    self._cached_xsp_snap = fetched
                    self._cached_xsp_mono = now_m
                    return fetched
            except Exception as exc:
                logger.warning("On-demand ThetaData XSP chain fetch failed: %s", exc)
        return self._cached_xsp_snap

    async def _compute_challenge_ledger_metrics(self) -> tuple[float, float, float, float, float]:
        """Return `(cumulative_realized_pnl, challenge_equity, max_deployed_cap, current_deployed_risk, remaining_cap)`."""
        active_env = self._config.mode if self._config.mode in ("SHADOW", "PAPER", "LIVE") else None
        reset_cutoff = self._config.ledger_reset_at or ""
        cum_pnl = await self._db.sum_execution_realized_pnl(
            account_lane=self._account_lane,
            env=active_env,
            reset_cutoff=reset_cutoff,
        )
        equity = round(max(0.0, self._config.starting_capital_usd + cum_pnl), 2)
        max_cap = round(equity * (self._config.max_deployed_pct / 100.0), 2)

        open_struct_risk = sum(
            s.max_risk_usd
            for s in self._open_structures.values()
            if s.status in ("OPEN", "CLOSING") and (not active_env or s.env == active_env)
        )
        # Also count in-flight working ENTRY orders that have not yet created an open structure
        open_entry_oids = {s.entry_order_id for s in self._open_structures.values() if s.entry_order_id}
        working_order_risk = sum(
            od.max_risk_usd
            for od in self._active_orders.values()
            if od.action == "OPEN"
            and od.order_role == "ENTRY"
            and (not active_env or od.env == active_env)
            and od.status not in _TERMINAL_ORDER_STATUSES
            and od.status != "REPLACED"
            and od.client_order_id not in open_entry_oids
        )
        cur_deployed = round(open_struct_risk + working_order_risk, 2)
        rem_cap = round(max(0.0, max_cap - cur_deployed), 2)
        return cum_pnl, equity, max_cap, cur_deployed, rem_cap

    async def _compute_today_pnl(self, session_date: str) -> tuple[float, float, float]:
        today_cst = self._today_cst()
        if self._clear_expired_daily_halt_if_needed(today_cst):
            await self._persist_halt_state()

        await self._refresh_open_structures_mtm()
        structs = await self._db.list_execution_structures(
            session_date=session_date,
            account_lane=self._account_lane,
            limit=100,
        )
        by_id = {s.structure_id: s for s in structs}
        for sid, live_s in self._open_structures.items():
            if live_s.session_date == session_date:
                by_id[sid] = live_s

        active_env = self._config.mode if self._config.mode in ("SHADOW", "PAPER", "LIVE") else None
        realized = 0.0
        unrealized = 0.0
        seen_entry_oids: set[str] = set()
        for s in by_id.values():
            if active_env and s.env != active_env:
                continue
            if s.entry_order_id:
                if s.entry_order_id in seen_entry_oids:
                    continue
                seen_entry_oids.add(s.entry_order_id)
            if s.status in ("CLOSED", "CASH_SETTLED") and s.realized_pnl_usd is not None:
                realized += s.realized_pnl_usd
            elif s.status in ("OPEN", "CLOSING"):
                if s.realized_pnl_usd is not None:
                    realized += s.realized_pnl_usd
                unrealized += s.unrealized_pnl_usd
        total = round(realized + unrealized, 2)
        if (
            session_date == today_cst
            and self._config.mode != "OFF"
            and total <= -abs(self._config.max_daily_loss_usd)
            and not self._daily_halt_tripped
        ):
            self._daily_halt_tripped = True
            self._daily_halt_date = session_date
            self._daily_halt_reason = (
                f"{self._account_lane} Daily P&L (${total:+,.0f}) hit "
                f"-${abs(self._config.max_daily_loss_usd):,.0f} circuit breaker."
            )
            await self._persist_halt_state()
            await self._notify(
                "EXECUTION CIRCUIT BREAKER TRIPPED",
                self._daily_halt_reason,
                {"event": "CIRCUIT_BREAKER_TRIPPED", "today_pnl_usd": total},
            )
        return round(realized, 2), round(unrealized, 2), total

    async def _refresh_open_structures_mtm(self) -> None:
        if not self._open_structures:
            return
        spx_snap = self._get_latest_snapshot("SPX")
        need_xsp = any(s.instrument == "XSP" for s in self._open_structures.values())
        xsp_snap = (await self._get_xsp_snapshot_cached()) if need_xsp else None

        for sid, st in list(self._open_structures.items()):
            if st.status not in ("OPEN", "CLOSING"):
                continue
            target_snap = xsp_snap if st.instrument == "XSP" else spx_snap
            if target_snap is None and spx_snap is None:
                continue
            fresh_legs = [lg.model_copy(update={"bid": 0.0, "ask": 0.0, "mid": 0.0}) for lg in st.legs]
            upd_legs, net_mid, _ = price_legs_from_snapshot(
                fresh_legs,
                st.order_side,
                st.instrument,
                target_snap,
                fallback_spx_snapshot=spx_snap,
            )
            if net_mid <= 0.0 or any(lg.ask <= 0.0 or lg.ask < lg.bid for lg in upd_legs):
                continue
            if st.order_side == "DEBIT":
                unrl = (net_mid - st.entry_price) * 100.0 * st.qty
            else:
                unrl = (st.entry_price - net_mid) * 100.0 * st.qty
            updated = st.model_copy(
                update={
                    "current_mark": net_mid,
                    "unrealized_pnl_usd": round(unrl, 2),
                }
            )
            self._open_structures[sid] = updated

    async def on_alert_event(self, event: AlertEvent) -> Optional[ExecutionIntentRecord]:
        """Entry point invoked non-blockingly by `AlertDispatcher.emit(event)`."""
        if self._stopped or self._config.mode == "OFF":
            return None

        d = event.details or {}
        tag = str(d.get("source_tag") or "").strip().upper()
        if not tag or tag.startswith("TEST_"):
            return None

        # Fix Bug #2: Ignore advisory Breakeven Ratchet arming notifications (`BE_ARMED`) where position stays OPEN
        alert_kind = str(d.get("alert_kind") or "").strip().upper()
        if alert_kind == "BE_ARMED":
            return None
        if event.event_type in ("EXIT_TAKE_PROFIT", "EXIT_STOP_LOSS") and str(d.get("status") or "").strip().upper() == "OPEN":
            return None

        today = self._today_cst()
        if self._clear_expired_daily_halt_if_needed(today):
            await self._persist_halt_state()

        if event.event_type == "NEW_TICKET":
            return await self._handle_entry_alert(event, tag)
        if event.event_type in (
            "EXIT_TAKE_PROFIT",
            "EXIT_STOP_LOSS",
            "EXIT_TIME_STOP",
            "EXIT_TRAILING_STOP",
            "MANUAL_CLOSE",
        ):
            return await self._handle_exit_alert(event, tag)
        return None

    async def _handle_entry_alert(
        self,
        event: AlertEvent,
        source_tag: str,
    ) -> Optional[ExecutionIntentRecord]:
        async with self._entry_lock:
            return await self._handle_entry_alert_locked(event, source_tag)

    async def _handle_entry_alert_locked(
        self,
        event: AlertEvent,
        source_tag: str,
    ) -> Optional[ExecutionIntentRecord]:
        enabled, inst, qty, req_approval = resolve_desk_settings(self._config, source_tag)
        if not enabled:
            return None

        # Fix Bug #3: Enforce exact 1:1 tranche parity (e.g., block VERTICAL_DESK V1 in 5K/3K & PRIMARY_1030 in 3K)
        if is_preset_tranche_excluded(self._config.preset, event) is not None:
            return None

        spx_snap = self._get_latest_snapshot("SPX")
        xsp_snap = (await self._get_xsp_snapshot_cached()) if inst == "XSP" else None
        active_env: Optional[AlpacaEnv] = (
            self._config.mode if self._config.mode in ("PAPER", "LIVE") else None  # type: ignore[assignment]
        )
        session_date = str((event.details or {}).get("session_date") or self._today_cst()).strip()[:10]
        root_sym = "SPXW" if inst == "SPXW" else "XSP"
        listed_map = await self._alpaca.get_listed_contracts_map(active_env, root_sym, session_date)

        intent = build_entry_intent(
            event,
            self._config,
            instrument=inst,
            qty=qty,
            spx_snapshot=spx_snap,
            xsp_snapshot=xsp_snap,
            listed_contracts=listed_map,
            require_approval=req_approval,
        )
        if intent is None:
            return None

        _, _, today_total = await self._compute_today_pnl(intent.session_date)
        _, _, max_deployed_cap, current_deployed_risk, _ = await self._compute_challenge_ledger_metrics()

        acct: Optional[AlpacaAccountSnapshot] = None
        broker_positions: list[dict[str, Any]] = []
        if active_env is not None:
            acct = await self._alpaca.get_account_snapshot(active_env)
            if acct.connected:
                try:
                    broker_positions = await self._alpaca.list_positions(active_env)
                except Exception:
                    broker_positions = []

        verdict = evaluate_pre_trade_risk(
            intent,
            self._config,
            desk_enabled=enabled,
            existing_open_intent_ids=self._processed_open_intents,
            open_structures=list(self._open_structures.values()),
            today_total_pnl_usd=today_total,
            daily_halt_tripped=self._daily_halt_tripped,
            account=acct,
            broker_positions=broker_positions,
            enforce_quote_freshness=(not self._settings.mock_mode),
            max_deployed_cap_usd=max_deployed_cap,
            current_deployed_risk_usd=current_deployed_risk,
        )

        if not verdict.passed:
            rejected = intent.model_copy(
                update={"verdict": verdict.code, "verdict_detail": verdict.detail}
            )
            self._intents_by_id[rejected.intent_id] = rejected
            await self._db.upsert_execution_intent(rejected)
            await self._notify(
                f"EXEC BLOCKED • {source_tag}",
                f"{verdict.code}: {verdict.detail}",
                {"event": "ORDER_BLOCKED", "intent_id": rejected.intent_id, "code": verdict.code},
            )
            return rejected

        self._processed_open_intents.add(intent.intent_id)
        self._processed_open_intents.add(
            self._canonical_open_key(intent.session_date, intent.source_tag, intent.tranche_key)
        )

        if req_approval and self._config.mode in ("PAPER", "LIVE"):
            pending = intent.model_copy(
                update={
                    "verdict": "PENDING_APPROVAL",
                    "verdict_detail": f"Awaiting 1-click approval ({self._config.approval_ttl_seconds}s TTL).",
                }
            )
            self._pending_approvals[pending.intent_id] = pending
            self._intents_by_id[pending.intent_id] = pending
            await self._db.upsert_execution_intent(pending)
            await self._notify(
                f"APPROVAL NEEDED ({self._config.mode}) • {source_tag}",
                f"{pending.headline} | {pending.instrument} Mid ${pending.net_mid:.2f} · Risk ${pending.max_risk_usd:,.0f}",
                {"event": "APPROVAL_NEEDED", "intent_id": pending.intent_id},
            )
            return pending

        approved = intent.model_copy(update={"verdict": "PASSED", "verdict_detail": verdict.detail})
        self._intents_by_id[approved.intent_id] = approved
        await self._db.upsert_execution_intent(approved)
        await self._dispatch_intent(approved, order_role="ENTRY", retry_round=0)
        return approved

    async def _handle_exit_alert(
        self,
        event: AlertEvent,
        source_tag: str,
    ) -> Optional[ExecutionIntentRecord]:
        if is_preset_tranche_excluded(self._config.preset, event) is not None:
            return None
        d = event.details or {}
        has_explicit_tranche = any(
            str(d.get(k) or "").strip()
            for k in ("tranche", "setup_type", "sub_strategy", "slot")
        )
        tranche_key = extract_alert_tranche_key(event)
        session_date = str(d.get("session_date") or d.get("trade_date") or self._today_cst()).strip()[:10]
        candidates = [
            s
            for s in self._open_structures.values()
            if s.status == "OPEN" and s.session_date == session_date and s.source_tag == source_tag
        ]
        # Cross-day 1DTE support: if exit alert didn't specify the entry session_date (e.g. Day T+1 exit),
        # match open structures for this source_tag across prior session dates as well.
        if not candidates and not (d.get("session_date") or d.get("trade_date")):
            candidates = [
                s
                for s in self._open_structures.values()
                if s.status == "OPEN" and s.source_tag == source_tag
            ]
        if not candidates:
            return None
        exact = [s for s in candidates if s.tranche_key == tranche_key]
        if exact:
            target = exact[0]
        elif not has_explicit_tranche and len(candidates) == 1:
            target = candidates[0]
        else:
            logger.info(
                "Exit alert skipped (%s %s): no open structure matches tranche=%s (open=%s)",
                self._account_lane,
                source_tag,
                tranche_key,
                [s.tranche_key for s in candidates],
            )
            return None

        alert_kind = str(d.get("alert_kind") or "").strip().upper()
        # Urgent marketable execution applies to Stop-Losses, Time-Stops, Trailing Stops, Breakeven Ratchet Locks (`BE_LOCK`), and TPs
        urgent = (
            event.event_type in ("EXIT_STOP_LOSS", "EXIT_TIME_STOP", "EXIT_TRAILING_STOP", "EXIT_TAKE_PROFIT")
            or alert_kind == "BE_LOCK"
        )
        reason = str(d.get("exit_reason") or alert_kind or event.event_type)
        return await self.close_structure(target.structure_id, reason=reason, urgent_marketable=urgent)

    async def approve_intent(self, intent_id: str) -> ExecutionIntentRecord:
        async with self._entry_lock:
            if self._config.mode == "OFF":
                raise ValueError("Execution mode is OFF; cannot approve orders while disarmed.")
            pending = self._pending_approvals.pop(intent_id, None)
            if pending is None:
                raise ValueError(f"Approval ticket {intent_id} not found or already handled.")
            if pending.expires_at and pending.expires_at < self._now_iso():
                expired = pending.model_copy(
                    update={"verdict": "EXPIRED_APPROVAL", "verdict_detail": "60s approval window expired."}
                )
                self._intents_by_id[expired.intent_id] = expired
                await self._db.upsert_execution_intent(expired)
                raise ValueError("Approval window expired (60s TTL); stale signal discarded for safety.")

            spx_snap = self._get_latest_snapshot("SPX")
            xsp_snap = (await self._get_xsp_snapshot_cached()) if pending.instrument == "XSP" else None
            target_snap = xsp_snap if pending.instrument == "XSP" else spx_snap
            fresh_legs = [lg.model_copy(update={"bid": 0.0, "ask": 0.0, "mid": 0.0}) for lg in pending.legs]
            priced_legs, net_mid, net_nat = price_legs_from_snapshot(
                fresh_legs,
                pending.order_side,
                pending.instrument,
                target_snap,
                fallback_spx_snapshot=spx_snap,
            )
            _, fresh_risk = compute_structure_max_risk_usd(
                priced_legs, pending.order_side, pending.qty, net_mid, net_nat
            )
            now_ref = datetime.now(timezone.utc)
            ref_snap = target_snap if target_snap is not None else spx_snap
            quote_age: Optional[float] = None
            if ref_snap is not None and ref_snap.timestamp is not None:
                snap_ts = (
                    ref_snap.timestamp.replace(tzinfo=timezone.utc)
                    if ref_snap.timestamp.tzinfo is None
                    else ref_snap.timestamp.astimezone(timezone.utc)
                )
                quote_age = round(max(0.0, (now_ref - snap_ts).total_seconds()), 2)

            max_leg_age = compute_max_leg_quote_age_seconds(
                priced_legs, pending.instrument, target_snap, spx_snap, now_ref
            )

            candidate = pending.model_copy(
                update={
                    "mode": self._config.mode,
                    "legs": priced_legs,
                    "net_mid": net_mid,
                    "net_natural": net_nat,
                    "initial_limit_price": net_mid,
                    "max_risk_usd": fresh_risk,
                    "quote_age_seconds": quote_age,
                    "max_leg_quote_age_seconds": max_leg_age,
                }
            )

            enabled, _, _, _ = resolve_desk_settings(self._config, candidate.source_tag)
            _, _, today_total = await self._compute_today_pnl(candidate.session_date)
            _, _, max_deployed_cap, current_deployed_risk, _ = await self._compute_challenge_ledger_metrics()

            active_env: Optional[AlpacaEnv] = (
                self._config.mode if self._config.mode in ("PAPER", "LIVE") else None  # type: ignore[assignment]
            )
            acct: Optional[AlpacaAccountSnapshot] = None
            broker_positions: list[dict[str, Any]] = []
            if active_env is not None:
                acct = await self._alpaca.get_account_snapshot(active_env)
                if acct.connected:
                    try:
                        broker_positions = await self._alpaca.list_positions(active_env)
                    except Exception:
                        broker_positions = []

            verdict = evaluate_pre_trade_risk(
                candidate,
                self._config,
                desk_enabled=enabled,
                existing_open_intent_ids=self._processed_open_intents - {candidate.intent_id},
                open_structures=list(self._open_structures.values()),
                today_total_pnl_usd=today_total,
                daily_halt_tripped=self._daily_halt_tripped,
                account=acct,
                broker_positions=broker_positions,
                enforce_quote_freshness=(not self._settings.mock_mode),
                max_deployed_cap_usd=max_deployed_cap,
                current_deployed_risk_usd=current_deployed_risk,
            )
            if not verdict.passed:
                blocked = candidate.model_copy(
                    update={"verdict": verdict.code, "verdict_detail": verdict.detail}
                )
                self._intents_by_id[blocked.intent_id] = blocked
                await self._db.upsert_execution_intent(blocked)
                raise ValueError(blocked.verdict_detail)

            refreshed = candidate.model_copy(
                update={
                    "verdict": "APPROVED",
                    "verdict_detail": f"Approved & re-priced live @ ${net_mid:.2f} Mid.",
                }
            )
            self._intents_by_id[refreshed.intent_id] = refreshed
            await self._db.upsert_execution_intent(refreshed)
            await self._dispatch_intent(refreshed, order_role="ENTRY", retry_round=0)
            return refreshed

    async def reject_intent(self, intent_id: str) -> ExecutionIntentRecord:
        pending = self._pending_approvals.pop(intent_id, None)
        if pending is None:
            raise ValueError(f"Approval ticket {intent_id} not found.")
        rejected = pending.model_copy(
            update={"verdict": "REJECTED_BY_USER", "verdict_detail": "Dismissed manually in UI."}
        )
        self._intents_by_id[rejected.intent_id] = rejected
        await self._db.upsert_execution_intent(rejected)
        return rejected

    async def _cancel_resting_tp_before_close(self, st: ExecutionStructureRecord) -> bool:
        """If `st` has an open resting `+200%` TP order on Alpaca, cancel & confirm before closing.

        Returns `True` if the resting TP order ALREADY filled during check/cancel (meaning no new close order is needed!).
        """
        tp_cid = st.resting_tp_order_id
        tp_aid = st.resting_tp_alpaca_id
        if not tp_cid and not tp_aid:
            return False

        env: Optional[AlpacaEnv] = st.env if st.env in ("PAPER", "LIVE") else None  # type: ignore[assignment]
        tp_od = self._active_orders.get(tp_cid) if tp_cid else None
        if tp_od is not None and tp_od.status == "FILLED":
            return True

        if env is not None and tp_aid:
            try:
                chk0 = await self._alpaca.get_order(env, tp_aid)
                if tp_od is not None:
                    await self._apply_remote_order_state(tp_od, chk0)
                    tp_od = self._active_orders.get(tp_od.client_order_id, tp_od)
                if str(chk0.get("status") or "").upper() == "FILLED" or (tp_od and tp_od.status == "FILLED"):
                    return True
            except Exception as chk_exc:
                logger.warning(
                    "Resting TP pre-cancel get_order failed (lane=%s cid=%s aid=%s): %s",
                    self._account_lane,
                    tp_cid,
                    tp_aid,
                    chk_exc,
                )

            try:
                await self._alpaca.cancel_order(env, tp_aid)
            except Exception as c_exc:
                logger.info("Cancel resting TP order %s warning: %s", tp_aid, c_exc)

            # Await terminal CANCELED confirmation (up to 4.0s) so Alpaca unlocks the option legs
            confirmed_cancel = False
            for _ in range(8):
                await asyncio.sleep(0.5)
                try:
                    chk = await self._alpaca.get_order(env, tp_aid)
                    if tp_od is not None:
                        await self._apply_remote_order_state(tp_od, chk)
                        tp_od = self._active_orders.get(tp_od.client_order_id, tp_od)
                    st_up = str(chk.get("status") or "").upper()
                    if st_up == "FILLED" or (tp_od and tp_od.status == "FILLED"):
                        return True
                    if st_up in ("CANCELED", "EXPIRED", "REJECTED"):
                        confirmed_cancel = True
                        break
                except Exception as poll_exc:
                    logger.warning(
                        "Resting TP cancel-confirm poll error (lane=%s aid=%s): %s",
                        self._account_lane,
                        tp_aid,
                        poll_exc,
                    )

            if not confirmed_cancel:
                msg = (
                    f"Resting +200% TP order {tp_aid} could not be confirmed CANCELED within 4s; "
                    f"aborting close on {st.structure_id} to prevent conflicting sell legs."
                )
                logger.error(msg)
                await self._notify(
                    f"CRITICAL: RESTING TP CANCEL UNCONFIRMED ({env}) • {st.source_tag}",
                    msg,
                    {"event": "CRITICAL_TP_CANCEL_UNCONFIRMED", "structure_id": st.structure_id, "alpaca_order_id": tp_aid},
                )
                raise ValueError(msg)

        if tp_od is not None and tp_od.status not in _TERMINAL_ORDER_STATUSES:
            cancelled_tp = tp_od.model_copy(
                update={
                    "status": "CANCELED",
                    "status_detail": "Resting +200% TP cancelled prior to active exit.",
                    "updated_at": self._now_iso(),
                }
            )
            self._active_orders[tp_od.client_order_id] = cancelled_tp
            await self._db.upsert_execution_order(cancelled_tp)

        if st.structure_id in self._open_structures:
            cleared = self._open_structures[st.structure_id].model_copy(
                update={"resting_tp_order_id": None, "resting_tp_alpaca_id": None}
            )
            self._open_structures[st.structure_id] = cleared
            await self._db.upsert_execution_structure(cleared)
        return False

    async def close_structure(
        self,
        structure_id: str,
        *,
        reason: str = "MANUAL_CLOSE",
        urgent_marketable: bool = True,
        extra_ticks_past_natural: int = 0,
        retry_round: int = 0,
    ) -> Optional[ExecutionIntentRecord]:
        lock = self._close_locks.setdefault(structure_id, asyncio.Lock())
        async with lock:
            st = self._open_structures.get(structure_id)
            if st is None or (retry_round == 0 and st.status != "OPEN") or (retry_round > 0 and st.status not in ("OPEN", "CLOSING")):
                if retry_round > 0:
                    return None
                if st is not None and st.status == "CLOSING":
                    raise ValueError(f"Structure {structure_id} already has a close order in flight.")
                raise ValueError(f"Open structure {structure_id} not found.")

            # Ensure any resting +200% TP order is cancelled & confirmed first so Alpaca releases the legs
            already_filled = await self._cancel_resting_tp_before_close(st)
            if already_filled or structure_id not in self._open_structures:
                return None
            st = self._open_structures[structure_id]

            spx_snap = self._get_latest_snapshot("SPX")
            xsp_snap = (await self._get_xsp_snapshot_cached()) if st.instrument == "XSP" else None
            try:
                close_intent = build_close_intent_for_structure(
                    st,
                    self._config,
                    reason=reason,
                    urgent_marketable=urgent_marketable,
                    spx_snapshot=spx_snap,
                    xsp_snapshot=xsp_snap,
                    extra_ticks_past_natural=extra_ticks_past_natural,
                )
            except ValueError as quote_exc:
                await self._notify(
                    f"CRITICAL: MISSING EXIT QUOTES ({st.env}) • {st.source_tag}",
                    str(quote_exc),
                    {"event": "CRITICAL_MISSING_EXIT_QUOTES", "structure_id": structure_id},
                )
                if retry_round > 0:
                    return None
                raise

            attempt_num = self._close_attempts.get(structure_id, 0)
            if retry_round == 0:
                self._close_attempts[structure_id] = attempt_num + 1

            approved = close_intent.model_copy(
                update={"verdict": "PASSED", "verdict_detail": f"Closing structure ({reason})."}
            )
            self._open_structures[structure_id] = st.model_copy(
                update={"status": "CLOSING", "exit_reason": reason}
            )
            self._intents_by_id[approved.intent_id] = approved
            await self._db.upsert_execution_structure(self._open_structures[structure_id])
            await self._db.upsert_execution_intent(approved)
            ttl_override = 12.0 if retry_round > 0 else None
            await self._dispatch_intent(
                approved,
                order_role="EXIT",
                retry_round=retry_round,
                close_attempt=attempt_num,
                ttl_override_seconds=ttl_override,
            )
            return approved

    async def flatten_all(self) -> ExecutionFlattenResponse:
        """Emergency Halt & Flatten All for this Challenge lane."""
        prev_mode = self._config.mode
        now_iso = self._now_iso()
        self._config = self._config.model_copy(update={"mode": "OFF", "updated_at": now_iso})
        await self._db.set_app_setting(
            _config_setting_key(self._account_lane),
            self._config.model_dump_json(),
            now_iso,
        )

        for t in list(self._walk_tasks):
            t.cancel()
        for iid, pend in list(self._pending_approvals.items()):
            self._pending_approvals.pop(iid, None)
            cleared_p = pend.model_copy(
                update={"verdict": "EXPIRED_APPROVAL", "verdict_detail": "Cleared by Emergency Flatten All."}
            )
            self._intents_by_id[iid] = cleared_p
            await self._db.upsert_execution_intent(cleared_p)

        cancelled = 0
        closed = 0
        affected_envs: set[AlpacaEnv] = set()
        if prev_mode in ("PAPER", "LIVE"):
            affected_envs.add(prev_mode)  # type: ignore[arg-type]
        for st in self._open_structures.values():
            if st.env in ("PAPER", "LIVE") and st.status in ("OPEN", "CLOSING"):
                affected_envs.add(st.env)  # type: ignore[arg-type]
        for od in self._active_orders.values():
            if od.env in ("PAPER", "LIVE") and od.status not in _TERMINAL_ORDER_STATUSES and od.status != "REPLACED":
                affected_envs.add(od.env)  # type: ignore[arg-type]

        env_ok: dict[str, bool] = {}
        errors: list[str] = []
        if not self._settings.mock_mode:
            for target_env in sorted(affected_envs):
                if not self._alpaca.is_configured(target_env):
                    env_ok[target_env] = False
                    errors.append(f"{target_env} credentials not configured")
                    continue
                ok_env = True
                try:
                    c_res = await self._alpaca.cancel_all_orders(target_env)
                    cancelled += len(c_res)
                except Exception as exc:
                    ok_env = False
                    errors.append(f"{target_env} cancel_all_orders failed: {exc}")
                    logger.error("Flatten (%s %s) cancel_all_orders error: %s", self._account_lane, target_env, exc)
                try:
                    p_res = await self._alpaca.close_all_positions(target_env, cancel_orders=True)
                    closed += len(p_res)
                except Exception as exc:
                    ok_env = False
                    errors.append(f"{target_env} close_all_positions failed: {exc}")
                    logger.error("Flatten (%s %s) close_all_positions error: %s", self._account_lane, target_env, exc)
                env_ok[target_env] = ok_env
        else:
            for target_env in affected_envs:
                env_ok[target_env] = True

        for sid, st in list(self._open_structures.items()):
            if st.status not in ("OPEN", "CLOSING"):
                continue
            if st.env in ("PAPER", "LIVE") and not env_ok.get(st.env, False):
                # Do NOT mask failed broker flatten by marking local structure CLOSED!
                continue
            fin = st.model_copy(
                update={
                    "status": "CLOSED",
                    "resting_tp_order_id": None,
                    "resting_tp_alpaca_id": None,
                    "exit_reason": "EMERGENCY_FLATTEN_ALL",
                    "exit_price": st.current_mark if st.current_mark is not None else st.entry_price,
                    "realized_pnl_usd": st.unrealized_pnl_usd,
                    "closed_at": now_iso,
                }
            )
            self._open_structures.pop(sid, None)
            await self._db.upsert_execution_structure(fin)
            if st.env == "SHADOW" or self._settings.mock_mode:
                closed += 1

        all_ok = len(errors) == 0
        detail = (
            f"{self._account_lane} execution disarmed ({prev_mode} -> OFF). "
            f"Cancelled {cancelled} working orders; flattened {closed} open positions."
            if all_ok
            else f"{self._account_lane} disarmed ({prev_mode} -> OFF) WITH BROKER ERRORS: {'; '.join(errors)}. Remaining open structures preserved."
        )
        await self._notify(
            "EMERGENCY HALT & FLATTEN ALL" if all_ok else "CRITICAL: FLATTEN ALL PARTIAL FAILURE",
            detail,
            {"event": "FLATTEN_ALL" if all_ok else "CRITICAL_FLATTEN_FAILED", "cancelled": cancelled, "closed": closed},
        )
        return ExecutionFlattenResponse(
            ok=all_ok,
            account_lane=self._account_lane,
            mode_after="OFF",
            cancelled_orders=cancelled,
            closed_positions=closed,
            detail=detail,
        )

    def _make_client_order_id_for_role(
        self,
        session_date: str,
        source_tag: str,
        tranche_key: str,
        *,
        role: str,
        step: int = 0,
    ) -> str:
        """Deterministic client_order_id per (lane, date, desk, tranche, role, step) for Alpaca server-side idempotency."""
        ymd = session_date.replace("-", "")
        lane = self._account_lane.lower()
        desk = source_tag[:10].lower()
        tr = tranche_key[:8].lower()
        return f"zdte_{lane}_{ymd}_{desk}_{tr}_{role}s{step}"[:48]

    def _make_client_order_id(self, intent: ExecutionIntentRecord, step: int = 0) -> str:
        role = "o" if intent.action == "OPEN" else "c"
        return self._make_client_order_id_for_role(
            intent.session_date,
            intent.source_tag,
            intent.tranche_key,
            role=role,
            step=step,
        )

    async def _dispatch_intent(
        self,
        intent: ExecutionIntentRecord,
        *,
        order_role: ExecutionOrderRole = "ENTRY",
        retry_round: int = 0,
        close_attempt: int = 0,
        ttl_override_seconds: Optional[float] = None,
    ) -> None:
        now_iso = self._now_iso()
        if intent.action == "OPEN":
            role_code = "o"
        elif retry_round > 0:
            role_code = f"r{retry_round}c"
        elif close_attempt > 0:
            role_code = f"a{close_attempt}c"
        else:
            role_code = "c"
        cid = self._make_client_order_id_for_role(
            intent.session_date,
            intent.source_tag,
            intent.tranche_key,
            role=role_code,
            step=0,
        )

        # SHADOW mode: instant deterministic simulated fill at ThetaData mid (or natural on urgent stop)
        if intent.mode == "SHADOW" or self._config.mode == "SHADOW":
            fill_px = intent.initial_limit_price
            shadow_order = ExecutionOrderRecord(
                client_order_id=cid,
                alpaca_order_id=f"shadow_{cid}",
                account_lane=self._account_lane,
                session_date=intent.session_date,
                tranche_key=intent.tranche_key,
                order_role=order_role,
                intent_id=intent.intent_id,
                structure_id=intent.structure_id,
                env="SHADOW",
                source_tag=intent.source_tag,
                action=intent.action,
                instrument=intent.instrument,
                order_class=intent.order_class,
                order_side=intent.order_side,
                qty=intent.qty,
                legs=intent.legs,
                initial_mid=intent.net_mid,
                natural_price=intent.net_natural,
                current_limit_price=fill_px,
                max_risk_usd=intent.max_risk_usd,
                filled_avg_price=fill_px,
                filled_qty=intent.qty,
                walk_step=0,
                retry_round=retry_round,
                status="FILLED",
                status_detail=f"SHADOW simulated fill @ ${fill_px:.2f} (ThetaData OPRA).",
                created_at=now_iso,
                updated_at=now_iso,
            )
            self._active_orders[cid] = shadow_order
            await self._db.upsert_execution_order(shadow_order)
            filled_intent = intent.model_copy(
                update={"verdict": "SHADOW_FILLED", "verdict_detail": shadow_order.status_detail}
            )
            self._intents_by_id[filled_intent.intent_id] = filled_intent
            await self._db.upsert_execution_intent(filled_intent)
            await self._on_order_filled(shadow_order, filled_intent)
            return

        env: AlpacaEnv = "LIVE" if intent.mode == "LIVE" else "PAPER"
        order_rec = ExecutionOrderRecord(
            client_order_id=cid,
            account_lane=self._account_lane,
            session_date=intent.session_date,
            tranche_key=intent.tranche_key,
            order_role=order_role,
            intent_id=intent.intent_id,
            structure_id=intent.structure_id,
            env=env,
            source_tag=intent.source_tag,
            action=intent.action,
            instrument=intent.instrument,
            order_class=intent.order_class,
            order_side=intent.order_side,
            qty=intent.qty,
            legs=intent.legs,
            initial_mid=intent.net_mid,
            natural_price=intent.net_natural,
            current_limit_price=intent.initial_limit_price,
            max_risk_usd=intent.max_risk_usd,
            walk_step=0,
            retry_round=retry_round,
            status="PENDING_NEW",
            status_detail=f"Submitting {intent.order_class} {intent.order_side} @ ${intent.initial_limit_price:.2f}",
            created_at=now_iso,
            updated_at=now_iso,
        )
        self._active_orders[cid] = order_rec
        await self._db.upsert_execution_order(order_rec)

        order_req = build_alpaca_order_request(
            client_order_id=cid,
            order_class=intent.order_class,
            order_side=intent.order_side,
            qty=intent.qty,
            limit_price=intent.initial_limit_price,
            legs=intent.legs,
        )
        try:
            remote = await self._alpaca.submit_order(env, order_req)
        except Exception as exc:
            failed = order_rec.model_copy(
                update={
                    "status": "REJECTED",
                    "status_detail": str(exc),
                    "updated_at": self._now_iso(),
                }
            )
            self._active_orders[cid] = failed
            await self._db.upsert_execution_order(failed)
            await self._notify(
                f"ALPACA ORDER REJECTED ({env}) • {intent.source_tag}",
                str(exc),
                {"event": "ORDER_REJECTED", "client_order_id": cid},
            )
            return

        aid = str(remote.get("id") or "")
        if aid:
            self._alpaca_id_to_client_id[aid] = cid

        # Fix Bug #1: Re-read latest order state under lock before applying `SUBMITTED` or REST `remote`
        # so an ultra-fast WebSocket `FILLED` update can NEVER be downgraded back to `SUBMITTED`/`ACCEPTED`!
        cur_before_submit = self._active_orders.get(cid, order_rec)
        if cur_before_submit.status not in _TERMINAL_ORDER_STATUSES:
            submitted = cur_before_submit.model_copy(
                update={
                    "alpaca_order_id": aid or cur_before_submit.alpaca_order_id,
                    "status": "SUBMITTED",
                    "status_detail": f"Working on Alpaca {env} @ ${order_rec.current_limit_price:.2f} (step 0)",
                    "updated_at": self._now_iso(),
                }
            )
            self._active_orders[cid] = submitted
            await self._db.upsert_execution_order(submitted)
        elif aid and not cur_before_submit.alpaca_order_id:
            patched_aid = cur_before_submit.model_copy(update={"alpaca_order_id": aid})
            self._active_orders[cid] = patched_aid
            await self._db.upsert_execution_order(patched_aid)

        await self._apply_remote_order_state(self._active_orders[cid], remote, intent=intent)

        legs_txt = " / ".join(
            f"{'+' if lg.side == 'buy' else '-'}{lg.ratio_qty if lg.ratio_qty > 1 else ''}{lg.occ_symbol}"
            for lg in intent.legs
        )
        retry_lbl = f" [Retry #{retry_round}]" if retry_round > 0 else ""
        await self._notify(
            f"ORDER SUBMITTED ({env}) • {intent.source_tag}{retry_lbl}",
            f"{intent.action} {intent.qty}x {intent.instrument} ({intent.order_side}) accepted @ ${order_rec.current_limit_price:.2f} Limit (Nat ${intent.net_natural:.2f})",
            {
                "event": "ORDER_SUBMITTED",
                "env": env,
                "source_tag": intent.source_tag,
                "action": intent.action,
                "alpaca_order_id": aid,
                "client_order_id": cid,
                "legs": legs_txt,
                "limit_price": f"${order_rec.current_limit_price:.2f}",
                "max_risk_usd": f"${intent.max_risk_usd:,.2f}",
            },
        )

        latest = self._active_orders.get(cid)
        if latest is not None and latest.status not in _TERMINAL_ORDER_STATUSES:
            self._spawn_price_walk_if_needed(
                env,
                cid,
                intent,
                ttl_override_seconds=ttl_override_seconds,
            )

    async def _submit_resting_tp_for_structure(
        self,
        struct: ExecutionStructureRecord,
    ) -> None:
        """Auto-place a resting DAY `+200%` (`3.0x` fill) Limit Sell order on Alpaca for `LONG_STRANGLE_ME PRIMARY_1030`."""
        if (
            not self._config.resting_tp_enabled
            or struct.env not in ("PAPER", "LIVE")
            or struct.source_tag != "LONG_STRANGLE_ME"
            or "BONUS" in struct.tranche_key.upper()
            or "1445" in struct.tranche_key.upper()
        ):
            return
        if struct.resting_tp_order_id:
            return

        env: AlpacaEnv = "LIVE" if struct.env == "LIVE" else "PAPER"
        tp_legs, tp_px = build_resting_tp_legs_and_price(struct, tp_multiple=3.0)
        tp_cid = self._make_client_order_id_for_role(
            struct.session_date,
            struct.source_tag,
            struct.tranche_key,
            role="tp",
            step=0,
        )
        now_iso = self._now_iso()
        tp_rec = ExecutionOrderRecord(
            client_order_id=tp_cid,
            account_lane=self._account_lane,
            session_date=struct.session_date,
            tranche_key=struct.tranche_key,
            order_role="RESTING_TP",
            intent_id=f"{struct.structure_id}:RESTING_TP",
            structure_id=struct.structure_id,
            env=env,
            source_tag=struct.source_tag,
            action="CLOSE",
            instrument=struct.instrument,
            order_class=struct.order_class,
            order_side="CREDIT",
            qty=struct.qty,
            legs=tp_legs,
            initial_mid=tp_px,
            natural_price=tp_px,
            current_limit_price=tp_px,
            walk_step=0,
            status="PENDING_NEW",
            status_detail=f"Submitting resting +200% TP Limit Sell @ ${tp_px:.2f}",
            created_at=now_iso,
            updated_at=now_iso,
        )
        self._active_orders[tp_cid] = tp_rec
        await self._db.upsert_execution_order(tp_rec)

        tp_req = build_alpaca_order_request(
            client_order_id=tp_cid,
            order_class=struct.order_class,
            order_side="CREDIT",
            qty=struct.qty,
            limit_price=tp_px,
            legs=tp_legs,
        )
        try:
            remote = await self._alpaca.submit_order(env, tp_req)
        except Exception as exc:
            rej = tp_rec.model_copy(
                update={"status": "REJECTED", "status_detail": f"Resting TP rejected: {exc}", "updated_at": self._now_iso()}
            )
            self._active_orders[tp_cid] = rej
            await self._db.upsert_execution_order(rej)
            logger.warning("Resting +200%% TP order rejected on %s: %s", struct.structure_id, exc)
            return

        tp_aid = str(remote.get("id") or "")
        if tp_aid:
            self._alpaca_id_to_client_id[tp_aid] = tp_cid

        cur_tp = self._active_orders.get(tp_cid, tp_rec)
        if cur_tp.status not in _TERMINAL_ORDER_STATUSES:
            sub_tp = cur_tp.model_copy(
                update={
                    "alpaca_order_id": tp_aid or cur_tp.alpaca_order_id,
                    "status": "SUBMITTED",
                    "status_detail": f"Resting +200% TP working on Alpaca {env} @ ${tp_px:.2f}",
                    "updated_at": self._now_iso(),
                }
            )
            self._active_orders[tp_cid] = sub_tp
            await self._db.upsert_execution_order(sub_tp)

        if struct.structure_id in self._open_structures:
            linked = self._open_structures[struct.structure_id].model_copy(
                update={
                    "resting_tp_order_id": tp_cid,
                    "resting_tp_alpaca_id": tp_aid or None,
                    "resting_tp_price": tp_px,
                }
            )
            self._open_structures[struct.structure_id] = linked
            await self._db.upsert_execution_structure(linked)

        await self._apply_remote_order_state(self._active_orders[tp_cid], remote)

    async def _run_smart_price_walk(
        self,
        env: AlpacaEnv,
        client_order_id: str,
        intent: Optional[ExecutionIntentRecord],
        *,
        ttl_override_seconds: Optional[float] = None,
    ) -> None:
        """Walk limit price 1 Cboe tick every `walk_step_seconds` toward live ThetaData Natural up to `walk_ttl_seconds`."""
        step_sec = max(1.0, float(self._config.walk_step_seconds))
        ttl_sec = max(
            step_sec,
            float(ttl_override_seconds if ttl_override_seconds is not None else self._config.walk_ttl_seconds),
        )
        max_steps = max(1, int(round(ttl_sec / step_sec)))
        cur_cid = client_order_id
        od0 = self._active_orders.get(cur_cid)
        is_mleg = (intent.order_class == "mleg") if intent is not None else (od0.order_class == "mleg" if od0 else True)
        is_urgent = bool(intent.urgent_marketable) if intent is not None else (od0.retry_round > 0 if od0 else False)

        try:
            await self._execute_smart_price_walk_body(
                env=env,
                cur_cid=cur_cid,
                intent=intent,
                step_sec=step_sec,
                ttl_sec=ttl_sec,
                max_steps=max_steps,
                is_mleg=is_mleg,
                is_urgent=is_urgent,
            )
        except asyncio.CancelledError:
            raise
        except Exception as walk_exc:
            logger.exception("Unhandled error in Smart Price Walk (%s): %s", cur_cid, walk_exc)
            od_err = self._active_orders.get(cur_cid) or od0
            struct_id = (od_err.structure_id if od_err else None) or (intent.structure_id if intent else None)
            if struct_id and struct_id in self._open_structures:
                st_cur = self._open_structures[struct_id]
                if st_cur.status == "CLOSING":
                    self._open_structures[struct_id] = st_cur.model_copy(update={"status": "OPEN"})
                    await self._db.upsert_execution_structure(self._open_structures[struct_id])
            await self._notify(
                f"CRITICAL: PRICE WALK ERROR ({env}) • {od_err.source_tag if od_err else 'EXEC'}",
                f"Smart Price Walk aborted on {cur_cid}: {walk_exc}. Verify position on Alpaca.",
                {"event": "CRITICAL_WALK_ERROR", "client_order_id": cur_cid, "structure_id": struct_id or ""},
            )

    async def _execute_smart_price_walk_body(
        self,
        *,
        env: AlpacaEnv,
        cur_cid: str,
        intent: Optional[ExecutionIntentRecord],
        step_sec: float,
        ttl_sec: float,
        max_steps: int,
        is_mleg: bool,
        is_urgent: bool,
    ) -> None:

        for step_idx in range(1, max_steps + 1):
            await asyncio.sleep(step_sec)
            od = self._active_orders.get(cur_cid)
            if od is None or od.status in _TERMINAL_ORDER_STATUSES:
                return

            if od.alpaca_order_id:
                try:
                    remote = await self._alpaca.get_order(env, od.alpaca_order_id)
                    await self._apply_remote_order_state(od, remote, intent=intent)
                    od = self._active_orders.get(cur_cid, od)
                    if od.status in _TERMINAL_ORDER_STATUSES:
                        return
                except Exception as poll_exc:
                    logger.warning(
                        "Price-walk get_order failed (lane=%s cid=%s aid=%s step=%d): %s",
                        self._account_lane,
                        cur_cid,
                        od.alpaca_order_id,
                        step_idx,
                        poll_exc,
                    )

            if step_idx >= max_steps:
                break

            spx_snap = self._get_latest_snapshot("SPX")
            xsp_snap = (await self._get_xsp_snapshot_cached()) if od.instrument == "XSP" else None
            target_snap = xsp_snap if od.instrument == "XSP" else spx_snap
            fresh_legs = [lg.model_copy(update={"bid": 0.0, "ask": 0.0, "mid": 0.0}) for lg in od.legs]
            upd_legs, live_mid, live_nat = price_legs_from_snapshot(
                fresh_legs,
                od.order_side,
                od.instrument,
                target_snap,
                fallback_spx_snapshot=spx_snap,
            )
            if (
                live_mid <= 0.0
                or live_nat <= 0.0
                or any(lg.ask <= 0.0 or lg.ask < lg.bid for lg in upd_legs)
            ):
                logger.warning(
                    "Price-walk step %d skipped on %s: missing/crossed OPRA leg quotes (mid=%.2f nat=%.2f)",
                    step_idx,
                    cur_cid,
                    live_mid,
                    live_nat,
                )
                continue

            tick = cboe_tick_size(od.current_limit_price, od.instrument, is_mleg=is_mleg)
            slip_frac = min(1.0, max(0.0, self._config.max_slippage_pct_of_spread / 100.0))
            extra_ticks = max(2, 2 + od.retry_round)
            # Adaptive spread-aware stepping: traverse Mid -> worst_cap smoothly across remaining walk steps
            # (tight spreads still step gently by 1 Cboe tick; wide 4-leg spreads reach Natural before TTL).
            remaining_steps = max(1, max_steps - step_idx)

            # Mirror the 50% fire-sale collar on CREDIT orders so transient $0.00-bid glitches never dump spreads
            eff_live_nat = live_nat
            credit_collar_floor = 0.0
            if od.order_side == "CREDIT":
                ref_mark = max(
                    float(live_mid or 0.0),
                    float(od.initial_mid or 0.0),
                    float(od.current_limit_price or 0.0),
                )
                has_zero_sell_bid = any(lg.side == "sell" and lg.bid <= 0.0 for lg in upd_legs)
                if ref_mark >= 0.50:
                    credit_collar_floor = max(tick, round(0.50 * ref_mark, 2))
                    if has_zero_sell_bid or eff_live_nat < credit_collar_floor:
                        eff_live_nat = max(eff_live_nat, credit_collar_floor)

            if od.order_side == "DEBIT":
                worst_cap = live_mid + (max(live_mid, live_nat) - live_mid) * slip_frac
                if is_urgent:
                    worst_cap = live_nat + extra_ticks * tick
                remaining_gap = max(0.0, worst_cap - od.current_limit_price)
                step_delta = max(tick, remaining_gap / remaining_steps)
                next_px = min(worst_cap, od.current_limit_price + step_delta)
            else:
                worst_cap = max(tick, live_mid - (live_mid - min(live_mid, eff_live_nat)) * slip_frac)
                if is_urgent:
                    worst_cap = max(tick, eff_live_nat - extra_ticks * tick)
                if credit_collar_floor > 0.0:
                    worst_cap = max(worst_cap, credit_collar_floor)
                remaining_gap = max(0.0, od.current_limit_price - worst_cap)
                step_delta = max(tick, remaining_gap / remaining_steps)
                next_px = max(worst_cap, od.current_limit_price - step_delta)

            next_rounded = round_cboe_tick(
                next_px,
                od.instrument,
                is_mleg=is_mleg,
                order_side=od.order_side,
                favor_fill=True,
            )
            if abs(next_rounded - od.current_limit_price) < 1e-6 or not od.alpaca_order_id:
                continue

            signed_limit = (
                f"{next_rounded:.2f}"
                if (not is_mleg or od.order_side == "DEBIT")
                else f"-{next_rounded:.2f}"
            )
            base_cid_prefix = cur_cid.rsplit("s", 1)[0] if "s" in cur_cid else cur_cid
            walk_cid = f"{base_cid_prefix}s{step_idx}"[:48]
            try:
                rep = await self._alpaca.replace_order_limit(
                    env,
                    od.alpaca_order_id,
                    new_signed_limit_price=signed_limit,
                    client_order_id=walk_cid,
                )
                new_aid = str(rep.get("id") or od.alpaca_order_id)
                new_cid = str(rep.get("client_order_id") or walk_cid or cur_cid)
                latest_od = self._active_orders.get(cur_cid, od)
                if latest_od.status in _TERMINAL_ORDER_STATUSES:
                    return
                walked = latest_od.model_copy(
                    update={
                        "client_order_id": new_cid,
                        "alpaca_order_id": new_aid,
                        "current_limit_price": next_rounded,
                        "natural_price": live_nat,
                        "walk_step": step_idx,
                        "status": "SUBMITTED",
                        "status_detail": f"Walk step {step_idx}: limit -> ${next_rounded:.2f} (Nat ${live_nat:.2f})",
                        "updated_at": self._now_iso(),
                    }
                )
                self._active_orders[new_cid] = walked
                if new_cid != cur_cid:
                    superseded = latest_od.model_copy(update={"status": "REPLACED", "updated_at": self._now_iso()})
                    self._active_orders[cur_cid] = superseded
                    await self._db.upsert_execution_order(superseded)
                    self._walked_order_ids.add(new_cid)
                    cur_cid = new_cid
                self._alpaca_id_to_client_id[new_aid] = cur_cid
                await self._db.upsert_execution_order(walked)
                await self._apply_remote_order_state(walked, rep, intent=intent)
                if self._active_orders[cur_cid].status in _TERMINAL_ORDER_STATUSES:
                    return
            except AlpacaApiError as exc:
                if exc.status_code == 422 and od.alpaca_order_id:
                    replaced_cid = await self._cancel_and_resubmit_walk_step(
                        env=env,
                        cur_cid=cur_cid,
                        od=od,
                        intent=intent,
                        next_rounded=next_rounded,
                        live_nat=live_nat,
                        step_idx=step_idx,
                    )
                    if replaced_cid is None:
                        return
                    cur_cid = replaced_cid
                else:
                    logger.info("Price-walk PATCH skipped on %s (%s)", cur_cid, exc)

        # TTL reached: cancel if still unfilled, and confirm terminal status before marking CANCELED or retrying
        od_final = self._active_orders.get(cur_cid)
        if od_final and od_final.status not in _TERMINAL_ORDER_STATUSES:
            confirmed_terminal = False
            if od_final.alpaca_order_id:
                try:
                    await self._alpaca.cancel_order(env, od_final.alpaca_order_id)
                except Exception as cancel_exc:
                    logger.warning(
                        "Price-walk TTL cancel_order failed (lane=%s cid=%s aid=%s): %s",
                        self._account_lane,
                        cur_cid,
                        od_final.alpaca_order_id,
                        cancel_exc,
                    )
                for poll_i in range(8):
                    if poll_i > 0:
                        await asyncio.sleep(0.5)
                    try:
                        chk_end = await self._alpaca.get_order(env, od_final.alpaca_order_id)
                        await self._apply_remote_order_state(od_final, chk_end, intent=intent)
                        od_final = self._active_orders.get(cur_cid, od_final)
                        if od_final.status == "FILLED":
                            return
                        if od_final.status in _TERMINAL_ORDER_STATUSES:
                            confirmed_terminal = True
                            break
                    except Exception as end_exc:
                        logger.warning(
                            "Price-walk TTL get_order confirm failed (lane=%s cid=%s aid=%s poll=%d): %s",
                            self._account_lane,
                            cur_cid,
                            od_final.alpaca_order_id,
                            poll_i,
                            end_exc,
                        )
            else:
                confirmed_terminal = True

            if not confirmed_terminal:
                struct_id = od_final.structure_id or (intent.structure_id if intent else None)
                pending_od = od_final.model_copy(
                    update={
                        "status": "PENDING_CANCEL",
                        "status_detail": f"Cancel unconfirmed after {ttl_sec:.0f}s TTL; lane halted for manual triage.",
                        "updated_at": self._now_iso(),
                    }
                )
                self._active_orders[cur_cid] = pending_od
                await self._db.upsert_execution_order(pending_od)
                if od_final.action == "CLOSE" and is_urgent:
                    await self._trip_lane_halt(
                        (
                            f"{self._account_lane} urgent CLOSE cancel unconfirmed on {cur_cid} "
                            f"(Alpaca order {od_final.alpaca_order_id}). Lane halted to prevent duplicate order; inspect broker."
                        ),
                        title=f"CRITICAL: UNCONFIRMED CANCEL HALT ({env}) • {od_final.source_tag}",
                        event_code="CRITICAL_CANCEL_UNCONFIRMED",
                        extra={
                            "client_order_id": cur_cid,
                            "alpaca_order_id": od_final.alpaca_order_id or "",
                            "structure_id": struct_id or "",
                        },
                    )
                else:
                    await self._notify(
                        f"CRITICAL: CANCEL UNCONFIRMED ({env}) • {od_final.source_tag}",
                        f"Order {cur_cid} cancel was not confirmed within 4s; refusing to assume CANCELED.",
                        {
                            "event": "CRITICAL_CANCEL_UNCONFIRMED",
                            "client_order_id": cur_cid,
                            "alpaca_order_id": od_final.alpaca_order_id or "",
                            "structure_id": struct_id or "",
                        },
                    )
                return

            cancelled = od_final.model_copy(
                update={
                    "status": od_final.status if od_final.status in _TERMINAL_ORDER_STATUSES else "CANCELED",
                    "status_detail": f"Unfilled after {ttl_sec:.0f}s Smart Walk TTL; auto-cancelled.",
                    "updated_at": self._now_iso(),
                }
            )
            self._active_orders[cur_cid] = cancelled
            await self._db.upsert_execution_order(cancelled)

            # 3-Round Urgent Exit Escalation Loop (Gap #6b) — ONLY when cancel is broker-confirmed!
            struct_id = od_final.structure_id or (intent.structure_id if intent else None)
            if (
                self._running
                and not self._daily_halt_tripped
                and cancelled.status in ("CANCELED", "EXPIRED")
                and od_final.action == "CLOSE"
                and is_urgent
                and struct_id
                and struct_id in self._open_structures
            ):
                max_retries = int(self._config.urgent_exit_max_retries)
                if od_final.retry_round < max_retries:
                    next_round = od_final.retry_round + 1
                    st_cur = self._open_structures[struct_id]
                    base_rsn = (st_cur.exit_reason or "URGENT_EXIT").split("_RETRY_")[0]
                    logger.warning(
                        "Urgent exit %s unfilled on round %d; escalating to retry round %d/%d (+%d ticks past Natural)",
                        struct_id,
                        od_final.retry_round,
                        next_round,
                        max_retries,
                        next_round + 1,
                    )
                    await self.close_structure(
                        struct_id,
                        reason=f"{base_rsn}_RETRY_{next_round}",
                        urgent_marketable=True,
                        extra_ticks_past_natural=next_round,
                        retry_round=next_round,
                    )
                    return

                # Exhausted all urgent exit retry rounds -> revert to OPEN & send CRITICAL alert
                st_exhausted = self._open_structures[struct_id]
                if st_exhausted.status == "CLOSING":
                    self._open_structures[struct_id] = st_exhausted.model_copy(update={"status": "OPEN"})
                    await self._db.upsert_execution_structure(self._open_structures[struct_id])
                await self._notify(
                    f"CRITICAL: UNFILLED URGENT EXIT ({env}) • {od_final.source_tag}",
                    (
                        f"Urgent CLOSE for {struct_id} remained unfilled after {max_retries + 1} walk attempts. "
                        f"Position remains OPEN on Alpaca — intervene or click HALT & FLATTEN ALL."
                    ),
                    {
                        "event": "CRITICAL_UNFILLED_EXIT",
                        "structure_id": struct_id,
                        "client_order_id": cur_cid,
                        "retry_rounds": max_retries,
                    },
                )
                return

            if od_final.action == "CLOSE" and struct_id and struct_id in self._open_structures:
                st = self._open_structures[struct_id]
                if st.status == "CLOSING":
                    self._open_structures[struct_id] = st.model_copy(update={"status": "OPEN"})
                    await self._db.upsert_execution_structure(self._open_structures[struct_id])

            await self._notify(
                f"ORDER TTL EXPIRED ({env}) • {od_final.source_tag}",
                cancelled.status_detail,
                {"event": "ORDER_TTL_EXPIRED", "client_order_id": cur_cid},
            )

    async def _cancel_and_resubmit_walk_step(
        self,
        *,
        env: AlpacaEnv,
        cur_cid: str,
        od: ExecutionOrderRecord,
        intent: Optional[ExecutionIntentRecord],
        next_rounded: float,
        live_nat: float,
        step_idx: int,
    ) -> Optional[str]:
        """422 MLEG replace fallback: verify unfilled, cancel, await cancel ack, and resubmit via alpaca-py."""
        if not od.alpaca_order_id:
            return cur_cid
        try:
            snap_remote = await self._alpaca.get_order(env, od.alpaca_order_id)
            await self._apply_remote_order_state(od, snap_remote, intent=intent)
            cur_state = self._active_orders.get(cur_cid, od)
            if cur_state.status == "FILLED" or cur_state.filled_qty > 0:
                return None
        except Exception:
            pass

        try:
            await self._alpaca.cancel_order(env, od.alpaca_order_id)
        except Exception as c_exc:
            logger.info("422 fallback cancel warning on %s: %s", cur_cid, c_exc)

        confirmed_cancel = False
        for _ in range(4):
            await asyncio.sleep(0.5)
            try:
                chk = await self._alpaca.get_order(env, od.alpaca_order_id)
                await self._apply_remote_order_state(self._active_orders.get(cur_cid, od), chk, intent=intent)
                latest = self._active_orders.get(cur_cid, od)
                if latest.status == "FILLED" or latest.filled_qty > 0:
                    return None
                if latest.status in ("CANCELED", "EXPIRED", "REJECTED"):
                    confirmed_cancel = True
                    break
            except Exception as poll_exc:
                logger.warning(
                    "422 fallback cancel-confirm get_order error (lane=%s cid=%s aid=%s): %s",
                    self._account_lane,
                    cur_cid,
                    od.alpaca_order_id,
                    poll_exc,
                )
                continue

        if not confirmed_cancel:
            return cur_cid

        base_cid_prefix = cur_cid.rsplit("s", 1)[0] if "s" in cur_cid else cur_cid
        new_cid = f"{base_cid_prefix}s{step_idx}"[:48]
        new_req = build_alpaca_order_request(
            client_order_id=new_cid,
            order_class=od.order_class,
            order_side=od.order_side,
            qty=od.qty,
            limit_price=next_rounded,
            legs=od.legs,
        )
        resub: Optional[dict[str, Any]] = None
        last_err: Optional[Exception] = None
        for attempt in range(2):
            try:
                resub = await self._alpaca.submit_order(env, new_req)
                break
            except Exception as sub_exc:
                last_err = sub_exc
                if attempt == 0:
                    # Brief pause for broker margin/leg unlock right after cancel ack
                    await asyncio.sleep(0.5)
                    continue

        if resub is None:
            rej_od = od.model_copy(
                update={
                    "status": "REJECTED",
                    "status_detail": f"422 cancel+resubmit failed: {last_err}",
                    "updated_at": self._now_iso(),
                }
            )
            self._active_orders[cur_cid] = rej_od
            await self._db.upsert_execution_order(rej_od)
            struct_id = od.structure_id or (intent.structure_id if intent else None)
            if od.action == "CLOSE" and struct_id and struct_id in self._open_structures:
                st_cur = self._open_structures[struct_id]
                if st_cur.status == "CLOSING":
                    self._open_structures[struct_id] = st_cur.model_copy(update={"status": "OPEN"})
                    await self._db.upsert_execution_structure(self._open_structures[struct_id])
            await self._notify(
                f"CRITICAL: WALK RESUBMIT FAILED ({env}) • {od.source_tag}",
                f"Original order {cur_cid} was canceled during 422 walk, and resubmit failed ({last_err}).",
                {
                    "event": "CRITICAL_WALK_RESUBMIT_FAILED",
                    "client_order_id": cur_cid,
                    "structure_id": struct_id or "",
                },
            )
            return None
        new_aid = str(resub.get("id") or "")
        if new_aid:
            self._alpaca_id_to_client_id[new_aid] = new_cid

        walked = od.model_copy(
            update={
                "client_order_id": new_cid,
                "alpaca_order_id": new_aid or None,
                "current_limit_price": next_rounded,
                "natural_price": live_nat,
                "walk_step": step_idx,
                "status": "SUBMITTED",
                "status_detail": f"Walk step {step_idx} (cancel+resubmit): limit -> ${next_rounded:.2f}",
                "updated_at": self._now_iso(),
            }
        )
        superseded_od = od.model_copy(update={"status": "REPLACED", "updated_at": self._now_iso()})
        self._active_orders[cur_cid] = superseded_od
        await self._db.upsert_execution_order(superseded_od)
        self._walked_order_ids.add(new_cid)
        if new_cid not in self._active_orders or self._active_orders[new_cid].status not in _TERMINAL_ORDER_STATUSES:
            self._active_orders[new_cid] = walked
            await self._db.upsert_execution_order(walked)
        await self._apply_remote_order_state(self._active_orders[new_cid], resub, intent=intent)
        if self._active_orders[new_cid].status in _TERMINAL_ORDER_STATUSES:
            return None
        return new_cid

    async def handle_alpaca_trade_update(self, env: AlpacaEnv, data: dict[str, Any]) -> None:
        order_obj = data.get("order")
        if not isinstance(order_obj, dict):
            return
        aid = str(order_obj.get("id") or "")
        cid = str(order_obj.get("client_order_id") or "") or self._alpaca_id_to_client_id.get(aid, "")
        od = self._active_orders.get(cid)
        if od is None and aid:
            cid_mapped = self._alpaca_id_to_client_id.get(aid)
            if cid_mapped:
                od = self._active_orders.get(cid_mapped)
        if od is None:
            return
        await self._apply_remote_order_state(
            od,
            order_obj,
            intent=self._intents_by_id.get(od.intent_id),
        )

    async def _apply_remote_order_state(
        self,
        od: ExecutionOrderRecord,
        remote: dict[str, Any],
        *,
        intent: Optional[ExecutionIntentRecord] = None,
    ) -> None:
        fill_to_process: Optional[tuple[ExecutionOrderRecord, Optional[ExecutionIntentRecord]]] = None
        async with self._order_state_lock:
            cur = self._active_orders.get(od.client_order_id, od)
            aid = str(remote.get("id") or cur.alpaca_order_id or "") or None
            if aid:
                self._alpaca_id_to_client_id[aid] = cur.client_order_id

            st_raw = str(remote.get("status") or cur.status).upper()
            was_terminal = cur.status in _TERMINAL_ORDER_STATUSES
            was_filled = (
                cur.status == "FILLED"
                or cur.client_order_id in self._filled_order_tokens
                or (aid is not None and aid in self._filled_order_tokens)
            )

            # Monotonic terminal-status guard: NEVER downgrade a FILLED/CANCELED/REJECTED order back to NEW/ACCEPTED!
            if was_terminal and st_raw not in _TERMINAL_ORDER_STATUSES:
                if aid and not cur.alpaca_order_id:
                    patched = cur.model_copy(update={"alpaca_order_id": aid})
                    self._active_orders[cur.client_order_id] = patched
                    await self._db.upsert_execution_order(patched)
                return

            # Even if `cur.status` was CANCELED, if broker later reports FILLED (cancel lost race), FILLED wins!
            if cur.status in ("CANCELED", "EXPIRED") and st_raw != "FILLED":
                st_effective = cur.status
            elif cur.status == "FILLED":
                st_effective = "FILLED"
            else:
                st_effective = st_raw

            fill_px_raw = remote.get("filled_avg_price")
            fill_px = abs(float(fill_px_raw)) if fill_px_raw not in (None, "") else cur.filled_avg_price
            try:
                filled_qty = int(float(remote.get("filled_qty") or cur.filled_qty))
            except (TypeError, ValueError):
                filled_qty = cur.filled_qty

            updated = cur.model_copy(
                update={
                    "alpaca_order_id": aid,
                    "status": st_effective,
                    "filled_avg_price": round(fill_px, 4) if fill_px is not None else None,
                    "filled_qty": filled_qty,
                    "status_detail": (
                        f"FILLED @ ${abs(fill_px):.2f}"
                        if (st_effective == "FILLED" and fill_px is not None)
                        else f"Alpaca status: {st_effective}"
                    ),
                    "updated_at": self._now_iso(),
                }
            )
            self._active_orders[cur.client_order_id] = updated
            await self._db.upsert_execution_order(updated)

            is_terminal_partial = (
                st_effective in ("CANCELED", "EXPIRED")
                and filled_qty > 0
                and not was_filled
            )
            if (st_effective == "FILLED" and not was_filled) or is_terminal_partial:
                self._filled_order_tokens.add(updated.client_order_id)
                if aid:
                    self._filled_order_tokens.add(aid)
                resolved_intent = intent or self._intents_by_id.get(updated.intent_id)
                fill_to_process = (updated, resolved_intent)

        if fill_to_process is not None:
            await self._on_order_filled(fill_to_process[0], fill_to_process[1])

    async def _on_order_filled(
        self,
        order: ExecutionOrderRecord,
        intent: Optional[ExecutionIntentRecord] = None,
    ) -> None:
        fill_px = order.filled_avg_price if order.filled_avg_price is not None else order.current_limit_price
        now_iso = self._now_iso()
        is_partial = 0 < order.filled_qty < order.qty
        eff_qty = order.filled_qty if is_partial else order.qty

        if order.action == "OPEN":
            tranche_key = (
                (intent.tranche_key if intent is not None else None)
                or order.tranche_key
                or "PRIMARY"
            )
            session_date = (
                (intent.session_date if intent is not None else None)
                or order.session_date
                or self._today_cst()
            )
            sid = f"{self._account_lane}:{session_date}:{order.env}:{order.source_tag}:{tranche_key}"
            # Strict idempotency check: never create a 2nd structure for the same sid or entry_order_id
            if sid in self._open_structures or any(
                s.entry_order_id == order.client_order_id for s in self._open_structures.values()
            ):
                return

            raw_max_risk = (
                intent.max_risk_usd
                if (intent is not None and intent.max_risk_usd > 0)
                else (order.max_risk_usd if order.max_risk_usd > 0 else round(fill_px * 100.0 * order.qty, 2))
            )
            max_risk = (
                round(raw_max_risk * (eff_qty / max(1, order.qty)), 2)
                if is_partial
                else raw_max_risk
            )
            struct = ExecutionStructureRecord(
                structure_id=sid,
                account_lane=self._account_lane,
                session_date=session_date,
                env=order.env,
                source_tag=order.source_tag,
                tranche_key=tranche_key,
                instrument=order.instrument,
                order_class=order.order_class,
                order_side=order.order_side,
                qty=eff_qty,
                legs=order.legs,
                entry_order_id=order.client_order_id,
                entry_price=fill_px,
                current_mark=fill_px,
                max_risk_usd=max_risk,
                failsafe_stop_price=intent.failsafe_stop_price if intent is not None else None,
                failsafe_deadline_utc=intent.failsafe_deadline_utc if intent is not None else None,
                unrealized_pnl_usd=0.0,
                status="OPEN",
                opened_at=now_iso,
            )
            self._open_structures[sid] = struct
            await self._db.upsert_execution_structure(struct)
            title_prefix = "PARTIAL FILL ACTIVE" if is_partial else "ORDER FILLED"
            partial_note = f" (partial {eff_qty}/{order.qty} before {order.status})" if is_partial else ""
            await self._notify(
                f"{title_prefix} ({order.env}) • {order.source_tag}",
                f"OPENED {eff_qty}x {order.instrument} {order.order_side} @ ${fill_px:.2f} (Mid ${order.initial_mid:.2f}){partial_note}",
                {
                    "event": "PARTIAL_FILL_ACTIVE" if is_partial else "ORDER_FILLED",
                    "env": order.env,
                    "source_tag": order.source_tag,
                    "structure_id": sid,
                    "action": "OPEN",
                    "alpaca_order_id": order.alpaca_order_id or "",
                    "client_order_id": order.client_order_id,
                    "fill_price": f"${fill_px:.2f}",
                    "filled_qty": eff_qty,
                    "ordered_qty": order.qty,
                    "walk_step": order.walk_step,
                },
            )
            # Auto-place resting +200% TP limit order on Alpaca for Month-End Primary 10:30 Long Strangle
            await self._submit_resting_tp_for_structure(struct)
            return

        # CLOSE fill (either active EXIT order or exchange-filled RESTING_TP order!)
        sid = order.structure_id or (intent.structure_id if intent else None)
        st = self._open_structures.get(sid) if sid else None
        if st is not None:
            closed_qty = min(eff_qty, st.qty)
            if st.order_side == "DEBIT":
                realized = round((fill_px - st.entry_price) * 100.0 * closed_qty, 2)
            else:
                realized = round((st.entry_price - fill_px) * 100.0 * closed_qty, 2)

            prev_realized = float(st.realized_pnl_usd or 0.0)
            acc_realized = round(prev_realized + realized, 2)

            if closed_qty < st.qty:
                rem_qty = st.qty - closed_qty
                rem_risk = round(st.max_risk_usd * (rem_qty / max(1, st.qty)), 2)
                updated_st = st.model_copy(
                    update={
                        "qty": rem_qty,
                        "max_risk_usd": rem_risk,
                        "status": "OPEN",
                        "current_mark": fill_px,
                        "realized_pnl_usd": acc_realized,
                    }
                )
                self._open_structures[st.structure_id] = updated_st
                await self._db.upsert_execution_structure(updated_st)
                await self._compute_today_pnl(updated_st.session_date)
                await self._notify(
                    f"PARTIAL CLOSE ({order.env}) • {order.source_tag}",
                    f"Closed {closed_qty}/{st.qty}x @ ${fill_px:.2f} (Realized ${realized:+,.2f}); {rem_qty}x remain OPEN.",
                    {
                        "event": "PARTIAL_POSITION_CLOSED",
                        "env": order.env,
                        "source_tag": order.source_tag,
                        "structure_id": st.structure_id,
                        "closed_qty": closed_qty,
                        "remaining_qty": rem_qty,
                        "fill_price": f"${fill_px:.2f}",
                        "realized_pnl": f"${realized:+,.2f}",
                    },
                )
                return

            self._open_structures.pop(sid, None)
            exit_rsn = (
                "TP_+200%_RESTING"
                if order.order_role == "RESTING_TP"
                else (st.exit_reason or "CLOSED")
            )
            closed_st = st.model_copy(
                update={
                    "status": "CLOSED",
                    "resting_tp_order_id": None,
                    "resting_tp_alpaca_id": None,
                    "exit_order_id": order.client_order_id,
                    "exit_reason": exit_rsn,
                    "exit_price": fill_px,
                    "current_mark": fill_px,
                    "unrealized_pnl_usd": 0.0,
                    "realized_pnl_usd": acc_realized,
                    "closed_at": now_iso,
                }
            )
            await self._db.upsert_execution_structure(closed_st)
            await self._compute_today_pnl(closed_st.session_date)
            await self._notify(
                f"POSITION CLOSED ({order.env}) • {order.source_tag}",
                f"CLOSED ({exit_rsn}) @ ${fill_px:.2f} (Entry ${st.entry_price:.2f}) · Realized P&L ${realized:+,.2f}",
                {
                    "event": "POSITION_CLOSED",
                    "env": order.env,
                    "source_tag": order.source_tag,
                    "structure_id": closed_st.structure_id,
                    "exit_reason": exit_rsn,
                    "alpaca_order_id": order.alpaca_order_id or "",
                    "fill_price": f"${fill_px:.2f}",
                    "realized_pnl": f"${realized:+,.2f}",
                },
            )

    async def finalize_cash_settlement_for_date(self, session_date: str, settlement_spot: float) -> int:
        """Settle any remaining OPEN SPXW/XSP structures whose legs expire on `session_date` (never settles 1DTE legs early)."""
        if settlement_spot <= 0:
            return 0
        settled_count = 0
        now_iso = self._now_iso()
        for sid, st in list(self._open_structures.items()):
            if st.status != "OPEN":
                continue
            # Only cash-settle structures where ALL legs expire on `session_date` (protects 1DTE / multi-day positions!)
            leg_exps = {(lg.expiration or st.session_date).strip()[:10] for lg in st.legs}
            if not leg_exps or any(exp != session_date for exp in leg_exps):
                continue
            ref_spot = (settlement_spot / 10.0) if st.instrument == "XSP" else settlement_spot
            net_intrinsic = 0.0
            for lg in st.legs:
                intr = (
                    max(0.0, ref_spot - lg.strike)
                    if lg.right == "C"
                    else max(0.0, lg.strike - ref_spot)
                )
                if lg.side == "buy":
                    net_intrinsic += intr * lg.ratio_qty
                else:
                    net_intrinsic -= intr * lg.ratio_qty

            if st.order_side == "DEBIT":
                settle_px = max(0.0, net_intrinsic)
                realized = round((settle_px - st.entry_price) * 100.0 * st.qty, 2)
            else:
                settle_px = max(0.0, -net_intrinsic)
                realized = round((st.entry_price - settle_px) * 100.0 * st.qty, 2)

            fin = st.model_copy(
                update={
                    "status": "CASH_SETTLED",
                    "resting_tp_order_id": None,
                    "resting_tp_alpaca_id": None,
                    "exit_reason": "15:00_CASH_SETTLEMENT",
                    "exit_price": round(settle_px, 4),
                    "current_mark": round(settle_px, 4),
                    "unrealized_pnl_usd": 0.0,
                    "realized_pnl_usd": realized,
                    "closed_at": now_iso,
                }
            )
            self._open_structures.pop(sid, None)
            await self._db.upsert_execution_structure(fin)
            settled_count += 1
        if settled_count > 0:
            await self._compute_today_pnl(session_date)
        return settled_count

    async def run_premarket_readiness_check(self, *, notify_on_failure: bool = True) -> tuple[bool, str]:
        """Run 08:25 CST pre-market readiness check for armed (`PAPER`/`LIVE`) lane; notify ONLY on failure."""
        now_iso = self._now_iso()
        if self._config.mode not in ("PAPER", "LIVE"):
            self._last_readiness_at = now_iso
            self._last_readiness_ok = True
            self._last_readiness_detail = f"Lane in {self._config.mode} mode (broker check skipped)."
            return True, self._last_readiness_detail

        env: AlpacaEnv = "LIVE" if self._config.mode == "LIVE" else "PAPER"
        issues: list[str] = []

        # 1. ThetaData SPX snapshot check
        spx_snap = self._get_latest_snapshot("SPX")
        if spx_snap is None or spx_snap.spot <= 0:
            issues.append("ThetaData SPX snapshot missing/offline")
        elif not self._settings.mock_mode and spx_snap.timestamp is not None:
            snap_ts = (
                spx_snap.timestamp.replace(tzinfo=timezone.utc)
                if spx_snap.timestamp.tzinfo is None
                else spx_snap.timestamp.astimezone(timezone.utc)
            )
            age_s = (datetime.now(timezone.utc) - snap_ts).total_seconds()
            if age_s > max(60.0, self._config.max_quote_age_seconds * 4.0):
                issues.append(f"ThetaData SPX quote stale ({age_s:.0f}s old)")

        # 2. Alpaca REST & WebSocket & Buying Power check
        known_occ = {
            lg.occ_symbol.upper()
            for st in self._open_structures.values()
            for lg in st.legs
        }
        acct = await self._alpaca.get_account_snapshot(env, known_open_occ_symbols=known_occ)
        if not acct.configured:
            issues.append(f"Alpaca {self._account_lane} {env} API keys unset")
        elif not acct.connected:
            issues.append(f"Alpaca REST auth failed ({acct.error or 'disconnected'})")
        else:
            if acct.status and acct.status.upper() != "ACTIVE":
                issues.append(f"Alpaca account status is {acct.status}")
            if acct.options_approved_level < 3:
                issues.append(f"Options approval Level {acct.options_approved_level} < required Level 3 (mleg)")
            if acct.options_buying_power < 500.0:
                issues.append(f"Low options buying power (${acct.options_buying_power:,.0f})")
            if not acct.ws_connected:
                issues.append("Alpaca TradingStream WebSocket disconnected")
            if acct.orphan_broker_symbols:
                issues.append(f"Unmapped broker positions present ({', '.join(acct.orphan_broker_symbols[:4])})")
            if not self._settings.mock_mode and is_us_trading_day(datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date()):
                root_sym = "SPXW" if self._config.default_instrument == "SPXW" else "XSP"
                today_str = self._today_cst()
                listed = await self._alpaca.get_listed_contracts_map(env, root_sym, today_str)
                if not listed:
                    issues.append(f"No active {root_sym} option contracts returned by Alpaca for {today_str}")

        ok = len(issues) == 0
        detail = (
            f"All pre-market checks green ({self._account_lane} {env} Acct #{acct.account_number or '--'} · L{acct.options_approved_level} · WSS Live)."
            if ok
            else " | ".join(issues)
        )
        self._last_readiness_at = now_iso
        self._last_readiness_ok = ok
        self._last_readiness_detail = detail

        if not ok and notify_on_failure:
            await self._notify(
                f"PRE-MARKET READINESS WARNING ({env})",
                f"{self._account_lane} Challenge lane failed 08:25 CST check: {detail}",
                {"event": "PREMARKET_READINESS_FAILED", "issues": detail},
            )
        return ok, detail

    async def reconcile_intraday_broker_positions(self) -> int:
        """Detect externally closed positions on Alpaca so local state never drifts or submits duplicate CLOSE orders."""
        if self._config.mode not in ("PAPER", "LIVE") or not self._open_structures:
            return 0
        env: AlpacaEnv = "LIVE" if self._config.mode == "LIVE" else "PAPER"
        if not self._alpaca.is_configured(env):
            return 0
        try:
            broker_positions = await self._alpaca.list_positions(env)
        except Exception as exc:
            logger.debug("Intraday broker position reconciliation skipped (%s %s): %s", self._account_lane, env, exc)
            return 0

        broker_syms = {
            str(p.get("symbol") or "").strip().upper()
            for p in broker_positions
            if p.get("symbol") and abs(float(p.get("qty") or 0.0)) > 0.0
        }
        reconciled = 0
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        for sid, st in list(self._open_structures.items()):
            if st.env != env or st.status != "OPEN":
                continue
            # 45s grace period after entry fill for Alpaca /v2/positions eventual consistency
            try:
                opened_dt = datetime.fromisoformat(st.opened_at.replace("Z", "+00:00"))
                if opened_dt.tzinfo is None:
                    opened_dt = opened_dt.replace(tzinfo=timezone.utc)
                if (now_utc - opened_dt).total_seconds() < 45.0:
                    continue
            except Exception:
                pass

            st_syms = {lg.occ_symbol.strip().upper() for lg in st.legs if lg.occ_symbol}
            if not st_syms:
                continue
            present = st_syms & broker_syms
            # Partial-leg (legged-out) broker mismatch -> halt lane & alert operator immediately!
            if 0 < len(present) < len(st_syms):
                missing = sorted(st_syms - broker_syms)
                await self._trip_lane_halt(
                    (
                        f"{self._account_lane} partial-leg drift detected on {sid}: "
                        f"present={sorted(present)} missing={missing}. Lane halted for manual triage."
                    ),
                    title=f"CRITICAL: LEGGED-OUT POSITION DRIFT ({env}) • {st.source_tag}",
                    event_code="CRITICAL_PARTIAL_LEG_DRIFT",
                    extra={"structure_id": sid, "present": sorted(present), "missing": missing},
                )
                continue
            # If ZERO legs of this tracked structure remain open on Alpaca, it was closed externally (e.g. dashboard/risk desk)
            if not present:
                if st.resting_tp_alpaca_id:
                    try:
                        await self._alpaca.cancel_order(env, st.resting_tp_alpaca_id)
                    except Exception as tp_exc:
                        logger.warning(
                            "External close resting TP cancel warning (lane=%s sid=%s aid=%s): %s",
                            self._account_lane,
                            sid,
                            st.resting_tp_alpaca_id,
                            tp_exc,
                        )
                closed_ext = st.model_copy(
                    update={
                        "status": "CLOSED",
                        "resting_tp_order_id": None,
                        "resting_tp_alpaca_id": None,
                        "exit_reason": "EXTERNAL_BROKER_CLOSE",
                        "exit_price": st.current_mark if st.current_mark is not None else st.entry_price,
                        "realized_pnl_usd": st.unrealized_pnl_usd,
                        "unrealized_pnl_usd": 0.0,
                        "closed_at": now_iso,
                    }
                )
                self._open_structures.pop(sid, None)
                await self._db.upsert_execution_structure(closed_ext)
                reconciled += 1
                await self._notify(
                    f"EXTERNAL CLOSE RECONCILED ({env}) • {st.source_tag}",
                    f"Structure {sid} is no longer open on Alpaca; marked CLOSED (EXTERNAL_BROKER_CLOSE).",
                    {"event": "EXTERNAL_BROKER_CLOSE", "structure_id": sid},
                )
        if reconciled > 0:
            await self._compute_today_pnl(self._today_cst())
        return reconciled

    async def _evaluate_execution_failsafes(self, now_utc: Optional[datetime] = None) -> int:
        """Broker-independent safety net for actively managed desks with persisted failsafe stop/deadline.

        Only fires on OPEN structures that explicitly recorded `failsafe_stop_price` or `failsafe_deadline_utc`
        at entry (e.g., GAMMA_FLIP, LONG_OTM, OPENING_BELL_SCALP, VWAP_THETA, LONG_STRANGLE_ME, CONVEX_CALL_1DTE).
        Defined-risk hold-to-15:00-CST spreads have both fields set to None and are left untouched.
        """
        if self._config.mode == "OFF" or not self._open_structures:
            return 0
        now_ref = now_utc or datetime.now(timezone.utc)
        now_iso = now_ref.strftime("%Y-%m-%dT%H:%M:%SZ")
        spx_snap = self._get_latest_snapshot("SPX")
        need_xsp = any(s.instrument == "XSP" for s in self._open_structures.values())
        xsp_snap = (await self._get_xsp_snapshot_cached()) if need_xsp else None

        triggered = 0
        for sid, st in list(self._open_structures.items()):
            if st.status != "OPEN":
                continue
            if st.failsafe_stop_price is None and not st.failsafe_deadline_utc:
                continue

            if st.failsafe_deadline_utc and now_iso >= st.failsafe_deadline_utc:
                try:
                    await self.close_structure(
                        sid,
                        reason="EXEC_FAILSAFE_DEADLINE",
                        urgent_marketable=True,
                    )
                    triggered += 1
                    continue
                except Exception as exc:
                    logger.warning("Execution failsafe deadline close failed (%s): %s", sid, exc)

            if st.failsafe_stop_price is not None and st.failsafe_stop_price > 0.0:
                target_snap = xsp_snap if st.instrument == "XSP" else spx_snap
                if target_snap is None and spx_snap is None:
                    continue
                fresh_legs = [lg.model_copy(update={"bid": 0.0, "ask": 0.0, "mid": 0.0}) for lg in st.legs]
                upd_legs, net_mid, _ = price_legs_from_snapshot(
                    fresh_legs,
                    st.order_side,
                    st.instrument,
                    target_snap,
                    fallback_spx_snapshot=spx_snap,
                )
                if (
                    net_mid <= 0.0
                    or any(lg.ask <= 0.0 or lg.ask < lg.bid for lg in upd_legs)
                    or any(lg.bid <= 0.0 and lg.ask > 0.15 for lg in upd_legs)
                ):
                    continue
                breached = (
                    (st.order_side == "DEBIT" and net_mid <= st.failsafe_stop_price)
                    or (st.order_side == "CREDIT" and net_mid >= st.failsafe_stop_price)
                )
                if breached:
                    try:
                        await self.close_structure(
                            sid,
                            reason="EXEC_FAILSAFE_STOP",
                            urgent_marketable=True,
                        )
                        triggered += 1
                    except Exception as exc:
                        logger.warning("Execution failsafe stop close failed (%s): %s", sid, exc)
        return triggered

    async def _housekeeping_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(5.0)
                now_utc = datetime.now(timezone.utc)
                now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
                now_cst = now_utc.astimezone(CENTRAL_TZ)
                today_str = now_cst.strftime("%Y-%m-%d")

                # 0. Auto-clear daily circuit breaker & prune prior-day terminal RAM caches on date rollover
                if self._clear_expired_daily_halt_if_needed(today_str):
                    await self._persist_halt_state()
                self._prune_stale_memory_caches(today_str)

                # 0b. Broker-independent failsafe stop/deadline evaluation for actively managed desks
                if self._open_structures:
                    await self._evaluate_execution_failsafes(now_utc)

                # 1. Expire stale 1-click approvals past 60s TTL
                for iid, pend in list(self._pending_approvals.items()):
                    if pend.expires_at and pend.expires_at < now_iso:
                        self._pending_approvals.pop(iid, None)
                        exp = pend.model_copy(
                            update={
                                "verdict": "EXPIRED_APPROVAL",
                                "verdict_detail": "Auto-expired after approval TTL.",
                            }
                        )
                        self._intents_by_id[exp.intent_id] = exp
                        await self._db.upsert_execution_intent(exp)

                # 1b. Every 30s, reconcile open local structures against live Alpaca broker positions
                now_mono = time.monotonic()
                if (
                    not self._settings.mock_mode
                    and self._config.mode in ("PAPER", "LIVE")
                    and self._open_structures
                    and (now_mono - self._last_intraday_reconcile_mono) >= 30.0
                ):
                    self._last_intraday_reconcile_mono = now_mono
                    await self.reconcile_intraday_broker_positions()

                # 2. 08:25 CST failure-only pre-market readiness check on US trading days
                if (
                    not self._settings.mock_mode
                    and self._last_readiness_date != today_str
                    and now_cst.hour == 8
                    and 25 <= now_cst.minute <= 29
                    and is_us_trading_day(now_cst.date())
                ):
                    self._last_readiness_date = today_str
                    await self.run_premarket_readiness_check(notify_on_failure=True)

                # 3. Auto cash-settle expiring 0DTE index structures (12:01 CST on NYSE half-days, 15:01 CST normal days)
                settle_hour = 12 if is_us_half_day(now_cst.date()) else 15
                if (
                    not self._settings.mock_mode
                    and (now_cst.hour > settle_hour or (now_cst.hour == settle_hour and now_cst.minute >= 1))
                    and self._open_structures
                ):
                    spx_snap = self._get_latest_snapshot("SPX")
                    if spx_snap is not None and spx_snap.spot > 0:
                        await self.finalize_cash_settlement_for_date(today_str, spx_snap.spot)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Execution (%s) housekeeping tick warning: %s", self._account_lane, exc)

    async def get_status(self) -> ExecutionStatusResponse:
        today = self._today_cst()
        realized, unrealized, total = await self._compute_today_pnl(today)
        cum_pnl, ch_equity, max_dep_cap, cur_dep_risk, rem_dep_cap = await self._compute_challenge_ledger_metrics()

        active_acct: Optional[AlpacaAccountSnapshot] = None
        known_occ = {
            lg.occ_symbol.upper()
            for st in self._open_structures.values()
            for lg in st.legs
        }
        if self._config.mode in ("PAPER", "LIVE"):
            active_acct = await self._alpaca.get_account_snapshot(
                self._config.mode,  # type: ignore[arg-type]
                known_open_occ_symbols=known_occ,
            )
        elif self._alpaca.is_configured("PAPER"):
            active_acct = await self._alpaca.get_account_snapshot(
                "PAPER",
                known_open_occ_symbols=known_occ,
            )

        recent_orders = await self._db.list_execution_orders(
            limit=50,
            account_lane=self._account_lane,
        )
        recent_intents = await self._db.list_execution_intents(
            limit=50,
            account_lane=self._account_lane,
        )

        return ExecutionStatusResponse(
            account_lane=self._account_lane,
            config=self._config,
            paper_configured=self._alpaca.is_configured("PAPER"),
            live_configured=self._alpaca.is_configured("LIVE"),
            active_account=active_acct,
            daily_halt_tripped=self._daily_halt_tripped,
            daily_halt_reason=self._daily_halt_reason,
            session_date=today,
            today_realized_pnl_usd=realized,
            today_unrealized_pnl_usd=unrealized,
            today_total_pnl_usd=total,
            challenge_starting_capital_usd=self._config.starting_capital_usd,
            challenge_cumulative_pnl_usd=cum_pnl,
            challenge_equity_usd=ch_equity,
            max_deployed_cap_usd=max_dep_cap,
            current_deployed_risk_usd=cur_dep_risk,
            remaining_deployed_cap_usd=rem_dep_cap,
            last_readiness_check_at=self._last_readiness_at,
            last_readiness_ok=self._last_readiness_ok,
            last_readiness_detail=self._last_readiness_detail,
            open_structures=sorted(
                self._open_structures.values(),
                key=lambda s: s.opened_at,
                reverse=True,
            ),
            pending_approvals=sorted(
                self._pending_approvals.values(),
                key=lambda p: p.created_at,
                reverse=True,
            ),
            recent_orders=recent_orders,
            recent_intents=recent_intents,
            available_desks=build_available_desk_rules(self._config),
        )

    async def _notify(self, title: str, body: str, data: dict[str, Any]) -> None:
        if self._push_notify is not None:
            payload = dict(data)
            payload.setdefault("env", self._config.mode)
            payload.setdefault("account_lane", self._account_lane)
            payload["send_email"] = bool(self._config.email_notifications_enabled)
            try:
                await self._push_notify(title, body, payload)
            except Exception as exc:
                logger.debug("Execution (%s) push/email notify warning: %s", self._account_lane, exc)


class AlpacaMultiAccountManager:
    """Simultaneous Dual-Account (`5K` Challenge + `3K` Challenge) Execution Supervisor."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        *,
        get_latest_snapshot: SnapshotProvider,
        fetch_xsp_snapshot: Optional[OnDemandXspFetcher] = None,
        push_notify: Optional[PushNotifyCallback] = None,
        alpaca_clients: Optional[dict[ExecutionAccountLane, AlpacaTradingClient]] = None,
    ) -> None:
        clients = alpaca_clients or {}
        self._settings = settings
        self._lanes: dict[ExecutionAccountLane, AlpacaExecutionEngine] = {
            "5K": AlpacaExecutionEngine(
                settings=settings,
                db=db,
                account_lane="5K",
                get_latest_snapshot=get_latest_snapshot,
                fetch_xsp_snapshot=fetch_xsp_snapshot,
                push_notify=push_notify,
                alpaca_client=clients.get("5K"),
            ),
            "3K": AlpacaExecutionEngine(
                settings=settings,
                db=db,
                account_lane="3K",
                get_latest_snapshot=get_latest_snapshot,
                fetch_xsp_snapshot=fetch_xsp_snapshot,
                push_notify=push_notify,
                alpaca_client=clients.get("3K"),
            ),
        }

    def lane(self, account_lane: Optional[str] = None) -> AlpacaExecutionEngine:
        norm = str(account_lane or "5K").strip().upper()
        return self._lanes["3K"] if norm == "3K" else self._lanes["5K"]

    def _validate_distinct_lane_credentials(self, env: AlpacaEnv) -> None:
        """Fail closed if 5K and 3K lanes share the exact same Alpaca API key for the same environment."""
        if self._settings.mock_mode:
            return
        if self._settings.alpaca_lane_configured("5K", env) and self._settings.alpaca_lane_configured("3K", env):
            _, k5, _ = self._settings.alpaca_credentials_for("5K", env)
            _, k3, _ = self._settings.alpaca_credentials_for("3K", env)
            if k5.strip() and k3.strip() and k5.strip() == k3.strip():
                raise ValueError(
                    f"Alpaca {env} credentials for 5K and 3K lanes share the same API key. "
                    f"Configure distinct Alpaca accounts/keys for 5K and 3K to prevent position collisions."
                )

    async def start(self) -> None:
        for env_name in ("PAPER", "LIVE"):
            self._validate_distinct_lane_credentials(env_name)  # type: ignore[arg-type]
        await asyncio.gather(*(eng.start() for eng in self._lanes.values()))

    async def stop(self) -> None:
        await asyncio.gather(*(eng.stop() for eng in self._lanes.values()))

    async def on_alert_event(
        self,
        event: AlertEvent,
    ) -> dict[ExecutionAccountLane, Optional[ExecutionIntentRecord]]:
        """Fan out incoming live AlertEvent concurrently to both `5K` and `3K` Challenge lanes."""
        res_5k, res_3k = await asyncio.gather(
            self._lanes["5K"].on_alert_event(event),
            self._lanes["3K"].on_alert_event(event),
        )
        return {"5K": res_5k, "3K": res_3k}

    async def get_multi_status(self) -> ExecutionMultiStatusResponse:
        st_5k, st_3k = await asyncio.gather(
            self._lanes["5K"].get_status(),
            self._lanes["3K"].get_status(),
        )
        return ExecutionMultiStatusResponse(lanes={"5K": st_5k, "3K": st_3k})

    async def get_status(self, account_lane: Optional[str] = None) -> ExecutionStatusResponse:
        return await self.lane(account_lane).get_status()

    async def update_config(
        self,
        upd: ExecutionConfigUpdate,
        account_lane: Optional[str] = None,
    ) -> ExecutionConfig:
        if upd.mode in ("PAPER", "LIVE"):
            self._validate_distinct_lane_credentials(upd.mode)  # type: ignore[arg-type]
        return await self.lane(account_lane).update_config(upd)

    async def approve_intent(
        self,
        intent_id: str,
        account_lane: Optional[str] = None,
    ) -> ExecutionIntentRecord:
        inferred = "3K" if intent_id.upper().startswith("3K:") else (account_lane or "5K")
        return await self.lane(inferred).approve_intent(intent_id)

    async def reject_intent(
        self,
        intent_id: str,
        account_lane: Optional[str] = None,
    ) -> ExecutionIntentRecord:
        inferred = "3K" if intent_id.upper().startswith("3K:") else (account_lane or "5K")
        return await self.lane(inferred).reject_intent(intent_id)

    async def close_structure(
        self,
        structure_id: str,
        *,
        reason: str = "MANUAL_CLOSE",
        urgent_marketable: bool = True,
        account_lane: Optional[str] = None,
    ) -> Optional[ExecutionIntentRecord]:
        inferred = "3K" if structure_id.upper().startswith("3K:") else (account_lane or "5K")
        return await self.lane(inferred).close_structure(
            structure_id,
            reason=reason,
            urgent_marketable=urgent_marketable,
        )

    async def flatten_all(
        self,
        account_lane: Optional[str] = None,
    ) -> ExecutionFlattenResponse:
        """Flatten a single lane (`5K` or `3K`), or flatten BOTH lanes simultaneously when `account_lane` is None/`ALL`."""
        norm = str(account_lane or "").strip().upper()
        if norm in ("5K", "3K"):
            return await self.lane(norm).flatten_all()
        r5, r3 = await asyncio.gather(
            self._lanes["5K"].flatten_all(),
            self._lanes["3K"].flatten_all(),
        )
        return ExecutionFlattenResponse(
            ok=r5.ok and r3.ok,
            account_lane=None,
            mode_after="OFF",
            cancelled_orders=r5.cancelled_orders + r3.cancelled_orders,
            closed_positions=r5.closed_positions + r3.closed_positions,
            detail=f"{r5.detail} | {r3.detail}",
        )

    def reset_circuit_breaker(self, account_lane: Optional[str] = None) -> None:
        norm = str(account_lane or "").strip().upper()
        if norm in ("5K", "3K"):
            self.lane(norm).reset_circuit_breaker()
        else:
            for eng in self._lanes.values():
                eng.reset_circuit_breaker()

    async def reset_challenge_ledger(
        self,
        account_lane: Optional[str] = None,
    ) -> ExecutionConfig:
        return await self.lane(account_lane).reset_challenge_ledger()

    async def finalize_cash_settlement_for_date(self, session_date: str, settlement_spot: float) -> int:
        c5, c3 = await asyncio.gather(
            self._lanes["5K"].finalize_cash_settlement_for_date(session_date, settlement_spot),
            self._lanes["3K"].finalize_cash_settlement_for_date(session_date, settlement_spot),
        )
        return c5 + c3
