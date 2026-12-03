from __future__ import annotations

import asyncio
import sys
import types
from datetime import date, datetime, timezone
from typing import Any

import polars as pl
import pytest

from app.config import Settings
from app.ingestion import (
    CENTRAL_TZ,
    CandleStore,
    IngestionWorker,
    ThetaDataFeed,
    get_shared_theta_client,
    is_live_market_hours,
    reset_shared_theta_client,
)
from app.models import RawMarketSnapshot


def test_default_settings_tickers_is_spx_only() -> None:
    cfg = Settings(_env_file=None)
    assert cfg.ticker_list == ["SPX"]


def test_is_live_market_hours_cst_boundaries() -> None:
    # 2026-11-30 is Monday
    assert not is_live_market_hours(datetime(2026, 11, 30, 8, 24, 59, tzinfo=CENTRAL_TZ).astimezone(timezone.utc))
    assert is_live_market_hours(datetime(2026, 11, 30, 8, 25, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc))
    assert is_live_market_hours(datetime(2026, 11, 30, 15, 5, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc))
    assert not is_live_market_hours(datetime(2026, 11, 30, 15, 5, 1, tzinfo=CENTRAL_TZ).astimezone(timezone.utc))
    assert not is_live_market_hours(datetime(2026, 11, 30, 22, 56, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc))
    # 2026-11-28 is Saturday
    assert not is_live_market_hours(datetime(2026, 11, 28, 10, 0, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc))


