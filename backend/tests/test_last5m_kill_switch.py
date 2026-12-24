from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from app.consolidated_alerts import build_consolidated_live_alerts
from app.last5m import (
    Last5mKillSwitchManager,
    evaluate_last5m_live,
)
from app.models import Last5mBacktestRequest


def test_last5m_kill_switch_trips_on_minus_500_or_70_pct_wr(tmp_path: Path) -> None:
    req = Last5mBacktestRequest()
    assert req.enforce_kill_switch is True

    ks_path = tmp_path / "l5_ks.json"
    mgr = Last5mKillSwitchManager(state_path=ks_path)
    st0 = mgr.get_state()
    assert st0.status == "ARMED"
    assert st0.min_pnl_threshold_usd == -500.0
    assert st0.min_wr_threshold_pct == 70.0

    # 2 wins + 2 losses = 50% WR (< 70%) over 4 trades -> STAND_DOWN even if PnL > -$500
    mgr.record_settled_trade(trade_date="2026-07-01", natural_pnl=50.0, is_win=True)
    mgr.record_settled_trade(trade_date="2026-07-02", natural_pnl=50.0, is_win=True)
    mgr.record_settled_trade(trade_date="2026-07-03", natural_pnl=-150.0, is_win=False)
    st4 = mgr.record_settled_trade(trade_date="2026-07-04", natural_pnl=-150.0, is_win=False)
    assert st4.status == "STAND_DOWN"
    assert mgr.is_blocked()[0] is True

    # Reload from disk
    mgr2 = Last5mKillSwitchManager(state_path=ks_path)
    assert mgr2.get_state().status == "STAND_DOWN"


def test_last5m_live_and_consolidated_reflect_kill_switch(tmp_path: Path) -> None:
    mgr = Last5mKillSwitchManager(state_path=tmp_path / "l5_ks2.json")
    tripped = mgr.set_manual_override(True, "Manual operator STAND_DOWN")
    now_utc = datetime(2026, 7, 15, 19, 56, 0, tzinfo=timezone.utc)

    live = evaluate_last5m_live(
        ticker="SPX",
        latest_snapshot=None,
        now_utc=now_utc,
        kill_switch_state=tripped,
    )
    assert live.readiness == "STAND_DOWN"
    assert live.kill_switch is not None
    assert live.kill_switch.status == "STAND_DOWN"
    assert live.gates[0].key == "kill_switch"
    assert live.gates[0].status == "FAIL"

    consolidated = build_consolidated_live_alerts(
        session_date="2026-07-15",
        now_utc=now_utc,
        last5m_live=live,
    )
    l5_desk = next(d for d in consolidated.desks if d.strategy_id == "LAST_5_MINS")
    assert l5_desk.status == "STAND_DOWN"
    assert l5_desk.status_text == "KILL SWITCH"
