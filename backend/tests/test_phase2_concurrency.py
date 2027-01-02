"""Phase 2 Concurrency, EOD Cache Invalidation, SQLite Aggregation, & Housekeeping Tests."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import polars as pl
import pytest

from app import convex_call_1dte, opening_bell_scalp, strategy, vertical_desk
from app.config import Settings
from app.consolidated_alerts import normalize_db_alert_fallback
from app.db import Database
from app.eod_backfill import EodBackfillScheduler, invalidate_desk_memory_caches
from app.main import EngineRuntime
from app.models import (
    AlertEvent,
    ExecutionLegSpec,
    ExecutionStructureRecord,
    RawMarketSnapshot,
    TradeTicket,
)
from app.simulation import SimulationDataError
from app.wall_break import WallBreakLiveBarTracker

CENTRAL_TZ = ZoneInfo("America/Chicago")


def test_phase2_eod_cache_invalidation_and_negative_hl_cache(tmp_path: Path) -> None:
    """Negative (None, None) HL lookups are cached and invalidate_desk_memory_caches clears all desk caches."""
    empty_cache = tmp_path / "empty_cache"
    empty_cache.mkdir()

    # 1. Misses are cached for strategy & opening_bell_scalp
    h1, l1 = strategy.load_prior_day_high_low(empty_cache, "SPX", "2026-06-15")
    assert (h1, l1) == (None, None)
    assert (str(empty_cache), "SPX", "2026-06-15") in strategy._PRIOR_DAY_HL_CACHE

    h2, l2 = opening_bell_scalp.get_prior_day_hl(empty_cache, "2026-06-15", "SPX")
    assert (h2, l2) == (None, None)
    assert (str(empty_cache), "SPX", "2026-06-15") in opening_bell_scalp._PRIOR_DAY_HL_CACHE

    # Seed vertical_desk & convex_call_1dte caches
    with vertical_desk._INDEX_LOCK:
        vertical_desk._PREV_RET_CACHE["SPX::dummy"] = {"2026-06-15": 0.5}
        vertical_desk._SMA200_CACHE["SPX::dummy"] = {"2026-06-15": (5800.0, True)}
    with convex_call_1dte._INDEX_LOCK:
        convex_call_1dte._DOWN3D_MEM_CACHE[(str(empty_cache), "SPX:2026-06-15")] = (False, [], [])
        convex_call_1dte._SMA50_MEM_CACHE[(str(empty_cache), "SPX:2026-06-15:50")] = (None, 0)

    # 2. invalidate_desk_memory_caches clears ALL of them cleanly
    invalidate_desk_memory_caches()
    assert len(strategy._PRIOR_DAY_HL_CACHE) == 0
    assert len(opening_bell_scalp._PRIOR_DAY_HL_CACHE) == 0
    assert len(vertical_desk._PREV_RET_CACHE) == 0
    assert len(vertical_desk._SMA200_CACHE) == 0
    assert len(convex_call_1dte._DOWN3D_MEM_CACHE) == 0
    assert len(convex_call_1dte._SMA50_MEM_CACHE) == 0


@pytest.mark.asyncio
async def test_phase2_eod_backfill_never_blacklists_today(tmp_path: Path) -> None:
    """Transient 15:25 CST 404/no-data errors for today must NOT blacklist today in _known_no_data_dates."""
    today_cst = datetime(2026, 6, 15, 15, 26, 0, tzinfo=CENTRAL_TZ)
    loader = AsyncMock()
    loader.load_day.side_effect = SimulationDataError("No data available yet", status_code=404)

    settings = Settings(
        mock_mode=False,
        thetadata_api_key="test-key",
        thetadata_cache_dir=str(tmp_path / "cache"),
        database_path=str(tmp_path / "db.sqlite"),
    )
    sched = EodBackfillScheduler(
        settings=settings,
        loader=loader,
        state_path=tmp_path / "eod_state.json",
        now_provider=lambda: today_cst,
    )
    res = await sched.run_backfill_once(dates_override=["2026-06-12", "2026-06-15"])
    # Past date 2026-06-12 -> blacklisted as holiday/no-data
    assert "2026-06-12" in res.no_data_holidays
    assert "2026-06-12" in sched._known_no_data_dates
    # Today 2026-06-15 -> NOT blacklisted (recorded as retryable error instead)
    assert "2026-06-15" not in res.no_data_holidays
    assert "2026-06-15" not in sched._known_no_data_dates
    assert "2026-06-15" in res.errors


@pytest.mark.asyncio
async def test_phase2_sql_sum_execution_realized_pnl_and_atomic_position_close(tmp_path: Path) -> None:
    """SQLite sum_execution_realized_pnl preserves entry_order_id dedup, cutoffs & partial closes;
    update_position_mark enforces WHERE status='OPEN'."""
    db = Database(tmp_path / "phase2.db")
    await db.init()
    try:
        leg = ExecutionLegSpec(
            occ_symbol="SPXW260615P06000000",
            root_symbol="SPXW",
            expiration="2026-06-15",
            strike=6000.0,
            right="P",
            side="sell",
            position_intent="sell_to_open",
            ratio_qty=1,
            bid=2.0,
            ask=2.2,
            mid=2.1,
        )
        # Closed trade 1 (before cutoff)
        await db.upsert_execution_structure(
            ExecutionStructureRecord(
                structure_id="s-old",
                account_lane="5K",
                session_date="2026-06-10",
                env="PAPER",
                source_tag="LAST_30_MINS",
                tranche_key="LAST_30_MINS",
                instrument="SPXW",
                strategy_label="Bull Put",
                order_class="simple",
                order_side="CREDIT",
                legs=[leg],
                qty=1,
                entry_order_id="oid-old",
                entry_fill_price=2.0,
                max_risk_usd=800.0,
                opened_at="2026-06-10T19:30:00Z",
                closed_at="2026-06-10T20:00:00Z",
                status="CLOSED",
                realized_pnl_usd=150.0,
            )
        )
        # Closed trade 2 + duplicate structure sharing same entry_order_id (dedup must count latest only)
        await db.upsert_execution_structure(
            ExecutionStructureRecord(
                structure_id="s-dup-1",
                account_lane="5K",
                session_date="2026-06-15",
                env="PAPER",
                source_tag="LAST_30_MINS",
                tranche_key="LAST_30_MINS",
                instrument="SPXW",
                strategy_label="Bull Put",
                order_class="simple",
                order_side="CREDIT",
                legs=[leg],
                qty=1,
                entry_order_id="oid-dup",
                entry_fill_price=2.0,
                max_risk_usd=800.0,
                opened_at="2026-06-15T19:30:00Z",
                closed_at="2026-06-15T20:00:00Z",
                status="CLOSED",
                realized_pnl_usd=200.0,
            )
        )
        await db.upsert_execution_structure(
            ExecutionStructureRecord(
                structure_id="s-dup-2",
                account_lane="5K",
                session_date="2026-06-15",
                env="PAPER",
                source_tag="LAST_30_MINS",
                tranche_key="LAST_30_MINS",
                instrument="SPXW",
                strategy_label="Bull Put",
                order_class="simple",
                order_side="CREDIT",
                legs=[leg],
                qty=1,
                entry_order_id="oid-dup",
                entry_fill_price=2.0,
                max_risk_usd=800.0,
                opened_at="2026-06-15T19:31:00Z",
                closed_at="2026-06-15T20:01:00Z",
                status="CLOSED",
                realized_pnl_usd=225.0,
            )
        )
        # Open structure with partial close realized P&L (+75.0)
        await db.upsert_execution_structure(
            ExecutionStructureRecord(
                structure_id="s-partial",
                account_lane="5K",
                session_date="2026-06-15",
                env="PAPER",
                source_tag="GAMMA_FLIP",
                tranche_key="GAMMA_FLIP",
                instrument="SPXW",
                strategy_label="Gamma-Flip",
                order_class="simple",
                order_side="DEBIT",
                legs=[leg],
                qty=1,
                entry_order_id="oid-partial",
                entry_fill_price=5.0,
                max_risk_usd=500.0,
                opened_at="2026-06-15T15:00:00Z",
                status="OPEN",
                realized_pnl_usd=75.0,
            )
        )
        # Different lane (3K) — must be excluded from 5K sum
        await db.upsert_execution_structure(
            ExecutionStructureRecord(
                structure_id="s-3k",
                account_lane="3K",
                session_date="2026-06-15",
                env="PAPER",
                source_tag="VERTICAL_DESK",
                tranche_key="V1",
                instrument="XSP",
                strategy_label="V1",
                order_class="simple",
                order_side="DEBIT",
                legs=[leg],
                qty=1,
                entry_order_id="oid-3k",
                entry_fill_price=1.0,
                max_risk_usd=100.0,
                opened_at="2026-06-15T15:00:00Z",
                closed_at="2026-06-15T16:00:00Z",
                status="CLOSED",
                realized_pnl_usd=999.0,
            )
        )

        total_all = await db.sum_execution_realized_pnl(account_lane="5K", env="PAPER", reset_cutoff="")
        assert total_all == pytest.approx(150.0 + 225.0 + 75.0)

        total_after_reset = await db.sum_execution_realized_pnl(
            account_lane="5K", env="PAPER", reset_cutoff="2026-06-15T00:00:00Z"
        )
        assert total_after_reset == pytest.approx(225.0 + 75.0)

        # Atomic position close: second close must NOT overwrite status/closed_at of an already-closed position
        tk = TradeTicket(
            strategy="LONG_CALL",
            expiration="2026-06-15",
            short_strike=6010.0,
            long_strike=6010.0,
            short_delta=0.40,
            credit=4.0,
            max_risk=400.0,
            take_profit=8.0,
            stop_loss=2.4,
            status="ACTIONABLE",
            rationale="test",
        )
        pos = await db.create_position("SPX", tk, "2026-06-15T14:00:00Z")
        await db.update_position_mark(pos.id, 8.0, 400.0, 100.0, status="CLOSED_TP", closed_at="2026-06-15T14:30:00Z")
        # Racing manual close arrives after mechanical TP close -> must be a no-op
        await db.update_position_mark(pos.id, 2.0, -200.0, -50.0, status="CLOSED_MANUAL", closed_at="2026-06-15T14:31:00Z")
        after = await db.get_position_by_id(pos.id)
        assert after is not None
        assert after.status == "CLOSED_TP"
        assert after.closed_at == "2026-06-15T14:30:00Z"
    finally:
        await db.close()


def test_phase2_consolidated_fallback_regex_and_keys() -> None:
    """_VERT_RE handles 6010P/5995P format and WALL_BREAK / GAMMA_FLIP use primary_15w, max_risk, stop_loss_risk."""
    ev_wb = AlertEvent(
        id=10,
        timestamp="2026-06-15T18:10:00+00:00",
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="BEAR_PUT_DEBIT",
        title="NEG_GEX Wall-Break Bear Put (15w • 6010P/5995P)",
        message="BUY 6010P / SELL 5995P",
        details={
            "source_tag": "WALL_BREAK",
            "session_date": "2026-06-15",
            "time_cst": "13:10:00 CST",
            "direction": "BEAR_PUT_SPREAD",
            "spot": 6008.0,
            "primary_15w": "BUY 6010P/5995P @ $5.20 Limit",
            "debit_limit": 5.20,
            "max_risk": 520.0,
        },
    )
    wb_item = normalize_db_alert_fallback(ev_wb)
    assert wb_item is not None
    assert len(wb_item.legs) == 2
    assert wb_item.legs[0].strike == 6010.0 and wb_item.legs[0].option_type == "PUT"
    assert wb_item.legs[1].strike == 5995.0 and wb_item.legs[1].option_type == "PUT"
    assert wb_item.max_risk_label == "$520 / ct"

    ev_gf = AlertEvent(
        id=11,
        timestamp="2026-06-15T15:10:00+00:00",
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="LONG_CALL",
        title="Gamma-Flip Cross LONG_CALL 6020C",
        message="BUY 1x SPX 6020C",
        details={
            "source_tag": "GAMMA_FLIP",
            "session_date": "2026-06-15",
            "time_cst": "10:10:00 CST",
            "direction": "LONG_CALL",
            "spot": 6015.0,
            "primary_ticket": "BUY 1x SPX 2026-06-15 6020C @ $5.00",
            "entry_ask": 5.00,
            "stop_loss_risk": 175.0,
        },
    )
    gf_item = normalize_db_alert_fallback(ev_gf)
    assert gf_item is not None
    assert gf_item.max_risk_label == "SL ~$175"


@pytest.mark.asyncio
async def test_phase2_rollover_pruning_and_desk_isolation(tmp_path: Path) -> None:
    """Session-rollover prunes prior-day keys and one crashing desk never aborts subsequent desks."""
    # 1. WallBreakLiveBarTracker prunes prior-day sessions
    wb_tr = WallBreakLiveBarTracker()
    wb_tr._get_or_create("SPX", "2026-06-12")
    assert ("SPX", "2026-06-12") in wb_tr._sessions
    wb_tr._get_or_create("SPX", "2026-06-15")
    assert ("SPX", "2026-06-12") not in wb_tr._sessions
    assert ("SPX", "2026-06-15") in wb_tr._sessions

    # 2. EngineRuntime prunes prior-day dicts & isolates desk exceptions
    cfg = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "iso.db"),
        thetadata_cache_dir=str(tmp_path / "cache"),
        live_ticks_dir=str(tmp_path / "ticks"),
        skip_startup_ks_seed=True,
    )
    rt = EngineRuntime(cfg)
    await rt.db.init()
    try:
        rt._session_day_opens[("SPX", "2026-06-12")] = 5950.0
        rt._session_day_opens[("SPX", "2026-06-15")] = 6000.0
        rt._gap_up_trap_ib_spots_by_date["2026-06-12"] = [5950.0]
        rt._gap_up_trap_ib_spots_by_date["2026-06-15"] = [6000.0]

        called_after_crash = {"ran": False}

        async def _boom(*_args, **_kwargs):
            raise RuntimeError("simulated desk crash")

        async def _ok(*_args, **_kwargs):
            called_after_crash["ran"] = True

        rt._evaluate_opening_bell_scalp_auto_alert = _boom  # type: ignore[method-assign]
        rt._evaluate_long_strangle_auto_alert = _ok  # type: ignore[method-assign]

        ts_utc = datetime(2026, 6, 15, 15, 0, 0, tzinfo=timezone.utc)
        chain = pl.DataFrame(
            [
                {"expiration": "2026-06-15", "strike": 6000.0, "right": "C", "bid": 5.0, "ask": 5.2, "mid": 5.1, "delta": 0.5, "gamma": 0.02, "iv": 16.0, "open_interest": 500.0},
                {"expiration": "2026-06-15", "strike": 6000.0, "right": "P", "bid": 5.0, "ask": 5.2, "mid": 5.1, "delta": -0.5, "gamma": 0.02, "iv": 16.0, "open_interest": 500.0},
            ]
        )
        snap = RawMarketSnapshot(
            ticker="SPX", timestamp=ts_utc, spot=6000.0, vix=16.0, vix1d=14.0, chain=chain, source="THETADATA"
        )
        await rt._process_snapshot(snap)

        assert ("SPX", "2026-06-12") not in rt._session_day_opens
        assert ("SPX", "2026-06-15") in rt._session_day_opens
        assert "2026-06-12" not in rt._gap_up_trap_ib_spots_by_date
        assert called_after_crash["ran"] is True
    finally:
        await rt.db.close()
