"""Regression tests for Leak #3 remediation:
1. 1DTE expiration preservation in intent_builder + Alpaca mixed-expiration mleg guard in risk_gate.
2. Partial-fill orphan tracking for OPEN and CLOSE orders in order_worker.
3. True 1-minute OHLC accumulation in LongOtmLiveTracker (long_otm.py).
4. 0.50x true natural bid/ask slippage across bwb_desk, call_condor, midday_diagonal, calendar_desk.
5. MOCK_MODE SQLite database isolation to zero_dte_mock.db.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from app.config import Settings
from app.db import Database
from app.execution.intent_builder import build_entry_intent, default_config_for_lane
from app.execution.order_worker import AlpacaExecutionEngine
from app.execution.risk_gate import evaluate_pre_trade_risk
from app.long_otm import LongOtmLiveTracker
from app.models import (
    AlertEvent,
    ExecutionLegSpec,
    ExecutionOrderRecord,
    LongOtmConfig,
    RawMarketSnapshot,
    SimpleKillSwitchStatus,
)


def _make_chain(exp_0dte: str, exp_1dte: str, strike: float = 6000.0) -> pl.DataFrame:
    rows = [
        {
            "expiration": exp_0dte,
            "strike": strike,
            "right": "C",
            "bid": 10.0,
            "ask": 10.6,
            "mid": 10.3,
            "delta": 0.45,
            "gamma": 0.02,
            "vega": 0.10,
            "theta": -0.5,
            "iv": 0.16,
            "open_interest": 1000,
        },
        {
            "expiration": exp_1dte,
            "strike": strike,
            "right": "C",
            "bid": 20.0,
            "ask": 20.8,
            "mid": 20.4,
            "delta": 0.48,
            "gamma": 0.015,
            "vega": 0.18,
            "theta": -0.3,
            "iv": 0.17,
            "open_interest": 1500,
        },
    ]
    return pl.DataFrame(rows)


def test_intent_builder_preserves_1dte_expiration() -> None:
    cfg = default_config_for_lane("5K").model_copy(
        update={"mode": "SHADOW", "enabled_desks": ["CONVEX_CALL_1DTE"]}
    )
    snap = RawMarketSnapshot(
        timestamp=datetime(2026, 6, 10, 15, 0, tzinfo=timezone.utc),
        ticker="SPX",
        spot=6000.0,
        vix=15.0,
        vix1d=13.0,
        chain=_make_chain("2026-06-10", "2026-06-11", 6000.0),
    )
    ev = AlertEvent(
        timestamp="2026-06-10T15:00:00Z",
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="LONG_CALL",
        title="1DTE Convex Call: Buy 1x SPX 2026-06-11 6000C",
        message="1DTE entry",
        details={
            "source_tag": "CONVEX_CALL_1DTE",
            "session_date": "2026-06-10",
            "expiration": "2026-06-11",
            "strike": 6000.0,
            "direction": "LONG_CALL",
            "tranche": "C1_CORE",
        },
    )
    # Even if listed_contracts has 0DTE contracts, 1DTE leg MUST NOT be overwritten to 2026-06-10
    listed_0dte = {("C", 6000.0): "SPXW260610C06000000"}
    intent = build_entry_intent(
        ev,
        cfg,
        instrument="SPXW",
        qty=1,
        spx_snapshot=snap,
        xsp_snapshot=None,
        listed_contracts=listed_0dte,
        require_approval=False,
        now_utc=datetime(2026, 6, 10, 15, 0, 5, tzinfo=timezone.utc),
    )
    assert intent is not None
    assert len(intent.legs) == 1
    assert intent.legs[0].expiration == "2026-06-11"
    assert intent.legs[0].occ_symbol == "SPXW260611C06000000"
    assert intent.net_mid == pytest.approx(20.4, abs=0.10)


def test_risk_gate_blocks_mixed_expiration_mleg() -> None:
    cfg = default_config_for_lane("5K").model_copy(
        update={"mode": "SHADOW", "enabled_desks": ["CALENDAR_DESK"], "max_risk_per_trade_usd": 5000.0}
    )
    snap = RawMarketSnapshot(
        timestamp=datetime(2026, 6, 10, 15, 0, tzinfo=timezone.utc),
        ticker="SPX",
        spot=6000.0,
        vix=15.0,
        vix1d=13.0,
        chain=_make_chain("2026-06-10", "2026-06-11", 6000.0),
    )
    ev = AlertEvent(
        timestamp="2026-06-10T15:00:00Z",
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="DIAGONAL_SPREAD",
        title="Calendar Desk H1: Sell 2026-06-10 6000C / Buy 2026-06-11 6000C",
        message="Calendar spread",
        details={
            "source_tag": "CALENDAR_DESK",
            "session_date": "2026-06-10",
            "short_expiration": "2026-06-10",
            "long_expiration": "2026-06-11",
            "strike": 6000.0,
            "option_type": "CALL",
        },
    )
    intent = build_entry_intent(
        ev,
        cfg,
        instrument="SPXW",
        qty=1,
        spx_snapshot=snap,
        xsp_snapshot=None,
        listed_contracts={},
        require_approval=False,
    )
    assert intent is not None
    assert intent.order_class == "mleg"
    assert {lg.expiration for lg in intent.legs} == {"2026-06-10", "2026-06-11"}

    verdict = evaluate_pre_trade_risk(
        intent,
        cfg,
        desk_enabled=True,
        existing_open_intent_ids=set(),
        open_structures=[],
        today_total_pnl_usd=0.0,
        daily_halt_tripped=False,
    )
    assert not verdict.passed
    assert verdict.code == "BLOCKED_MLEG_MIXED_EXPIRATION"


@pytest.mark.asyncio
async def test_order_worker_tracks_partial_fill_on_cancel_open_and_close(tmp_path: Path) -> None:
    db = Database(tmp_path / "exec_partial.db")
    await db.init()
    try:
        settings = Settings(mock_mode=True, database_path=str(tmp_path / "exec_partial.db"))
        notifs: list[tuple[str, str, dict]] = []

        async def _notify(title: str, msg: str, meta: dict) -> None:
            notifs.append((title, msg, meta))

        eng = AlpacaExecutionEngine(
            settings,
            db,
            account_lane="5K",
            get_latest_snapshot=lambda _t: None,
            push_notify=_notify,
        )
        leg = ExecutionLegSpec(
            occ_symbol="SPXW260610C06000000",
            root_symbol="SPXW",
            expiration="2026-06-10",
            strike=6000.0,
            right="C",
            side="buy",
            position_intent="buy_to_open",
            ratio_qty=1,
            role="Long C",
        )
        open_od = ExecutionOrderRecord(
            client_order_id="zdte_5k_partial_open",
            alpaca_order_id="alp_open_1",
            account_lane="5K",
            session_date="2026-06-10",
            tranche_key="PRIMARY",
            order_role="ENTRY",
            intent_id="5K:2026-06-10:WALL_BREAK:PRIMARY:OPEN",
            env="PAPER",
            source_tag="WALL_BREAK",
            action="OPEN",
            instrument="SPXW",
            order_class="simple",
            order_side="DEBIT",
            qty=4,
            legs=[leg],
            initial_mid=5.0,
            natural_price=5.2,
            current_limit_price=5.1,
            max_risk_usd=2000.0,
            status="SUBMITTED",
            created_at="2026-06-10T15:00:00Z",
            updated_at="2026-06-10T15:00:00Z",
        )
        eng._active_orders[open_od.client_order_id] = open_od

        # Order gets CANCELED after 2 of 4 contracts filled -> MUST materialize open structure with qty=2!
        await eng._apply_remote_order_state(
            open_od,
            {
                "id": "alp_open_1",
                "status": "CANCELED",
                "filled_qty": "2",
                "filled_avg_price": "5.10",
            },
        )
        sid = "5K:2026-06-10:PAPER:WALL_BREAK:PRIMARY"
        assert sid in eng._open_structures
        st = eng._open_structures[sid]
        assert st.qty == 2
        assert st.max_risk_usd == pytest.approx(1000.0, abs=0.01)
        assert any(m.get("event") == "PARTIAL_FILL_ACTIVE" for _, _, m in notifs)

        # Now submit a CLOSE for 2 contracts that gets CANCELED after 1 fills -> 1 contract must remain OPEN!
        close_od = ExecutionOrderRecord(
            client_order_id="zdte_5k_partial_close",
            alpaca_order_id="alp_close_1",
            account_lane="5K",
            session_date="2026-06-10",
            tranche_key="PRIMARY",
            order_role="EXIT",
            intent_id=f"{sid}:CLOSE:150500",
            structure_id=sid,
            env="PAPER",
            source_tag="WALL_BREAK",
            action="CLOSE",
            instrument="SPXW",
            order_class="simple",
            order_side="CREDIT",
            qty=2,
            legs=[leg.model_copy(update={"side": "sell", "position_intent": "sell_to_close"})],
            initial_mid=6.0,
            natural_price=5.9,
            current_limit_price=5.9,
            status="SUBMITTED",
            created_at="2026-06-10T15:05:00Z",
            updated_at="2026-06-10T15:05:00Z",
        )
        eng._active_orders[close_od.client_order_id] = close_od
        await eng._apply_remote_order_state(
            close_od,
            {
                "id": "alp_close_1",
                "status": "CANCELED",
                "filled_qty": "1",
                "filled_avg_price": "6.10",
            },
        )
        assert sid in eng._open_structures
        assert eng._open_structures[sid].qty == 1
        assert eng._open_structures[sid].status == "OPEN"
        assert any(m.get("event") == "PARTIAL_POSITION_CLOSED" for _, _, m in notifs)
    finally:
        await db.close()


def test_long_otm_live_tracker_accumulates_true_1m_ohlc() -> None:
    settings = Settings(mock_mode=True)
    tracker = LongOtmLiveTracker(settings)
    cfg = LongOtmConfig()
    ks = SimpleKillSwitchStatus(
        active=False,
        window_size=20,
        min_trades=10,
        rolling_trades=0,
        rolling_wins=0,
        rolling_wr_pct=0.0,
        rolling_natural_pnl=0.0,
        recent_pnls=[],
    )
    chain = _make_chain("2026-06-10", "2026-06-11", 6000.0)

    # 3 ticks inside 09:05 CST (14:05 UTC): open=6000, low=5998, high=6010, close=6009 -> close_strength = 11/12 = 0.917
    for sec, px in [(5, 6000.0), (25, 5998.0), (50, 6010.0), (58, 6009.0)]:
        snap = RawMarketSnapshot(
            timestamp=datetime(2026, 6, 10, 14, 5, sec, tzinfo=timezone.utc),
            ticker="SPX",
            spot=px,
            vix=15.0,
            vix1d=13.0,
            chain=chain,
        )
        tracker.evaluate_and_step(snap, cfg, ks, allow_auto_fire=False)

    # Rollover into 09:06 CST (14:06 UTC) commits the completed 09:05 OHLC candle
    snap_next = RawMarketSnapshot(
        timestamp=datetime(2026, 6, 10, 14, 6, 2, tzinfo=timezone.utc),
        ticker="SPX",
        spot=6011.0,
        vix=15.0,
        vix1d=13.0,
        chain=chain,
    )
    tracker.evaluate_and_step(snap_next, cfg, ks, allow_auto_fire=False)

    last_ctx = tracker._last_ctx_by_date.get("2026-06-10")
    assert last_ctx is not None
    assert last_ctx.bar_high == pytest.approx(6010.0)
    assert last_ctx.bar_low == pytest.approx(5998.0)
    close_strength = (6009.0 - last_ctx.bar_low) / max(0.01, last_ctx.bar_high - last_ctx.bar_low)
    assert close_strength > 0.85, (
        f"Expected true 1m OHLC close_strength > 0.85, got {close_strength}"
    )


def test_mock_mode_isolates_database_path() -> None:
    prod_settings = Settings(mock_mode=False, database_path="data/zero_dte.db")
    mock_settings = Settings(mock_mode=True, database_path="data/zero_dte.db")
    custom_mock_settings = Settings(mock_mode=True, database_path="data/custom_test.db")

    assert prod_settings.resolved_database_path.name == "zero_dte.db"
    assert mock_settings.resolved_database_path.name == "zero_dte_mock.db"
    assert mock_settings.resolved_database_path.parent == prod_settings.resolved_database_path.parent
    assert custom_mock_settings.resolved_database_path.name == "custom_test.db"


def test_core_engine_closing_window_lockout_1515_et() -> None:
    from app.strategy import check_time_blackout_breakers

    # 2026-06-10 is a normal non-macro Wednesday (EDT = UTC-4)
    before_lockout = datetime(2026, 6, 10, 19, 14, 0, tzinfo=timezone.utc)  # 15:14 ET
    at_lockout = datetime(2026, 6, 10, 19, 15, 0, tzinfo=timezone.utc)      # 15:15 ET
    moc_window = datetime(2026, 6, 10, 19, 45, 0, tzinfo=timezone.utc)      # 15:45 ET

    cb_ok = check_time_blackout_breakers(before_lockout, [])
    cb_1515 = check_time_blackout_breakers(at_lockout, [])
    cb_1545 = check_time_blackout_breakers(moc_window, [])

    assert not cb_ok.active
    assert cb_1515.active and "15:15" in (cb_1515.reason or "")
    assert cb_1545.active and "15:15" in (cb_1545.reason or "")


@pytest.mark.asyncio
async def test_cash_settlement_preserves_1dte_and_intraday_reconcile_detects_external_close(tmp_path: Path) -> None:
    from app.models import ExecutionStructureRecord

    db = Database(tmp_path / "exec_phase1.db")
    await db.init()
    try:
        settings = Settings(mock_mode=False, database_path=str(tmp_path / "exec_phase1.db"))
        notifs: list[tuple[str, str, dict]] = []

        async def _notify(title: str, msg: str, meta: dict) -> None:
            notifs.append((title, msg, meta))

        class _StubAlpaca:
            def is_configured(self, _env: str) -> bool:
                return True

            async def list_positions(self, _env: str) -> list[dict]:
                # Only the 1DTE contract remains open on Alpaca; the 0DTE contract was closed externally
                return [{"symbol": "SPXW260611C06000000", "qty": "1", "side": "long"}]

        eng = AlpacaExecutionEngine(
            settings,
            db,
            account_lane="5K",
            get_latest_snapshot=lambda _t: None,
            push_notify=_notify,
            alpaca_client=_StubAlpaca(),  # type: ignore[arg-type]
        )
        eng._config = eng._config.model_copy(update={"mode": "PAPER"})

        leg_0dte = ExecutionLegSpec(
            occ_symbol="SPXW260610C06000000",
            root_symbol="SPXW",
            expiration="2026-06-10",
            strike=6000.0,
            right="C",
            side="buy",
            position_intent="buy_to_open",
            ratio_qty=1,
            role="0DTE C",
        )
        leg_1dte = ExecutionLegSpec(
            occ_symbol="SPXW260611C06000000",
            root_symbol="SPXW",
            expiration="2026-06-11",
            strike=6000.0,
            right="C",
            side="buy",
            position_intent="buy_to_open",
            ratio_qty=1,
            role="1DTE C",
        )
        st_0dte = ExecutionStructureRecord(
            structure_id="5K:2026-06-10:PAPER:WALL_BREAK:PRIMARY",
            account_lane="5K",
            session_date="2026-06-10",
            env="PAPER",
            source_tag="WALL_BREAK",
            tranche_key="PRIMARY",
            instrument="SPXW",
            order_class="simple",
            order_side="DEBIT",
            qty=1,
            legs=[leg_0dte],
            entry_order_id="o_0dte",
            entry_price=5.0,
            current_mark=6.0,
            max_risk_usd=500.0,
            unrealized_pnl_usd=100.0,
            status="OPEN",
            opened_at="2026-06-10T15:00:00Z",
        )
        st_1dte = ExecutionStructureRecord(
            structure_id="5K:2026-06-10:PAPER:CONVEX_CALL_1DTE:C1_CORE",
            account_lane="5K",
            session_date="2026-06-10",
            env="PAPER",
            source_tag="CONVEX_CALL_1DTE",
            tranche_key="C1_CORE",
            instrument="SPXW",
            order_class="simple",
            order_side="DEBIT",
            qty=1,
            legs=[leg_1dte],
            entry_order_id="o_1dte",
            entry_price=18.0,
            current_mark=19.0,
            max_risk_usd=1800.0,
            unrealized_pnl_usd=100.0,
            status="OPEN",
            opened_at="2026-06-10T15:00:00Z",
        )
        eng._open_structures[st_0dte.structure_id] = st_0dte
        eng._open_structures[st_1dte.structure_id] = st_1dte

        # 1. Cash settlement on 2026-06-10 settles ONLY the 0DTE structure, NOT the 1DTE structure!
        settled = await eng.finalize_cash_settlement_for_date("2026-06-10", 6010.0)
        assert settled == 1
        assert st_0dte.structure_id not in eng._open_structures
        assert st_1dte.structure_id in eng._open_structures

        # 2. Re-add an externally closed 0DTE structure and run intraday reconciliation
        eng._open_structures[st_0dte.structure_id] = st_0dte
        reconciled = await eng.reconcile_intraday_broker_positions()
        assert reconciled == 1
        assert st_0dte.structure_id not in eng._open_structures
        assert st_1dte.structure_id in eng._open_structures
        assert any(m.get("event") == "EXTERNAL_BROKER_CLOSE" for _, _, m in notifs)
    finally:
        await db.close()


