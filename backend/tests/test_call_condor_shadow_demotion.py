from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from app.call_condor import (
    CALL_CONDOR_SHADOW_TRANCHES,
    CallCondorLiveAlertTracker,
    evaluate_call_condor_live,
)
from app.consolidated_alerts import build_consolidated_live_alerts
from app.models import (
    CallCondorBacktestRequest,
    CallCondorSimRequest,
    RawMarketSnapshot,
)


def test_call_condor_defaults_to_c1_only() -> None:
    assert CALL_CONDOR_SHADOW_TRANCHES == {"C2_1100_VOL_COMP", "C3_1300_FLAT_SMILE"}
    assert CallCondorBacktestRequest().tranche_mode == "C1_1430_TERM_SPIKE"
    assert CallCondorSimRequest(date="2026-06-15").tranche_mode == "C1_1430_TERM_SPIKE"


def test_call_condor_live_tracker_and_consolidated_block_c2_c3(tmp_path: Path) -> None:
    # 11:02 CST (inside C2's old entry window) -> C2 & C3 must remain PAPER / SHADOW ONLY STAND_DOWN
    now_utc = datetime(2026, 6, 15, 16, 2, 0, tzinfo=timezone.utc)
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=now_utc,
        spot=6000.0,
        vix=16.0,
        vix1d=14.0,
        chain=pl.DataFrame(),
    )

    live = evaluate_call_condor_live(
        snapshot=snap,
        cache_dir=tmp_path,
        now_utc=now_utc,
    )
    by_tid = {t.tranche: t for t in live.tranches}
    for shadow_tid in ("C2_1100_VOL_COMP", "C3_1300_FLAT_SMILE"):
        tr = by_tid[shadow_tid]
        assert tr.is_shadow_only is True
        assert tr.readiness == "STAND_DOWN"
        assert tr.recommendation is None
        assert "PAPER / SHADOW ONLY" in tr.headline
        sh_gate = next(g for g in tr.gates if g.key == "shadow_only")
        assert sh_gate.status == "FAIL"

    c1 = by_tid["C1_1430_TERM_SPIKE"]
    assert c1.is_shadow_only is False
    assert c1.readiness == "READY_BEFORE_WINDOW"
    assert live.overall_readiness == "READY_BEFORE_WINDOW"

    tracker = CallCondorLiveAlertTracker()
    _, events = tracker.process_snapshot(snap, tmp_path)
    assert events == []

    cons = build_consolidated_live_alerts(
        session_date="2026-06-15",
        now_utc=now_utc,
        call_condor_live=live,
    )
    cc_desk = next(d for d in cons.desks if d.strategy_id == "CALL_CONDOR_PIN")
    assert "C1 Only" in cc_desk.window_label
    assert "C2/C3 Shadow" in cc_desk.window_label
