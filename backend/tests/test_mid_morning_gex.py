from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
import pytest

from app.alerts import LIVE_GMAIL_SOURCE_TAGS, THREE_K_GMAIL_SOURCE_TAGS
from app.consolidated_alerts import build_consolidated_live_alerts
from app.mid_morning_gex import (
    MidMorningGexKillSwitchManager,
    evaluate_mid_morning_gex_live,
    format_mid_morning_alert_event,
    run_mid_morning_gex_backtest,
    simulate_mid_morning_gex_day,
)
from app.models import (
    LiveSessionStatus,
    MidMorningBacktestRequest,
    MidMorningSimRequest,
    MidMorningTriggeredAlert,
    RawMarketSnapshot,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")
CACHE_DIR = Path(__file__).resolve().parents[1] / "data" / "thetadata_cache"


def _make_snapshot(
    *,
    session_date: str = "2026-06-15",
    hour_cst: int = 10,
    minute_cst: int = 0,
    spot: float = 5982.0,
    vix: float = 16.5,
    positive_gex: bool = True,
) -> RawMarketSnapshot:
    dt_cst = datetime(2026, 6, 15, hour_cst, minute_cst, 10, tzinfo=CENTRAL_TZ)
    dt_utc = dt_cst.astimezone(timezone.utc)
    rows = []
    # Positive GEX: heavy call OI > put OI; Negative GEX: heavy put OI > call OI
    call_oi = 12000 if positive_gex else 500
    put_oi = 1000 if positive_gex else 18000
    # Construct clean 5pt strikes around spot with realistic deltas and bid/ask
    for k in range(5920, 6060, 5):
        # Calls
        c_delta = max(0.02, min(0.95, 0.50 - (k - spot) * 0.012))
        c_mid = max(0.15, (c_delta ** 1.4) * 18.0)
        rows.append(
            {
                "expiration": session_date,
                "strike": float(k),
                "right": "C",
                "bid": round(max(0.05, c_mid - 0.15), 2),
                "ask": round(c_mid + 0.15, 2),
                "mid": round(c_mid, 2),
                "delta": round(c_delta, 4),
                "gamma": 0.015,
                "open_interest": float(call_oi),
                "volume": 500,
                "iv": 0.16,
            }
        )
        # Puts
        p_delta = -max(0.02, min(0.95, 0.50 - (spot - k) * 0.012))
        p_mid = max(0.15, (abs(p_delta) ** 1.4) * 18.0)
        rows.append(
            {
                "expiration": session_date,
                "strike": float(k),
                "right": "P",
                "bid": round(max(0.05, p_mid - 0.15), 2),
                "ask": round(p_mid + 0.15, 2),
                "mid": round(p_mid, 2),
                "delta": round(p_delta, 4),
                "gamma": 0.015,
                "open_interest": float(put_oi),
                "volume": 500,
                "iv": 0.16,
            }
        )
    chain = pl.DataFrame(rows)
    return RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt_utc,
        spot=spot,
        vix=vix,
        vix1d=14.0,
        chain=chain,
        source="THETADATA",
    )


