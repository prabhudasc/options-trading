"""Phase 1 Pre-Live Safety Regression Suite.

Covers:
1. Intraday desk ticket restart persistence & rehydration (SQLite app_settings).
2. Execution-level failsafe stop/deadline firing ONLY on actively managed desks.
3. 1DTE CONVEX_CALL_1DTE Day T+1 exit alert formatting & cross-day AlertDispatcher routing.
4. Real OPRA exchange timestamps (quote_epoch), two-tier freshness (15s chain / 60s leg), & gRPC close.
5. Zero-bid glitch immunity ($0.00 / $4.00 ignored; $0.00 / $0.10 requires 2 consecutive polls).
6. NaN/inf quant_engine guards, fail-closed vix1d == 0.0, strict_missing_data, & vertical_desk open/SMA200 fail-closed.
7. NYSE half-day parity (12:00 CST settlement & afternoon desk / MIDDAY_BUTTERFLY block).
8. Kill-switch fixes (VerticalDesk date import, rearm clearing & rearm_watermark_date, atomic JSON & corrupt logging).
"""

from __future__ import annotations

import logging
import math
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import polars as pl
import pytest

from app.alerts import AlertDispatcher
from app.config import Settings
from app.convex_call_1dte import format_convex_call_exit_alert_event
from app.db import Database
from app.execution.intent_builder import build_entry_intent, compute_max_leg_quote_age_seconds
from app.execution.order_worker import AlpacaExecutionEngine
from app.execution.risk_gate import evaluate_pre_trade_risk
from app.gamma_flip import (
    GammaFlipKillSwitchManager,
    evaluate_scalp_exit_step,
    mark_live_option_bid_guarded,
)
from app.ingestion import ThetaDataFeed, reset_shared_theta_client
from app.iron_condor import IronCondorKillSwitchManager, evaluate_iron_condor_readiness
from app.last10m import Last10mKillSwitchManager
from app.last30m import evaluate_strategy_h_gates
from app.last5m import Last5mKillSwitchManager
from app.long_strangle import update_long_strangle_live_mtm
from app.main import EngineRuntime
from app.midday_butterfly import (
    MiddayButterflyKillSwitchManager,
    evaluate_midday_butterfly_gates,
)
from app.models import (
    AlertEvent,
    AlpacaAccountSnapshot,
    ExecutionConfig,
    ExecutionIntentRecord,
    ExecutionLegSpec,
    ExecutionStructureRecord,
    GammaFlipCandidate,
    GammaFlipTriggeredAlert,
    LongStrangleSignal,
    RawMarketSnapshot,
    TrackedPosition,
)
from app.predicted_close import build_post_moc_signal
from app.quant_engine import compute_expected_move, compute_gex_metrics, synthesize_vix1d_from_chain
from app.safety_utils import atomic_write_json, is_valid_live_option_quote, resolve_live_exit_bid, safe_read_json
from app.strategy import evaluate_mechanical_exit
from app.vertical_desk import VerticalDeskKillSwitchManager, evaluate_vertical_desk_live
from app.wall_break import WallBreakKillSwitchManager, evaluate_wall_break_live

CENTRAL_TZ = ZoneInfo("America/Chicago")


def _sample_gf_alert(session_date: str) -> GammaFlipTriggeredAlert:
    cand = GammaFlipCandidate(
        strategy="LONG_CALL",
        right="C",
        expiration=session_date,
        strike=6010.0,
        delta_tier="45D_OTM",
        bid=5.00,
        ask=5.20,
        mid=5.10,
        limit_entry=5.15,
        spread_cost=0.20,
        spread_pct=3.9,
        delta=0.45,
        gamma=0.02,
        iv=16.0,
        max_risk_contract=520.0,
        limit_risk_contract=515.0,
        stop_loss_price=3.38,
        stop_loss_risk_contract=182.0,
        trail_arm_price=7.28,
        trail_floor_price=5.98,
        take_profit_price=10.40,
        time_stop_minutes=45,
        breakeven=6015.20,
        gamma_flip_level=6005.0,
        dist_from_gflip_pts=5.0,
        passes_liquidity_guard=True,
        passes_risk_cap=True,
        order_ticket_text=f"BUY 1x SPX {session_date} 6010C @ $5.20",
    )
    return GammaFlipTriggeredAlert(
        alert_id=101,
        session_date=session_date,
        triggered_at=f"{session_date}T15:00:00+00:00",
        triggered_time_cst="10:00:00 CST",
        ticker="SPX",
        direction="LONG_CALL",
        spot_at_trigger=6010.0,
        gamma_flip_level=6005.0,
        net_gex=-1.2e9,
        vix=18.0,
        ema9=6008.0,
        atr14=4.5,
        mom5=3.2,
        primary=cand,
        status="OPEN",
        current_bid=6.50,
        peak_bid=7.40,
        trail_armed=True,
        active_stop_price=5.98,
    )


