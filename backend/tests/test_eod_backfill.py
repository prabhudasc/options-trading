"""Unit tests for automated End-of-Day ThetaData backfill scheduler."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.config import Settings
from app.eod_backfill import (
    EodBackfillScheduler,
    is_likely_trading_day,
    latest_cached_date,
    latest_completed_trading_day,
    list_missing_cache_dates,
)
from app.simulation import SimulationDataError

CENTRAL_TZ = ZoneInfo("America/Chicago")


def _touch_cached_day(cache_dir: Path, ds: str, ticker: str = "SPX") -> None:
    folder = cache_dir / f"{ticker}_{ds}_1m"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "bars.parquet").write_bytes(b"bars")
    (folder / "chains.parquet").write_bytes(b"chains")


def test_trading_day_and_cutoff_logic() -> None:
    # Weekend and Christmas are not trading days
    assert is_likely_trading_day(date(2026, 12, 19)) is False  # Saturday
    assert is_likely_trading_day(date(2026, 12, 20)) is False  # Sunday
    assert is_likely_trading_day(date(2026, 12, 25)) is False  # Christmas
    assert is_likely_trading_day(date(2026, 12, 23)) is True   # Wednesday

    # Before 15:25 CST on Dec 24 -> latest completed day is Dec 23
    morning = datetime(2026, 12, 24, 9, 0, 0, tzinfo=CENTRAL_TZ)
    assert latest_completed_trading_day(morning) == date(2026, 12, 23)

    # At/after 15:25 CST on Dec 24 -> includes Dec 24
    after_close = datetime(2026, 12, 24, 15, 30, 0, tzinfo=CENTRAL_TZ)
    assert latest_completed_trading_day(after_close) == date(2026, 12, 24)


def test_list_missing_cache_dates(tmp_path: Path) -> None:
    _touch_cached_day(tmp_path, "2026-12-18")
    now_cst = datetime(2026, 12, 24, 1, 30, 0, tzinfo=CENTRAL_TZ)
    missing = list_missing_cache_dates(
        tmp_path,
        ticker="SPX",
        now_cst=now_cst,
        lookback_days=5,
    )
    assert missing == ["2026-12-21", "2026-12-22", "2026-12-23"]
    assert latest_cached_date(tmp_path, "SPX") == "2026-12-18"


@pytest.mark.asyncio
async def test_scheduler_downloads_missing_and_records_holidays(tmp_path: Path) -> None:
    cache_dir = tmp_path / "thetadata_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    _touch_cached_day(cache_dir, "2026-12-18")

    class _FakeLoader:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def load_day(self, ticker: str, ds: str, interval: str):
            self.calls.append(ds)
            if ds == "2026-12-22":
                raise SimulationDataError("No data available", status_code=404)
            _touch_cached_day(cache_dir, ds, ticker)
            return None

    cfg = Settings(
        mock_mode=False,
        thetadata_api_key="test-key",
        thetadata_cache_dir=str(cache_dir),
    )
    fake_loader = _FakeLoader()
    now_cst = datetime(2026, 12, 24, 1, 30, 0, tzinfo=CENTRAL_TZ)
    sched = EodBackfillScheduler(
        cfg,
        loader=fake_loader,  # type: ignore[arg-type]
        lookback_days=5,
        state_path=tmp_path / "eod_state.json",
        now_provider=lambda: now_cst,
    )

    res = await sched.run_backfill_once()
    assert res.downloaded == ["2026-12-21", "2026-12-23"]
    assert res.no_data_holidays == ["2026-12-22"]
    assert res.errors == {}
    assert res.latest_cached_date == "2026-12-23"

    # Second run skips already-cached days AND remembered 404 holiday
    res2 = await sched.run_backfill_once()
    assert res2.downloaded == []
    assert res2.no_data_holidays == []
    assert fake_loader.calls == ["2026-12-21", "2026-12-22", "2026-12-23"]
