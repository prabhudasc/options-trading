from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from app.consolidated_alerts import build_consolidated_live_alerts
from app.midday_butterfly import (
    MiddayButterflyKillSwitchManager,
    evaluate_midday_butterfly_gates,
    evaluate_midday_butterfly_live,
    get_live_mb_ext50_pct,
    run_midday_butterfly_backtest,
)
from app.models import (
    MiddayButterflyBacktestRequest,
    MiddayButterflySimRequest,
    RawMarketSnapshot,
)


def test_midday_butterfly_kill_switch_thresholds_and_rearm(tmp_path: Path) -> None:
    mgr = MiddayButterflyKillSwitchManager(state_path=tmp_path / "mb_ks.json")

    # < 4 trades never trips
    for i in range(3):
        mgr.record_settled_trade(f"2026-01-0{i+1}", -900.0, False)
    assert mgr.get_state().status == "ARMED"
    assert mgr.is_blocked()[0] is False

    # 4th loss -> -$3,600 (< -$1,800) and 0% WR (< 40%) -> STAND_DOWN
    mgr.record_settled_trade("2026-01-04", -900.0, False)
    st = mgr.get_state()
    assert st.status == "STAND_DOWN"
    assert st.tripped_reason is not None and "PnL" in st.tripped_reason
    assert mgr.is_blocked()[0] is True

    # Manual rearm restores ARMED
    rearmed = mgr.rearm()
    assert rearmed.status == "ARMED"
    assert mgr.is_blocked()[0] is False

    # Trips on WR < 40% even if PnL >= -$1,800 (1 big win + 3 small losses = 25% WR)
    mgr.record_settled_trade("2026-02-01", 800.0, True)
    mgr.record_settled_trade("2026-02-02", -200.0, False)
    mgr.record_settled_trade("2026-02-03", -200.0, False)
    mgr.record_settled_trade("2026-02-04", -200.0, False)
    st2 = mgr.get_state()
    assert st2.status == "STAND_DOWN"
    assert st2.rolling_limit_pnl == 200.0
    assert st2.rolling_win_rate_pct == 25.0


def test_midday_butterfly_live_and_consolidated_enforce_kill_switch(tmp_path: Path) -> None:
    mgr = MiddayButterflyKillSwitchManager(state_path=tmp_path / "mb_ks_live.json")
    for i in range(4):
        mgr.record_settled_trade(f"2026-03-0{i+1}", -600.0, False)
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
            "iv": [16.0, 16.0],
        }
    )
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=datetime(2026, 6, 15, 17, 5, 0, tzinfo=timezone.utc),  # 12:05 CST
        spot=6000.0,
        vix=16.0,
        vix1d=13.0,
        chain=chain,
    )
    live = evaluate_midday_butterfly_live(
        ticker="SPX",
        latest_snapshot=snap,
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
        kill_switch_state=ks_state,
    )
    assert live.readiness == "STAND_DOWN"
    assert live.recommendation is None
    assert "KILL SWITCH" in live.headline
    ks_gate = next(g for g in live.gates if g.key == "kill_switch")
    assert ks_gate.status == "FAIL"

    cons = build_consolidated_live_alerts(
        session_date="2026-06-15",
        now_utc=datetime(2026, 6, 15, 17, 5, 0, tzinfo=timezone.utc),
        butterfly_live=live,
    )
    mb_desk = next(d for d in cons.desks if d.strategy_id == "MIDDAY_BUTTERFLY")
    assert mb_desk.status == "STAND_DOWN"
    assert mb_desk.status_text == "KILL SWITCH"


def test_midday_butterfly_backtest_returns_kill_switch_state() -> None:
    cache_dir = Path(__file__).resolve().parents[1] / "data" / "thetadata_cache"
    if not cache_dir.exists():
        return
    res = run_midday_butterfly_backtest(
        MiddayButterflyBacktestRequest(
            ticker="SPX",
            start_date="2025-01-01",
            end_date="2026-12-31",
            enforce_kill_switch=True,
        ),
        cache_dir,
    )
    assert res.skip_overbought_low_vix is True
    assert res.kill_switch is not None
    assert res.kill_switch.status == "ARMED"
    assert res.kill_switch.trades_in_window == 10
    assert res.summary.total_trades == 96


