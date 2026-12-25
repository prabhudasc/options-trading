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
from app.models import AlertEvent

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
    }
)

# Strict Rank #1-#5 desks for the 3K Challenge Gmail filter.
# Note: LONG_STRANGLE_ME is further restricted to BONUS_1445 ONLY in _is_three_k_challenge_event().
THREE_K_GMAIL_SOURCE_TAGS: frozenset[str] = frozenset(
    {
        "VERTICAL_DESK",
        "MIDDAY_BUTTERFLY",
        "WALL_BREAK",
        "LONG_STRANGLE_ME",
        "GAMMA_FLIP",
    }
)

THREE_K_SUBJECT_TAGS: dict[str, str] = {
    "VERTICAL_DESK": "3K #1 VERTICAL",
    "MIDDAY_BUTTERFLY": "3K #2 FLY",
    "WALL_BREAK": "3K #3 WALL-BREAK",
    "LONG_STRANGLE_ME": "3K #4 ME-1445",
    "GAMMA_FLIP": "3K #5 GAMMA-FLIP",
}

VALID_GMAIL_ALERT_SCOPES: frozenset[str] = frozenset(
    {"THREE_K_CHALLENGE", "CONSOLIDATED_NON_3K", "ALL", "OFF", "LAST_30_MINS", "ENTRIES_ONLY"}
)
GMAIL_SCOPE_SETTING_KEY = "gmail_alert_scope"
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

    @property
    def gmail_alert_scope(self) -> str:
        return self._gmail_alert_scope

    @property
    def three_k_alerts_mail(self) -> bool:
        return self._gmail_alert_scope in {"THREE_K_CHALLENGE", "ALL", "ENTRIES_ONLY"}

    @property
    def consolidated_alerts_mail(self) -> bool:
        return self._gmail_alert_scope in {"ALL", "CONSOLIDATED_NON_3K", "LAST_30_MINS", "ENTRIES_ONLY"}

    async def set_email_toggles(
        self,
        three_k_alerts_mail: bool,
        consolidated_alerts_mail: bool,
    ) -> str:
        if three_k_alerts_mail and consolidated_alerts_mail:
            target = "ALL"
        elif three_k_alerts_mail and not consolidated_alerts_mail:
            target = "THREE_K_CHALLENGE"
        elif not three_k_alerts_mail and consolidated_alerts_mail:
            target = "CONSOLIDATED_NON_3K"
        else:
            target = "OFF"
        return await self.set_gmail_alert_scope(target)

    async def set_gmail_alert_scope(self, scope: str) -> str:
        normalized = scope.strip().upper()
        if normalized not in VALID_GMAIL_ALERT_SCOPES:
            raise ValueError(
                f"Invalid gmail_alert_scope '{scope}'. Expected one of: {sorted(VALID_GMAIL_ALERT_SCOPES)}"
            )
        self._gmail_alert_scope = normalized
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        await self._db.set_app_setting(GMAIL_SCOPE_SETTING_KEY, normalized, ts)
        logger.info("Updated live Gmail alert scope to %s (persisted in SQLite)", normalized)
        return normalized

    @property
    def webhooks_configured(self) -> bool:
        return bool(
            self._settings.discord_webhook_url
            or (self._settings.telegram_bot_token and self._settings.telegram_chat_id)
            or self._settings.gmail_configured
        )

    async def start(self) -> None:
        try:
            saved_scope = await self._db.get_app_setting(GMAIL_SCOPE_SETTING_KEY)
            if saved_scope and saved_scope.strip().upper() in VALID_GMAIL_ALERT_SCOPES:
                self._gmail_alert_scope = saved_scope.strip().upper()
                logger.info("Restored persisted Gmail alert scope from SQLite: %s", self._gmail_alert_scope)
        except Exception as exc:
            logger.warning("Failed to load persisted Gmail alert scope: %s", exc)
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=4.0))
        self._worker_task = asyncio.create_task(self._dispatch_loop(), name="alert-dispatcher")

    async def stop(self) -> None:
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
        if self.webhooks_configured:
            try:
                self._queue.put_nowait((alert_id, persisted))
            except asyncio.QueueFull:
                logger.warning("Alert webhook queue full; dropping external dispatch for alert %s", alert_id)
        return persisted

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

        # Must occur during today's live Mon–Fri RTH trading window (08:30–15:05 CST)
        now_utc = self._now_fn()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        now_cst = now_utc.astimezone(CENTRAL_TZ)
        if now_cst.weekday() >= 5:
            return False
        now_secs = now_cst.hour * 3600 + now_cst.minute * 60 + now_cst.second
        if not (_RTH_GMAIL_START_SECS <= now_secs <= _RTH_GMAIL_END_SECS):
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
        ev_secs = ev_cst.hour * 3600 + ev_cst.minute * 60 + ev_cst.second
        if not (_RTH_GMAIL_START_SECS <= ev_secs <= _RTH_GMAIL_END_SECS):
            return False

        session_date = str(details.get("session_date") or "").strip()
        if session_date and session_date != now_cst.date().isoformat():
            return False

        return True

    def _is_three_k_challenge_event(self, event: AlertEvent) -> bool:
        """True iff event belongs strictly to Rank #1-#5 (and BONUS 14:45 ONLY for LONG_STRANGLE_ME)."""
        details = event.details or {}
        source_tag = str(details.get("source_tag") or "").strip().upper()
        if source_tag not in THREE_K_GMAIL_SOURCE_TAGS:
            return False
        if source_tag == "LONG_STRANGLE_ME":
            haystack = " ".join(
                [
                    str(details.get("tranche") or ""),
                    str(details.get("tranche_label") or ""),
                    str(details.get("triggered_cst") or ""),
                    str(event.title or ""),
                    str(event.message or ""),
                ]
            ).upper()
            if "PRIMARY" in haystack or "10:30" in haystack:
                return False
            return "BONUS" in haystack or "14:45" in haystack
        return True

    def _should_send_gmail(self, event: AlertEvent) -> bool:
        if not self._is_live_desk_event(event):
            return False
        scope = self._gmail_alert_scope
        if scope == "OFF":
            return False
        if scope == "THREE_K_CHALLENGE":
            return self._is_three_k_challenge_event(event)
        if scope == "CONSOLIDATED_NON_3K":
            return not self._is_three_k_challenge_event(event)
        if scope == "LAST_30_MINS":
            return str(event.details.get("source_tag", "")).upper() == "LAST_30_MINS"
        if scope == "ENTRIES_ONLY":
            return event.event_type == "NEW_TICKET"
        return True

    def _build_gmail_message(self, event: AlertEvent) -> EmailMessage:
        sender = self._settings.gmail_smtp_user.strip()
        recipients = self._settings.gmail_recipients
        source_tag = str((event.details or {}).get("source_tag") or "").strip().upper()
        if self._is_three_k_challenge_event(event) and source_tag in THREE_K_SUBJECT_TAGS:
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
            "Month-End Strangle BONUS 14:45 Only, Gamma-Flip — Entries + Intraday Exits)"
            if scope == "THREE_K_CHALLENGE"
            else "Paused (OFF — live alert emails muted)"
            if scope == "OFF"
            else f"Scope: {scope}"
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
            f"• <b>{k.replace('_', ' ').title()}:</b> <code>{v}</code>"
            for k, v in event.details.items()
        )
        text = (
            f"<b>[{event.ticker}] {event.title}</b>\n"
            f"{event.message}\n"
            f"{detail_lines}\n"
            f"<i>{event.timestamp}</i>"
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