@pytest.mark.asyncio
async def test_phase1_intraday_ticket_restart_recovery(tmp_path: Path) -> None:
    """Active intraday desk tickets (e.g. GAMMA_FLIP with trail_armed) persist & rehydrate across restart."""
    today_cst = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
    db_path = tmp_path / "restart.db"
    cfg = Settings(
        mock_mode=True,
        database_path=str(db_path),
        thetadata_cache_dir=str(tmp_path / "cache"),
        live_ticks_dir=str(tmp_path / "ticks"),
        skip_startup_ks_seed=True,
    )

    rt1 = EngineRuntime(cfg)
    await rt1.db.init()
    gf = _sample_gf_alert(today_cst)
    rt1._gamma_flip_fired_by_date[today_cst] = gf
    await rt1._persist_intraday_desk_tickets(today_cst)
    await rt1.db.close()

    # Boot fresh EngineRuntime against the same SQLite DB
    rt2 = EngineRuntime(cfg)
    await rt2.start()
    try:
        restored = rt2._gamma_flip_fired_by_date.get(today_cst)
        assert restored is not None
        assert restored.status == "OPEN"
        assert restored.trail_armed is True
        assert restored.peak_bid == 7.40
        assert restored.active_stop_price == 5.98
        assert today_cst in rt2._gamma_flip_fired_dates_from_db
    finally:
        await rt2.stop()


