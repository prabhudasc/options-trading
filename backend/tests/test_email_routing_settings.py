"""Tests for independent 3K Alerts Mail & Consolidated Alerts Mail toggles in AlertDispatcher."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.alerts import AlertDispatcher
from app.config import Settings
from app.db import Database
from app.models import AlertEvent

CENTRAL_TZ = ZoneInfo("America/Chicago")


def _make_event(source_tag: str, extra: dict | None = None) -> AlertEvent:
    dt_cst = datetime(2026, 6, 10, 10, 15, 0, tzinfo=CENTRAL_TZ)
    details = {"source_tag": source_tag, "session_date": "2026-06-10"}
    if extra:
        details.update(extra)
    return AlertEvent(
        timestamp=dt_cst.astimezone(timezone.utc).isoformat(),
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="BULL_PUT_SPREAD",
        title=f"Test {source_tag}",
        message="Test alert",
        details=details,
    )


@pytest.mark.asyncio
async def test_independent_3k_and_consolidated_email_toggles(tmp_path: Path):
    db = Database(tmp_path / "test_email_settings.db")
    await db.init()
    settings = Settings(
        mock_mode=False,
        gmail_smtp_user="sender@example.com",
        gmail_app_password="app-password",
        gmail_to="dest@example.com",
    )
    now_utc = datetime(2026, 6, 10, 10, 16, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    disp = AlertDispatcher(settings, db, now_fn=lambda: now_utc)

    ev_3k = _make_event("VERTICAL_DESK")
    ev_last30 = _make_event("LAST_30_MINS")
    ev_me_bonus = _make_event("LONG_STRANGLE_ME", {"tranche": "BONUS_1445"})
    ev_non3k = _make_event("OPENING_DIP_FADE")

    # 1. 3K=ON, Consolidated=OFF -> THREE_K_CHALLENGE
    scope = await disp.set_email_toggles(True, False)
    assert scope == "THREE_K_CHALLENGE"
    assert disp.three_k_alerts_mail is True
    assert disp.consolidated_alerts_mail is False
    assert disp._should_send_gmail(ev_3k) is True
    assert disp._should_send_gmail(ev_last30) is True
    assert disp._should_send_gmail(ev_me_bonus) is False
    assert disp._should_send_gmail(ev_non3k) is False

    # 2. 3K=OFF, Consolidated=ON -> CONSOLIDATED_NON_3K
    scope = await disp.set_email_toggles(False, True)
    assert scope == "CONSOLIDATED_NON_3K"
    assert disp.three_k_alerts_mail is False
    assert disp.consolidated_alerts_mail is True
    assert disp._should_send_gmail(ev_3k) is False
    assert disp._should_send_gmail(ev_last30) is False
    assert disp._should_send_gmail(ev_me_bonus) is True
    assert disp._should_send_gmail(ev_non3k) is True

    # 3. 3K=ON, Consolidated=ON -> ALL (deduped)
    scope = await disp.set_email_toggles(True, True)
    assert scope == "ALL"
    assert disp.three_k_alerts_mail is True
    assert disp.consolidated_alerts_mail is True
    assert disp._should_send_gmail(ev_3k) is True
    assert disp._should_send_gmail(ev_non3k) is True

    # 4. 3K=OFF, Consolidated=OFF -> OFF
    scope = await disp.set_email_toggles(False, False)
    assert scope == "OFF"
    assert disp.three_k_alerts_mail is False
    assert disp.consolidated_alerts_mail is False
    assert disp._should_send_gmail(ev_3k) is False
    assert disp._should_send_gmail(ev_non3k) is False

    # 5. 3K=OFF, 5K=ON, Consolidated=OFF -> FIVE_K_CHALLENGE
    scope = await disp.set_email_toggles(False, False, True)
    assert scope == "FIVE_K_CHALLENGE"
    assert disp.three_k_alerts_mail is False
    assert disp.five_k_alerts_mail is True
    assert disp.consolidated_alerts_mail is False
    assert disp._should_send_gmail(ev_3k) is True
    assert disp._should_send_gmail(ev_last30) is True
    assert disp._should_send_gmail(ev_me_bonus) is True
    assert disp._should_send_gmail(ev_non3k) is False

    # 6. Switching directly to THREE_K_CHALLENGE clears 5K toggle
    scope = await disp.set_gmail_alert_scope("THREE_K_CHALLENGE")
    assert scope == "THREE_K_CHALLENGE"
    assert disp.five_k_alerts_mail is False
    assert disp._should_send_gmail(ev_me_bonus) is False

    await db.close()
