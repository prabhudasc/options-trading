"""In-process async Alpaca Execution Engine: Smart Mid-Walk, Approvals, MTM & Crash Recovery."""

from __future__ import annotations

import asyncio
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
    extract_alert_tranche_key,
    price_legs_from_snapshot,
    resolve_desk_settings,
)
from app.execution.risk_gate import evaluate_pre_trade_risk
from app.models import (
    AlertEvent,
    AlpacaAccountSnapshot,
    ExecutionConfig,
    ExecutionConfigUpdate,
    ExecutionFlattenResponse,
    ExecutionInstrument,
    ExecutionIntentRecord,
    ExecutionOrderRecord,
    ExecutionStatusResponse,
    ExecutionStructureRecord,
    RawMarketSnapshot,
)

logger = logging.getLogger(__name__)
CENTRAL_TZ = ZoneInfo("America/Chicago")
EXEC_CONFIG_SETTING_KEY = "alpaca_execution_config_v1"

SnapshotProvider = Callable[[str], Optional[RawMarketSnapshot]]
OnDemandXspFetcher = Callable[[], Awaitable[Optional[RawMarketSnapshot]]]
PushNotifyCallback = Callable[[str, str, dict[str, Any]], Awaitable[None]]


class AlpacaExecutionEngine:
    """Decoupled ThetaData-Signal -> Alpaca-Execution Supervisor."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        *,
        get_latest_snapshot: SnapshotProvider,
        fetch_xsp_snapshot: Optional[OnDemandXspFetcher] = None,
        push_notify: Optional[PushNotifyCallback] = None,
        alpaca_client: Optional[AlpacaTradingClient] = None,
    ) -> None:
        self._settings = settings
        self._db = db
        self._get_latest_snapshot = get_latest_snapshot
        self._fetch_xsp_snapshot = fetch_xsp_snapshot
        self._push_notify = push_notify
        self._alpaca = alpaca_client or AlpacaTradingClient(
            settings,
            on_trade_update=self.handle_alpaca_trade_update,
        )

        self._config = ExecutionConfig()
        self._daily_halt_tripped = False
        self._daily_halt_reason: Optional[str] = None
        self._daily_halt_date: str = ""

        self._pending_approvals: dict[str, ExecutionIntentRecord] = {}
        self._active_orders: dict[str, ExecutionOrderRecord] = {}
        self._alpaca_id_to_client_id: dict[str, str] = {}
        self._open_structures: dict[str, ExecutionStructureRecord] = {}
        self._processed_open_intents: set[str] = set()

        self._cached_xsp_snap: Optional[RawMarketSnapshot] = None
        self._cached_xsp_mono: float = 0.0
        self._walk_tasks: set[asyncio.Task[None]] = set()
        self._bg_task: Optional[asyncio.Task[None]] = None
        self._running = False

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

    async def start(self) -> None:
        self._running = True
        await self._load_persisted_state()
        await self._alpaca.start()
        await self.reconcile_on_startup()
        self._bg_task = asyncio.create_task(self._housekeeping_loop(), name="alpaca-exec-housekeeping")

    async def stop(self) -> None:
        self._running = False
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
            except Exception:
                pass
        self._walk_tasks.clear()
        await self._alpaca.stop()

    async def _load_persisted_state(self) -> None:
        raw_cfg = await self._db.get_app_setting(EXEC_CONFIG_SETTING_KEY)
        if raw_cfg:
            try:
                self._config = ExecutionConfig.model_validate_json(raw_cfg)
            except Exception as exc:
                logger.warning("Failed to parse persisted Alpaca ExecutionConfig: %s", exc)

        today = self._today_cst()
        open_structs = await self._db.list_execution_structures(only_open=True, limit=100)
        for st in open_structs:
            self._open_structures[st.structure_id] = st
            self._processed_open_intents.add(
                f"{st.session_date}:{st.source_tag}:{st.tranche_key}:OPEN"
            )

        intents = await self._db.list_execution_intents(limit=120)
        for it in intents:
            if (
                it.session_date == today
                and it.action == "OPEN"
                and it.verdict in ("PASSED", "SHADOW_FILLED", "SUBMITTED", "PENDING_APPROVAL")
            ):
                self._processed_open_intents.add(it.intent_id)
            if it.verdict == "PENDING_APPROVAL" and it.expires_at:
                if it.expires_at > self._now_iso():
                    self._pending_approvals[it.intent_id] = it

        orders = await self._db.list_execution_orders(limit=80)
        for od in orders:
            self._active_orders[od.client_order_id] = od
            if od.alpaca_order_id:
                self._alpaca_id_to_client_id[od.alpaca_order_id] = od.client_order_id

    async def update_config(self, upd: ExecutionConfigUpdate) -> ExecutionConfig:
        patch = upd.model_dump(exclude_unset=True)
        # Apply preset desk list automatically when preset changes unless custom enabled_desks also passed
        if "preset" in patch and "enabled_desks" not in patch:
            if patch["preset"] == "FIVE_K_CHALLENGE":
                patch["enabled_desks"] = list(FIVE_K_PRESET_DESKS)
            elif patch["preset"] == "THREE_K_CHALLENGE":
                patch["enabled_desks"] = list(THREE_K_PRESET_DESKS)

        now_iso = self._now_iso()
        patch["updated_at"] = now_iso
        merged = ExecutionConfig.model_validate({**self._config.model_dump(), **patch})

        # Validate credentials exist before allowing LIVE or PAPER arming
        if merged.mode == "PAPER" and not self._alpaca.is_configured("PAPER"):
            raise ValueError("Cannot switch to PAPER mode: ALPACA_PAPER_API_KEY / SECRET_KEY missing in backend/.env.")
        if merged.mode == "LIVE" and not self._alpaca.is_configured("LIVE"):
            raise ValueError("Cannot switch to LIVE mode: ALPACA_LIVE_API_KEY / SECRET_KEY missing in backend/.env.")

        self._config = merged
        await self._db.set_app_setting(EXEC_CONFIG_SETTING_KEY, self._config.model_dump_json(), now_iso)
        return self._config

    def reset_circuit_breaker(self) -> None:
        self._daily_halt_tripped = False
        self._daily_halt_reason = None

    async def reconcile_on_startup(self) -> None:
        """Passive crash-recovery: sync open `zdte_*` orders & positions from Alpaca without force-closing."""
        for env_name in ("PAPER", "LIVE"):
            env: AlpacaEnv = env_name  # type: ignore[assignment]
            if not self._alpaca.is_configured(env):
                continue
            try:
                open_orders = await self._alpaca.list_open_orders(env)
                open_ids = set()
                for bo in open_orders:
                    cid = str(bo.get("client_order_id") or "")
                    aid = str(bo.get("id") or "")
                    if aid and cid.startswith("zdte_"):
                        open_ids.add(cid)
                        self._alpaca_id_to_client_id[aid] = cid
                # Reconcile any active orders that filled while backend was restarting
                for cid, od in list(self._active_orders.items()):
                    if od.env != env or od.status in ("FILLED", "CANCELED", "EXPIRED", "REJECTED"):
                        continue
                    if od.alpaca_order_id and cid not in open_ids:
                        try:
                            remote = await self._alpaca.get_order(env, od.alpaca_order_id)
                            await self._apply_remote_order_state(od, remote)
                        except Exception:
                            pass
                logger.info(
                    "Alpaca %s startup reconciliation complete (%d open zdte orders, %d tracked structures)",
                    env,
                    len(open_ids),
                    len(self._open_structures),
                )
            except Exception as exc:
                logger.warning("Alpaca %s startup reconciliation skipped: %s", env, exc)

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

    async def _compute_today_pnl(self, session_date: str) -> tuple[float, float, float]:
        await self._refresh_open_structures_mtm()
        structs = await self._db.list_execution_structures(session_date=session_date, limit=100)
        # Merge live in-memory open structures so MTM is up-to-date
        by_id = {s.structure_id: s for s in structs}
        for sid, live_s in self._open_structures.items():
            if live_s.session_date == session_date:
                by_id[sid] = live_s

        active_env = self._config.mode if self._config.mode in ("SHADOW", "PAPER", "LIVE") else None
        realized = 0.0
        unrealized = 0.0
        for s in by_id.values():
            if active_env and s.env != active_env:
                continue
            if s.status in ("CLOSED", "CASH_SETTLED") and s.realized_pnl_usd is not None:
                realized += s.realized_pnl_usd
            elif s.status in ("OPEN", "CLOSING"):
                unrealized += s.unrealized_pnl_usd
        total = round(realized + unrealized, 2)
        if (
            self._config.mode != "OFF"
            and total <= -abs(self._config.max_daily_loss_usd)
            and not self._daily_halt_tripped
        ):
            self._daily_halt_tripped = True
            self._daily_halt_date = session_date
            self._daily_halt_reason = (
                f"Daily P&L (${total:+,.0f}) hit -${abs(self._config.max_daily_loss_usd):,.0f} circuit breaker."
            )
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
            _, net_mid, _ = price_legs_from_snapshot(
                st.legs,
                st.order_side,
                st.instrument,
                target_snap,
                fallback_spx_snapshot=spx_snap,
            )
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
        if self._config.mode == "OFF":
            return None

        d = event.details or {}
        tag = str(d.get("source_tag") or "").strip().upper()
        if not tag or tag.startswith("TEST_"):
            return None

        today = self._today_cst()
        if self._daily_halt_tripped and self._daily_halt_date and self._daily_halt_date != today:
            self.reset_circuit_breaker()

        if event.event_type == "NEW_TICKET":
            return await self._handle_entry_alert(event, tag)
        if event.event_type in ("EXIT_TAKE_PROFIT", "EXIT_STOP_LOSS", "MANUAL_CLOSE"):
            return await self._handle_exit_alert(event, tag)
        return None

    async def _handle_entry_alert(
        self,
        event: AlertEvent,
        source_tag: str,
    ) -> Optional[ExecutionIntentRecord]:
        enabled, inst, qty, req_approval = resolve_desk_settings(self._config, source_tag)
        if not enabled:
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
        )

        if not verdict.passed:
            rejected = intent.model_copy(
                update={"verdict": verdict.code, "verdict_detail": verdict.detail}
            )
            await self._db.upsert_execution_intent(rejected)
            await self._notify(
                f"EXEC BLOCKED • {source_tag}",
                f"{verdict.code}: {verdict.detail}",
                {"event": "ORDER_BLOCKED", "intent_id": rejected.intent_id, "code": verdict.code},
            )
            return rejected

        self._processed_open_intents.add(intent.intent_id)

        if req_approval and self._config.mode in ("PAPER", "LIVE"):
            pending = intent.model_copy(
                update={
                    "verdict": "PENDING_APPROVAL",
                    "verdict_detail": f"Awaiting 1-click approval ({self._config.approval_ttl_seconds}s TTL).",
                }
            )
            self._pending_approvals[pending.intent_id] = pending
            await self._db.upsert_execution_intent(pending)
            await self._notify(
                f"APPROVAL NEEDED ({self._config.mode}) • {source_tag}",
                f"{pending.headline} | {pending.instrument} Mid ${pending.net_mid:.2f} · Risk ${pending.max_risk_usd:,.0f}",
                {"event": "APPROVAL_NEEDED", "intent_id": pending.intent_id},
            )
            return pending

        approved = intent.model_copy(update={"verdict": "PASSED", "verdict_detail": verdict.detail})
        await self._db.upsert_execution_intent(approved)
        await self._dispatch_intent(approved)
        return approved

    async def _handle_exit_alert(
        self,
        event: AlertEvent,
        source_tag: str,
    ) -> Optional[ExecutionIntentRecord]:
        tranche_key = extract_alert_tranche_key(event)
        session_date = str((event.details or {}).get("session_date") or self._today_cst()).strip()[:10]
        # Match open structure for (session_date, source_tag, tranche_key) or fallback (session_date, source_tag)
        candidates = [
            s
            for s in self._open_structures.values()
            if s.status == "OPEN" and s.session_date == session_date and s.source_tag == source_tag
        ]
        if not candidates:
            return None
        exact = [s for s in candidates if s.tranche_key == tranche_key]
        target = exact[0] if exact else candidates[0]

        urgent = event.event_type == "EXIT_STOP_LOSS"
        reason = str((event.details or {}).get("exit_reason") or event.event_type)
        return await self.close_structure(target.structure_id, reason=reason, urgent_marketable=urgent)

    async def approve_intent(self, intent_id: str) -> ExecutionIntentRecord:
        pending = self._pending_approvals.pop(intent_id, None)
        if pending is None:
            raise ValueError(f"Approval ticket {intent_id} not found or already handled.")
        if pending.expires_at and pending.expires_at < self._now_iso():
            expired = pending.model_copy(
                update={"verdict": "EXPIRED_APPROVAL", "verdict_detail": "60s approval window expired."}
            )
            await self._db.upsert_execution_intent(expired)
            raise ValueError("Approval window expired (60s TTL); stale signal discarded for safety.")

        # Re-price live off current ThetaData OPRA snapshot at click-time!
        spx_snap = self._get_latest_snapshot("SPX")
        xsp_snap = (await self._get_xsp_snapshot_cached()) if pending.instrument == "XSP" else None
        target_snap = xsp_snap if pending.instrument == "XSP" else spx_snap
        priced_legs, net_mid, net_nat = price_legs_from_snapshot(
            pending.legs,
            pending.order_side,
            pending.instrument,
            target_snap,
            fallback_spx_snapshot=spx_snap,
        )
        from app.execution.intent_builder import compute_structure_max_risk_usd

        _, fresh_risk = compute_structure_max_risk_usd(
            priced_legs, pending.order_side, pending.qty, net_mid, net_nat
        )
        if fresh_risk > self._config.max_risk_per_trade_usd:
            blocked = pending.model_copy(
                update={
                    "legs": priced_legs,
                    "net_mid": net_mid,
                    "net_natural": net_nat,
                    "max_risk_usd": fresh_risk,
                    "verdict": "BLOCKED_REPRICE_RISK",
                    "verdict_detail": f"Live re-priced risk ${fresh_risk:,.0f} exceeds ${self._config.max_risk_per_trade_usd:,.0f} cap.",
                }
            )
            await self._db.upsert_execution_intent(blocked)
            raise ValueError(blocked.verdict_detail)

        refreshed = pending.model_copy(
            update={
                "legs": priced_legs,
                "net_mid": net_mid,
                "net_natural": net_nat,
                "initial_limit_price": net_mid,
                "max_risk_usd": fresh_risk,
                "verdict": "APPROVED",
                "verdict_detail": f"Approved & re-priced live @ ${net_mid:.2f} Mid.",
            }
        )
        await self._db.upsert_execution_intent(refreshed)
        await self._dispatch_intent(refreshed)
        return refreshed

    async def reject_intent(self, intent_id: str) -> ExecutionIntentRecord:
        pending = self._pending_approvals.pop(intent_id, None)
        if pending is None:
            raise ValueError(f"Approval ticket {intent_id} not found.")
        rejected = pending.model_copy(
            update={"verdict": "REJECTED_BY_USER", "verdict_detail": "Dismissed manually in UI."}
        )
        await self._db.upsert_execution_intent(rejected)
        return rejected

    async def close_structure(
        self,
        structure_id: str,
        *,
        reason: str = "MANUAL_CLOSE",
        urgent_marketable: bool = True,
    ) -> ExecutionIntentRecord:
        st = self._open_structures.get(structure_id)
        if st is None or st.status not in ("OPEN", "CLOSING"):
            raise ValueError(f"Open structure {structure_id} not found.")

        spx_snap = self._get_latest_snapshot("SPX")
        xsp_snap = (await self._get_xsp_snapshot_cached()) if st.instrument == "XSP" else None
        close_intent = build_close_intent_for_structure(
            st,
            self._config,
            reason=reason,
            urgent_marketable=urgent_marketable,
            spx_snapshot=spx_snap,
            xsp_snapshot=xsp_snap,
        )
        approved = close_intent.model_copy(
            update={"verdict": "PASSED", "verdict_detail": f"Closing structure ({reason})."}
        )
        self._open_structures[structure_id] = st.model_copy(
            update={"status": "CLOSING", "exit_reason": reason}
        )
        await self._db.upsert_execution_structure(self._open_structures[structure_id])
        await self._db.upsert_execution_intent(approved)
        await self._dispatch_intent(approved)
        return approved

    async def flatten_all(self) -> ExecutionFlattenResponse:
        """Emergency Halt & Flatten All: disarm to OFF, cancel working orders, close open positions."""
        prev_mode = self._config.mode
        now_iso = self._now_iso()
        self._config = self._config.model_copy(update={"mode": "OFF", "updated_at": now_iso})
        await self._db.set_app_setting(EXEC_CONFIG_SETTING_KEY, self._config.model_dump_json(), now_iso)

        for t in list(self._walk_tasks):
            t.cancel()
        self._pending_approvals.clear()

        cancelled = 0
        closed = 0
        target_env: Optional[AlpacaEnv] = (
            prev_mode if prev_mode in ("PAPER", "LIVE") else (
                "PAPER" if self._alpaca.is_configured("PAPER") else None
            )  # type: ignore[assignment]
        )

        if target_env is not None and self._alpaca.is_configured(target_env):
            try:
                c_res = await self._alpaca.cancel_all_orders(target_env)
                cancelled = len(c_res)
            except Exception as exc:
                logger.warning("Flatten cancel_all_orders warning: %s", exc)
            try:
                p_res = await self._alpaca.close_all_positions(target_env, cancel_orders=True)
                closed = len(p_res)
            except Exception as exc:
                logger.warning("Flatten close_all_positions warning: %s", exc)

        # Mark all open in-memory structures CLOSED in SHADOW or emergency flatten
        for sid, st in list(self._open_structures.items()):
            if st.status in ("OPEN", "CLOSING"):
                fin = st.model_copy(
                    update={
                        "status": "CLOSED",
                        "exit_reason": "EMERGENCY_FLATTEN_ALL",
                        "exit_price": st.current_mark if st.current_mark is not None else st.entry_price,
                        "realized_pnl_usd": st.unrealized_pnl_usd,
                        "closed_at": now_iso,
                    }
                )
                self._open_structures.pop(sid, None)
                await self._db.upsert_execution_structure(fin)
                if target_env is None:
                    closed += 1

        detail = (
            f"Execution disarmed ({prev_mode} -> OFF). Cancelled {cancelled} working orders; "
            f"flattened {closed} open positions."
        )
        await self._notify(
            "EMERGENCY HALT & FLATTEN ALL",
            detail,
            {"event": "FLATTEN_ALL", "cancelled": cancelled, "closed": closed},
        )
        return ExecutionFlattenResponse(
            ok=True,
            mode_after="OFF",
            cancelled_orders=cancelled,
            closed_positions=closed,
            detail=detail,
        )

    def _make_client_order_id(self, intent: ExecutionIntentRecord, step: int = 0) -> str:
        ymd = intent.session_date.replace("-", "")
        desk = intent.source_tag[:12].lower()
        tr = intent.tranche_key[:10].lower()
        act = "o" if intent.action == "OPEN" else "c"
        ms = int(time.time() * 1000) % 100000
        return f"zdte_{ymd}_{desk}_{tr}_{act}{step}_{ms}"[:48]

    async def _dispatch_intent(self, intent: ExecutionIntentRecord) -> None:
        now_iso = self._now_iso()
        cid = self._make_client_order_id(intent, step=0)

        # SHADOW mode: instant deterministic simulated fill at ThetaData mid (or natural on urgent stop)
        if intent.mode == "SHADOW" or self._config.mode == "SHADOW":
            fill_px = intent.initial_limit_price
            shadow_order = ExecutionOrderRecord(
                client_order_id=cid,
                alpaca_order_id=f"shadow_{cid}",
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
                filled_avg_price=fill_px,
                filled_qty=intent.qty,
                walk_step=0,
                status="FILLED",
                status_detail=f"SHADOW simulated fill @ ${fill_px:.2f} (ThetaData OPRA).",
                created_at=now_iso,
                updated_at=now_iso,
            )
            self._active_orders[cid] = shadow_order
            await self._db.upsert_execution_order(shadow_order)
            await self._db.upsert_execution_intent(
                intent.model_copy(update={"verdict": "SHADOW_FILLED", "verdict_detail": shadow_order.status_detail})
            )
            await self._on_order_filled(shadow_order, intent)
            return

        env: AlpacaEnv = "LIVE" if intent.mode == "LIVE" else "PAPER"
        order_rec = ExecutionOrderRecord(
            client_order_id=cid,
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
            walk_step=0,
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
        submitted = order_rec.model_copy(
            update={
                "alpaca_order_id": aid or None,
                "status": "SUBMITTED",
                "status_detail": f"Working on Alpaca {env} @ ${order_rec.current_limit_price:.2f} (step 0)",
                "updated_at": self._now_iso(),
            }
        )
        self._active_orders[cid] = submitted
        if aid:
            self._alpaca_id_to_client_id[aid] = cid
        await self._db.upsert_execution_order(submitted)
        legs_txt = " / ".join(
            f"{'+' if lg.side == 'buy' else '-'}{lg.ratio_qty if lg.ratio_qty > 1 else ''}{lg.occ_symbol}"
            for lg in intent.legs
        )
        await self._notify(
            f"ORDER SUBMITTED ({env}) • {intent.source_tag}",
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
        await self._apply_remote_order_state(submitted, remote, intent=intent)

        latest = self._active_orders.get(cid, submitted)
        if latest.status not in ("FILLED", "CANCELED", "EXPIRED", "REJECTED"):
            task = asyncio.create_task(
                self._run_smart_price_walk(env, cid, intent),
                name=f"walk-{cid}",
            )
            self._walk_tasks.add(task)
            task.add_done_callback(self._walk_tasks.discard)

    async def _run_smart_price_walk(
        self,
        env: AlpacaEnv,
        client_order_id: str,
        intent: ExecutionIntentRecord,
    ) -> None:
        """Walk limit price 1 Cboe tick every `walk_step_seconds` toward live ThetaData Natural up to `walk_ttl_seconds`."""
        step_sec = max(1.0, float(self._config.walk_step_seconds))
        ttl_sec = max(step_sec, float(self._config.walk_ttl_seconds))
        max_steps = max(1, int(round(ttl_sec / step_sec)))
        is_mleg = intent.order_class == "mleg"
        cur_cid = client_order_id

        for step_idx in range(1, max_steps + 1):
            await asyncio.sleep(step_sec)
            od = self._active_orders.get(cur_cid)
            if od is None or od.status in ("FILLED", "CANCELED", "EXPIRED", "REJECTED"):
                return

            # Poll order status directly in case WSS had a momentary drop
            if od.alpaca_order_id:
                try:
                    remote = await self._alpaca.get_order(env, od.alpaca_order_id)
                    await self._apply_remote_order_state(od, remote, intent=intent)
                    od = self._active_orders.get(cur_cid, od)
                    if od.status in ("FILLED", "CANCELED", "EXPIRED", "REJECTED"):
                        return
                except Exception:
                    pass

            if step_idx >= max_steps:
                break

            # Refresh live OPRA quotes from ThetaData
            spx_snap = self._get_latest_snapshot("SPX")
            xsp_snap = (await self._get_xsp_snapshot_cached()) if od.instrument == "XSP" else None
            target_snap = xsp_snap if od.instrument == "XSP" else spx_snap
            _, live_mid, live_nat = price_legs_from_snapshot(
                od.legs,
                od.order_side,
                od.instrument,
                target_snap,
                fallback_spx_snapshot=spx_snap,
            )

            tick = cboe_tick_size(od.current_limit_price, od.instrument, is_mleg=is_mleg)
            slip_frac = min(1.0, max(0.0, self._config.max_slippage_pct_of_spread / 100.0))

            if od.order_side == "DEBIT":
                worst_cap = live_mid + (max(live_mid, live_nat) - live_mid) * slip_frac
                if intent.urgent_marketable:
                    worst_cap = live_nat + tick
                next_px = min(worst_cap, od.current_limit_price + tick)
            else:
                worst_cap = max(tick, live_mid - (live_mid - min(live_mid, live_nat)) * slip_frac)
                if intent.urgent_marketable:
                    worst_cap = max(tick, live_nat - tick)
                next_px = max(worst_cap, od.current_limit_price - tick)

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
            try:
                rep = await self._alpaca.replace_order_limit(
                    env,
                    od.alpaca_order_id,
                    new_signed_limit_price=signed_limit,
                )
                new_aid = str(rep.get("id") or od.alpaca_order_id)
                new_cid = str(rep.get("client_order_id") or cur_cid)
                walked = od.model_copy(
                    update={
                        "client_order_id": new_cid,
                        "alpaca_order_id": new_aid,
                        "current_limit_price": next_rounded,
                        "natural_price": live_nat,
                        "walk_step": step_idx,
                        "status": "REPLACED",
                        "status_detail": f"Walk step {step_idx}: limit -> ${next_rounded:.2f} (Nat ${live_nat:.2f})",
                        "updated_at": self._now_iso(),
                    }
                )
                self._active_orders[new_cid] = walked
                if new_cid != cur_cid:
                    self._active_orders[cur_cid] = od.model_copy(update={"status": "REPLACED"})
                    cur_cid = new_cid
                self._alpaca_id_to_client_id[new_aid] = cur_cid
                await self._db.upsert_execution_order(walked)
                await self._apply_remote_order_state(walked, rep, intent=intent)
                if self._active_orders[cur_cid].status in ("FILLED", "CANCELED", "EXPIRED", "REJECTED"):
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

        # TTL reached: cancel if still unfilled
        od_final = self._active_orders.get(cur_cid)
        if od_final and od_final.status not in ("FILLED", "CANCELED", "EXPIRED", "REJECTED"):
            if od_final.alpaca_order_id:
                try:
                    await self._alpaca.cancel_order(env, od_final.alpaca_order_id)
                except Exception:
                    pass
            cancelled = od_final.model_copy(
                update={
                    "status": "CANCELED",
                    "status_detail": f"Unfilled after {ttl_sec:.0f}s Smart Walk TTL; auto-cancelled.",
                    "updated_at": self._now_iso(),
                }
            )
            self._active_orders[cur_cid] = cancelled
            await self._db.upsert_execution_order(cancelled)
            # If a CLOSE order timed out, revert structure status back to OPEN so user can retry/flatten
            if intent.action == "CLOSE" and intent.structure_id in self._open_structures:
                st = self._open_structures[intent.structure_id]
                if st.status == "CLOSING":
                    self._open_structures[intent.structure_id] = st.model_copy(update={"status": "OPEN"})
                    await self._db.upsert_execution_structure(self._open_structures[intent.structure_id])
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
        intent: ExecutionIntentRecord,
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

        # Wait up to 2.0s for terminal CANCELED confirmation (preventing cancel-race double fill)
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
            except Exception:
                confirmed_cancel = True
                break

        if not confirmed_cancel:
            return cur_cid

        new_cid = self._make_client_order_id(intent, step=step_idx)
        new_req = build_alpaca_order_request(
            client_order_id=new_cid,
            order_class=od.order_class,
            order_side=od.order_side,
            qty=od.qty,
            limit_price=next_rounded,
            legs=od.legs,
        )
        resub = await self._alpaca.submit_order(env, new_req)
        new_aid = str(resub.get("id") or "")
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
        self._active_orders[cur_cid] = od.model_copy(update={"status": "REPLACED"})
        self._active_orders[new_cid] = walked
        if new_aid:
            self._alpaca_id_to_client_id[new_aid] = new_cid
        await self._db.upsert_execution_order(walked)
        await self._apply_remote_order_state(walked, resub, intent=intent)
        if self._active_orders[new_cid].status in ("FILLED", "CANCELED", "EXPIRED", "REJECTED"):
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
        await self._apply_remote_order_state(od, order_obj)

    async def _apply_remote_order_state(
        self,
        od: ExecutionOrderRecord,
        remote: dict[str, Any],
        *,
        intent: Optional[ExecutionIntentRecord] = None,
    ) -> None:
        st_raw = str(remote.get("status") or od.status).upper()
        was_filled = od.status == "FILLED"
        fill_px_raw = remote.get("filled_avg_price")
        fill_px = abs(float(fill_px_raw)) if fill_px_raw not in (None, "") else od.filled_avg_price
        try:
            filled_qty = int(float(remote.get("filled_qty") or od.filled_qty))
        except (TypeError, ValueError):
            filled_qty = od.filled_qty

        updated = od.model_copy(
            update={
                "status": st_raw,
                "filled_avg_price": round(fill_px, 4) if fill_px is not None else None,
                "filled_qty": filled_qty,
                "status_detail": (
                    f"FILLED @ ${abs(fill_px):.2f}"
                    if (st_raw == "FILLED" and fill_px is not None)
                    else f"Alpaca status: {st_raw}"
                ),
                "updated_at": self._now_iso(),
            }
        )
        self._active_orders[od.client_order_id] = updated
        await self._db.upsert_execution_order(updated)

        if st_raw == "FILLED" and not was_filled:
            await self._on_order_filled(updated, intent)

    async def _on_order_filled(
        self,
        order: ExecutionOrderRecord,
        intent: Optional[ExecutionIntentRecord] = None,
    ) -> None:
        fill_px = order.filled_avg_price if order.filled_avg_price is not None else order.current_limit_price
        now_iso = self._now_iso()

        if order.action == "OPEN":
            tranche_key = intent.tranche_key if intent is not None else "PRIMARY"
            session_date = intent.session_date if intent is not None else self._today_cst()
            sid = f"{session_date}:{order.env}:{order.source_tag}:{tranche_key}"
            max_risk = intent.max_risk_usd if intent is not None else round(fill_px * 100.0 * order.qty, 2)
            struct = ExecutionStructureRecord(
                structure_id=sid,
                session_date=session_date,
                env=order.env,
                source_tag=order.source_tag,
                tranche_key=tranche_key,
                instrument=order.instrument,
                order_class=order.order_class,
                order_side=order.order_side,
                qty=order.qty,
                legs=order.legs,
                entry_order_id=order.client_order_id,
                entry_price=fill_px,
                current_mark=fill_px,
                max_risk_usd=max_risk,
                unrealized_pnl_usd=0.0,
                status="OPEN",
                opened_at=now_iso,
            )
            self._open_structures[sid] = struct
            await self._db.upsert_execution_structure(struct)
            await self._notify(
                f"ORDER FILLED ({order.env}) • {order.source_tag}",
                f"OPENED {order.qty}x {order.instrument} {order.order_side} @ ${fill_px:.2f} (Mid ${order.initial_mid:.2f})",
                {
                    "event": "ORDER_FILLED",
                    "env": order.env,
                    "source_tag": order.source_tag,
                    "structure_id": sid,
                    "action": "OPEN",
                    "alpaca_order_id": order.alpaca_order_id or "",
                    "client_order_id": order.client_order_id,
                    "fill_price": f"${fill_px:.2f}",
                    "walk_step": order.walk_step,
                },
            )
            return

        # CLOSE fill
        sid = order.structure_id or (intent.structure_id if intent else None)
        st = self._open_structures.pop(sid, None) if sid else None
        if st is not None:
            if st.order_side == "DEBIT":
                realized = round((fill_px - st.entry_price) * 100.0 * st.qty, 2)
            else:
                realized = round((st.entry_price - fill_px) * 100.0 * st.qty, 2)
            closed_st = st.model_copy(
                update={
                    "status": "CLOSED",
                    "exit_order_id": order.client_order_id,
                    "exit_price": fill_px,
                    "current_mark": fill_px,
                    "unrealized_pnl_usd": 0.0,
                    "realized_pnl_usd": realized,
                    "closed_at": now_iso,
                }
            )
            await self._db.upsert_execution_structure(closed_st)
            await self._compute_today_pnl(closed_st.session_date)
            await self._notify(
                f"POSITION CLOSED ({order.env}) • {order.source_tag}",
                f"CLOSED @ ${fill_px:.2f} (Entry ${st.entry_price:.2f}) · Realized P&L ${realized:+,.2f}",
                {
                    "event": "POSITION_CLOSED",
                    "env": order.env,
                    "source_tag": order.source_tag,
                    "structure_id": closed_st.structure_id,
                    "alpaca_order_id": order.alpaca_order_id or "",
                    "fill_price": f"${fill_px:.2f}",
                    "realized_pnl": f"${realized:+,.2f}",
                },
            )

    async def finalize_cash_settlement_for_date(self, session_date: str, settlement_spot: float) -> int:
        """Settle any remaining OPEN 0DTE SPXW/XSP structures at 15:00 CST intrinsic value."""
        if settlement_spot <= 0:
            return 0
        settled_count = 0
        now_iso = self._now_iso()
        for sid, st in list(self._open_structures.items()):
            if st.session_date != session_date or st.status != "OPEN":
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
        return settled_count

    async def _housekeeping_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(5.0)
                now_iso = self._now_iso()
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
                        await self._db.upsert_execution_intent(exp)

                # 2. Auto cash-settle open 0DTE index structures after 15:01 CST during live sessions
                now_cst = datetime.now(timezone.utc).astimezone(CENTRAL_TZ)
                today_str = now_cst.strftime("%Y-%m-%d")
                if (
                    not self._settings.mock_mode
                    and (now_cst.hour > 15 or (now_cst.hour == 15 and now_cst.minute >= 1))
                    and self._open_structures
                ):
                    spx_snap = self._get_latest_snapshot("SPX")
                    if spx_snap is not None and spx_snap.spot > 0:
                        await self.finalize_cash_settlement_for_date(today_str, spx_snap.spot)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Execution housekeeping tick warning: %s", exc)

    async def get_status(self) -> ExecutionStatusResponse:
        today = self._today_cst()
        realized, unrealized, total = await self._compute_today_pnl(today)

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

        recent_orders = await self._db.list_execution_orders(limit=50)
        recent_intents = await self._db.list_execution_intents(limit=50)

        return ExecutionStatusResponse(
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
            payload["send_email"] = bool(self._config.email_notifications_enabled)
            try:
                await self._push_notify(title, body, payload)
            except Exception as exc:
                logger.debug("Execution push/email notify warning: %s", exc)
