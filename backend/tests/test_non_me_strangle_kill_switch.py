from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from app.consolidated_alerts import build_consolidated_live_alerts
from app.models import (
    NonMeStrangleBacktestRequest,
    NonMeStrangleLiveResponse,
    RawMarketSnapshot,
)
from app.non_me_strangle import (
    NonMeStrangleKillSwitchManager,
    evaluate_non_me_strangle_live,
    run_non_me_strangle_backtest,
)


def test_kill_switch_per_preset_thresholds_and_rearm(tmp_path: Path) -> None:
    mgr = NonMeStrangleKillSwitchManager(state_path=tmp_path / "nms_ks.json")

    # Fewer than 4 trades should NEVER trip even if all are losses
    for i in range(3):
        mgr.record_settled_trade("RETAIL_CAP", "E1_0900_PW_BREAK", f"2026-01-0{i+1}", -600.0, False)
    st = mgr.get_state("RETAIL_CAP")
    assert st.overall_status == "ARMED"
    assert mgr.is_tranche_blocked("RETAIL_CAP", "E1_0900_PW_BREAK")[0] is False

    # 4th trade pushes E1 to -$2,400 (< -$1,000) and 0% WR (< 40%) -> STAND_DOWN
    mgr.record_settled_trade("RETAIL_CAP", "E1_0900_PW_BREAK", "2026-01-04", -600.0, False)
    st = mgr.get_state("RETAIL_CAP")
    assert st.overall_status == "PARTIAL_STAND_DOWN"
    blocked_e1, rsn_e1 = mgr.is_tranche_blocked("RETAIL_CAP", "E1_0900_PW_BREAK")
    assert blocked_e1 is True
    assert rsn_e1 is not None and "PnL" in rsn_e1
    # E2 and APEX remain completely independent & ARMED
    assert mgr.is_tranche_blocked("RETAIL_CAP", "E2_1430_TERM_DISC")[0] is False
    assert mgr.get_state("APEX").overall_status == "ARMED"

    # E2 trips if rolling PnL < $0 even with 50% WR (e.g. 2 small wins + 2 big losses)
    mgr.record_settled_trade("RETAIL_CAP", "E2_1430_TERM_DISC", "2026-02-01", 100.0, True)
    mgr.record_settled_trade("RETAIL_CAP", "E2_1430_TERM_DISC", "2026-02-02", 100.0, True)
    mgr.record_settled_trade("RETAIL_CAP", "E2_1430_TERM_DISC", "2026-02-03", -250.0, False)
    mgr.record_settled_trade("RETAIL_CAP", "E2_1430_TERM_DISC", "2026-02-04", -250.0, False)
    st = mgr.get_state("RETAIL_CAP")
    assert st.overall_status == "STAND_DOWN"
    assert mgr.is_tranche_blocked("RETAIL_CAP", "E2_1430_TERM_DISC")[0] is True

    # Manual rearm clears E1 while leaving E2 tripped
    st_e1_rearmed = mgr.rearm("RETAIL_CAP", "E1_0900_PW_BREAK")
    assert st_e1_rearmed.overall_status == "PARTIAL_STAND_DOWN"
    assert mgr.is_tranche_blocked("RETAIL_CAP", "E1_0900_PW_BREAK")[0] is False
    assert mgr.is_tranche_blocked("RETAIL_CAP", "E2_1430_TERM_DISC")[0] is True

    # Rearm ALL restores ARMED
    st_all = mgr.rearm("RETAIL_CAP", "ALL")
    assert st_all.overall_status == "ARMED"


def test_live_and_consolidated_enforce_kill_switch(tmp_path: Path) -> None:
    mgr = NonMeStrangleKillSwitchManager(state_path=tmp_path / "nms_ks_live.json")
    for i in range(4):
        mgr.record_settled_trade("RETAIL_CAP", "E1_0900_PW_BREAK", f"2026-03-0{i+1}", -400.0, False)
        mgr.record_settled_trade("RETAIL_CAP", "E2_1430_TERM_DISC", f"2026-03-0{i+1}", -200.0, False)
    ks_state = mgr.get_state("RETAIL_CAP")
    assert ks_state.overall_status == "STAND_DOWN"

    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=datetime(2026, 6, 10, 14, 0, 0, tzinfo=timezone.utc),  # 09:00 CST
        spot=6000.0,
        vix=20.0,
        vix1d=18.0,
        chain=pl.DataFrame(),
    )
    live: NonMeStrangleLiveResponse = evaluate_non_me_strangle_live(
        snapshot=snap,
        cache_dir=tmp_path,
        preset="RETAIL_CAP",
        kill_switch_state=ks_state,
        now_utc=datetime(2026, 6, 10, 14, 0, 0, tzinfo=timezone.utc),
    )
    assert live.overall_readiness == "STAND_DOWN"
    for tr in live.tranches:
        assert tr.readiness == "STAND_DOWN"
        assert tr.recommendation is None
        assert "KILL SWITCH" in tr.headline
        ks_gate = next(g for g in tr.gates if g.key == "kill_switch")
        assert ks_gate.status == "FAIL"

    cons = build_consolidated_live_alerts(
        session_date="2026-06-10",
        now_utc=datetime(2026, 6, 10, 14, 0, 0, tzinfo=timezone.utc),
        non_me_strangle_live=live,
    )
    nms_desk = next(d for d in cons.desks if d.strategy_id == "NON_ME_STRANGLE")
    assert nms_desk.status == "STAND_DOWN"
    assert nms_desk.status_text == "KILL SWITCH"


def test_backtest_returns_kill_switch_state() -> None:
    cache_dir = Path(__file__).resolve().parents[1] / "data" / "thetadata_cache"
    if not cache_dir.exists():
        return
    res = run_non_me_strangle_backtest(
        NonMeStrangleBacktestRequest(
            ticker="SPX",
            start_date="2024-01-01",
            end_date="2026-12-31",
            preset="RETAIL_CAP",
            enforce_kill_switch=True,
        ),
        cache_dir,
    )
    assert res.kill_switch is not None
    assert res.kill_switch.preset == "RETAIL_CAP"
    assert res.kill_switch.overall_status == "ARMED"
    assert len(res.kill_switch.tranches) == 2