def test_midday_butterfly_overbought_low_vix_guard(tmp_path: Path) -> None:
    assert MiddayButterflyBacktestRequest().skip_overbought_low_vix is True
    assert MiddayButterflySimRequest(date="2026-06-15").skip_overbought_low_vix is True

    # Unit gate truth table
    blk = evaluate_midday_butterfly_gates(
        net_gex=5e9, vix=14.2, vix1d=10.0, ext_above_50dma_pct=3.5, skip_overbought_low_vix=True
    )
    assert blk["is_overbought_low_vix"] is True
    assert blk["overbought_low_vix_ok"] is False
    assert blk["structural_ok"] is False

    # Same Ext50 > +3% with VIX >= 15 MUST PASS
    ok_vix = evaluate_midday_butterfly_gates(
        net_gex=5e9, vix=15.5, vix1d=11.0, ext_above_50dma_pct=4.5, skip_overbought_low_vix=True
    )
    assert ok_vix["is_overbought_low_vix"] is False
    assert ok_vix["structural_ok"] is True

    # Low VIX < 15 with Ext50 <= +3% MUST PASS
    ok_ext = evaluate_midday_butterfly_gates(
        net_gex=5e9, vix=13.8, vix1d=10.0, ext_above_50dma_pct=2.5, skip_overbought_low_vix=True
    )
    assert ok_ext["is_overbought_low_vix"] is False
    assert ok_ext["structural_ok"] is True

    # Strictly causal cache check: 12 rising days -> prev_close 6300 vs avg ~6025 (+4.56% > +3%)
    for i in range(12):
        ds = f"2026-05-{i + 1:02d}"
        d_dir = tmp_path / f"SPX_{ds}_1m"
        d_dir.mkdir(parents=True, exist_ok=True)
        close_px = 6000.0 if i < 11 else 6300.0
        pl.DataFrame({"bar_epoch": [1000 + i], "close": [close_px]}).write_parquet(
            d_dir / "bars.parquet"
        )

    prev_c, sma50, ext50 = get_live_mb_ext50_pct("SPX", "2026-05-15", tmp_path)
    assert prev_c == 6300.0
    assert sma50 is not None and ext50 is not None and ext50 > 3.0

    chain = pl.DataFrame(
        {
            "expiration": ["2026-05-15", "2026-05-15"],
            "strike": [6300.0, 6300.0],
            "right": ["C", "P"],
            "bid": [5.0, 5.0],
            "ask": [5.2, 5.2],
            "mid": [5.1, 5.1],
            "delta": [0.5, -0.5],
            "gamma": [0.02, 0.02],
            "open_interest": [1000.0, 1000.0],
            "iv": [14.0, 14.0],
        }
    )
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=datetime(2026, 5, 15, 17, 5, 0, tzinfo=timezone.utc),
        spot=6300.0,
        vix=14.2,
        vix1d=10.5,
        chain=chain,
    )
    live_blk = evaluate_midday_butterfly_live(
        ticker="SPX",
        latest_snapshot=snap,
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
        skip_overbought_low_vix=True,
    )
    assert live_blk.is_overbought_low_vix is True
    assert live_blk.ext_above_50dma_pct is not None and live_blk.ext_above_50dma_pct > 3.0
    g_ob = next(g for g in live_blk.gates if g.key == "overbought_low_vix")
    assert g_ob.status == "FAIL"

    live_off = evaluate_midday_butterfly_live(
        ticker="SPX",
        latest_snapshot=snap,
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
        skip_overbought_low_vix=False,
    )
    g_ob_off = next(g for g in live_off.gates if g.key == "overbought_low_vix")
    assert g_ob_off.status == "PASS"