def test_mid_morning_gex_live_gates_and_plain_order_wording(tmp_path: Path) -> None:
    ks_mgr = MidMorningGexKillSwitchManager(tmp_path / "mm_ks.json")

    # 1. Before 10:00 CST -> WAITING_WINDOW
    snap_early = _make_snapshot(hour_cst=9, minute_cst=45, spot=5982.0, positive_gex=True)
    resp_early = evaluate_mid_morning_gex_live(
        snap_early, open_spot=6000.0, dvix_3d=-2.8, kill_switch_status=ks_mgr.get_status()
    )
    assert resp_early.tranches[0].state == "WAITING_WINDOW"
    assert resp_early.tranches[1].state == "WAITING_WINDOW"

    # 2. At 10:00 CST with Pos GEX & RetOpen = -0.30% -> M1 ARMED with plain Sell/Buy wording
    snap_1000 = _make_snapshot(hour_cst=10, minute_cst=0, spot=5982.0, positive_gex=True)
    resp_1000 = evaluate_mid_morning_gex_live(
        snap_1000, open_spot=6000.0, dvix_3d=-2.8, kill_switch_status=ks_mgr.get_status()
    )
    m1 = resp_1000.tranches[0]
    assert m1.tranche == "M1_1000_BCS"
    assert m1.state == "ARMED"
    assert m1.candidate is not None
    assert m1.candidate.option_type == "CALL"
    assert m1.candidate.long_strike - m1.candidate.short_strike == pytest.approx(10.0)
    assert "Sell " in m1.candidate.order_ticket_text and "Buy " in m1.candidate.order_ticket_text
    assert "STO" not in m1.candidate.order_ticket_text and "BTO" not in m1.candidate.order_ticket_text

    # 3. At 10:30 CST with Pos GEX & dvix_3d = -2.8 -> M2 ARMED with plain Sell/Buy wording
    snap_1030 = _make_snapshot(hour_cst=10, minute_cst=30, spot=6005.0, positive_gex=True)
    resp_1030 = evaluate_mid_morning_gex_live(
        snap_1030, open_spot=6000.0, dvix_3d=-2.8, kill_switch_status=ks_mgr.get_status()
    )
    m2 = resp_1030.tranches[1]
    assert m2.tranche == "M2_1030_BPS"
    assert m2.state == "ARMED"
    assert m2.candidate is not None
    assert m2.candidate.option_type == "PUT"
    assert m2.candidate.short_strike - m2.candidate.long_strike == pytest.approx(10.0)
    assert "Sell " in m2.candidate.order_ticket_text and "Buy " in m2.candidate.order_ticket_text
    assert "STO" not in m2.candidate.order_ticket_text and "BTO" not in m2.candidate.order_ticket_text

    # 4. Negative GEX fails gate inside window (SCANNING, not ARMED) and is SKIPPED after window
    snap_neg = _make_snapshot(hour_cst=10, minute_cst=30, spot=5982.0, positive_gex=False)
    resp_neg = evaluate_mid_morning_gex_live(
        snap_neg, open_spot=6000.0, dvix_3d=-2.8, kill_switch_status=ks_mgr.get_status()
    )
    assert resp_neg.tranches[1].state == "SCANNING"
    assert any(g.key == "net_gex" and not g.passed for g in resp_neg.tranches[1].gates)

    snap_after = _make_snapshot(hour_cst=10, minute_cst=35, spot=5982.0, positive_gex=False)
    resp_after = evaluate_mid_morning_gex_live(
        snap_after, open_spot=6000.0, dvix_3d=-2.8, kill_switch_status=ks_mgr.get_status()
    )
    assert resp_after.tranches[1].state == "SKIPPED"


def test_mid_morning_gex_independent_kill_switch_and_persistence(tmp_path: Path) -> None:
    ks_path = tmp_path / "mm_ks.json"
    ks_mgr = MidMorningGexKillSwitchManager(ks_path)

    # Record 4 losses on M1 -> trips M1 (< 65% WR and < -$1,200) while leaving M2 active
    for i, pnl in enumerate([-450.0, -420.0, -390.0, 120.0], start=1):
        ks_mgr.record_trade("M1_1000_BCS", f"2026-06-0{i}", pnl)

    st = ks_mgr.get_status()
    assert st.m1.active is True
    assert st.m2.active is False
    assert st.any_tripped is True
    assert st.all_tripped is False

    # Reload from disk to verify persistence
    ks_reloaded = MidMorningGexKillSwitchManager(ks_path)
    st2 = ks_reloaded.get_status()
    assert st2.m1.active is True
    assert st2.m2.active is False

    # M1 locked at 10:00, M2 still ARMED at 10:30
    snap_1000 = _make_snapshot(hour_cst=10, minute_cst=0, spot=5982.0, positive_gex=True)
    r1 = evaluate_mid_morning_gex_live(snap_1000, 6000.0, -2.5, st2)
    assert r1.tranches[0].state == "LOCKED_KILL_SWITCH"

    snap_1030 = _make_snapshot(hour_cst=10, minute_cst=30, spot=6005.0, positive_gex=True)
    r2 = evaluate_mid_morning_gex_live(snap_1030, 6000.0, -2.5, st2)
    assert r2.tranches[1].state == "ARMED"

    # Selective reset of M1
    st3 = ks_reloaded.reset("M1_1000_BCS")
    assert st3.m1.active is False
    assert st3.any_tripped is False


