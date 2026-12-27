from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.alerts import AlertDispatcher
from app.config import Settings
from app.db import Database
from app.main import create_app
from app.models import AlertEvent
from app.push import build_expo_push_messages, is_valid_expo_push_token


def test_expo_push_token_validation() -> None:
    assert is_valid_expo_push_token("ExponentPushToken[xxxxxxxxxxxxxxxxxxxxxx]")
    assert is_valid_expo_push_token("ExpoPushToken[abcdef1234567890]")
    assert not is_valid_expo_push_token("")
    assert not is_valid_expo_push_token("not-a-valid-token")
    assert not is_valid_expo_push_token("ExponentPushToken[short")


def test_build_expo_push_messages() -> None:
    ev = AlertEvent(
        id=42,
        timestamp="2026-04-15T16:30:00Z",
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="IRON_BUTTERFLY",
        title="MIDDAY FLY ENTRY",
        message="Buy 7380P / Sell 7400P+C / Buy 7420C (20w)",
        details={"source_tag": "MIDDAY_BUTTERFLY", "contract": "Buy 7380P / Sell 7400P+C / Buy 7420C (20w)"},
    )
    msgs = build_expo_push_messages(
        ["ExponentPushToken[validToken1234567890]", "bad-token"],
        ev,
        title_prefix="3K #2 FLY",
    )
    assert len(msgs) == 1
    assert msgs[0]["to"] == "ExponentPushToken[validToken1234567890]"
    assert "[3K #2 FLY] [SPX] MIDDAY FLY ENTRY" in msgs[0]["title"]
    assert msgs[0]["data"]["source_tag"] == "MIDDAY_BUTTERFLY"


@pytest.mark.asyncio
async def test_alert_dispatcher_sends_mobile_push_when_enabled(tmp_path: Path) -> None:
    db = Database(tmp_path / "push_test.db")
    await db.init()
    settings = Settings(
        mock_mode=False,
        database_path=str(tmp_path / "push_test.db"),
        gmail_alert_scope="THREE_K_CHALLENGE",
        gmail_smtp_user="",
        gmail_app_password="",
        discord_webhook_url="",
        telegram_bot_token="",
    )
    # Wednesday 2026-04-15 11:30:00 CST = 16:30:00 UTC (US RTH open)
    fixed_now = datetime(2026, 4, 15, 16, 30, 0, tzinfo=timezone.utc)
    dispatcher = AlertDispatcher(settings, db, now_fn=lambda: fixed_now)
    await dispatcher.start()
    try:
        assert not dispatcher.webhooks_configured
        await dispatcher.register_push_token(
            "ExponentPushToken[testDeviceToken123456]",
            platform="ios",
            device_name="Test iPhone",
        )
        assert dispatcher.webhooks_configured
        assert dispatcher.mobile_push_token_count == 1

        ev = AlertEvent(
            id=7,
            timestamp="2026-04-15T16:30:00Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="IRON_BUTTERFLY",
            title="MIDDAY FLY ENTRY",
            message="Buy 7380P / Sell 7400P+C / Buy 7420C (20w)",
            details={"source_tag": "MIDDAY_BUTTERFLY"},
        )

        with patch("app.alerts.send_expo_push_messages", new_callable=AsyncMock) as mock_send:
            mock_send.return_value = (True, 1, "Sent push notification to 1 device(s).")
            sent = await dispatcher._send_all(ev)
            assert sent is True
            assert mock_send.await_count == 1

            # Disable master mobile push toggle -> should not send
            await dispatcher.set_mobile_push_enabled(False)
            sent_when_off = await dispatcher._send_all(ev)
            assert sent_when_off is False
            assert mock_send.await_count == 1
    finally:
        await dispatcher.stop()
        await db.close()


def test_mobile_push_api_endpoints(tmp_path: Path) -> None:
    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "mobile_api.db"),
        thetadata_cache_dir=str(tmp_path / "empty_cache"),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        # Invalid token rejected
        bad = client.post("/api/mobile/push-token", json={"token": "invalid"})
        assert bad.status_code == 400

        # Valid token registers
        tok = "ExponentPushToken[apiTestDevice987654321]"
        reg = client.post(
            "/api/mobile/push-token",
            json={"token": tok, "platform": "android", "device_name": "Pixel 9"},
        )
        assert reg.status_code == 200
        assert reg.json()["registered_devices"] == 1

        # Settings reflects registered device
        cfg = client.get("/api/mobile/settings")
        assert cfg.status_code == 200
        body = cfg.json()
        assert body["mobile_push_enabled"] is True
        assert body["registered_devices"] == 1
        assert body["devices"][0]["platform"] == "android"

        # Toggle off & back on
        upd = client.put("/api/mobile/settings", json={"mobile_push_enabled": False})
        assert upd.status_code == 200
        assert upd.json()["mobile_push_enabled"] is False

        # Unregister token
        rem = client.request("DELETE", "/api/mobile/push-token", json={"token": tok})
        assert rem.status_code == 200
        assert rem.json()["removed"] is True
        assert rem.json()["registered_devices"] == 0
