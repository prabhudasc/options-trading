from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.alerts import AlertDispatcher
from app.config import Settings
from app.db import Database
from app.main import create_app
from app.models import AlertEvent


async def test_gmail_smtp_dispatch_and_scope_filtering(tmp_path: Path) -> None:
    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "gmail_test.db"),
        gmail_smtp_user="trader@gmail.com",
        gmail_app_password="abcd efgh ijkl mnop",
        gmail_alert_to="trader@gmail.com, backup@gmail.com",
        gmail_alert_scope="ALL",
    )
    db = Database(settings.resolved_database_path)
    await db.init()
    dispatcher = AlertDispatcher(settings, db)
    assert dispatcher.webhooks_configured is True

    mock_smtp = MagicMock()
    mock_smtp_cm = MagicMock()
    mock_smtp_cm.__enter__.return_value = mock_smtp

    ev_last30m = AlertEvent(
        timestamp="2026-12-07T20:30:15Z",
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="BEAR_CALL_SPREAD",
        title="LAST 30 MINS (14:30 CST) • BEAR CALL SPREAD 6020/6030C",
        message="10-Wide Primary: SELL 6020C / BUY 6030C @ $1.66 Limit",
        details={"source_tag": "LAST_30_MINS", "primary_10w": "6020/6030C", "alt_5w": "6020/6025C"},
    )
    ev_exit = AlertEvent(
        timestamp="2026-12-07T16:10:00Z",
        ticker="SPX",
        event_type="EXIT_TAKE_PROFIT",
        strategy="LONG_CALL",
        title="TP Hit",
        message="Closed Long Call at profit target",
        details={"source_tag": "LIVE_ALERTS"},
    )

    try:
        with patch("app.alerts.smtplib.SMTP_SSL", return_value=mock_smtp_cm) as smtp_cls:
            sent = await dispatcher._send_all(ev_last30m)
            assert sent is True
            smtp_cls.assert_called_once()
            # Spaces stripped cleanly from Google App Password
            mock_smtp.login.assert_called_once_with("trader@gmail.com", "abcdefghijklmnop")
            mock_smtp.send_message.assert_called_once()
            sent_msg = mock_smtp.send_message.call_args[0][0]
            assert sent_msg["Subject"] == "[SPX] LAST 30 MINS (14:30 CST) • BEAR CALL SPREAD 6020/6030C"
            assert "trader@gmail.com" in sent_msg["To"]
            assert "backup@gmail.com" in sent_msg["To"]

        # Scope checks
        assert dispatcher._should_send_gmail(ev_exit) is True

        settings_l30 = settings.model_copy(update={"gmail_alert_scope": "LAST_30_MINS"})
        disp_l30 = AlertDispatcher(settings_l30, db)
        assert disp_l30._should_send_gmail(ev_last30m) is True
        assert disp_l30._should_send_gmail(ev_exit) is False

        settings_entries = settings.model_copy(update={"gmail_alert_scope": "ENTRIES_ONLY"})
        disp_entries = AlertDispatcher(settings_entries, db)
        assert disp_entries._should_send_gmail(ev_last30m) is True
        assert disp_entries._should_send_gmail(ev_exit) is False
    finally:
        await db.close()


def test_gmail_config_secret_redaction_and_test_email_endpoint(tmp_path: Path) -> None:
    # 1. Unconfigured returns 400 on /api/alerts/test-email
    settings_off = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "gmail_off.db"),
        gmail_smtp_user="",
        gmail_app_password="",
        gmail_alert_to="",
    )
    with TestClient(create_app(settings_off)) as client:
        cfg = client.get("/api/config").json()
        assert cfg["gmail_configured"] is False
        assert "gmail_app_password" not in cfg
        r_fail = client.post("/api/alerts/test-email")
        assert r_fail.status_code == 400

    # 2. Configured returns 200 on /api/alerts/test-email and never leaks password
    settings_on = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "gmail_on.db"),
        gmail_smtp_user="trader@gmail.com",
        gmail_app_password="secret app pass",
        gmail_alert_scope="ALL",
    )
    mock_smtp_cm = MagicMock()
    mock_smtp_cm.__enter__.return_value = MagicMock()
    with patch("app.alerts.smtplib.SMTP_SSL", return_value=mock_smtp_cm):
        with TestClient(create_app(settings_on)) as client:
            cfg = client.get("/api/config").json()
            assert cfg["gmail_configured"] is True
            assert cfg["gmail_alert_scope"] == "ALL"
            assert "gmail_app_password" not in cfg
            r_ok = client.post("/api/alerts/test-email")
            assert r_ok.status_code == 200
            assert r_ok.json()["ok"] is True
