from __future__ import annotations

import asyncio
import html
import logging
import smtplib
import ssl
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Callable, Optional
from zoneinfo import ZoneInfo

import httpx

from app.config import Settings
from app.db import Database
from app.market_calendar import is_us_market_open
from app.models import AlertEvent
from app.push import (
    build_expo_push_messages,
    is_valid_expo_push_token,
    send_expo_push_messages,
)

logger = logging.getLogger(__name__)
CENTRAL_TZ = ZoneInfo("America/Chicago")
GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 465

# Official live desks on Consolidated Live Alerts eligible for Gmail delivery.
LIVE_GMAIL_SOURCE_TAGS: frozenset[str] = frozenset(
    {
        "LIVE_ALERTS",
        "IRON_CONDOR",
        "GAMMA_FLIP",
        "MIDDAY_BUTTERFLY",
        "MIDDAY_DIAGONAL",
        "BWB_DESK",
        "NON_ME_STRANGLE",
        "CALL_CONDOR_PIN",
        "CALENDAR_DESK",
        "VERTICAL_DESK",
        "WALL_BREAK",
        "LAST_30_MINS",
        "POST_MOC",
        "CROWDED_FLOW",
        "LAST_5_MINS",
        "LONG_STRANGLE_ME",
        "OPENING_DIP_FADE",
        "MID_MORNING_GEX",
        "CONVEX_CALL_1DTE",
        "GAP_UP_TRAP",
        "OVERNIGHT_FEAR_DIP",
        "OPENING_BELL_SCALP",
        "VWAP_THETA",
        "LONG_OTM",
    }
)

# Strict Rank #1-#6 desks for the 3K Challenge Gmail/Mobile Push filter.
# Rank #6 adds LONG_STRANGLE_ME strictly for the 14:45 CST Bonus tranche (PRIMARY_1030 blocked on 3K).
THREE_K_GMAIL_SOURCE_TAGS: frozenset[str] = frozenset(
    {
        "VERTICAL_DESK",
        "MIDDAY_BUTTERFLY",
        "WALL_BREAK",
        "LAST_30_MINS",
        "GAMMA_FLIP",
        "LONG_STRANGLE_ME",
    }
)

THREE_K_SUBJECT_TAGS: dict[str, str] = {
    "VERTICAL_DESK": "3K #1 VERTICAL",
    "MIDDAY_BUTTERFLY": "3K #2 FLY",
    "WALL_BREAK": "3K #3 WALL-BREAK",
    "LAST_30_MINS": "3K #4 LAST-30M",
    "GAMMA_FLIP": "3K #5 GAMMA-FLIP",
    "LONG_STRANGLE_ME": "3K #6 ME-14:45",
}

# Strict Rank #1-#6 desks for the $5,000 Account Challenge (P1 Top 6 SPX Compounder)
FIVE_K_GMAIL_SOURCE_TAGS: frozenset[str] = frozenset(
    {
        "MIDDAY_BUTTERFLY",
        "LONG_STRANGLE_ME",
        "VERTICAL_DESK",
        "WALL_BREAK",
        "LAST_30_MINS",
        "MID_MORNING_GEX",
    }
)

FIVE_K_SUBJECT_TAGS: dict[str, str] = {
    "MIDDAY_BUTTERFLY": "5K #1 FLY",
    "LONG_STRANGLE_ME": "5K #2 ME-STRANGLE",
    "VERTICAL_DESK": "5K #3 VERTICAL",
    "WALL_BREAK": "5K #4 WALL-BREAK",
    "LAST_30_MINS": "5K #5 LAST-30M",
    "MID_MORNING_GEX": "5K #6 MID-AM-GEX",
}

SHARED_3K_5K_SUBJECT_TAGS: dict[str, str] = {
    "MIDDAY_BUTTERFLY": "3K/5K #1 FLY",
    "LONG_STRANGLE_ME": "3K/5K ME-14:45",
    "VERTICAL_DESK": "3K/5K #3 VERTICAL",
    "WALL_BREAK": "3K/5K #4 WALL-BREAK",
    "LAST_30_MINS": "3K/5K #5 LAST-30M",
}

VALID_GMAIL_ALERT_SCOPES: frozenset[str] = frozenset(
    {
        "THREE_K_CHALLENGE",
        "FIVE_K_CHALLENGE",
        "CONSOLIDATED_NON_3K",
        "ALL",
        "OFF",
        "LAST_30_MINS",
        "ENTRIES_ONLY",
    }
)
GMAIL_SCOPE_SETTING_KEY = "gmail_alert_scope"
FIVE_K_MAIL_SETTING_KEY = "five_k_alerts_mail"
MOBILE_PUSH_ENABLED_KEY = "mobile_push_enabled"
_SIM_OR_HIST_MARKERS: tuple[str, ...] = ("SIM", "HIST", "BACKTEST", "MOCK", "REPLAY", "CACHE")
_RTH_GMAIL_START_SECS = 8 * 3600 + 30 * 60   # 08:30:00 CST
_RTH_GMAIL_END_SECS = 15 * 3600 + 5 * 60     # 15:05:00 CST (5m buffer for 15:00 CST close)