def test_mid_morning_gex_consolidated_isolation() -> None:
    # Must be eligible for Consolidated Gmail, NEVER for audited 3K Challenge core
    assert "MID_MORNING_GEX" in LIVE_GMAIL_SOURCE_TAGS
    assert "MID_MORNING_GEX" not in THREE_K_GMAIL_SOURCE_TAGS

    snap = _make_snapshot(hour_cst=10, minute_cst=0, spot=5982.0, positive_gex=True)
    ks = MidMorningGexKillSwitchManager(Path("/nonexistent/mm_ks_unused.json")).get_status()
    live_resp = evaluate_mid_morning_gex_live(snap, 6000.0, -2.5, ks)
    cand = live_resp.tranches[0].candidate
    assert cand is not None

    trig = MidMorningTriggeredAlert(
        tranche="M1_1000_BCS",
        session_date="2026-06-15",
        triggered_at=snap.timestamp.isoformat(),
        triggered_time_cst="10:00:10 CST",
        ticker="SPX",
        open_spot=6000.0,
        spot_at_trigger=5982.0,
        ret_open_pct=-0.30,
        dvix_3d=-2.5,
        net_gex=live_resp.net_gex,
        vix=16.5,
        candidate=cand,
    )
    ev = format_mid_morning_alert_event(trig)
    assert ev.details["source_tag"] == "MID_MORNING_GEX"
    assert ev.strategy == "BEAR_CALL_SPREAD"

    cons = build_consolidated_live_alerts(
        session_date="2026-06-15",
        now_utc=snap.timestamp,
        ticker_filter="ALL",
        spot=5982.0,
        net_gex=live_resp.net_gex,
        vix=16.5,
        vix1d=14.0,
        is_live_feed=True,
        live_session_status=LiveSessionStatus(
            session_date="2026-06-15",
            active=True,
            current_time_cst="10:00:10 CST",
            feed_mode="THETADATA_AUTO",
            feed_active=True,
        ),
        live_alert_rows=[],
        mid_morning_gex_live=live_resp,
        mid_morning_gex_fired=[trig],
    )
    assert any(d.strategy_id == "MID_MORNING_GEX" for d in cons.desks)
    assert any(a.strategy_id == "MID_MORNING_GEX" for a in cons.alerts)
    assert cons.summary.by_strategy["MID_MORNING_GEX"] == 1


@pytest.mark.skipif(not CACHE_DIR.exists(), reason="ThetaData cache not present")
def test_mid_morning_gex_5y_backtest_and_sim() -> None:
    res = run_mid_morning_gex_backtest(
        MidMorningBacktestRequest(
            ticker="SPX",
            start_date="2022-01-03",
            end_date="2026-12-24",
            tranche_mode="BOTH",
        ),
        cache_dir=CACHE_DIR,
    )
    s = res.summary
    assert s.m1_trades >= 50
    assert s.m2_trades >= 80
    assert s.total_natural_pnl > 10000.0
    assert s.profit_factor_nat >= 2.0
    assert s.avg_delay1m_natural_pnl > 0.0

    # Simulate the first traded session
    first_date = res.trades[0].date
    sim = simulate_mid_morning_gex_day(
        MidMorningSimRequest(ticker="SPX", date=first_date, tranche_mode="BOTH"),
        cache_dir=CACHE_DIR,
    )
    assert sim.total_bars >= 300
    assert len(sim.trades) >= 1
