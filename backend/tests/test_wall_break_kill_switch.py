from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from app.consolidated_alerts import build_consolidated_live_alerts
from app.models import RawMarketSnapshot, WallBreakBacktestRequest
from app.wall_break import (
    WallBreakKillSwitchManager,
    WallBreakLiveBarTracker,
    evaluate_wall_break_live,
    run_wall_break_backtest,
)


def test_wall_break_kill_switch_thresholds_and_rearm(tmp_path: Path) -> None:
    mgr = WallBreakKillSwitchManager(state_path=tmp_path / "wb_ks.json")

    # < 4 trades never trips
    for i in range(3):
        mgr.record_settled_trade(f"2026-01-0{i+1}", -500.0, False)
    assert mgr.get_state().status == "ARMED"
    assert mgr.is_blocked()[0] is False

    # 4th trade pushes PnL < $0 and WR < 40% -> STAND_DOWN
    mgr.record_settled_trade("2026-01-04", -500.0, False)
    st = mgr.get_state()
    assert st.status == "STAND_DOWN"
    assert st.tripped_reason is not None and "PnL" in st.tripped_reason
    assert mgr.is_blocked()[0] is True

    # Manual rearm restores ARMED
    rearmed = mgr.rearm()
    assert rearmed.status == "ARMED"
    assert mgr.is_blocked()[0] is False

    # Trips on PnL < $0 even with 50% WR (2 small wins + 2 larger losses)
    mgr.record_settled_trade("2026-02-01", 200.0, True)
    mgr.record_settled_trade("2026-02-02", 200.0, True)
    mgr.record_settled_trade("2026-02-03", -300.0, False)
    mgr.record_settled_trade("2026-02-04", -300.0, False)
    st2 = mgr.get_state()
    assert st2.status == "STAND_DOWN"
    assert st2.rolling_natural_pnl == -200.0
    assert st2.rolling_win_rate_pct == 50.0


def test_wall_break_live_and_consolidated_enforce_kill_switch(tmp_path: Path) -> None:
    mgr = WallBreakKillSwitchManager(state_path=tmp_path / "wb_ks_live.json")
    for i in range(4):
        mgr.record_settled_trade(f"2026-03-0{i+1}", -400.0, False)
    ks_state = mgr.get_state()
    assert ks_state.status == "STAND_DOWN"

    chain = pl.DataFrame(
        {
            "expiration": ["2026-06-15", "2026-06-15"],
            "strike": [6000.0, 6000.0],
            "right": ["C", "P"],
            "bid": [5.0, 5.0],
            "ask": [5.2, 5.2],
            "mid": [5.1, 5.1],
            "delta": [0.5, -0.5],
            "gamma": [0.02, 0.02],
            "open_interest": [1000.0, 1000.0],
            "iv": [18.0, 18.0],
        }
    )
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=datetime(2026, 6, 15, 18, 0, 0, tzinfo=timezone.utc),  # 13:00 CST
        spot=6000.0,
        vix=18.0,
        vix1d=15.0,
        chain=chain,
    )
    live = evaluate_wall_break_live(
        ticker="SPX",
        latest_snapshot=snap,
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
        bar_tracker=WallBreakLiveBarTracker(),
        kill_switch_state=ks_state,
    )
    assert live.readiness == "STAND_DOWN"
    assert live.recommendation is None
    assert "KILL SWITCH" in live.headline
    ks_gate = next(g for g in live.gates if g.key == "kill_switch")
    assert ks_gate.status == "FAIL"

    cons = build_consolidated_live_alerts(
        session_date="2026-06-15",
        now_utc=datetime(2026, 6, 15, 18, 0, 0, tzinfo=timezone.utc),
        wall_break_live=live,
    )
    wb_desk = next(d for d in cons.desks if d.strategy_id == "WALL_BREAK")
    assert wb_desk.status == "STAND_DOWN"
    assert wb_desk.status_text == "KILL SWITCH"


def test_wall_break_backtest_returns_kill_switch_state() -> None:
    cache_dir = Path(__file__).resolve().parents[1] / "data" / "thetadata_cache"
    if not cache_dir.exists():
        return
    res = run_wall_break_backtest(
        WallBreakBacktestRequest(
            ticker="SPX",
            start_date="2025-01-01",
            end_date="2026-12-31",
            enforce_kill_switch=True,
        ),
        cache_dir,
    )
    assert res.kill_switch is not None
    assert res.kill_switch.status == "ARMED"
    assert res.kill_switch.trades_in_window == 10
