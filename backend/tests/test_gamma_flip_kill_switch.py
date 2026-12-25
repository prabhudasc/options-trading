from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from app.consolidated_alerts import build_consolidated_live_alerts
from app.gamma_flip import (
    GAMMA_FLIP_DEFAULT_MAX_ASK,
    GammaFlipKillSwitchManager,
    GammaFlipLiveBarTracker,
    evaluate_gamma_flip_live,
    get_live_sma50_regime,
    run_gamma_flip_backtest,
)
from app.models import (
    GammaFlipBacktestRequest,
    GammaFlipConfig,
    GammaFlipSimRequest,
    RawMarketSnapshot,
)


def test_gamma_flip_locked_max_entry_ask_default() -> None:
    assert GAMMA_FLIP_DEFAULT_MAX_ASK == 15.0
    assert GammaFlipConfig().max_entry_ask == 15.0
    assert GammaFlipBacktestRequest().max_entry_ask == 15.0
    assert GammaFlipSimRequest(date="2026-06-15").max_entry_ask == 15.0
    assert GammaFlipConfig().require_below_50dma is True
    assert GammaFlipBacktestRequest().require_below_50dma is True
    assert GammaFlipSimRequest(date="2026-06-15").require_below_50dma is True


def test_gamma_flip_kill_switch_thresholds_and_rearm(tmp_path: Path) -> None:
    mgr = GammaFlipKillSwitchManager(state_path=tmp_path / "gf_ks.json")

    # < 4 trades never trips
    for i in range(3):
        mgr.record_settled_trade(f"2026-01-0{i+1}", -400.0, False)
    assert mgr.get_state().status == "ARMED"
    assert mgr.is_blocked()[0] is False

    # 4th loss -> -$1,600 (< -$500) and 0% WR (< 40%) -> STAND_DOWN
    mgr.record_settled_trade("2026-01-04", -400.0, False)
    st = mgr.get_state()
    assert st.status == "STAND_DOWN"
    assert st.tripped_reason is not None and "PnL" in st.tripped_reason
    assert mgr.is_blocked()[0] is True

    # Manual rearm restores ARMED
    rearmed = mgr.rearm()
    assert rearmed.status == "ARMED"
    assert mgr.is_blocked()[0] is False

    # Trips on WR < 40% even if PnL >= -$500
    mgr.record_settled_trade("2026-02-01", 600.0, True)
    mgr.record_settled_trade("2026-02-02", -100.0, False)
    mgr.record_settled_trade("2026-02-03", -100.0, False)
    mgr.record_settled_trade("2026-02-04", -100.0, False)
    st2 = mgr.get_state()
    assert st2.status == "STAND_DOWN"
    assert st2.rolling_natural_pnl == 300.0
    assert st2.rolling_win_rate_pct == 25.0


def test_gamma_flip_live_and_consolidated_enforce_kill_switch(tmp_path: Path) -> None:
    mgr = GammaFlipKillSwitchManager(state_path=tmp_path / "gf_ks_live.json")
    for i in range(4):
        mgr.record_settled_trade(f"2026-03-0{i+1}", -300.0, False)
    ks_state = mgr.get_state()
    assert ks_state.status == "STAND_DOWN"

    chain = pl.DataFrame(
        {
            "expiration": ["2026-06-15", "2026-06-15"],
            "strike": [6000.0, 6000.0],
            "right": ["C", "P"],
            "bid": [10.0, 10.0],
            "ask": [10.2, 10.2],
            "mid": [10.1, 10.1],
            "delta": [0.45, -0.45],
            "gamma": [0.02, 0.02],
            "open_interest": [1000.0, 1000.0],
            "iv": [20.0, 20.0],
        }
    )
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=datetime(2026, 6, 15, 14, 30, 0, tzinfo=timezone.utc),  # 09:30 CST
        spot=6000.0,
        vix=21.0,
        vix1d=19.0,
        chain=chain,
    )
    live = evaluate_gamma_flip_live(
        ticker="SPX",
        latest_snapshot=snap,
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
        bar_tracker=GammaFlipLiveBarTracker(),
        kill_switch_state=ks_state,
    )
    assert live.readiness == "STAND_DOWN"
    assert live.recommendation is None
    assert "KILL SWITCH" in live.headline
    ks_gate = next(g for g in live.gates if g.key == "kill_switch")
    assert ks_gate.status == "FAIL"

    cons = build_consolidated_live_alerts(
        session_date="2026-06-15",
        now_utc=datetime(2026, 6, 15, 14, 30, 0, tzinfo=timezone.utc),
        gamma_flip_live=live,
    )
    gf_desk = next(d for d in cons.desks if d.strategy_id == "GAMMA_FLIP")
    assert gf_desk.status == "STAND_DOWN"
    assert gf_desk.status_text == "KILL SWITCH"