@pytest.mark.asyncio
async def test_phase1_execution_failsafe_active_desks_only(tmp_path: Path) -> None:
    """Execution failsafe fields populate ONLY on actively managed desks and fire urgent close on breach."""
    s_date = "2026-06-15"
    ts_utc = datetime(2026, 6, 15, 14, 40, 0, tzinfo=timezone.utc)
    chain = pl.DataFrame(
        [
            {"expiration": s_date, "strike": 6010.0, "right": "C", "bid": 5.0, "ask": 5.2, "mid": 5.1, "delta": 0.45, "gamma": 0.02, "iv": 16.0, "open_interest": 1000.0},
            {"expiration": s_date, "strike": 6000.0, "right": "P", "bid": 2.0, "ask": 2.2, "mid": 2.1, "delta": -0.30, "gamma": 0.02, "iv": 16.0, "open_interest": 1000.0},
            {"expiration": s_date, "strike": 5990.0, "right": "P", "bid": 0.5, "ask": 0.6, "mid": 0.55, "delta": -0.10, "gamma": 0.01, "iv": 16.0, "open_interest": 1000.0},
        ]
    )
    snap = RawMarketSnapshot(
        ticker="SPX", timestamp=ts_utc, spot=6010.0, vix=17.0, vix1d=14.0, chain=chain, source="THETADATA"
    )
    exec_cfg = ExecutionConfig(mode="SHADOW", instrument="SPXW", preset="CUSTOM")

    # 1. Active desk (GAMMA_FLIP) gets failsafe_stop_price + failsafe_deadline_utc
    gf_ev = AlertEvent(
        id=1,
        timestamp=ts_utc.isoformat(),
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="LONG_CALL",
        title="Gamma-Flip LONG_CALL 6010C",
        message=f"BUY 1x SPX {s_date} 6010C @ $5.20",
        details={
            "source_tag": "GAMMA_FLIP",
            "session_date": s_date,
            "expiration": s_date,
            "strike": 6010.0,
            "option_type": "CALL",
            "stop_loss_price": 3.38,
        },
    )
    gf_intent = build_entry_intent(
        gf_ev,
        exec_cfg,
        instrument="SPXW",
        qty=1,
        spx_snapshot=snap,
        xsp_snapshot=None,
        listed_contracts={},
        require_approval=False,
        now_utc=ts_utc,
    )
    assert gf_intent is not None
    # SPXW >= $3.00 rounds to nearest $0.10 tick (3.38 -> 3.40)
    assert gf_intent.failsafe_stop_price == pytest.approx(3.40)
    assert gf_intent.failsafe_deadline_utc is not None

    # 2. Defined-risk hold-to-expiry desk (LAST_30_MINS) keeps BOTH failsafe fields as None
    l30_ev = AlertEvent(
        id=2,
        timestamp=ts_utc.isoformat(),
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="BULL_PUT_SPREAD",
        title="Last 30 Mins Bull Put 6000/5990P",
        message="SELL 6000P / BUY 5990P",
        details={
            "source_tag": "LAST_30_MINS",
            "session_date": s_date,
            "expiration": s_date,
            "primary_10w": "6000/5990P (10-Wide)",
        },
    )
    l30_intent = build_entry_intent(
        l30_ev,
        exec_cfg,
        instrument="SPXW",
        qty=1,
        spx_snapshot=snap,
        xsp_snapshot=None,
        listed_contracts={},
        require_approval=False,
        now_utc=ts_utc,
    )
    assert l30_intent is not None
    assert l30_intent.failsafe_stop_price is None
    assert l30_intent.failsafe_deadline_utc is None

    # 3. Verify _evaluate_execution_failsafes ignores $0.00 glitch bid and triggers on genuine breach
    db = Database(tmp_path / "exec_fs.db")
    await db.init()
    try:
        glitch_snap = RawMarketSnapshot(
            ticker="SPX",
            timestamp=ts_utc,
            spot=6010.0,
            vix=17.0,
            vix1d=14.0,
            chain=pl.DataFrame(
                [{"expiration": s_date, "strike": 6010.0, "right": "C", "bid": 0.0, "ask": 4.20, "mid": 2.10, "delta": 0.30, "gamma": 0.01, "iv": 16.0, "open_interest": 500.0}]
            ),
            source="THETADATA",
        )
        breach_snap = RawMarketSnapshot(
            ticker="SPX",
            timestamp=ts_utc,
            spot=6002.0,
            vix=17.0,
            vix1d=14.0,
            chain=pl.DataFrame(
                [{"expiration": s_date, "strike": 6010.0, "right": "C", "bid": 3.00, "ask": 3.20, "mid": 3.10, "delta": 0.25, "gamma": 0.01, "iv": 16.0, "open_interest": 500.0}]
            ),
            source="THETADATA",
        )
        cur_snap = [glitch_snap]
        eng = AlpacaExecutionEngine(
            Settings(mock_mode=True, database_path=str(tmp_path / "exec_fs.db")),
            db,
            get_latest_snapshot=lambda _t: cur_snap[0],
        )
        eng._config = ExecutionConfig(mode="SHADOW", instrument="SPXW")
        st_active = ExecutionStructureRecord(
            structure_id="st-gf-1",
            session_date=s_date,
            env="SHADOW",
            source_tag="GAMMA_FLIP",
            tranche_key="GAMMA_FLIP",
            instrument="SPXW",
            strategy_label="Gamma-Flip",
            order_class="simple",
            order_side="DEBIT",
            legs=[
                ExecutionLegSpec(
                    occ_symbol="SPXW260615C06010000",
                    root_symbol="SPXW",
                    expiration=s_date,
                    strike=6010.0,
                    right="C",
                    side="buy",
                    position_intent="buy_to_open",
                    ratio_qty=1,
                    bid=5.0,
                    ask=5.2,
                    mid=5.1,
                )
            ],
            qty=1,
            entry_order_id="cid-1",
            entry_fill_price=5.15,
            max_risk_usd=515.0,
            opened_at=ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            status="OPEN",
            failsafe_stop_price=3.38,
            failsafe_deadline_utc="2026-06-15T19:45:00Z",
        )
        eng._open_structures["st-gf-1"] = st_active
        await db.upsert_execution_structure(st_active)

        # Glitched $0.00 / $4.20 bid must NOT trigger failsafe
        fired_glitch = await eng._evaluate_execution_failsafes(now_utc=ts_utc)
        assert fired_glitch == 0
        assert eng._open_structures["st-gf-1"].status == "OPEN"

        # Genuine $3.00 / $3.20 (mid $3.10 <= $3.38 stop) triggers EXEC_FAILSAFE_STOP
        cur_snap[0] = breach_snap
        fired_breach = await eng._evaluate_execution_failsafes(now_utc=ts_utc)
        assert fired_breach == 1
        assert "st-gf-1" not in eng._open_structures
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_phase1_convex_call_1dte_exit_alert_and_cross_day_routing(tmp_path: Path) -> None:
    """Day T+1 1DTE exit alerts format cleanly and pass AlertDispatcher._is_live_desk_event."""
    ev_morn = format_convex_call_exit_alert_event(
        entry_session_date="2026-06-15",
        expiration="2026-06-16",
        tranche="C1_VIX1D_INV",
        strike=6050.0,
        exit_reason="MORN_0930_EXIT",
        exit_bid=8.40,
        entry_ask=5.00,
        net_pnl_usd=338.70,
        ts_iso="2026-06-16T14:30:05+00:00",
    )
    assert ev_morn.event_type == "EXIT_TIME_STOP"
    assert ev_morn.details["source_tag"] == "CONVEX_CALL_1DTE"
    assert ev_morn.details["session_date"] == "2026-06-15"

    ev_trail = format_convex_call_exit_alert_event(
        entry_session_date="2026-06-15",
        expiration="2026-06-16",
        tranche="C1_VIX1D_INV",
        strike=6050.0,
        exit_reason="TRAIL_STOP_40PCT",
        exit_bid=9.00,
        entry_ask=5.00,
        net_pnl_usd=398.70,
        ts_iso="2026-06-16T15:10:00+00:00",
    )
    assert ev_trail.event_type == "EXIT_TRAILING_STOP"

    db = Database(tmp_path / "alerts_1dte.db")
    await db.init()
    try:
        day_t_plus_1_rth = datetime(2026, 6, 16, 9, 30, 5, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
        disp = AlertDispatcher(
            Settings(mock_mode=False, database_path=str(tmp_path / "alerts_1dte.db")),
            db,
            now_fn=lambda: day_t_plus_1_rth,
        )
        # Cross-day exit (session_date < today) MUST be allowed
        assert disp._is_live_desk_event(ev_morn) is True
        assert disp._is_live_desk_event(ev_trail) is True
        # Stale prior-day NEW_TICKET must still be rejected
        stale_entry = ev_morn.model_copy(update={"event_type": "NEW_TICKET"})
        assert disp._is_live_desk_event(stale_entry) is False
    finally:
        await db.close()


def test_phase1_opra_timestamps_two_tier_freshness_and_grpc_close() -> None:
    """Real OPRA quote_epoch extraction, 15s chain / 60s per-leg risk gate, and gRPC channel cleanup."""
    base_utc = datetime(2026, 6, 15, 15, 0, 0, tzinfo=timezone.utc)
    # 1. Extract UTC quote_epoch from timezone-aware Datetime("ms") OPRA column
    qdf = pl.DataFrame(
        {
            "strike": [6000.0, 5990.0],
            "right": ["P", "P"],
            "bid": [2.0, 0.5],
            "ask": [2.2, 0.6],
            "timestamp": [
                datetime(2026, 6, 15, 14, 59, 55, tzinfo=timezone.utc),  # 5s old
                datetime(2026, 6, 15, 14, 58, 30, tzinfo=timezone.utc),  # 90s old (stale wing)
            ],
        }
    )
    out_df, has_ts = ThetaDataFeed._extract_quote_epoch_df(qdf, date(2026, 6, 15))
    assert has_ts is True
    assert "quote_epoch" in out_df.columns

    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=datetime(2026, 6, 15, 14, 59, 55, tzinfo=timezone.utc),  # chain max = 5s old
        spot=6010.0,
        vix=16.0,
        vix1d=14.0,
        chain=out_df.with_columns(
            pl.lit("2026-06-15").alias("expiration"),
            pl.lit(1.0).alias("mid"),
            pl.lit(-0.2).alias("delta"),
            pl.lit(0.01).alias("gamma"),
            pl.lit(16.0).alias("iv"),
            pl.lit(100.0).alias("open_interest"),
        ),
        source="THETADATA",
    )
    legs = [
        ExecutionLegSpec(occ_symbol="SPXW260615P06000000", root_symbol="SPXW", expiration="2026-06-15", strike=6000.0, right="P", side="sell", position_intent="sell_to_open", ratio_qty=1, bid=2.0, ask=2.2, mid=2.1),
        ExecutionLegSpec(occ_symbol="SPXW260615P05990000", root_symbol="SPXW", expiration="2026-06-15", strike=5990.0, right="P", side="buy", position_intent="buy_to_open", ratio_qty=1, bid=0.5, ask=0.6, mid=0.55),
    ]
    max_leg_age = compute_max_leg_quote_age_seconds(legs, "SPXW", snap, snap, base_utc)
    assert max_leg_age == pytest.approx(90.0)

    # 2. Risk gate: chain is 5s old (<= 15s PASS), but quiet wing leg is 90s old (> 60s BLOCK)
    cfg = ExecutionConfig(
        mode="PAPER",
        instrument="SPXW",
        enforce_quote_freshness=True,
        max_quote_age_seconds=15.0,
        max_leg_quote_age_seconds=60.0,
        max_deployed_pct=100.0,
        starting_capital_usd=5000.0,
    )
    acct = AlpacaAccountSnapshot(
        env="PAPER",
        connected=True,
        account_number="PA-1",
        status="ACTIVE",
        buying_power=50000.0,
        options_buying_power=50000.0,
        equity=50000.0,
        options_approved_level=3,
    )
    intent_stale_leg = ExecutionIntentRecord(
        intent_id="i-stale-leg",
        created_at=base_utc.isoformat(),
        session_date="2026-06-15",
        env="PAPER",
        mode="PAPER",
        action="OPEN",
        source_tag="LAST_30_MINS",
        tranche_key="LAST_30_MINS",
        instrument="SPXW",
        strategy_label="Bull Put",
        order_class="mleg",
        order_side="CREDIT",
        legs=legs,
        qty=1,
        net_mid=1.55,
        net_natural=1.40,
        initial_limit_price=1.50,
        max_risk_usd=850.0,
        quote_age_seconds=5.0,
        max_leg_quote_age_seconds=90.0,
    )
    r_stale = evaluate_pre_trade_risk(
        intent_stale_leg,
        cfg,
        desk_enabled=True,
        existing_open_intent_ids=set(),
        open_structures=[],
        today_total_pnl_usd=0.0,
        daily_halt_tripped=False,
        account=acct,
        enforce_quote_freshness=True,
    )
    assert r_stale.passed is False
    assert r_stale.code == "BLOCKED_STALE_LEG_QUOTE"

    # Quiet wing at 45s old (<= 60s) is ALLOWED
    intent_ok_leg = intent_stale_leg.model_copy(update={"max_leg_quote_age_seconds": 45.0})
    r_ok = evaluate_pre_trade_risk(
        intent_ok_leg,
        cfg,
        desk_enabled=True,
        existing_open_intent_ids=set(),
        open_structures=[],
        today_total_pnl_usd=0.0,
        daily_halt_tripped=False,
        account=acct,
        enforce_quote_freshness=True,
    )
    assert r_ok.passed is True

    # 3. reset_shared_theta_client closes underlying gRPC stub._channel when client lacks .close()
    import app.ingestion as ing_mod

    fake_channel = MagicMock()
    fake_stub = MagicMock()
    fake_stub._channel = fake_channel
    fake_client = MagicMock(spec=["stub"])
    fake_client.stub = fake_stub
    ing_mod._SHARED_THETA_CLIENT = fake_client
    reset_shared_theta_client()
    fake_channel.close.assert_called_once()
    assert ing_mod._SHARED_THETA_CLIENT is None