def test_ingestion_worker_pauses_live_polling_outside_market_hours() -> None:
    async def _run() -> None:
        settings = Settings(_env_file=None, mock_mode=False, poll_interval_seconds=1.0)
        candle_store = CandleStore()
        queue: asyncio.Queue[RawMarketSnapshot] = asyncio.Queue(maxsize=4)

        current_utc = datetime(2026, 11, 30, 22, 56, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
        calls: list[list[str]] = []

        class _SpyLiveFeed:
            greeks_tier = "all"

            async def next_snapshots(self, tickers: list[str]) -> list[RawMarketSnapshot]:
                calls.append(list(tickers))
                return [
                    RawMarketSnapshot(
                        timestamp=current_utc,
                        ticker="SPX",
                        spot=6000.0,
                        vix=16.0,
                        vix1d=13.0,
                        chain=pl.DataFrame(),
                        source="THETADATA",
                    )
                ]

        worker = IngestionWorker(
            settings,
            candle_store,
            queue,
            now_fn=lambda: current_utc,
            live_feed=_SpyLiveFeed(),  # type: ignore[arg-type]
        )
        worker.start()
        await asyncio.sleep(0.08)
        assert calls == []
        assert queue.empty()

        # Switch clock to 10:00 AM CST on Monday -> polling resumes for SPX only
        current_utc = datetime(2026, 11, 30, 10, 0, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
        # Re-start worker cleanly with short interval wait to avoid waiting full 30s after-hours sleep
        await worker.stop()
        worker.start()
        await asyncio.sleep(0.08)
        await worker.stop()

        assert len(calls) >= 1
        assert calls[0] == ["SPX"]
        assert not queue.empty()

    asyncio.run(_run())


def test_thetadata_feed_resets_and_reconnects_on_invalid_session_id() -> None:
    settings = Settings(_env_file=None, mock_mode=False, thetadata_api_key="test-key")
    candle_store = CandleStore()

    clients_created: list[Any] = []

    class _FakeClient:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self.quote_calls = 0

        def index_snapshot_price(self, *, symbol: str) -> pl.DataFrame:
            if self.idx == 1 and symbol == "VIX":
                raise RuntimeError(
                    'StatusCode.UNAUTHENTICATED details = "Invalid session ID. This can occur if more than one terminal is running."'
                )
            px = {"VIX": 16.5, "VIX1D": 13.2, "SPX": 6012.5}[symbol]
            return pl.DataFrame({"price": [px]})

        def option_list_expirations(self, *, symbol: str) -> pl.DataFrame:
            return pl.DataFrame({"expiration": [date.today().isoformat()]})

        def option_snapshot_quote(self, *, symbol: str, expiration: date, strike: str, right: str) -> pl.DataFrame:
            self.quote_calls += 1
            return pl.DataFrame(
                {
                    "strike": [6020.0],
                    "right": ["C"],
                    "bid": [4.0],
                    "ask": [4.4],
                }
            )

        def option_snapshot_greeks_all(self, *, symbol: str, expiration: date) -> pl.DataFrame:
            return pl.DataFrame(
                {
                    "strike": [6020.0],
                    "right": ["C"],
                    "delta": [0.32],
                    "gamma": [0.02],
                    "implied_vol": [0.16],
                }
            )

        def option_snapshot_open_interest(self, *, symbol: str, expiration: date) -> pl.DataFrame:
            return pl.DataFrame({"strike": [6020.0], "right": ["C"], "open_interest": [1500.0]})

    def _factory() -> _FakeClient:
        c = _FakeClient(len(clients_created) + 1)
        clients_created.append(c)
        return c

    feed = ThetaDataFeed(settings, candle_store, client_factory=_factory)

    # First poll hits UNAUTHENTICATED -> raises immediately without falling through to option quotes, and clears client
    with pytest.raises(RuntimeError, match="Invalid session ID"):
        feed._fetch_sync(["SPX"])

    assert len(clients_created) == 1
    assert clients_created[0].quote_calls == 0
    assert feed._client is None

    # Next poll reconnects with a fresh client #2 and succeeds
    snaps = feed._fetch_sync(["SPX"])
    assert len(clients_created) == 2
    assert len(snaps) == 1
    assert snaps[0].ticker == "SPX"
    assert snaps[0].spot == 6012.5
    assert snaps[0].vix == 16.5


def test_shared_theta_client_singleton_and_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[Any] = []
    closed: list[Any] = []

    class _StubThetaClient:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            created.append(self)

        def close(self) -> None:
            closed.append(self)

    stub_mod = types.ModuleType("thetadata")
    stub_mod.ThetaClient = _StubThetaClient  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "thetadata", stub_mod)

    reset_shared_theta_client()
    try:
        c1 = get_shared_theta_client("k1")
        c2 = get_shared_theta_client(" k1 ")
        assert c1 is c2
        assert len(created) == 1

        reset_shared_theta_client(expected_client=c1)
        assert closed == [c1]

        c3 = get_shared_theta_client("k1")
        assert c3 is not c1
        assert len(created) == 2
    finally:
        reset_shared_theta_client()


def test_candle_store_opens_at_first_tick_and_seeds_full_ohlc() -> None:
    store = CandleStore()
    base = datetime(2026, 12, 2, 16, 8, 0, tzinfo=timezone.utc)
    store.update_tick("SPX", base, 7406.0)
    store.update_tick("SPX", base.replace(second=45), 7407.5)
    # Next minute opens LOWER (7406.60) than previous minute close (7407.50)
    next_min = base.replace(minute=9, second=2)
    store.update_tick("SPX", next_min, 7406.6)
    store.update_tick("SPX", next_min.replace(second=55), 7408.0)

    bars = store.get_candles("SPX", "1m")
    assert len(bars) == 2
    assert bars[1].open == 7406.6
    assert bars[1].close == 7408.0
    assert bars[1].high == 7408.0
    assert bars[1].low == 7406.6

    # seed_bar preserves full historical OHLC without collapsing open/high/low to close
    store.seed_bar("SPX", int(base.replace(minute=10).timestamp()), 7408.5, 7411.0, 7407.0, 7410.25)
    bars_after = store.get_candles("SPX", "1m")
    assert len(bars_after) == 3
    assert (bars_after[2].open, bars_after[2].high, bars_after[2].low, bars_after[2].close) == (
        7408.5,
        7411.0,
        7407.0,
        7410.25,
    )

