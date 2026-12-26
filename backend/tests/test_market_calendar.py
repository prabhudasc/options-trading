"""Tests for NYSE/CBOE Market Calendar, Half-Days, Stale-Chain Defense, and Alert Blocking."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from app.alerts import AlertDispatcher
from app.config import Settings
from app.db import Database
from app.ingestion import is_live_market_hours
from app.market_calendar import (
    get_us_market_holiday_name,
    has_live_0dte_expiration,
    is_us_half_day,
    is_us_market_holiday,
    is_us_market_open,
    is_us_trading_day,
    market_closed_reason,
)
from app.models import AlertEvent

CENTRAL_TZ = ZoneInfo("America/Chicago")


def test_nyse_holidays_and_half_days() -> None:
    # Christmas Day 2026 (Friday) — closed!
    assert is_us_market_holiday(date(2026, 12, 25)) is True
    assert is_us_trading_day(date(2026, 12, 25)) is False
    assert "Christmas" in (get_us_market_holiday_name(date(2026, 12, 25)) or "")

    # National Day of Mourning (Jimmy Carter, Thu 2025-01-09) — closed!
    assert is_us_market_holiday(date(2025, 1, 9)) is True
    assert is_us_trading_day(date(2025, 1, 9)) is False

    # Good Friday 2026 (2026-04-03), Juneteenth 2026 (2026-06-19), July 4 observed (Fri 2026-07-03)
    assert is_us_market_holiday(date(2026, 4, 3)) is True
    assert is_us_market_holiday(date(2026, 6, 19)) is True
    assert is_us_market_holiday(date(2026, 7, 3)) is True  # Jul 4 2026 is Saturday -> observed Friday Jul 3

    # Christmas Eve 2026 (Thursday) — official 12:00 CST early-close half-day!
    assert is_us_trading_day(date(2026, 12, 24)) is True
    assert is_us_half_day(date(2026, 12, 24)) is True
    dt_eve_open = datetime(2026, 12, 24, 11, 30, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    dt_eve_closed = datetime(2026, 12, 24, 12, 15, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    assert is_us_market_open(dt_eve_open) is True
    assert is_us_market_open(dt_eve_closed) is False
    assert is_live_market_hours(dt_eve_open) is True
    assert is_live_market_hours(dt_eve_closed) is False

    # Christmas Day 10:00 CST — blocked in both market_calendar and ingestion!
    dt_xmas = datetime(2026, 12, 25, 10, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    assert is_us_market_open(dt_xmas) is False
    assert is_live_market_hours(dt_xmas) is False
    assert "Christmas" in (market_closed_reason(dt_xmas) or "")

    # Regular trading day 10:00 CST (e.g. Mon 2026-12-28) — open!
    dt_reg = datetime(2026, 12, 28, 10, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    assert is_us_market_open(dt_reg) is True
    assert is_live_market_hours(dt_reg) is True


def test_stale_0dte_chain_defense() -> None:
    # Chain only has yesterday's expiration (2026-12-24), NOT today (2026-12-25)
    stale_chain = pl.DataFrame({"expiration": ["2026-12-24", "2026-12-28"], "strike": [7400.0, 7400.0]})
    assert has_live_0dte_expiration(stale_chain, "2026-12-25") is False
    assert has_live_0dte_expiration(stale_chain, "2026-12-24") is True
    assert has_live_0dte_expiration(pl.DataFrame(), "2026-12-28") is False


def test_alert_dispatcher_blocks_christmas_holiday(tmp_path: Path) -> None:
    dt_xmas = datetime(2026, 12, 25, 10, 15, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    settings = Settings(database_path=str(tmp_path / "test.db"), mock_mode=False)
    db = Database(tmp_path / "test.db")
    disp = AlertDispatcher(settings, db, now_fn=lambda: dt_xmas)

    ev = AlertEvent(
        timestamp=dt_xmas.isoformat(),
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="BULL_PUT_SPREAD",
        title="Test Christmas Alert",
        message="Should be blocked",
        details={"source_tag": "VERTICAL_DESK", "session_date": "2026-12-25"},
    )
    assert disp._is_live_desk_event(ev) is False

    # Same alert on an open regular trading day (Mon 2026-12-28 10:15 CST) is eligible
    dt_open = datetime(2026, 12, 28, 10, 15, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    disp_open = AlertDispatcher(settings, db, now_fn=lambda: dt_open)
    ev_open = ev.model_copy(
        update={
            "timestamp": dt_open.isoformat(),
            "details": {"source_tag": "VERTICAL_DESK", "session_date": "2026-12-28"},
        }
    )
    assert disp_open._is_live_desk_event(ev_open) is True
