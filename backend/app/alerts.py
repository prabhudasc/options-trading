from __future__ import annotations

import asyncio
import logging
from typing import Optional

import httpx

from app.config import Settings
from app.db import Database
from app.models import AlertEvent

logger = logging.getLogger(__name__)


class AlertDispatcher:
    """Non-blocking async Discord & Telegram webhook dispatcher powered by httpx."""

    def __init__(self, settings: Settings, db: Database) -> None:
        self._settings = settings
        self._db = db
        self._queue: asyncio.Queue[tuple[int, AlertEvent]] = asyncio.Queue(maxsize=256)
        self._client: Optional[httpx.AsyncClient] = None
        self._worker_task: Optional[asyncio.Task[None]] = None

    @property
    def webhooks_configured(self) -> bool:
        return bool(
            self._settings.discord_webhook_url
            or (self._settings.telegram_bot_token and self._settings.telegram_chat_id)
        )

    async def start(self) -> None:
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
        if self._client is None:
            return False

        sent_any = False
        if self._settings.discord_webhook_url:
            sent_any = (await self._send_discord(event)) or sent_any
        if self._settings.telegram_bot_token and self._settings.telegram_chat_id:
            sent_any = (await self._send_telegram(event)) or sent_any
        return sent_any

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
