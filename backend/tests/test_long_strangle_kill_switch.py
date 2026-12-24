"""Unit tests for Month-End Long Strangle Rolling 8-Trade Edge-Decay Kill Switch."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from app.long_strangle import LongStrangleKillSwitchManager, evaluate_long_strangle_live
from app.models import RawMarketSnapshot

CENTRAL_TZ = ZoneInfo("America/Chicago")


def test_long_strangle_kill_switch_real_imp_pnl_wr_and_rearm(tmp_path: Path) -> None:
    ks = LongStrangleKillSwitchManager(cache_dir=None, state_path=tmp_path / "ls_ks.json")

    # 1. Healthy 4 trades on PRIMARY_1030 -> ARMED
    for i in range(4):
        ks.record_live_trade(
            f"2026-0{i+1}-30",
            "PRIMARY_1030",
            nat_pnl_usd=1500.0 if i < 3 else -600.0,
            realized_move_pct=0.80,
            implied_move_pct=0.50,  # 1.60x >= 1.05x
        )
    st = ks.evaluate()
    p_st = next(x for x in st.tranches if x.tranche == "PRIMARY_1030")
    assert p_st.tripped is False
    assert p_st.win_rate_pct == 75.0
    assert p_st.avg_real_imp_ratio == 1.60
    assert st.any_tripped is False

    # 2. Real/Imp compression (< 1.05x) on BONUS_1445 even with 75% WR & positive P&L -> TRIPS!
    for i in range(4):
        ks.record_live_trade(
            f"2026-0{i+1}-30",
            "BONUS_1445",
            nat_pnl_usd=100.0 if i < 3 else -50.0,
            realized_move_pct=0.14,
            implied_move_pct=0.15,  # 0.93x < 1.05x
        )
    st2 = ks.evaluate()
    b_st = next(x for x in st2.tranches if x.tranche == "BONUS_1445")
    assert b_st.tripped is True
    assert "Real/Imp" in b_st.reason
    assert st2.any_tripped is True
    assert ks.is_tranche_blocked("BONUS_1445") is True
    assert ks.is_tranche_blocked("PRIMARY_1030") is False

    # 3. Verify hard STAND_DOWN enforcement in evaluate_long_strangle_live
    dt_cst = datetime(2026, 4, 30, 14, 46, 0, tzinfo=CENTRAL_TZ)
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt_cst.astimezone(timezone.utc),
        spot=6000.0,
        vix=17.0,
        vix1d=16.0,
        chain=pl.DataFrame(),
    )
    live = evaluate_long_strangle_live(
        ticker="SPX",
        snapshot=snap,
        data_source="LIVE_FEED",
        now_utc=dt_cst.astimezone(timezone.utc),
        kill_switch_status=st2,
    )
    assert live.bonus_1445.state == "STAND_DOWN"
    assert live.bonus_1445.preview_signal is None
    assert "Kill Switch" in live.bonus_1445.state_reason
    ks_gate = next(g for g in live.bonus_1445.gates if g.key == "kill_switch")
    assert ks_gate.status == "FAIL"

    # 4. Rolling 8-trade negative P&L + WR < 45% on PRIMARY_1030 -> TRIPS!
    for i in range(5, 9):
        ks.record_live_trade(
            f"2026-0{i}-30",
            "PRIMARY_1030",
            nat_pnl_usd=-1200.0,
            realized_move_pct=0.60,
            implied_move_pct=0.50,
        )
    st3 = ks.evaluate()
    p_st3 = next(x for x in st3.tranches if x.tranche == "PRIMARY_1030")
    assert p_st3.trades_in_window == 8
    assert p_st3.tripped is True
    assert p_st3.rolling_pnl_usd < 0.0
    assert p_st3.win_rate_pct < 45.0

    # 5. Manual Re-Arm resets watermark and restores ARMED
    st4 = ks.rearm("ALL")
    assert st4.any_tripped is False
    assert all(not x.tripped for x in st4.tranches)
