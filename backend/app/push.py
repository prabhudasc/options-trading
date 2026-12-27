from __future__ import annotations

import logging
from typing import Any

import httpx

from app.models import AlertEvent

logger = logging.getLogger(__name__)

EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"


def is_valid_expo_push_token(token: str) -> bool:
    """Validate Expo Push Token format (ExponentPushToken[...] or ExpoPushToken[...])."""
    cleaned = token.strip()
    if len(cleaned) < 20 or len(cleaned) > 256:
        return False
    return (
        (cleaned.startswith("ExponentPushToken[") or cleaned.startswith("ExpoPushToken["))
        and cleaned.endswith("]")
    )


def build_expo_push_messages(
    tokens: list[str],
    event: AlertEvent,
    *,
    title_prefix: str = "",
) -> list[dict[str, Any]]:
    """Format an AlertEvent into Expo Push API message payloads."""
    prefix = f"[{title_prefix}] " if title_prefix else ""
    title = f"{prefix}[{event.ticker}] {event.title}"
    body = event.message.strip() or f"{event.strategy} • {event.event_type}"
    source_tag = str((event.details or {}).get("source_tag") or "").strip().upper()

    data_payload: dict[str, Any] = {
        "alert_id": event.id,
        "ticker": event.ticker,
        "strategy": event.strategy,
        "event_type": event.event_type,
        "source_tag": source_tag,
        "timestamp": event.timestamp,
        "headline": str((event.details or {}).get("contract") or (event.details or {}).get("headline") or ""),
    }

    messages: list[dict[str, Any]] = []
    for tok in tokens:
        if not is_valid_expo_push_token(tok):
            continue
        messages.append(
            {
                "to": tok,
                "sound": "default",
                "title": title[:160],
                "body": body[:320],
                "priority": "high",
                "channelId": "trading-alerts",
                "data": data_payload,
            }
        )
    return messages


async def send_expo_push_messages(
    client: httpx.AsyncClient,
    messages: list[dict[str, Any]],
) -> tuple[bool, int, str]:
    """Send batched push messages to Expo's Push API. Returns (ok, sent_count, detail)."""
    if not messages:
        return False, 0, "No valid Expo push tokens registered."

    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "gzip, deflate",
        "Content-Type": "application/json",
    }
    sent_count = 0
    errors: list[str] = []

    # Expo accepts up to 100 messages per HTTP request.
    for idx in range(0, len(messages), 100):
        chunk = messages[idx : idx + 100]
        try:
            resp = await client.post(EXPO_PUSH_URL, json=chunk, headers=headers)
            if resp.status_code >= 400:
                msg = f"Expo Push HTTP {resp.status_code}: {resp.text[:180]}"
                logger.warning(msg)
                errors.append(msg)
                continue
            payload = resp.json()
            tickets = payload.get("data", []) if isinstance(payload, dict) else []
            if isinstance(tickets, list) and tickets:
                for ticket in tickets:
                    if isinstance(ticket, dict) and ticket.get("status") == "ok":
                        sent_count += 1
                    elif isinstance(ticket, dict):
                        err_msg = str(ticket.get("message") or ticket.get("details") or "unknown ticket error")
                        errors.append(err_msg)
            else:
                sent_count += len(chunk)
        except Exception as exc:
            logger.warning("Expo Push request failed: %s", exc)
            errors.append(str(exc))

    if sent_count > 0:
        suffix = f" ({len(errors)} warning(s))" if errors else ""
        return True, sent_count, f"Sent push notification to {sent_count} device(s){suffix}."
    return False, 0, "; ".join(errors) if errors else "Expo Push delivery failed."
