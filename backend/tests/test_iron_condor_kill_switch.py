from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from app.config import Settings
from app.consolidated_alerts import build_consolidated_live_alerts
from app.iron_condor import (
    IronCondorKillSwitchManager,
    evaluate_iron_condor_readiness,
)


def test_iron_condor_kill_switch_trips_on_pnl_and_wr(tmp_path: Path) -> None:
    ks_path = tmp_path / "ic_ks.json"
    mgr = IronCondorKillSwitchManager(state_path=ks_path)
    st0 = mgr.get_state()
    assert st0.status == "ARMED"
    assert st0.trades_in_window == 0

    # 3 losses is below min_trades=4 -> still ARMED
    for i in range(3):
        st = mgr.record_settled_trade(
            trade_date=f"2026-07-0{i+1}",
            tranche="MORNING",
            natural_pnl=-800.0,
            is_win=False,
        )
    assert st.status == "ARMED"

    # 4th loss: rolling PnL = -$3,200 (< -$2,000) and WR = 0% (< 60%) -> STAND_DOWN
    st4 = mgr.record_settled_trade(
        trade_date="2026-07-04",
        tranche="AFTERNOON",
        natural_pnl=-800.0,
        is_win=False,
    )
    assert st4.status == "STAND_DOWN"
    assert mgr.is_blocked()[0] is True
    assert st4.tripped_reason is not None

    # Persisted across reload
    mgr2 = IronCondorKillSwitchManager(state_path=ks_path)
    assert mgr2.get_state().status == "STAND_DOWN"

    # Manual re-arm clears latched stand-down only if window is reset or overridden
    mgr2.reset()
    assert mgr2.get_state().status == "ARMED"


def test_iron_condor_readiness_and_consolidated_alerts_reflect_kill_switch(tmp_path: Path) -> None:
    mgr = IronCondorKillSwitchManager(state_path=tmp_path / "ic_ks2.json")
    tripped_state = mgr.set_manual_override(True, "Manual operator STAND_DOWN")
    assert tripped_state.status == "STAND_DOWN"

    now_utc = datetime(2026, 7, 15, 14, 30, 0, tzinfo=timezone.utc)  # Wednesday 09:30 CST
    readiness = evaluate_iron_condor_readiness(
        now_utc=now_utc,
        ticker="SPX",
        spot=6000.0,
        vix=16.0,
        vix1d=14.0,
        chain=None,
        intraday_closes=[5998.0, 6000.0, 5999.0, 6000.0],
        settings=Settings(),
        kill_switch=tripped_state,
    )
    assert readiness.g3_all_clear is False
    assert readiness.kill_switch is not None
    assert readiness.kill_switch.status == "STAND_DOWN"
    assert readiness.gates[0].key == "kill_switch"
    assert readiness.gates[0].status == "FAIL"

    consolidated = build_consolidated_live_alerts(
        session_date="2026-07-15",
        now_utc=now_utc,
        ic_kill_switch=tripped_state,
    )
    ic_desk = next(d for d in consolidated.desks if d.strategy_id == "IRON_CONDOR")
    assert ic_desk.status == "STAND_DOWN"
    assert ic_desk.status_text == "KILL SWITCH"
    assert "$10k+ Cap" in ic_desk.window_label
    assert "$10k+ Capital" in ic_desk.detail