def test_phase1_zero_bid_glitch_immunity_across_desks() -> None:
    """$0.00 / $4.00 glitch is ignored; $0.00 / $0.10 requires 2 consecutive polls."""
    assert is_valid_live_option_quote(1.0, 1.2) is True
    assert is_valid_live_option_quote(1.5, 1.2) is False  # crossed
    assert is_valid_live_option_quote(float("nan"), 1.2) is False
    assert is_valid_live_option_quote(0.0, 0.0) is False

    # Transient feed glitch ($0.00 / $4.00) -> holds last valid mark, streak stays 0
    eff, streak = resolve_live_exit_bid(0.0, 4.00, 0)
    assert eff is None and streak == 0

    # Genuine near-worthless ($0.00 / $0.10) -> poll 1 holds, poll 2 confirms $0.00
    eff1, s1 = resolve_live_exit_bid(0.0, 0.10, 0)
    assert eff1 is None and s1 == 1
    eff2, s2 = resolve_live_exit_bid(0.0, 0.10, s1)
    assert eff2 == 0.0 and s2 == 2

    # Gamma-Flip guarded bid + exit evaluator skip on bad quote
    gf = _sample_gf_alert("2026-06-15")
    z_glitch = {"C": {6010.0: (0.0, 4.00, 2.00, 0.40, 0.02, 16.0)}}
    gb, gs = mark_live_option_bid_guarded(gf.primary, z_glitch, 0)
    assert gb is None and gs == 0

    _, _, _, exit_reason = evaluate_scalp_exit_step(
        entry_ask=5.20,
        current_bid=0.0,
        prev_peak_bid=6.00,
        prev_trail_armed=False,
        minutes_held=5,
        cur_mins_cst=10 * 60 + 5,
        quote_valid_for_price_exit=False,
    )
    assert exit_reason is None

    # Half-day 12:00 CST EOD flatten triggers at 11:45 CST (705 mins)
    _, _, _, hd_exit = evaluate_scalp_exit_step(
        entry_ask=5.20,
        current_bid=5.50,
        prev_peak_bid=5.50,
        prev_trail_armed=False,
        minutes_held=10,
        cur_mins_cst=11 * 60 + 45,
        eod_flatten_mins=11 * 60 + 45,
    )
    assert hd_exit == "EOD_FLATTEN"

    # strategy.evaluate_mechanical_exit ignores $0.00 / $4.00 glitch on long OTM position
    pos = TrackedPosition(
        id=1,
        opened_at="2026-06-15T14:00:00Z",
        ticker="SPX",
        strategy="LONG_CALL",
        expiration="2026-06-15",
        short_strike=6010.0,
        long_strike=6010.0,
        short_delta=0.45,
        entry_credit=4.00,
        max_risk=400.0,
        take_profit=8.00,
        stop_loss=2.40,
        current_mark=4.10,
        unrealized_pnl=10.0,
        pnl_pct_of_max=2.5,
        status="OPEN",
    )
    glitch_chain = pl.DataFrame(
        [{"expiration": "2026-06-15", "strike": 6010.0, "right": "C", "bid": 0.0, "ask": 4.20, "mid": 0.0}]
    )
    mark_out, trig = evaluate_mechanical_exit(pos, glitch_chain)
    assert mark_out == 4.10
    assert trig is None

    # Long Strangle MTM ignores $0.00 / $4.00 glitch on call leg
    ls_sig = LongStrangleSignal(
        tranche="PRIMARY_1030",
        tranche_label="Primary 10:30",
        expiration="2026-06-15",
        entry_time_cst="10:30:00 CST",
        spot_at_entry=6000.0,
        call_strike=6030.0,
        put_strike=5970.0,
        call_delta=0.25,
        put_delta=-0.25,
        call_ask=2.00,
        call_mid=1.95,
        call_bid=1.90,
        put_ask=2.00,
        put_mid=1.95,
        put_bid=1.90,
        debit_natural=4.00,
        debit_mid=3.90,
        debit_natural_contract=400.0,
        debit_mid_contract=390.0,
        spread_pct=5.0,
        exit_rule_label="TP +200% / BE",
        order_ticket="BUY 6030C + 5970P",
        xsp_reference="XSP 603C + 597P",
        status="OPEN",
        current_value_nat=3.80,
    )
    ls_snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=datetime(2026, 6, 15, 16, 0, 0, tzinfo=timezone.utc),
        spot=6000.0,
        vix=16.0,
        vix1d=14.0,
        chain=pl.DataFrame(
            [
                {"expiration": "2026-06-15", "strike": 6030.0, "right": "C", "bid": 0.0, "ask": 3.50, "mid": 1.75, "delta": 0.25, "gamma": 0.01, "iv": 16.0, "open_interest": 200.0},
                {"expiration": "2026-06-15", "strike": 5970.0, "right": "P", "bid": 1.90, "ask": 2.10, "mid": 2.00, "delta": -0.25, "gamma": 0.01, "iv": 16.0, "open_interest": 200.0},
            ]
        ),
        source="THETADATA",
    )
    ls_upd = update_long_strangle_live_mtm(ls_sig, ls_snap, "11:00:00 CST", 11 * 60)
    assert ls_upd.status == "OPEN"
    assert ls_upd.current_value_nat == 3.80


