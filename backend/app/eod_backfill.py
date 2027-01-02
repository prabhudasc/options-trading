"""Automated End-of-Day (EOD) ThetaData 1-minute cache backfill scheduler.

Runs inside FastAPI's EngineRuntime lifespan:
1. Startup catch-up (15s after boot): downloads any missing recent trading days
   (up to `lookback_days`, default 10) into `backend/data/thetadata_cache/SPX_YYYY-MM-DD_1m/`.
2. Daily EOD trigger: every weekday at 15:25 CST (16:25 ET, 25 min after close),
   downloads and caches the just-completed session so all 16 strategy desks
   (Historical, Simulated, Consolidated Alerts, and 200-DMA regime gates)
   stay up to date with zero manual monitoring.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time as _time
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

from app.config import Settings
from app.ingestion import is_thetadata_no_data_error
from app.market_calendar import is_us_trading_day
from app.simulation import SimulationDataError, ThetaDataHistoricalLoader

logger = logging.getLogger(__name__)

CENTRAL_TZ = ZoneInfo("America/Chicago")
EASTERN_TZ = ZoneInfo("America/New_York")

# Run EOD backfill at 15:25 CST (16:25 ET) — 10 min past ThetaData's 16:15 ET persist cutoff
EOD_TRIGGER_TIME_CST = time(15, 25, 0)
EOD_RETRY_CUTOFF_CST = time(18, 0, 0)
DEFAULT_LOOKBACK_CALENDAR_DAYS = 14


def _fixed_us_market_holidays(year: int) -> set[date]:
    """Return major NYSE market holidays (observed) for a given year."""
    holidays: set[date] = set()

    def _observed(d: date) -> date:
        if d.weekday() == 5:  # Saturday -> Friday
            return d - timedelta(days=1)
        if d.weekday() == 6:  # Sunday -> Monday
            return d + timedelta(days=1)
        return d

    def _nth_weekday(y: int, m: int, wd: int, n: int) -> date:
        first = date(y, m, 1)
        offset = (wd - first.weekday()) % 7
        return first + timedelta(days=offset + 7 * (n - 1))

    def _last_weekday(y: int, m: int, wd: int) -> date:
        nxt = date(y + (1 if m == 12 else 0), 1 if m == 12 else m + 1, 1)
        last = nxt - timedelta(days=1)
        offset = (last.weekday() - wd) % 7
        return last - timedelta(days=offset)

    holidays.add(_observed(date(year, 1, 1)))  # New Year's Day
    holidays.add(_nth_weekday(year, 1, 0, 3))  # MLK Day (3rd Mon Jan)
    holidays.add(_nth_weekday(year, 2, 0, 3))  # Presidents' Day (3rd Mon Feb)
    holidays.add(_last_weekday(year, 5, 0))    # Memorial Day (Last Mon May)
    holidays.add(_observed(date(year, 6, 19))) # Juneteenth
    holidays.add(_observed(date(year, 7, 4)))  # Independence Day
    holidays.add(_nth_weekday(year, 9, 0, 1))  # Labor Day (1st Mon Sep)
    holidays.add(_nth_weekday(year, 11, 3, 4)) # Thanksgiving (4th Thu Nov)
    holidays.add(_observed(date(year, 12, 25)))# Christmas Day
    return holidays


def is_likely_trading_day(d: date) -> bool:
    """Return True if d is an official NYSE trading day (handles weekends, Good Friday, and ad-hoc closures)."""
    return is_us_trading_day(d)


def latest_completed_trading_day(now_cst: Optional[datetime] = None) -> date:
    """Return the most recent trading day whose 15:00 CST close is complete and ready to cache."""
    now = now_cst or datetime.now(CENTRAL_TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=CENTRAL_TZ)
    else:
        now = now.astimezone(CENTRAL_TZ)

    today = now.date()
    if is_likely_trading_day(today) and now.time() >= EOD_TRIGGER_TIME_CST:
        return today

    cur = today - timedelta(days=1)
    while not is_likely_trading_day(cur):
        cur -= timedelta(days=1)
    return cur


def list_missing_cache_dates(
    cache_dir: Path,
    ticker: str = "SPX",
    now_cst: Optional[datetime] = None,
    lookback_days: int = DEFAULT_LOOKBACK_CALENDAR_DAYS,
    skip_dates: Optional[set[str]] = None,
) -> list[str]:
    """Return sorted ISO dates in the recent window missing a valid `SPX_YYYY-MM-DD_1m` cache."""
    t_up = ticker.strip().upper() or "SPX"
    end_d = latest_completed_trading_day(now_cst)
    start_d = end_d - timedelta(days=max(1, lookback_days))
    skipped = skip_dates or set()

    missing: list[str] = []
    cur = start_d
    while cur <= end_d:
        ds = cur.isoformat()
        if is_likely_trading_day(cur) and ds not in skipped:
            folder = cache_dir / f"{t_up}_{ds}_1m"
            has_bars = (folder / "bars.parquet").exists()
            has_chains = (folder / "chains.parquet").exists()
            if not (has_bars and has_chains):
                missing.append(ds)
        cur += timedelta(days=1)
    return missing


def latest_cached_date(cache_dir: Path, ticker: str = "SPX") -> Optional[str]:
    from app.cache_manifest import list_cached_1m_dates_fast

    dates = list_cached_1m_dates_fast(cache_dir, ticker)
    return dates[-1] if dates else None


def invalidate_desk_memory_caches() -> None:
    """Clear in-memory desk index caches so newly backfilled days appear without a server restart."""
    try:
        from app.cache_manifest import invalidate_cache_manifest

        invalidate_cache_manifest()
    except Exception:
        pass
    try:
        from app import vertical_desk
        with vertical_desk._INDEX_LOCK:
            vertical_desk._INDEX_MEM_CACHE.clear()
            vertical_desk._PREV_RET_CACHE.clear()
            vertical_desk._SMA200_CACHE.clear()
    except Exception:
        pass

    try:
        from app import convex_call_1dte
        with convex_call_1dte._INDEX_LOCK:
            convex_call_1dte._INDEX_MEM_CACHE.clear()
            convex_call_1dte._DOWN3D_MEM_CACHE.clear()
            convex_call_1dte._SMA50_MEM_CACHE.clear()
    except Exception:
        pass

    try:
        from app import strategy
        with strategy._PRIOR_DAY_HL_LOCK:
            strategy._PRIOR_DAY_HL_CACHE.clear()
    except Exception:
        pass

    try:
        from app import opening_bell_scalp
        with opening_bell_scalp._PRIOR_DAY_HL_LOCK:
            opening_bell_scalp._PRIOR_DAY_HL_CACHE.clear()
    except Exception:
        pass

    for mod_name in (
        "app.calendar_desk",
        "app.call_condor",
        "app.bwb_desk",
        "app.non_me_strangle",
        "app.midday_diagonal",
    ):
        try:
            mod = __import__(mod_name, fromlist=["_INDEX_MEM_CACHE", "_INDEX_LOCK"])
            mem = getattr(mod, "_INDEX_MEM_CACHE", None)
            lock = getattr(mod, "_INDEX_LOCK", None)
            if isinstance(mem, dict):
                if lock is not None:
                    with lock:
                        mem.clear()
                else:
                    mem.clear()
        except Exception:
            pass


@dataclass
class BackfillRunResult:
    started_at_iso: str
    finished_at_iso: str
    ticker: str
    downloaded: list[str] = field(default_factory=list)
    no_data_holidays: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    latest_cached_date: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "started_at_iso": self.started_at_iso,
            "finished_at_iso": self.finished_at_iso,
            "ticker": self.ticker,
            "downloaded": list(self.downloaded),
            "no_data_holidays": list(self.no_data_holidays),
            "errors": dict(self.errors),
            "latest_cached_date": self.latest_cached_date,
        }


class EodBackfillScheduler:
    """Background asyncio scheduler for automated EOD ThetaData 1m cache backfill."""

    def __init__(
        self,
        settings: Settings,
        loader: Optional[ThetaDataHistoricalLoader] = None,
        ticker: str = "SPX",
        lookback_days: int = DEFAULT_LOOKBACK_CALENDAR_DAYS,
        state_path: Optional[Path] = None,
        now_provider: Optional[Callable[[], datetime]] = None,
        on_backfill_complete: Optional[Callable[[list[str]], Any]] = None,
    ) -> None:
        self._settings = settings
        self._loader = loader or ThetaDataHistoricalLoader(settings)
        self._ticker = ticker.strip().upper() or "SPX"
        self._lookback_days = lookback_days
        self._cache_dir = settings.resolved_cache_dir
        self._state_path = state_path or (self._cache_dir.parent / "eod_backfill_state.json")
        self._now_provider = now_provider or (lambda: datetime.now(CENTRAL_TZ))
        self._on_backfill_complete = on_backfill_complete
        self._task: Optional[asyncio.Task[None]] = None
        self._run_lock = asyncio.Lock()
        self._known_no_data_dates: set[str] = set()
        self._last_result: Optional[dict[str, Any]] = None
        self._status_cache: Optional[tuple[float, dict[str, Any]]] = None
        self._load_state()

    def _load_state(self) -> None:
        from app.safety_utils import safe_read_json

        raw = safe_read_json(self._state_path, context="EodBackfillWorker")
        if isinstance(raw, dict):
            self._known_no_data_dates = set(raw.get("known_no_data_dates", []))
            self._last_result = raw.get("last_result")

    def _save_state(self) -> None:
        from app.safety_utils import atomic_write_json

        try:
            payload = {
                "known_no_data_dates": sorted(self._known_no_data_dates)[-60:],
                "last_result": self._last_result,
            }
            atomic_write_json(self._state_path, payload)
        except Exception as exc:
            logger.warning("Failed to persist EOD backfill state: %s", exc)

    def get_status(self) -> dict[str, Any]:
        now_mono = _time.monotonic()
        if self._status_cache is not None and (now_mono - self._status_cache[0]) < 60.0:
            cached = dict(self._status_cache[1])
            cached["running"] = bool(self._task is not None and not self._task.done())
            cached["backfill_in_progress"] = bool(self._run_lock.locked())
            cached["last_result"] = self._last_result
            return cached

        now_cst = self._now_provider()
        missing = list_missing_cache_dates(
            self._cache_dir,
            ticker=self._ticker,
            now_cst=now_cst,
            lookback_days=self._lookback_days,
            skip_dates=self._known_no_data_dates,
        )
        result = {
            "enabled": bool(not self._settings.mock_mode and self._settings.thetadata_api_key.strip()),
            "running": bool(self._task is not None and not self._task.done()),
            "backfill_in_progress": bool(self._run_lock.locked()),
            "ticker": self._ticker,
            "schedule_cst": EOD_TRIGGER_TIME_CST.strftime("%H:%M CST"),
            "latest_cached_date": latest_cached_date(self._cache_dir, self._ticker),
            "pending_missing_dates": missing,
            "known_no_data_dates": sorted(self._known_no_data_dates)[-10:],
            "last_result": self._last_result,
        }
        self._status_cache = (now_mono, result)
        return result

    async def run_backfill_once(
        self,
        dates_override: Optional[list[str]] = None,
        lookback_days: Optional[int] = None,
    ) -> BackfillRunResult:
        """Download and cache any missing 1m ThetaData days (safe to call concurrently)."""
        async with self._run_lock:
            started_iso = datetime.now(timezone.utc).isoformat()
            now_cst = self._now_provider()
            target_dates = (
                list(dates_override)
                if dates_override is not None
                else list_missing_cache_dates(
                    self._cache_dir,
                    ticker=self._ticker,
                    now_cst=now_cst,
                    lookback_days=lookback_days or self._lookback_days,
                    skip_dates=self._known_no_data_dates,
                )
            )
            res = BackfillRunResult(
                started_at_iso=started_iso,
                finished_at_iso=started_iso,
                ticker=self._ticker,
            )

            if not self._settings.thetadata_api_key.strip():
                res.errors["config"] = "THETADATA_API_KEY not configured"
                res.finished_at_iso = datetime.now(timezone.utc).isoformat()
                res.latest_cached_date = latest_cached_date(self._cache_dir, self._ticker)
                return res

            today_cst_str = now_cst.date().isoformat()
            for ds in target_dates:
                try:
                    logger.info("[EOD-BACKFILL] Fetching %s 1m ThetaData for %s...", self._ticker, ds)
                    await self._loader.load_day(self._ticker, ds, "1m")
                    folder = self._cache_dir / f"{self._ticker}_{ds}_1m"
                    if (folder / "bars.parquet").exists() and (folder / "chains.parquet").exists():
                        res.downloaded.append(ds)
                        logger.info("[EOD-BACKFILL] Cached %s %s_1m successfully.", self._ticker, ds)
                    else:
                        res.errors[ds] = "Fetched but not persisted to disk (market may still be open)"
                except SimulationDataError as exc:
                    msg = str(exc.message or exc)
                    if exc.status_code == 404 or "no data" in msg.lower() or "empty" in msg.lower():
                        if ds >= today_cst_str:
                            # Never permanently blacklist today on transient 15:25 CST ThetaData persist lag
                            logger.info(
                                "[EOD-BACKFILL] Today's %s EOD data not yet persisted (%s) — will retry until 18:00 CST.",
                                ds,
                                msg,
                            )
                            res.errors[ds] = f"Pending EOD persist: {msg}"
                        else:
                            logger.info("[EOD-BACKFILL] No market data for %s (holiday/closed): %s", ds, msg)
                            res.no_data_holidays.append(ds)
                            self._known_no_data_dates.add(ds)
                    else:
                        logger.warning("[EOD-BACKFILL] Failed %s (%s): %s", ds, exc.status_code, msg)
                        res.errors[ds] = msg
                except Exception as exc:
                    if is_thetadata_no_data_error(exc):
                        if ds >= today_cst_str:
                            logger.info(
                                "[EOD-BACKFILL] Today's %s EOD data returned transient no-data — will retry until 18:00 CST.",
                                ds,
                            )
                            res.errors[ds] = f"Pending EOD persist: {exc}"
                        else:
                            logger.info("[EOD-BACKFILL] No market data for %s (holiday/closed).", ds)
                            res.no_data_holidays.append(ds)
                            self._known_no_data_dates.add(ds)
                    else:
                        logger.warning("[EOD-BACKFILL] Unexpected error for %s: %s", ds, exc)
                        res.errors[ds] = str(exc)

            if res.downloaded:
                invalidate_desk_memory_caches()
                # Also refresh Crowded-Flow sync if available
                try:
                    from app.crowded_flow import sync_crowded_flow_dates
                    from app.models import CrowdedFlowSyncRequest

                    cf_req = CrowdedFlowSyncRequest(
                        ticker=self._ticker,
                        start_date=min(res.downloaded),
                        end_date=max(res.downloaded),
                    )
                    await asyncio.to_thread(
                        sync_crowded_flow_dates,
                        cf_req,
                        cache_dir=self._cache_dir,
                        api_key=self._settings.thetadata_api_key,
                    )
                except Exception as cf_exc:
                    logger.warning("[EOD-BACKFILL] Crowded-Flow sync warning: %s", cf_exc)
                if self._on_backfill_complete is not None:
                    try:
                        cb_res = self._on_backfill_complete(list(res.downloaded))
                        if asyncio.iscoroutine(cb_res):
                            await cb_res
                    except Exception as exc:
                        logger.warning("[EOD-BACKFILL] Post-backfill callback warning: %s", exc)

            res.finished_at_iso = datetime.now(timezone.utc).isoformat()
            res.latest_cached_date = latest_cached_date(self._cache_dir, self._ticker)
            self._last_result = res.to_dict()
            self._status_cache = None
            self._save_state()
            return res

    def start(self) -> None:
        if self._settings.mock_mode or not self._settings.thetadata_api_key.strip():
            logger.info("EodBackfillScheduler disabled (mock_mode=%s).", self._settings.mock_mode)
            return
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop(), name="eod-thetadata-backfill")
        logger.info(
            "EodBackfillScheduler started for %s (daily EOD @ %s + startup catch-up).",
            self._ticker,
            EOD_TRIGGER_TIME_CST.strftime("%H:%M CST"),
        )

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        # 1. Brief startup delay so live feeds & HTTP server initialize cleanly first
        await asyncio.sleep(15.0)
        try:
            await self.run_backfill_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[EOD-BACKFILL] Startup catch-up error: %s", exc)

        # 2. Periodic check every 15 minutes; automatically downloads right after 15:25 CST
        #    on trading days (and retries until 18:00 CST if ThetaData had a transient blip).
        while True:
            try:
                await asyncio.sleep(900.0)
                now_cst = self._now_provider()
                if not is_likely_trading_day(now_cst.date()):
                    continue
                if EOD_TRIGGER_TIME_CST <= now_cst.time() <= EOD_RETRY_CUTOFF_CST:
                    missing = list_missing_cache_dates(
                        self._cache_dir,
                        ticker=self._ticker,
                        now_cst=now_cst,
                        lookback_days=self._lookback_days,
                        skip_dates=self._known_no_data_dates,
                    )
                    if missing:
                        await self.run_backfill_once(dates_override=missing)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("[EOD-BACKFILL] Loop error: %s", exc)
