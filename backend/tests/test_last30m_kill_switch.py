from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from app.consolidated_alerts import build_consolidated_live_alerts
from app.last30m import (
    Last30mKillSwitchManager,
    evaluate_last30m_live,
)
from app.models import RawMarketSnapshot


def _sample_l30_snapshot() -> RawMarketSnapshot:
    # 14:31 CDT (19:31 UTC) on 2026-07-15
    ts = datetime(2026, 7, 15, 19, 31, 0, tzinfo=timezone.utc)
    spot = 6010.0
    rows = []
    for strike in range(5980, 6045, 5):
        rows.append(
            {
                "expiration": "2026-07-15",
                "strike": float(strike),
                "right": "C",
                "bid": 1.60 if strike >= spot else 12.0,
                "ask": 1.80 if strike >= spot else 12.4,
                "mid": 1.70 if strike >= spot else 12.2,
                "delta": 0.30 if strike == 6020.0 else (0.12 if strike > 6020.0 else 0.55),
                "gamma": 0.02,
                "open_interest": 25000,
            }
        )
        rows.append(
            {
                "expiration": "2026-07-15",
                "strike": float(strike),
                "right": "P",
                "bid": 1.60 if strike <= spot else 12.0,
                "ask": 1.80 if strike <= spot else 12.4,
                "mid": 1.70 if strike <= spot else 12.2,
                "delta": -0.30 if strike == 6000.0 else (-0.12 if strike < 6000.0 else -0.55),
                "gamma": 0.005,
                "open_interest": 5000,
            }
        )
    return RawMarketSnapshot(
        ticker="SPX",
        timestamp=ts,
        spot=spot,
        vix=16.0,
        vix1d=14.0,
        chain=pl.DataFrame(rows),
    )


def test_last30m_kill_switch_trips_and_persists(tmp_path: Path) -> None:
    ks_path = tmp_path / "l30_ks.json"
    mgr = Last30mKillSwitchManager(state_path=ks_path)
    assert mgr.get_state().status == "ARMED"

    # 3 losses is below min_trades=4 -> still ARMED
    for i in range(3):
        st = mgr.record_settled_trade(trade_date=f"2026-07-0{i+1}", natural_pnl=-400.0, is_win=False)
    assert st.status == "ARMED"

    # 4th loss -> rolling PnL = -$1,600 (< -$1,000) and WR = 0% (< 50%) -> STAND_DOWN
    st4 = mgr.record_settled_trade(trade_date="2026-07-04", natural_pnl=-400.0, is_win=False)
    assert st4.status == "STAND_DOWN"
    assert mgr.is_blocked()[0] is True

    # Reload from disk
    mgr2 = Last30mKillSwitchManager(state_path=ks_path)
    assert mgr2.get_state().status == "STAND_DOWN"


def test_last30m_live_and_consolidated_respect_kill_switch(tmp_path: Path) -> None:
    mgr = Last30mKillSwitchManager(state_path=tmp_path / "l30_ks2.json")
    tripped = mgr.set_manual_override(True, "Manual operator STAND_DOWN")
    snap = _sample_l30_snapshot()

    live = evaluate_last30m_live(
        ticker="SPX",
        latest_snapshot=snap,
        day_open_override=5995.0,
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
        kill_switch_state=tripped,
    )
    assert live.readiness == "STAND_DOWN"
    assert live.kill_switch is not None
    assert live.kill_switch.status == "STAND_DOWN"
    assert live.gates[0].key == "kill_switch"
    assert live.gates[0].status == "FAIL"

    consolidated = build_consolidated_live_alerts(
        session_date="2026-07-15",
        now_utc=snap.timestamp,
        last30m_live=live,
    )
    l30_desk = next(d for d in consolidated.desks if d.strategy_id == "LAST_30_MINS")
    assert l30_desk.status == "STAND_DOWN"
    assert l30_desk.status_text == "KILL SWITCH"
