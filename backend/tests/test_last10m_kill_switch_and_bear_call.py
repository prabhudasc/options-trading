from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from app.consolidated_alerts import build_consolidated_live_alerts
from app.last10m import (
    Last10mKillSwitchManager,
    evaluate_last10m_live,
)
from app.models import (
    Last10mBacktestRequest,
    Last10mSimRequest,
    PostMocSignal,
    RawMarketSnapshot,
)


def _buy_shock_snapshot() -> RawMarketSnapshot:
    # 14:51 CDT (19:51 UTC) on 2026-07-15 with a +5.0 pt BUY MOC wave (Bull Put candidate -> must be blocked!)
    ts = datetime(2026, 7, 15, 19, 51, 0, tzinfo=timezone.utc)
    return RawMarketSnapshot(
        ticker="SPX",
        timestamp=ts,
        spot=6005.0,
        vix=16.0,
        vix1d=14.0,
        chain=pl.DataFrame(
            [
                {
                    "expiration": "2026-07-15",
                    "strike": 6005.0,
                    "right": "P",
                    "bid": 2.0,
                    "ask": 2.2,
                    "mid": 2.1,
                    "delta": -0.5,
                    "gamma": 0.02,
                    "open_interest": 1000,
                },
                {
                    "expiration": "2026-07-15",
                    "strike": 5995.0,
                    "right": "P",
                    "bid": 0.4,
                    "ask": 0.6,
                    "mid": 0.5,
                    "delta": -0.1,
                    "gamma": 0.01,
                    "open_interest": 1000,
                },
            ]
        ),
    )


def test_last10m_defaults_to_bear_call_only() -> None:
    bt = Last10mBacktestRequest()
    sim = Last10mSimRequest(date="2026-07-15")
    assert bt.side_mode == "BEAR_CALL_ONLY"
    assert bt.enforce_kill_switch is True
    assert sim.side_mode == "BEAR_CALL_ONLY"


def test_last10m_kill_switch_trips_at_minus_600_and_blocks_bull_put_live(tmp_path: Path) -> None:
    ks_path = tmp_path / "l10_ks.json"
    mgr = Last10mKillSwitchManager(state_path=ks_path)
    assert mgr.get_state().status == "ARMED"
    assert mgr.get_state().min_pnl_threshold_usd == -600.0

    # 4 trades totaling -$700 (< -$600) -> STAND_DOWN
    for i in range(4):
        st = mgr.record_settled_trade(trade_date=f"2026-07-0{i+1}", natural_pnl=-175.0, is_win=False)
    assert st.status == "STAND_DOWN"
    assert mgr.is_blocked()[0] is True

    # Reload persisted state
    mgr2 = Last10mKillSwitchManager(state_path=ks_path)
    assert mgr2.get_state().status == "STAND_DOWN"

    # Even when kill switch is ARMED, a BUY MOC (+5pt) Bull Put wave must STAND_DOWN as Paper/Shadow Only
    snap = _buy_shock_snapshot()
    live_armed = evaluate_last10m_live(
        ticker="SPX",
        latest_snapshot=snap,
        spot_1449=6000.0,
        spot_1450=6002.0,
        day_open=6015.0,
        now_utc=snap.timestamp,
        kill_switch_state=Last10mKillSwitchManager(state_path=tmp_path / "armed.json").get_state(),
    )
    assert live_armed.readiness == "STAND_DOWN"
    assert "Bull Put" in live_armed.headline
    side_gate = next(g for g in live_armed.gates if g.key == "side_mode")
    assert side_gate.status == "FAIL"
    assert "SHADOW" in side_gate.value


def test_consolidated_live_alerts_post_moc_bear_call_only_and_kill_switch(tmp_path: Path) -> None:
    mgr = Last10mKillSwitchManager(state_path=tmp_path / "l10_ks3.json")
    tripped = mgr.set_manual_override(True, "Manual operator STAND_DOWN")
    now_utc = datetime(2026, 7, 15, 19, 51, 0, tzinfo=timezone.utc)

    consolidated = build_consolidated_live_alerts(
        session_date="2026-07-15",
        now_utc=now_utc,
        post_moc_live=PostMocSignal(status="WAITING_1449", session_date="2026-07-15", headline="Waiting"),
        post_moc_kill_switch=tripped,
    )
    pm_desk = next(d for d in consolidated.desks if d.strategy_id == "POST_MOC")
    assert pm_desk.status == "STAND_DOWN"
    assert pm_desk.status_text == "KILL SWITCH"
    assert "Bear Call Only" in pm_desk.window_label