def test_gamma_flip_backtest_respects_cap_and_kill_switch() -> None:
    cache_dir = Path(__file__).resolve().parents[1] / "data" / "thetadata_cache"
    if not cache_dir.exists():
        return
    res = run_gamma_flip_backtest(
        GammaFlipBacktestRequest(
            ticker="SPX",
            start_date="2025-01-01",
            end_date="2026-12-31",
            enforce_kill_switch=True,
        ),
        cache_dir,
    )
    assert res.max_entry_ask == 15.0
    assert res.require_below_50dma is True
    assert res.kill_switch is not None
    assert res.kill_switch.status == "ARMED"
    assert res.summary.total_trades == 12
    assert res.summary.kill_switch_trips == 0
    for tr in res.trades:
        assert tr.entry_ask <= 15.0 + 1e-6


def test_gamma_flip_causal_50dma_gate_blocks_bull_and_allows_pullback(tmp_path: Path) -> None:
    # Build 12 prior daily sessions rising from 5900 -> 6010 (prev_close 6010 > avg 5955 -> Bull)
    for i in range(12):
        ds = f"2026-05-{i + 1:02d}"
        d_dir = tmp_path / f"SPX_{ds}_1m"
        d_dir.mkdir(parents=True, exist_ok=True)
        close_px = 5900.0 + i * 10.0
        pl.DataFrame({"bar_epoch": [1000 + i], "close": [close_px]}).write_parquet(
            d_dir / "bars.parquet"
        )

    prev_c, sma50, below, has_hist = get_live_sma50_regime("SPX", "2026-05-15", tmp_path)
    assert has_hist is True
    assert prev_c == 6010.0
    assert sma50 == 5955.0
    assert below is False

    chain = pl.DataFrame(
        {
            "expiration": ["2026-05-15", "2026-05-15"],
            "strike": [6000.0, 6000.0],
            "right": ["C", "P"],
            "bid": [10.0, 10.0],
            "ask": [10.2, 10.2],
            "mid": [10.1, 10.1],
            "delta": [0.45, -0.45],
            "gamma": [0.02, 0.02],
            "open_interest": [1000.0, 1000.0],
            "iv": [20.0, 20.0],
        }
    )
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=datetime(2026, 5, 15, 14, 30, 0, tzinfo=timezone.utc),
        spot=6010.0,
        vix=21.0,
        vix1d=19.0,
        chain=chain,
    )
    live_blocked = evaluate_gamma_flip_live(
        ticker="SPX",
        latest_snapshot=snap,
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
        bar_tracker=GammaFlipLiveBarTracker(),
        require_below_50dma=True,
    )
    assert live_blocked.readiness == "STAND_DOWN"
    assert live_blocked.below_50dma is False
    assert live_blocked.sma50 == 5955.0
    g50 = next(g for g in live_blocked.gates if g.key == "below_50dma")
    assert g50.status == "FAIL"

    # Bypassing the gate turns it into INFO
    live_bypass = evaluate_gamma_flip_live(
        ticker="SPX",
        latest_snapshot=snap,
        live_ticks_dir=tmp_path,
        cache_dir=tmp_path,
        bar_tracker=GammaFlipLiveBarTracker(),
        require_below_50dma=False,
    )
    g50_off = next(g for g in live_bypass.gates if g.key == "below_50dma")
    assert g50_off.status == "INFO"

    # Add a pullback close on 2026-05-13 at 5850 (< SMA) -> 2026-05-15 must now PASS
    d_pull = tmp_path / "SPX_2026-05-13_1m"
    d_pull.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"bar_epoch": [2000], "close": [5850.0]}).write_parquet(d_pull / "bars.parquet")
    prev_c2, sma50_2, below2, has_hist2 = get_live_sma50_regime("SPX", "2026-05-15", tmp_path)
    assert has_hist2 is True
    assert prev_c2 == 5850.0
    assert below2 is True
    assert prev_c2 <= sma50_2