def test_phase1_nan_inf_quant_guards_fail_closed_gates_and_half_days(tmp_path: Path) -> None:
    """quant_engine NaN/inf sanitization, fail-closed vix1d=0/missing data, & NYSE half-day blocks."""
    # 1. quant_engine NaN/inf & crossed quotes
    bad_chain = pl.DataFrame(
        [
            {"expiration": "2026-06-15", "strike": 6000.0, "right": "C", "bid": float("nan"), "ask": 5.0, "mid": float("nan"), "delta": 0.5, "gamma": float("inf"), "iv": float("inf"), "open_interest": float("nan")},
            {"expiration": "2026-06-15", "strike": 6000.0, "right": "P", "bid": 6.0, "ask": 5.0, "mid": 5.5, "delta": -0.5, "gamma": float("nan"), "iv": float("nan"), "open_interest": float("inf")},
            {"expiration": "2026-06-15", "strike": 6005.0, "right": "C", "bid": 3.0, "ask": 3.2, "mid": 3.1, "delta": 0.4, "gamma": 0.02, "iv": 15.0, "open_interest": 500.0},
            {"expiration": "2026-06-15", "strike": 6005.0, "right": "P", "bid": 7.8, "ask": 8.0, "mid": 7.9, "delta": -0.6, "gamma": 0.02, "iv": 15.2, "open_interest": 450.0},
            {"expiration": "2026-06-15", "strike": 5995.0, "right": "P", "bid": 2.8, "ask": 3.0, "mid": 2.9, "delta": -0.4, "gamma": 0.02, "iv": 15.5, "open_interest": 400.0},
        ]
    )
    gex = compute_gex_metrics(bad_chain, 6000.0)
    assert math.isfinite(gex.net_gex)
    assert math.isfinite(gex.call_wall) and math.isfinite(gex.put_wall)
    em = compute_expected_move(bad_chain, 6000.0)
    assert math.isfinite(em) and em > 0.0
    v1d = synthesize_vix1d_from_chain(bad_chain, 6000.0)
    assert v1d is not None and math.isfinite(v1d) and v1d > 0.0

    # 2. Fail-closed vix1d == 0.0 across desks
    mb_zero_v1d = evaluate_midday_butterfly_gates(net_gex=3e9, vix=16.0, vix1d=0.0, session_date="2026-06-15")
    assert mb_zero_v1d["is_contango"] is False
    assert mb_zero_v1d["structural_ok"] is False

    wb_snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=datetime(2026, 6, 15, 18, 0, 0, tzinfo=timezone.utc),
        spot=6025.0,
        vix=16.0,
        vix1d=0.0,
        chain=bad_chain,
        source="THETADATA",
    )
    wb_zero_v1d = evaluate_wall_break_live(
        ticker="SPX",
        latest_snapshot=wb_snap,
        live_ticks_dir=tmp_path / "ticks",
        cache_dir=tmp_path / "cache",
    )
    assert wb_zero_v1d.is_contango is False

    ic_zero_v1d = evaluate_iron_condor_readiness(
        now_utc=datetime(2026, 6, 15, 15, 0, 0, tzinfo=timezone.utc),
        ticker="SPX",
        spot=6000.0,
        vix=16.0,
        vix1d=0.0,
        chain=None,
        intraday_closes=[6000.0],
        settings=Settings(mock_mode=True, ic_require_contango=True),
    )
    assert ic_zero_v1d.is_contango is False

    pm_zero_v1d = build_post_moc_signal(
        session_date="2026-12-08",
        ticker="SPX",
        spot_1449=7257.0,
        spot_1451=7261.6,
        z_chain_1451={"P": {7260.0: (2.3, 2.5, 2.4, -0.4), 7250.0: (0.4, 0.5, 0.45, -0.1)}},
        expiration="2026-12-08",
        vix=18.0,
        vix1d=0.0,
    )
    assert pm_zero_v1d.status == "NO_SHOCK"

    # 3. strict_missing_data=True fails closed on missing morning_range_pct / rush / vix_chg
    mb_strict = evaluate_midday_butterfly_gates(
        net_gex=3e9,
        vix=16.0,
        vix1d=13.0,
        session_date="2026-06-15",
        spot=6000.0,
        call_wall_0dte=6030.0,
        put_wall_0dte=5970.0,
        morning_range_pct=None,
        pos_in_morning_range=None,
        strict_missing_data=True,
    )
    assert mb_strict["structural_ok"] is False

    l30_strict = evaluate_strategy_h_gates(
        net_gex=2e9,
        day_chg=5.0,
        spot=6005.0,
        call_wall=6020.0,
        put_wall=5980.0,
        vix=16.0,
        vix1d=13.0,
        session_date="2026-06-15",
        mom_15m_pts=None,
        vix_chg_30m=None,
        strict_missing_data=True,
    )
    assert l30_strict["rush_ok"] is False
    assert l30_strict["vix_surge_ok"] is False

    # 4. NYSE Half-day (2026-11-27, Black Friday -> 12:00 CST close) blocks Midday Butterfly & afternoon Vertical Desk
    mb_hd = evaluate_midday_butterfly_gates(net_gex=3e9, vix=16.0, vix1d=13.0, session_date="2026-11-27")
    assert mb_hd["is_half_day"] is True
    assert mb_hd["calendar_ok"] is False
    assert mb_hd["structural_ok"] is False

    # Vertical Desk fails closed on missing open_price / sma200 AND blocks V3/V4 on half-day
    hd_dt = datetime(2026, 11, 27, 13, 31, 0, tzinfo=CENTRAL_TZ)
    hd_snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=hd_dt.astimezone(timezone.utc),
        spot=6000.0,
        vix=16.0,
        vix1d=14.0,
        chain=pl.DataFrame(
            [
                {"expiration": "2026-11-27", "strike": 6000.0, "right": "P", "bid": 2.0, "ask": 2.2, "mid": 2.1, "delta": -0.45, "gamma": 0.02, "iv": 16.0, "open_interest": 1000.0},
                {"expiration": "2026-11-27", "strike": 5990.0, "right": "P", "bid": 0.5, "ask": 0.6, "mid": 0.55, "delta": -0.15, "gamma": 0.01, "iv": 16.0, "open_interest": 1000.0},
            ]
        ),
        source="THETADATA",
    )
    vd_hd = evaluate_vertical_desk_live(
        snapshot=hd_snap,
        now_utc=hd_dt.astimezone(timezone.utc),
        open_price=5995.0,
        open_vix=16.5,
        prev_day_ret_pct=0.5,
        sma200_override=5800.0,
    )
    v4_hd = next(t for t in vd_hd.tranches if t.tranche == "V4_1330_PUT_CREDIT")
    assert v4_hd.readiness in ("STAND_DOWN", "POST_WINDOW")
    assert v4_hd.recommendation is None

    # Missing open_price & sma200 fail closed on normal day
    norm_dt = datetime(2026, 4, 14, 9, 31, 0, tzinfo=CENTRAL_TZ)
    vd_missing = evaluate_vertical_desk_live(
        snapshot=replace(hd_snap, timestamp=norm_dt.astimezone(timezone.utc)),
        now_utc=norm_dt.astimezone(timezone.utc),
        open_price=0.0,
        open_vix=0.0,
        prev_day_ret_pct=0.8,
        sma200_override=None,
    )
    v1_missing = next(t for t in vd_missing.tranches if t.tranche == "V1_0930_CALL_DEBIT")
    assert v1_missing.readiness != "ACTIONABLE"


