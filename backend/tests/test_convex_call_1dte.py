"""Tests for 1DTE Convex Call Desk (Option A Sniper Gates, Kill Switch, Consolidated Isolation, 5Y Backtest)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
import pytest

from app.alerts import LIVE_GMAIL_SOURCE_TAGS, THREE_K_GMAIL_SOURCE_TAGS
from app.consolidated_alerts import build_consolidated_live_alerts
from app.convex_call_1dte import (
    ConvexCallKillSwitchManager,
    evaluate_convex_call_1dte_live,
    format_convex_call_alert_event,
    run_convex_call_1dte_backtest,
    simulate_convex_call_1dte_day,
)
from app.models import (
    ConvexCallBacktestRequest,
    ConvexCallSimRequest,
    ConvexCallTriggeredAlert,
    LiveSessionStatus,
    RawMarketSnapshot,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")
CACHE_DIR = Path(__file__).resolve().parents[1] / "data" / "thetadata_cache"


def _make_1dte_snapshot(
    *,
    session_date: str = "2026-06-15",
    next_exp: str = "2026-06-16",
    hour_cst: int = 14,
    minute_cst: int = 45,
    spot: float = 6000.0,
    vix: float = 18.0,
    vix1d: float = 21.5,
    positive_gex_0dte: bool = False,
    price_scale: float = 1.0,
) -> RawMarketSnapshot:
    dt_cst = datetime(2026, 6, 15, hour_cst, minute_cst, 10, tzinfo=CENTRAL_TZ)
    dt_utc = dt_cst.astimezone(timezone.utc)
    rows = []
    # 0DTE rows for Net GEX computation
    call_oi = 12000.0 if positive_gex_0dte else 500.0
    put_oi = 500.0 if positive_gex_0dte else 15000.0
    for k in range(5950, 6060, 5):
        rows.append(
            {
                "expiration": session_date,
                "strike": float(k),
                "right": "C",
                "bid": 5.0,
                "ask": 5.2,
                "mid": 5.1,
                "delta": 0.45,
                "gamma": 0.015,
                "open_interest": call_oi,
                "iv": 0.18,
            }
        )
        rows.append(
            {
                "expiration": session_date,
                "strike": float(k),
                "right": "P",
                "bid": 5.0,
                "ask": 5.2,
                "mid": 5.1,
                "delta": -0.45,
                "gamma": 0.015,
                "open_interest": put_oi,
                "iv": 0.18,
            }
        )
    # 1DTE Call rows
    for k in range(5950, 6100, 5):
        c_delta = max(0.05, min(0.92, 0.50 - (k - spot) * 0.008))
        c_mid = max(0.50, (c_delta ** 1.35) * 45.0 * price_scale)
        rows.append(
            {
                "expiration": next_exp,
                "strike": float(k),
                "right": "C",
                "bid": round(max(0.20, c_mid - 0.25), 2),
                "ask": round(c_mid + 0.25, 2),
                "mid": round(c_mid, 2),
                "delta": round(c_delta, 4),
                "gamma": 0.012,
                "open_interest": 3000.0,
                "iv": 0.19,
            }
        )
    return RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt_utc,
        spot=spot,
        vix=vix,
        vix1d=vix1d,
        chain=pl.DataFrame(rows),
        source="THETADATA",
    )


def test_convex_call_1dte_live_gates_and_option_a_sniper_guards(tmp_path: Path) -> None:
    ks = ConvexCallKillSwitchManager(tmp_path / "cc1_ks.json").get_status()

    # 1. Before 10:30 CST -> both WAITING_WINDOW
    snap_early = _make_1dte_snapshot(hour_cst=9, minute_cst=45, vix=18.0, vix1d=21.5)
    r_early = evaluate_convex_call_1dte_live(
        snap_early, True, [-0.5, -0.8, -0.4], ["2026-06-10", "2026-06-11", "2026-06-12"], ks
    )
    assert r_early.tranches[0].state == "WAITING_WINDOW"
    assert r_early.tranches[1].state == "WAITING_WINDOW"

    # 2. At 10:30 CST with 3 Red Days + Neg GEX + Ask <= $3,500 -> C2 ARMED
    snap_1030 = _make_1dte_snapshot(hour_cst=10, minute_cst=30, vix=18.0, vix1d=15.0, positive_gex_0dte=False)
    r_1030 = evaluate_convex_call_1dte_live(
        snap_1030, True, [-0.5, -0.8, -0.4], ["2026-06-10", "2026-06-11", "2026-06-12"], ks
    )
    c2 = r_1030.tranches[0]
    assert c2.tranche == "C2_DOWN3D_1030"
    assert c2.state == "ARMED"
    assert c2.candidate is not None
    assert "Buy " in c2.candidate.order_ticket_text
    assert "BTO" not in c2.candidate.order_ticket_text
    assert "XSP" in c2.candidate.xsp_ticket_text

    # 3. Option A Guard #1: Positive 0DTE Net GEX blocks C2 (dealer pin!)
    snap_pos_gex = _make_1dte_snapshot(hour_cst=10, minute_cst=30, vix=18.0, vix1d=15.0, positive_gex_0dte=True)
    r_pos = evaluate_convex_call_1dte_live(
        snap_pos_gex, True, [-0.5, -0.8, -0.4], ["2026-06-10", "2026-06-11", "2026-06-12"], ks
    )
    assert r_pos.tranches[0].state == "SCANNING"
    assert any(g.key == "neg_gex_0dte" and not g.passed for g in r_pos.tranches[0].gates)

    # 4. Option A Guard #2: Expensive panic ATM Ask > $3,500 blocks C2!
    snap_exp = _make_1dte_snapshot(hour_cst=10, minute_cst=30, vix=28.0, vix1d=25.0, positive_gex_0dte=False, price_scale=3.0)
    r_exp = evaluate_convex_call_1dte_live(
        snap_exp, True, [-1.5, -1.8, -1.4], ["2026-06-10", "2026-06-11", "2026-06-12"], ks
    )
    assert r_exp.tranches[0].state == "SCANNING"
    assert any(g.key == "max_ask_cap" and not g.passed for g in r_exp.tranches[0].gates)

    # 5. At 14:45 CST with VIX1D > VIX -> C1 ARMED
    snap_1445 = _make_1dte_snapshot(hour_cst=14, minute_cst=45, vix=18.0, vix1d=21.5)
    r_1445 = evaluate_convex_call_1dte_live(snap_1445, False, [0.3, -0.2, 0.4], [], ks)
    c1 = r_1445.tranches[1]
    assert c1.tranche == "C1_VIX1D_INV"
    assert c1.state == "ARMED"
    assert c1.candidate is not None
    assert c1.candidate.expiration == "2026-06-16"


def test_convex_call_1dte_independent_kill_switch(tmp_path: Path) -> None:
    ks_path = tmp_path / "cc1_ks.json"
    mgr = ConvexCallKillSwitchManager(ks_path)

    for i in range(1, 7):
        mgr.record_trade("C1_VIX1D_INV", f"2026-06-0{i}", -1500.0)

    st = mgr.get_status()
    assert st.c1.active is True
    assert st.c2.active is False

    mgr2 = ConvexCallKillSwitchManager(ks_path)
    st2 = mgr2.get_status()
    assert st2.c1.active is True
    assert st2.c2.active is False

    snap_1445 = _make_1dte_snapshot(hour_cst=14, minute_cst=45, vix=18.0, vix1d=22.0)
    assert evaluate_convex_call_1dte_live(snap_1445, False, [], [], st2).tranches[1].state == "LOCKED_KILL_SWITCH"
    snap_1030 = _make_1dte_snapshot(hour_cst=10, minute_cst=30, vix=18.0, vix1d=15.0, positive_gex_0dte=False)
    assert evaluate_convex_call_1dte_live(snap_1030, True, [-0.4, -0.5, -0.6], [], st2).tranches[0].state == "ARMED"

    st3 = mgr2.reset("C1_VIX1D_INV")
    assert st3.c1.active is False


def test_convex_call_1dte_consolidated_and_3k_isolation() -> None:
    assert "CONVEX_CALL_1DTE" in LIVE_GMAIL_SOURCE_TAGS
    assert "CONVEX_CALL_1DTE" not in THREE_K_GMAIL_SOURCE_TAGS

    snap = _make_1dte_snapshot(hour_cst=14, minute_cst=45, vix=18.0, vix1d=22.0)
    ks = ConvexCallKillSwitchManager(Path("/nonexistent/cc1_unused.json")).get_status()
    live = evaluate_convex_call_1dte_live(snap, False, [], [], ks)
    cand = live.tranches[1].candidate
    assert cand is not None

    trig = ConvexCallTriggeredAlert(
        tranche="C1_VIX1D_INV",
        session_date="2026-06-15",
        expiration="2026-06-16",
        triggered_at=snap.timestamp.isoformat(),
        triggered_time_cst="14:45:10 CST",
        ticker="SPX",
        spot_at_trigger=6000.0,
        vix=18.0,
        vix1d=22.0,
        candidate=cand,
    )
    ev = format_convex_call_alert_event(trig)
    assert ev.details["source_tag"] == "CONVEX_CALL_1DTE"
    assert ev.strategy == "LONG_CALL"

    cons = build_consolidated_live_alerts(
        session_date="2026-06-15",
        now_utc=snap.timestamp,
        ticker_filter="ALL",
        spot=6000.0,
        net_gex=0.0,
        vix=18.0,
        vix1d=22.0,
        is_live_feed=True,
        live_session_status=LiveSessionStatus(
            session_date="2026-06-15",
            active=True,
            current_time_cst="14:45:10 CST",
            feed_mode="THETADATA_AUTO",
            feed_active=True,
        ),
        live_alert_rows=[],
        convex_call_1dte_live=live,
        convex_call_1dte_fired=[trig],
    )
    assert any(d.strategy_id == "CONVEX_CALL_1DTE" for d in cons.desks)
    assert any(a.strategy_id == "CONVEX_CALL_1DTE" for a in cons.alerts)
    assert cons.summary.by_strategy["CONVEX_CALL_1DTE"] == 1


@pytest.mark.skipif(not CACHE_DIR.exists(), reason="ThetaData cache not present")
def test_convex_call_1dte_5y_option_a_backtest_and_2h26_loss_cut() -> None:
    res = run_convex_call_1dte_backtest(
        ConvexCallBacktestRequest(
            ticker="SPX",
            start_date="2022-01-03",
            end_date="2026-12-24",
            tranche_mode="BOTH",
            c1_variant="CORE_25D_0930",
        ),
        cache_dir=CACHE_DIR,
    )
    s = res.summary
    assert s.c1_trades >= 100
    assert s.c2_trades >= 55
    assert s.total_natural_pnl > 120000.0
    assert s.profit_factor_nat >= 2.00

    # Verify Option A slashed 2H 2026 (Jun 24 - Dec 24, 2026) C2 gross losses from -$28,910 to < -$5,000!
    c2_h2 = run_convex_call_1dte_backtest(
        ConvexCallBacktestRequest(
            ticker="SPX",
            start_date="2026-06-24",
            end_date="2026-12-24",
            tranche_mode="C2_ONLY",
        ),
        cache_dir=CACHE_DIR,
    )
    gross_loss_h2 = sum(tr.natural_pnl for tr in c2_h2.trades if tr.natural_pnl <= 0.0)
    assert gross_loss_h2 > -5000.0
    assert c2_h2.summary.total_natural_pnl > 0.0

    # Two-session simulation on first traded date
    first_date = res.trades[0].date
    sim = simulate_convex_call_1dte_day(
        ConvexCallSimRequest(ticker="SPX", date=first_date, tranche_mode="BOTH"),
        cache_dir=CACHE_DIR,
    )
    assert sim.total_bars >= 600
    assert len(sim.trades) >= 1