class AlertDispatcher:
    """Non-blocking async Discord, Telegram & Gmail SMTP alert dispatcher."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        *,
        now_fn: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._settings = settings
        self._db = db
        self._now_fn: Callable[[], datetime] = now_fn or (lambda: datetime.now(timezone.utc))
        self._queue: asyncio.Queue[tuple[int, AlertEvent]] = asyncio.Queue(maxsize=256)
        self._client: Optional[httpx.AsyncClient] = None
        self._worker_task: Optional[asyncio.Task[None]] = None
        self._gmail_alert_scope: str = settings.gmail_alert_scope
        self._five_k_alerts_mail: bool = settings.gmail_alert_scope == "FIVE_K_CHALLENGE"
        self._mobile_push_enabled: bool = True
        self._mobile_push_token_count: int = 0
        self._execution_listener: Optional[Callable[[AlertEvent], Any]] = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    def register_execution_listener(self, callback: Callable[[AlertEvent], Any]) -> None:
        """Attach non-blocking Alpaca Execution Engine subscriber for live RTH desk alerts."""
        self._execution_listener = callback

    @property
    def gmail_alert_scope(self) -> str:
        return self._gmail_alert_scope

    @property
    def three_k_alerts_mail(self) -> bool:
        return self._gmail_alert_scope in {"THREE_K_CHALLENGE", "ALL", "ENTRIES_ONLY"}

    @property
    def five_k_alerts_mail(self) -> bool:
        return self._five_k_alerts_mail or self._gmail_alert_scope == "FIVE_K_CHALLENGE"

    @property
    def consolidated_alerts_mail(self) -> bool:
        return self._gmail_alert_scope in {"ALL", "CONSOLIDATED_NON_3K", "LAST_30_MINS", "ENTRIES_ONLY"}

    async def set_email_toggles(
        self,
        three_k_alerts_mail: bool,
        consolidated_alerts_mail: bool,
        five_k_alerts_mail: Optional[bool] = None,
    ) -> str:
        fk = self._five_k_alerts_mail if five_k_alerts_mail is None else bool(five_k_alerts_mail)
        self._five_k_alerts_mail = fk
        if three_k_alerts_mail and consolidated_alerts_mail:
            target = "ALL"
        elif three_k_alerts_mail and not consolidated_alerts_mail:
            target = "THREE_K_CHALLENGE"
        elif not three_k_alerts_mail and consolidated_alerts_mail:
            target = "CONSOLIDATED_NON_3K"
        elif fk:
            target = "FIVE_K_CHALLENGE"
        else:
            target = "OFF"
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        await self._db.set_app_setting(FIVE_K_MAIL_SETTING_KEY, "true" if fk else "false", ts)
        return await self.set_gmail_alert_scope(target, _preserve_five_k=True)

    async def set_gmail_alert_scope(self, scope: str, _preserve_five_k: bool = False) -> str:
        normalized = scope.strip().upper()
        if normalized not in VALID_GMAIL_ALERT_SCOPES:
            raise ValueError(
                f"Invalid gmail_alert_scope '{scope}'. Expected one of: {sorted(VALID_GMAIL_ALERT_SCOPES)}"
            )
        self._gmail_alert_scope = normalized
        if not _preserve_five_k:
            if normalized == "FIVE_K_CHALLENGE":
                self._five_k_alerts_mail = True
            elif normalized in {"THREE_K_CHALLENGE", "CONSOLIDATED_NON_3K", "OFF"}:
                self._five_k_alerts_mail = False
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        await self._db.set_app_setting(GMAIL_SCOPE_SETTING_KEY, normalized, ts)
        await self._db.set_app_setting(FIVE_K_MAIL_SETTING_KEY, "true" if self._five_k_alerts_mail else "false", ts)
        logger.info(
            "Updated live Gmail alert scope to %s (five_k=%s, persisted in SQLite)",
            normalized,
            self._five_k_alerts_mail,
        )
        return normalized

    @property
    def webhooks_configured(self) -> bool:
        return bool(
            self._settings.discord_webhook_url
            or (self._settings.telegram_bot_token and self._settings.telegram_chat_id)
            or self._settings.gmail_configured
            or (self._mobile_push_enabled and self._mobile_push_token_count > 0)
        )

    @property
    def mobile_push_enabled(self) -> bool:
        return self._mobile_push_enabled

    @property
    def mobile_push_token_count(self) -> int:
        return self._mobile_push_token_count

    async def set_mobile_push_enabled(self, enabled: bool) -> bool:
        self._mobile_push_enabled = bool(enabled)
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        await self._db.set_app_setting(
            MOBILE_PUSH_ENABLED_KEY,
            "true" if self._mobile_push_enabled else "false",
            ts,
        )
        return self._mobile_push_enabled

    async def register_push_token(
        self,
        token: str,
        platform: str = "unknown",
        device_name: str = "",
    ) -> dict[str, object]:
        cleaned = token.strip()
        if not is_valid_expo_push_token(cleaned):
            raise ValueError(
                "Invalid Expo push token. Expected format ExponentPushToken[...] or ExpoPushToken[...]."
            )
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        await self._db.upsert_mobile_push_token(
            cleaned,
            platform.strip().lower()[:32] or "unknown",
            device_name.strip()[:80],
            ts,
        )
        tokens = await self._db.list_mobile_push_tokens()
        self._mobile_push_token_count = len(tokens)
        return {
            "ok": True,
            "registered_devices": self._mobile_push_token_count,
            "mobile_push_enabled": self._mobile_push_enabled,
        }

    async def unregister_push_token(self, token: str) -> dict[str, object]:
        removed = await self._db.delete_mobile_push_token(token.strip())
        tokens = await self._db.list_mobile_push_tokens()
        self._mobile_push_token_count = len(tokens)
        return {
            "ok": True,
            "removed": removed,
            "registered_devices": self._mobile_push_token_count,
        }

    async def list_push_tokens(self) -> list[dict[str, str]]:
        tokens = await self._db.list_mobile_push_tokens()
        self._mobile_push_token_count = len(tokens)
        return tokens

    async def start(self) -> None:
        try:
            saved_scope = await self._db.get_app_setting(GMAIL_SCOPE_SETTING_KEY)
            if saved_scope and saved_scope.strip().upper() in VALID_GMAIL_ALERT_SCOPES:
                self._gmail_alert_scope = saved_scope.strip().upper()
                logger.info("Restored persisted Gmail alert scope from SQLite: %s", self._gmail_alert_scope)
            saved_5k = await self._db.get_app_setting(FIVE_K_MAIL_SETTING_KEY)
            if saved_5k is not None:
                self._five_k_alerts_mail = saved_5k.strip().lower() == "true"
            elif self._gmail_alert_scope == "FIVE_K_CHALLENGE":
                self._five_k_alerts_mail = True
            saved_push = await self._db.get_app_setting(MOBILE_PUSH_ENABLED_KEY)
            if saved_push is not None:
                self._mobile_push_enabled = saved_push.strip().lower() == "true"
            existing_tokens = await self._db.list_mobile_push_tokens()
            self._mobile_push_token_count = len(existing_tokens)
        except Exception as exc:
            logger.warning("Failed to load persisted Gmail alert scope: %s", exc)
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=4.0))
        self._worker_task = asyncio.create_task(self._dispatch_loop(), name="alert-dispatcher")

    async def stop(self) -> None:
        for t in list(self._bg_tasks):
            t.cancel()
        for t in list(self._bg_tasks):
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        self._bg_tasks.clear()
        if self._worker_task is not None:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            self._worker_task = None
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def emit(self, event: AlertEvent) -> AlertEvent:
        """Persist alert to SQLite and enqueue webhook delivery without blocking callers."""
        alert_id = await self._db.log_alert(event)
        persisted = event.model_copy(update={"id": alert_id})
        if self._execution_listener is not None and self._is_live_desk_event(persisted):
            task = asyncio.create_task(
                self._invoke_execution_listener(persisted),
                name=f"alpaca-exec-alert-{alert_id}",
            )
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)
        if self.webhooks_configured:
            try:
                self._queue.put_nowait((alert_id, persisted))
            except asyncio.QueueFull:
                logger.warning("Alert webhook queue full; dropping external dispatch for alert %s", alert_id)
        return persisted

    async def _invoke_execution_listener(self, event: AlertEvent) -> None:
        if self._execution_listener is None:
            return
        try:
            res = self._execution_listener(event)
            if asyncio.iscoroutine(res):
                await res
        except Exception as exc:
            logger.exception("Execution listener failed for alert %s: %s", event.id, exc)

    async def _dispatch_loop(self) -> None:
        while True:
            alert_id, event = await self._queue.get()
            try:
                delivered = await self._send_all(event)
                if delivered:
                    await self._db.mark_alert_webhook_sent(alert_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Webhook delivery error for alert %s: %s", alert_id, exc)
            finally:
                self._queue.task_done()

    async def _send_all(self, event: AlertEvent) -> bool:
        sent_any = False
        if self._client is not None:
            if self._settings.discord_webhook_url:
                sent_any = (await self._send_discord(event)) or sent_any
            if self._settings.telegram_bot_token and self._settings.telegram_chat_id:
                sent_any = (await self._send_telegram(event)) or sent_any
        if self._settings.gmail_configured and self._should_send_gmail(event):
            sent_any = (await self._send_gmail(event)) or sent_any
        if (
            self._client is not None
            and self._mobile_push_enabled
            and self._mobile_push_token_count > 0
            and self._should_send_gmail(event)
        ):
            sent_any = (await self._send_mobile_push(event)) or sent_any
        return sent_any

    def _is_live_desk_event(self, event: AlertEvent) -> bool:
        """True iff event belongs to one of the 7 live Consolidated Live Alerts desks (never sim/hist/mock/legacy)."""
        if self._settings.mock_mode:
            return False

        details = event.details or {}
        if bool(details.get("is_simulated")) or bool(details.get("is_historical")) or bool(details.get("is_mock")):
            return False

        for key in ("source_tag", "mode", "source", "origin", "feed_source"):
            raw = str(details.get(key) or "").upper()
            if raw and any(m in raw for m in _SIM_OR_HIST_MARKERS):
                return False

        source_tag = str(details.get("source_tag") or "").strip().upper()
        is_official_desk = (source_tag in LIVE_GMAIL_SOURCE_TAGS) or (details.get("live_alert_id") is not None)
        if not is_official_desk:
            return False

        # Must occur during an official open US stock market session (blocks weekends,
        # NYSE holidays, outside 08:30–15:05 CST, and after 12:05 CST on NYSE half-days)
        now_utc = self._now_fn()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        now_cst = now_utc.astimezone(CENTRAL_TZ)
        if not is_us_market_open(now_utc, grace_after_close_mins=5):
            return False

        try:
            ev_dt = datetime.fromisoformat(event.timestamp.replace("Z", "+00:00"))
            if ev_dt.tzinfo is None:
                ev_dt = ev_dt.replace(tzinfo=timezone.utc)
            ev_cst = ev_dt.astimezone(CENTRAL_TZ)
        except ValueError:
            return False

        if ev_cst.date() != now_cst.date():
            return False
        if not is_us_market_open(ev_dt, grace_after_close_mins=5):
            return False

        session_date = str(details.get("session_date") or "").strip()
        # Allow Day T+1 exit alerts for overnight 1DTE positions whose entry `session_date` < today
        if session_date and session_date != now_cst.date().isoformat():
            if event.event_type == "NEW_TICKET" or session_date > now_cst.date().isoformat():
                return False

        return True

    def _is_vertical_v1_event(self, event: AlertEvent) -> bool:
        """True iff event is a Vertical Desk V1 (09:30 Bull Call Debit) entry/exit."""
        details = event.details or {}
        source_tag = str(details.get("source_tag") or "").strip().upper()
        if source_tag != "VERTICAL_DESK":
            return False
        tranche = str(details.get("tranche") or "").strip().upper()
        if tranche.startswith("V1"):
            return True
        combined = f"{event.title} {event.message} {details.get('contract', '')}".upper()
        return "V1_" in combined or "V1 ·" in combined or "09:30 BULL CALL DEBIT" in combined

    def _is_long_strangle_me_1445_event(self, event: AlertEvent) -> bool:
        """True iff event is strictly the Month-End Strangle 14:45 CST Bonus tranche (excludes 10:30 Primary)."""
        details = event.details or {}
        source_tag = str(details.get("source_tag") or "").strip().upper()
        if source_tag != "LONG_STRANGLE_ME":
            return False
        tranche = str(details.get("tranche") or "").strip().upper()
        if "PRIMARY" in tranche or "1030" in tranche:
            return False
        if "BONUS" in tranche or "1445" in tranche:
            return True
        combined = f"{event.title} {event.message}".upper()
        if "PRIMARY" in combined or "10:30" in combined:
            return False
        return "BONUS" in combined or "14:45" in combined or "1445" in combined

    def _is_three_k_challenge_event(self, event: AlertEvent) -> bool:
        """True iff event belongs strictly to 3K Rank #1-#6 (Vertical V3/V4, Midday Fly, Wall-Break, Last 30m, Gamma-Flip, ME 14:45 Bonus)."""
        details = event.details or {}
        source_tag = str(details.get("source_tag") or "").strip().upper()
        if source_tag not in THREE_K_GMAIL_SOURCE_TAGS:
            return False
        if self._is_vertical_v1_event(event):
            return False
        if source_tag == "LONG_STRANGLE_ME" and not self._is_long_strangle_me_1445_event(event):
            return False
        return True

    def _is_five_k_challenge_event(self, event: AlertEvent) -> bool:
        """True iff event belongs strictly to 5K Rank #1-#6 (Midday Fly, Long Strangle ME Full, Vertical V3/V4, Wall-Break, Last 30m, Mid-Morning GEX)."""
        details = event.details or {}
        source_tag = str(details.get("source_tag") or "").strip().upper()
        if source_tag not in FIVE_K_GMAIL_SOURCE_TAGS:
            return False
        if self._is_vertical_v1_event(event):
            return False
        return True

    def _should_send_gmail(self, event: AlertEvent) -> bool:
        if not self._is_live_desk_event(event):
            return False
        scope = self._gmail_alert_scope
        if scope == "LAST_30_MINS":
            return str(event.details.get("source_tag", "")).upper() == "LAST_30_MINS"
        if scope == "ENTRIES_ONLY":
            return event.event_type == "NEW_TICKET"
        if scope == "ALL":
            return True
        allow_3k = self.three_k_alerts_mail and self._is_three_k_challenge_event(event)
        allow_5k = self.five_k_alerts_mail and self._is_five_k_challenge_event(event)
        allow_cons = self.consolidated_alerts_mail and (not self._is_three_k_challenge_event(event))
        return allow_3k or allow_5k or allow_cons

    def _build_gmail_message(self, event: AlertEvent) -> EmailMessage:
        sender = self._settings.gmail_smtp_user.strip()
        recipients = self._settings.gmail_recipients
        source_tag = str((event.details or {}).get("source_tag") or "").strip().upper()
        is_3k = self._is_three_k_challenge_event(event)
        is_5k = self._is_five_k_challenge_event(event)
        if is_3k and is_5k and self.three_k_alerts_mail and self.five_k_alerts_mail and source_tag in SHARED_3K_5K_SUBJECT_TAGS:
            subject = f"[{SHARED_3K_5K_SUBJECT_TAGS[source_tag]}] [{event.ticker}] {event.title}"
        elif is_5k and self.five_k_alerts_mail and not (is_3k and self.three_k_alerts_mail) and source_tag in FIVE_K_SUBJECT_TAGS:
            subject = f"[{FIVE_K_SUBJECT_TAGS[source_tag]}] [{event.ticker}] {event.title}"
        elif is_3k and source_tag in THREE_K_SUBJECT_TAGS:
            subject = f"[{THREE_K_SUBJECT_TAGS[source_tag]}] [{event.ticker}] {event.title}"
        else:
            subject = f"[{event.ticker}] {event.title}"

        ts_cst = event.timestamp
        try:
            dt = datetime.fromisoformat(event.timestamp.replace("Z", "+00:00"))
            ts_cst = dt.astimezone(CENTRAL_TZ).strftime("%Y-%m-%d %H:%M:%S CST")
        except ValueError:
            pass

        plain_lines = [
            f"[{event.ticker}] {event.title}",
            "",
            event.message,
            "",
            "Details:",
            *[f"  - {k.replace('_', ' ').title()}: {v}" for k, v in event.details.items()],
            "",
            f"Strategy: {event.strategy} | Event: {event.event_type}",
            f"Time: {ts_cst}",
        ]

        accent = "#10b981" if event.event_type in ("NEW_TICKET", "EXIT_TAKE_PROFIT") else "#ef4444"
        rows_html = "".join(
            f"<tr>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #1e293b;color:#94a3b8;font-size:12px;'>"
            f"{html.escape(k.replace('_', ' ').title())}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #1e293b;color:#f8fafc;font-family:monospace;font-size:12px;font-weight:600;'>"
            f"{html.escape(str(v))}</td>"
            f"</tr>"
            for k, v in event.details.items()
        )
        html_body = (
            "<html><body style='margin:0;padding:16px;background:#070b11;color:#e2e8f0;font-family:Segoe UI,Arial,sans-serif;'>"
            f"<div style='max-width:600px;margin:0 auto;background:#0b111b;border:1px solid #1e293b;border-top:4px solid {accent};border-radius:8px;padding:18px;'>"
            f"<div style='font-size:11px;letter-spacing:1px;text-transform:uppercase;color:{accent};font-weight:700;'>"
            f"0DTE Quant Desk • {html.escape(event.strategy)}</div>"
            f"<h2 style='margin:6px 0 10px 0;font-size:16px;color:#ffffff;'>[{html.escape(event.ticker)}] {html.escape(event.title)}</h2>"
            f"<p style='margin:0 0 14px 0;font-size:13px;line-height:1.5;color:#cbd5e1;'>{html.escape(event.message)}</p>"
            f"<table style='width:100%;border-collapse:collapse;background:#070b11;border:1px solid #1e293b;border-radius:6px;'>{rows_html}</table>"
            f"<div style='margin-top:14px;font-size:11px;color:#64748b;'>Sent at {html.escape(ts_cst)}</div>"
            "</div></body></html>"
        )

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = f"0DTE Quant Desk <{sender}>"
        msg["To"] = ", ".join(recipients)
        msg.set_content("\n".join(plain_lines))
        msg.add_alternative(html_body, subtype="html")
        return msg

    def _send_gmail_sync(self, msg: EmailMessage) -> None:
        sender = self._settings.gmail_smtp_user.strip()
        # Strip spaces so 16-char Google App Passwords pasted with spaces work cleanly
        app_password = self._settings.gmail_app_password.replace(" ", "").strip()
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(GMAIL_SMTP_HOST, GMAIL_SMTP_PORT, timeout=10.0, context=context) as smtp:
            smtp.login(sender, app_password)
            smtp.send_message(msg)

    async def _send_gmail(self, event: AlertEvent) -> bool:
        try:
            msg = self._build_gmail_message(event)
            await asyncio.to_thread(self._send_gmail_sync, msg)
            return True
        except Exception as exc:
            logger.warning("Gmail SMTP delivery failed for alert %s: %s", event.id, exc)
            return False

    async def send_test_email(self) -> tuple[bool, str]:
        """Send a live diagnostic email through Gmail SMTP and return (ok, status_message)."""
        if not self._settings.gmail_configured:
            return (
                False,
                "Gmail SMTP is not configured. Set GMAIL_SMTP_USER and GMAIL_APP_PASSWORD in backend/.env and restart the backend.",
            )
        ts_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        scope = self._gmail_alert_scope
        scope_desc = (
            "3K Challenge Only (Rank #1–#5: Vertical Desk, Midday Butterfly, Wall-Break, "
            "Last 30 Mins, Gamma-Flip — Entries + Intraday Exits)"
            if scope == "THREE_K_CHALLENGE" and not self.five_k_alerts_mail
            else "5K Challenge Only (Rank #1–#5: Midday Butterfly, Long Strangles ME Full, "
            "Vertical Desk, Wall-Break, Last 30 Mins)"
            if scope == "FIVE_K_CHALLENGE"
            else "Paused (OFF — live alert emails muted)"
            if scope == "OFF" and not self.five_k_alerts_mail
            else f"Scope: {scope} (3K={self.three_k_alerts_mail}, 5K={self.five_k_alerts_mail}, Cons={self.consolidated_alerts_mail})"
        )
        test_event = AlertEvent(
            timestamp=ts_iso,
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="BEAR_CALL_SPREAD",
            title="TEST ALERT • Gmail Delivery Verified",
            message=(
                f"Your 0DTE Quant Desk Gmail alert channel is working! Active routing: {scope_desc}."
            ),
            details={
                "source_tag": "TEST_EMAIL",
                "alert_scope": scope,
                "recipients": ", ".join(self._settings.gmail_recipients),
            },
        )
        try:
            msg = self._build_gmail_message(test_event)
            await asyncio.to_thread(self._send_gmail_sync, msg)
            return True, f"Test email sent to {', '.join(self._settings.gmail_recipients)}."
        except smtplib.SMTPAuthenticationError:
            return (
                False,
                "Gmail authentication failed. Make sure 2-Step Verification is enabled and you are using a 16-character Google App Password (not your normal Gmail password).",
            )
        except Exception as exc:
            return False, f"Gmail SMTP error: {exc}"

    async def _send_mobile_push(self, event: AlertEvent) -> bool:
        if self._client is None:
            return False
        try:
            rows = await self._db.list_mobile_push_tokens()
            self._mobile_push_token_count = len(rows)
            tokens = [r["token"] for r in rows]
            if not tokens:
                return False
            source_tag = str((event.details or {}).get("source_tag") or "").strip().upper()
            is_3k = self._is_three_k_challenge_event(event)
            is_5k = self._is_five_k_challenge_event(event)
            title_prefix = ""
            if is_3k and is_5k and self.three_k_alerts_mail and self.five_k_alerts_mail and source_tag in SHARED_3K_5K_SUBJECT_TAGS:
                title_prefix = SHARED_3K_5K_SUBJECT_TAGS[source_tag]
            elif is_5k and self.five_k_alerts_mail and not (is_3k and self.three_k_alerts_mail) and source_tag in FIVE_K_SUBJECT_TAGS:
                title_prefix = FIVE_K_SUBJECT_TAGS[source_tag]
            elif is_3k and source_tag in THREE_K_SUBJECT_TAGS:
                title_prefix = THREE_K_SUBJECT_TAGS[source_tag]
            messages = build_expo_push_messages(tokens, event, title_prefix=title_prefix)
            ok, _, detail = await send_expo_push_messages(self._client, messages)
            if not ok:
                logger.warning("Mobile push delivery failed for alert %s: %s", event.id, detail)
            return ok
        except Exception as exc:
            logger.warning("Mobile push delivery error for alert %s: %s", event.id, exc)
            return False

    async def send_execution_push(
        self,
        title: str,
        body: str,
        data: Optional[dict[str, object]] = None,
    ) -> bool:
        """Send an instant Expo push notification for Alpaca execution fills, approvals, or rejections."""
        if self._client is None or not self._mobile_push_enabled:
            return False
        try:
            rows = await self._db.list_mobile_push_tokens()
            self._mobile_push_token_count = len(rows)
            tokens = [r["token"] for r in rows if is_valid_expo_push_token(r["token"])]
            if not tokens:
                return False
            payload_data = dict(data or {})
            payload_data.setdefault("channel", "ALPACA_EXECUTION")
            lane_lbl = str(payload_data.get("account_lane") or "").strip().upper()
            push_prefix = f"[ALPACA {lane_lbl}]" if lane_lbl else "[ALPACA]"
            messages = [
                {
                    "to": tok,
                    "sound": "default",
                    "title": f"{push_prefix} {title}"[:160],
                    "body": body[:320],
                    "priority": "high",
                    "channelId": "trading-alerts",
                    "data": payload_data,
                }
                for tok in tokens
            ]
            ok, _, detail = await send_expo_push_messages(self._client, messages)
            if not ok:
                logger.warning("Execution push delivery failed: %s", detail)
            return ok
        except Exception as exc:
            logger.warning("Execution push delivery error: %s", exc)
            return False

    def _build_execution_gmail_message(
        self,
        title: str,
        body: str,
        data: dict[str, object],
    ) -> EmailMessage:
        sender = self._settings.gmail_smtp_user.strip()
        recipients = self._settings.gmail_recipients
        lane_tag = str(data.get("account_lane") or "").strip().upper()
        env_tag = str(data.get("env") or "ALPACA").upper()
        ev_code = str(data.get("event") or "EXECUTION").upper()
        header_scope = f"{lane_tag} {env_tag}".strip() if lane_tag else env_tag
        subject = f"[ALPACA {header_scope}] {title}" if not title.upper().startswith("[ALPACA") else title
        ts_cst = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).strftime("%Y-%m-%d %H:%M:%S CST")

        display_rows = [
            (k.replace("_", " ").title(), str(v))
            for k, v in data.items()
            if k not in ("send_email", "channel") and v not in (None, "")
        ]
        plain_lines = [
            subject,
            "",
            body,
            "",
            "Execution Receipt Details:",
            *[f"  - {lbl}: {val}" for lbl, val in display_rows],
            "",
            f"Time: {ts_cst}",
        ]

        is_bad = (
            "CRITICAL" in ev_code
            or any(tok in ev_code for tok in ("REJECT", "BLOCK", "BREAKER", "EXPIRED", "FLATTEN", "FAILED"))
        )
        is_warn = "APPROVAL" in ev_code or "SUBMITTED" in ev_code or "WARNING" in ev_code
        accent = "#ef4444" if is_bad else ("#f59e0b" if is_warn else "#10b981")

        rows_html = "".join(
            f"<tr>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #1e293b;color:#94a3b8;font-size:12px;'>"
            f"{html.escape(lbl)}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #1e293b;color:#f8fafc;font-family:monospace;font-size:12px;font-weight:600;'>"
            f"{html.escape(val)}</td>"
            f"</tr>"
            for lbl, val in display_rows
        )
        html_body = (
            "<html><body style='margin:0;padding:16px;background:#070b11;color:#e2e8f0;font-family:Segoe UI,Arial,sans-serif;'>"
            f"<div style='max-width:600px;margin:0 auto;background:#0b111b;border:1px solid #1e293b;border-top:4px solid {accent};border-radius:8px;padding:18px;'>"
            f"<div style='font-size:11px;letter-spacing:1px;text-transform:uppercase;color:{accent};font-weight:700;'>"
            f"Alpaca Execution Engine • {html.escape(env_tag)} • {html.escape(ev_code)}</div>"
            f"<h2 style='margin:6px 0 10px 0;font-size:16px;color:#ffffff;'>{html.escape(title)}</h2>"
            f"<p style='margin:0 0 14px 0;font-size:13px;line-height:1.5;color:#cbd5e1;'>{html.escape(body)}</p>"
            f"<table style='width:100%;border-collapse:collapse;background:#070b11;border:1px solid #1e293b;border-radius:6px;'>{rows_html}</table>"
            f"<div style='margin-top:14px;font-size:11px;color:#64748b;'>Sent at {html.escape(ts_cst)}</div>"
            "</div></body></html>"
        )

        msg = EmailMessage()
        msg["Subject"] = subject[:180]
        msg["From"] = f"0DTE Alpaca Desk <{sender}>"
        msg["To"] = ", ".join(recipients)
        msg.set_content("\n".join(plain_lines))
        msg.add_alternative(html_body, subtype="html")
        return msg

    async def send_execution_notification(
        self,
        title: str,
        body: str,
        data: Optional[dict[str, object]] = None,
    ) -> bool:
        """Deliver both Gmail SMTP confirmation email and Expo mobile push for Alpaca execution lifecycle events."""
        if self._settings.mock_mode:
            logger.info("Skipping outbound execution notification in mock_mode: %s", title)
            return False
        payload = dict(data or {})
        want_email = bool(payload.get("send_email", True))
        push_ok = await self.send_execution_push(title, body, payload)
        mail_ok = False
        if want_email and self._settings.gmail_configured:
            try:
                msg = self._build_execution_gmail_message(title, body, payload)
                await asyncio.to_thread(self._send_gmail_sync, msg)
                mail_ok = True
            except Exception as exc:
                logger.warning("Execution Gmail SMTP delivery failed (%s): %s", title, exc)
        return push_ok or mail_ok

    async def send_test_mobile_push(self) -> tuple[bool, str]:
        """Send a live diagnostic push notification to all registered Expo devices."""
        rows = await self._db.list_mobile_push_tokens()
        self._mobile_push_token_count = len(rows)
        if not rows:
            return (
                False,
                "No mobile devices registered yet. Open the mobile app and tap Register Push Notifications.",
            )
        ts_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        test_event = AlertEvent(
            timestamp=ts_iso,
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="IRON_BUTTERFLY",
            title="TEST PUSH • Mobile Alerts Verified",
            message="Your 0DTE Quant Desk mobile push channel is live and connected.",
            details={
                "source_tag": "TEST_PUSH",
                "contract": "Buy 7380P / Sell 7400P+C / Buy 7420C (20w)",
            },
        )
        messages = build_expo_push_messages(
            [r["token"] for r in rows],
            test_event,
            title_prefix="0DTE MOBILE",
        )
        if self._client is not None:
            ok, _, detail = await send_expo_push_messages(self._client, messages)
            return ok, detail
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=4.0)) as client:
            ok, _, detail = await send_expo_push_messages(client, messages)
            return ok, detail

    async def _send_discord(self, event: AlertEvent) -> bool:
        color_map = {
            "NEW_TICKET": 0x10B981,       # Emerald
            "EXIT_TAKE_PROFIT": 0x22C55E, # Bright green
            "EXIT_STOP_LOSS": 0xEF4444,   # Crimson
            "MANUAL_CLOSE": 0x94A3B8,     # Slate
        }
        fields = [
            {"name": k.replace("_", " ").title(), "value": str(v), "inline": True}
            for k, v in event.details.items()
        ]
        payload = {
            "embeds": [
                {
                    "title": f"[{event.ticker}] {event.title}",
                    "description": event.message,
                    "color": color_map.get(event.event_type, 0x38BDF8),
                    "fields": fields[:12],
                    "timestamp": event.timestamp,
                    "footer": {"text": f"0DTE/1DTE Quant Engine • {event.strategy}"},
                }
            ]
        }
        assert self._client is not None
        resp = await self._client.post(self._settings.discord_webhook_url, json=payload)
        if resp.status_code >= 400:
            logger.warning("Discord webhook returned HTTP %s: %s", resp.status_code, resp.text[:200])
            return False
        return True

    async def _send_telegram(self, event: AlertEvent) -> bool:
        detail_lines = "\n".join(
            f"• <b>{html.escape(k.replace('_', ' ').title(), quote=False)}:</b> "
            f"<code>{html.escape(str(v), quote=False)}</code>"
            for k, v in event.details.items()
        )
        text = (
            f"<b>[{html.escape(event.ticker, quote=False)}] {html.escape(event.title, quote=False)}</b>\n"
            f"{html.escape(event.message, quote=False)}\n"
            f"{detail_lines}\n"
            f"<i>{html.escape(event.timestamp, quote=False)}</i>"
        )
        url = f"https://api.telegram.org/bot{self._settings.telegram_bot_token}/sendMessage"
        payload = {
            "chat_id": self._settings.telegram_chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        assert self._client is not None
        resp = await self._client.post(url, json=payload)
        if resp.status_code >= 400:
            logger.warning("Telegram webhook returned HTTP %s: %s", resp.status_code, resp.text[:200])
            return False
        return True