def test_phase1_kill_switches_rearm_watermark_and_atomic_json(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """VerticalDesk date import, rearm clearing & rearm_watermark_date, atomic JSON & corrupt logging."""
    # 1. VerticalDeskKillSwitchManager evaluate() works without NameError on date
    vd_ks = VerticalDeskKillSwitchManager(cache_dir=None, state_path=tmp_path / "vd_ks.json")
    vd_ks.record_live_trade("2026-06-01", "V1_0930_CALL_DEBIT", -250.0)
    st_vd = vd_ks.evaluate()
    assert st_vd is not None

    # 2. IronCondorKillSwitchManager, Last10mKillSwitchManager, Last5mKillSwitchManager rearm clears tripping state + sets watermark
    ic_ks = IronCondorKillSwitchManager(tmp_path / "ic_ks.json")
    for i in range(10):
        ic_ks.record_settled_trade(trade_date=f"2026-05-{i+1:02d}", tranche="MORNING", natural_pnl=-400.0, is_win=False)
    assert ic_ks.get_state().status == "STAND_DOWN"
    ic_rearmed = ic_ks.rearm()
    assert ic_rearmed.status == "ARMED"
    assert ic_ks._rearm_watermark_date is not None

    l10_ks = Last10mKillSwitchManager(tmp_path / "l10_ks.json")
    for i in range(10):
        l10_ks.record_settled_trade(trade_date=f"2026-05-{i+1:02d}", natural_pnl=-200.0, is_win=False)
    assert l10_ks.get_state().status == "STAND_DOWN"
    l10_rearmed = l10_ks.rearm()
    assert l10_rearmed.status == "ARMED"
    assert l10_ks._rearm_watermark_date is not None

    l5_ks = Last5mKillSwitchManager(tmp_path / "l5_ks.json")
    for i in range(10):
        l5_ks.record_settled_trade(trade_date=f"2026-05-{i+1:02d}", natural_pnl=-200.0, is_win=False)
    assert l5_ks.get_state().status == "STAND_DOWN"
    l5_rearmed = l5_ks.rearm()
    assert l5_rearmed.status == "ARMED"
    assert l5_ks._rearm_watermark_date is not None

    # 3. MiddayButterfly, WallBreak, GammaFlip persist rearm_watermark_date across reload
    for cls, fname in (
        (MiddayButterflyKillSwitchManager, "mb_ks.json"),
        (WallBreakKillSwitchManager, "wb_ks.json"),
        (GammaFlipKillSwitchManager, "gf_ks.json"),
    ):
        p = tmp_path / fname
        mgr = cls(p)
        mgr.rearm()
        assert mgr._rearm_watermark_date is not None
        mgr_reloaded = cls(p)
        assert mgr_reloaded._rearm_watermark_date == mgr._rearm_watermark_date

    # 4. atomic_write_json leaves no sibling temp files & safe_read_json logs CRITICAL on corruption
    target = tmp_path / "state.json"
    atomic_write_json(target, {"ok": True, "v": 42})
    assert safe_read_json(target, context="test") == {"ok": True, "v": 42}
    leftovers = list(tmp_path.glob("*.tmp"))
    assert leftovers == []

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{broken json", encoding="utf-8")
    with caplog.at_level(logging.CRITICAL):
        res = safe_read_json(corrupt, context="corrupt-test")
    assert res is None
    assert any("Corrupt or unreadable JSON" in rec.message for rec in caplog.records)
