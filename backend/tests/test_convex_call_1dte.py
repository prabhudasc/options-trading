"""Tests for 1DTE Convex Call Desk (V3 CRO-Hardened Gates, Disk Persistence, Causal 09:30 Fallback, 5Y Backtest)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
import pytest

from app.alerts import LIVE_GMAIL_SOURCE_TAGS, THREE_K_GMAIL_SOURCE_TAGS
from app.consolidated_alerts import build_consolidated_live_alerts
from app.convex_call_1dte import (
    ConvexCallConcurrencyManager,
    ConvexCallKillSwitchManager,
    ConvexCallLiveConfigManager,
    _track_t1_call_path,
    evaluate_convex_call_1dte_live,
    format_convex_call_alert_event,
    run_convex_call_1dte_backtest,
    simulate_convex_call_1dte_day,
)
from app.models import (
    ConvexCallBacktestRequest,
    ConvexCallLiveConfigUpdate,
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


def test_convex_call_1dte_live_gates_and_v3_cro_guards(tmp_path: Path) -> None:
    ks = ConvexCallKillSwitchManager(tmp_path / "cc1_ks.json").get_status()

    # 1. Before 10:30 CST -> both WAITING_WINDOW
    snap_early = _make_1dte_snapshot(hour_cst=9, minute_cst=45, vix=18.0, vix1d=21.5)
    r_early = evaluate_convex_call_1dte_live(
        snap_early, True, [-0.5, -0.8, -0.4], ["2026-06-10", "2026-06-11", "2026-06-12"], ks,
        day_open_spot=6010.0, sma50=5900.0,
    )
    assert r_early.tranches[0].state == "WAITING_WINDOW"
    assert r_early.tranches[1].state == "WAITING_WINDOW"

    # 2. At 10:30 CST with 3 Red Days + Spot >= SMA50 + Neg GEX + Ask <= $3,500 -> C2 ARMED
    snap_1030 = _make_1dte_snapshot(hour_cst=10, minute_cst=30, vix=18.0, vix1d=15.0, positive_gex_0dte=False)
    r_1030 = evaluate_convex_call_1dte_live(
        snap_1030, True, [-0.5, -0.8, -0.4], ["2026-06-10", "2026-06-11", "2026-06-12"], ks,
        day_open_spot=6010.0, sma50=5950.0,
    )
    c2 = r_1030.tranches[0]
    assert c2.tranche == "C2_DOWN3D_1030"
    assert c2.state == "ARMED"
    assert c2.candidate is not None
    assert "Buy " in c2.candidate.order_ticket_text
    assert "BTO" not in c2.candidate.order_ticket_text
    assert "XSP" in c2.candidate.xsp_ticket_text
    assert "Day T hold-only" in c2.candidate.exit_rule_label

    # 3. V3 C2 Fail-Closed: Missing SMA50 OR Spot < SMA50 blocks C2!
    r_no_sma = evaluate_convex_call_1dte_live(
        snap_1030, True, [-0.5, -0.8, -0.4], ["2026-06-10", "2026-06-11", "2026-06-12"], ks,
        day_open_spot=6010.0, sma50=None,
    )
    assert r_no_sma.tranches[0].state == "SCANNING"
    assert any(g.key == "above_sma50" and not g.passed for g in r_no_sma.tranches[0].gates)

    r_below_sma = evaluate_convex_call_1dte_live(
        snap_1030, True, [-0.5, -0.8, -0.4], ["2026-06-10", "2026-06-11", "2026-06-12"], ks,
        day_open_spot=6010.0, sma50=6100.0,
    )
    assert r_below_sma.tranches[0].state == "SCANNING"
    assert any(g.key == "above_sma50" and not g.passed for g in r_below_sma.tranches[0].gates)

    # 4. Option A Guard #1: Positive 0DTE Net GEX blocks C2 (dealer pin!)
    snap_pos_gex = _make_1dte_snapshot(hour_cst=10, minute_cst=30, vix=18.0, vix1d=15.0, positive_gex_0dte=True)
    r_pos = evaluate_convex_call_1dte_live(
        snap_pos_gex, True, [-0.5, -0.8, -0.4], ["2026-06-10", "2026-06-11", "2026-06-12"], ks,
        day_open_spot=6010.0, sma50=5950.0,
    )
    assert r_pos.tranches[0].state == "SCANNING"
    assert any(g.key == "neg_gex_0dte" and not g.passed for g in r_pos.tranches[0].gates)

    # 5. Option A Guard #2: Expensive panic ATM Ask > $3,500 blocks C2!
    snap_exp = _make_1dte_snapshot(hour_cst=10, minute_cst=30, vix=28.0, vix1d=25.0, positive_gex_0dte=False, price_scale=3.0)
    r_exp = evaluate_convex_call_1dte_live(
        snap_exp, True, [-1.5, -1.8, -1.4], ["2026-06-10", "2026-06-11", "2026-06-12"], ks,
        day_open_spot=6010.0, sma50=5950.0,
    )
    assert r_exp.tranches[0].state == "SCANNING"
    assert any(g.key == "max_ask_cap" and not g.passed for g in r_exp.tranches[0].gates)

    # 6. V3 C2 Concurrency Guard: Prior C2 still open thru today blocks new C2
    r_c2_ov = evaluate_convex_call_1dte_live(
        snap_1030, True, [-0.5, -0.8, -0.4], ["2026-06-10", "2026-06-11", "2026-06-12"], ks,
        day_open_spot=6010.0, sma50=5950.0, last_c2_expiration="2026-06-15",
    )
    assert r_c2_ov.tranches[0].state == "SCANNING"
    assert any(g.key == "no_concurrent" and not g.passed for g in r_c2_ov.tranches[0].gates)

    # 7. At 14:45 CST with VIX1D/VIX >= 1.08 + Open->14:45 > -1.0% + Ask <= $2,500 -> C1 ARMED
    snap_1445 = _make_1dte_snapshot(hour_cst=14, minute_cst=45, vix=18.0, vix1d=21.5)
    r_1445 = evaluate_convex_call_1dte_live(
        snap_1445, False, [0.3, -0.2, 0.4], [], ks,
        day_open_spot=6020.0, sma50=5950.0,
    )
    c1 = r_1445.tranches[1]
    assert c1.tranche == "C1_VIX1D_INV"
    assert c1.state == "ARMED"
    assert c1.candidate is not None
    assert c1.candidate.expiration == "2026-06-16"

    # 8. V3 C1 Fail-Closed: Missing 08:30 open, intraday crash <= -1.0%, shallow ratio < 1.08, Ask > $2.5K, or C2 open overnight
    r_c1_no_open = evaluate_convex_call_1dte_live(snap_1445, False, [], [], ks, day_open_spot=None)
    assert r_c1_no_open.tranches[1].state == "SCANNING"
    assert any(g.key == "open_liquidation_veto" and not g.passed for g in r_c1_no_open.tranches[1].gates)

    r_c1_crash = evaluate_convex_call_1dte_live(snap_1445, False, [], [], ks, day_open_spot=6100.0)
    assert r_c1_crash.tranches[1].state == "SCANNING"
    assert any(g.key == "open_liquidation_veto" and not g.passed for g in r_c1_crash.tranches[1].gates)

    snap_shallow = _make_1dte_snapshot(hour_cst=14, minute_cst=45, vix=20.0, vix1d=20.8)  # 1.04x < 1.08x
    r_c1_shallow = evaluate_convex_call_1dte_live(snap_shallow, False, [], [], ks, day_open_spot=6000.0)
    assert r_c1_shallow.tranches[1].state == "SCANNING"
    assert any(g.key == "vix1d_inv" and not g.passed for g in r_c1_shallow.tranches[1].gates)

    snap_c1_exp = _make_1dte_snapshot(hour_cst=14, minute_cst=45, vix=18.0, vix1d=21.5, price_scale=4.5)
    r_c1_exp = evaluate_convex_call_1dte_live(
        snap_c1_exp, False, [], [], ks, c1_variant="FREEROLL_35D", day_open_spot=6000.0
    )
    assert r_c1_exp.tranches[1].state == "SCANNING"
    assert any(g.key == "max_ask_cap" and not g.passed for g in r_c1_exp.tranches[1].gates)

    r_c1_conc = evaluate_convex_call_1dte_live(
        snap_1445, False, [], [], ks, day_open_spot=6000.0, last_c2_expiration="2026-06-16"
    )
    assert r_c1_conc.tranches[1].state == "SCANNING"
    assert any(g.key == "no_concurrent" and not g.passed for g in r_c1_conc.tranches[1].gates)


def test_convex_call_1dte_concurrency_persistence_and_causal_0930_fallback(tmp_path: Path) -> None:
    state_path = tmp_path / "cc1_state.json"
    mgr = ConvexCallConcurrencyManager(state_path)
    assert mgr.get_last_expirations() == (None, None)

    mgr.record_entry("C2_DOWN3D_1030", "2026-06-15", "2026-06-16")
    mgr.record_entry("C1_VIX1D_INV", "2026-06-17", "2026-06-18")

    # Reload from disk (simulating backend restart)
    mgr2 = ConvexCallConcurrencyManager(state_path)
    assert mgr2.get_last_expirations() == ("2026-06-18", "2026-06-16")

    # Verify _track_t1_call_path never falls back to 15:00 settlement when 09:30 quote is missing
    empty_ch = pl.DataFrame(schema={"bar_epoch": pl.Int64, "strike": pl.Float64, "right": pl.Utf8, "bid": pl.Float64})
    path = _track_t1_call_path(
        t1_0dte_ch=empty_ch,
        t1_eps=[100, 200, 300],
        t1_mins=[510, 570, 900],
        t1_spots=[7220.0, 7278.0, 7237.0],
        t1_close=7237.0,
        strike=7050.0,
        entry_ask=28.6,
    )
    assert path["val_0930_is_intrinsic"] is True
    assert path["spot_0930"] == 7278.0
    assert path["val_0930"] == 228.0  # causal 09:30 intrinsic, NOT 187.0 (15:00 settle)!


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
    # Default advisory mode (enforce_kill_switch=False): does NOT halt C1
    assert evaluate_convex_call_1dte_live(
        snap_1445, False, [], [], st2, day_open_spot=6000.0
    ).tranches[1].state == "ARMED"
    # Enforced mode (enforce_kill_switch=True): halts C1, leaves C2 armed
    assert evaluate_convex_call_1dte_live(
        snap_1445, False, [], [], st2, day_open_spot=6000.0, enforce_kill_switch=True
    ).tranches[1].state == "LOCKED_KILL_SWITCH"
    snap_1030 = _make_1dte_snapshot(hour_cst=10, minute_cst=30, vix=18.0, vix1d=15.0, positive_gex_0dte=False)
    assert evaluate_convex_call_1dte_live(
        snap_1030, True, [-0.4, -0.5, -0.6], [], st2, sma50=5950.0, enforce_kill_switch=True
    ).tranches[0].state == "ARMED"

    st3 = mgr2.reset("C1_VIX1D_INV")
    assert st3.c1.active is False


def test_convex_call_1dte_consolidated_and_3k_isolation() -> None:
    assert "CONVEX_CALL_1DTE" in LIVE_GMAIL_SOURCE_TAGS
    assert "CONVEX_CALL_1DTE" not in THREE_K_GMAIL_SOURCE_TAGS

    snap = _make_1dte_snapshot(hour_cst=14, minute_cst=45, vix=18.0, vix1d=22.0)
    ks = ConvexCallKillSwitchManager(Path("/nonexistent/cc1_unused.json")).get_status()
    live = evaluate_convex_call_1dte_live(snap, False, [], [], ks, day_open_spot=6000.0)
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
def test_convex_call_1dte_5y_v3_cro_hardened_backtest_and_legacy_parity() -> None:
    # 1. Default V3 CRO-Hardened Backtest (2022–2026)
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
    gross_loss = sum(tr.natural_pnl for tr in res.trades if tr.natural_pnl <= 0.0)
    assert s.c1_trades == 42
    assert s.c2_trades == 24
    assert s.total_trades == 66
    assert s.win_rate_nat >= 52.0
    assert s.total_natural_pnl > 80000.0
    assert s.profit_factor_nat >= 3.50
    assert s.max_drawdown_nat > -5000.0  # Clears hard <= 20% Max DD cap on $25K!
    assert gross_loss > -32000.0  # Slashed >= 73% off legacy -$116,864 gross loss!
    assert len(res.yearly) == 5
    assert all(y.natural_pnl > 0.0 for y in res.yearly)

    # 2. Legacy Baseline toggles reproduce full 193-trade unfiltered set
    legacy = run_convex_call_1dte_backtest(
        ConvexCallBacktestRequest(
            ticker="SPX",
            start_date="2022-01-03",
            end_date="2026-12-24",
            tranche_mode="BOTH",
            c1_variant="CORE_25D_0930",
            c1_min_vix_ratio=1.0,
            c1_min_open_ret_pct=-20.0,
            c1_max_ask_usd=15000.0,
            c2_require_neg_gex=True,
            c2_require_above_sma50=False,
            c2_max_ask_usd=3500.0,
            enforce_no_concurrent=False,
        ),
        cache_dir=CACHE_DIR,
    )
    assert legacy.summary.c1_trades == 128
    assert legacy.summary.c2_trades == 65

    # 3. 2H 2026 C2 check remains green with gross loss > -$5,000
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

    # 4. Two-session simulation parity on first traded V3 date
    first_date = res.trades[0].date
    sim = simulate_convex_call_1dte_day(
        ConvexCallSimRequest(ticker="SPX", date=first_date, tranche_mode="BOTH"),
        cache_dir=CACHE_DIR,
    )
    assert sim.total_bars >= 600
    assert len(sim.trades) >= 1
    assert sim.trades[0].date == first_date


def test_convex_call_1dte_live_config_persistence_and_rest_endpoints(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from app.config import Settings
    from app.main import create_app

    # 1. Manager persistence + profile computation
    cfg_path = tmp_path / "cc1_cfg.json"
    mgr = ConvexCallLiveConfigManager(cfg_path)
    c0 = mgr.get_config()
    assert c0.profile == "CRO_V3"
    assert c0.c1_variant == "CORE_25D_0930"
    assert mgr.to_eval_kwargs()["c1_min_vix_ratio"] == 1.08

    # Switch to Legacy Baseline preset
    c1 = mgr.update_config(ConvexCallLiveConfigUpdate(preset="LEGACY_BASELINE"))
    assert c1.profile == "LEGACY_BASELINE"
    assert not any([c1.c1_ratio_gate, c1.c1_open_veto, c1.c1_ask_cap, c1.c2_sma50_gate, c1.no_concurrent])
    kw_leg = mgr.to_eval_kwargs()
    assert kw_leg["c1_min_vix_ratio"] == 1.0
    assert kw_leg["c1_min_open_ret_pct"] == -20.0
    assert kw_leg["c1_max_ask_usd"] == 15000.0
    assert kw_leg["c2_require_above_sma50"] is False
    assert kw_leg["enforce_no_concurrent"] is False

    # Mix single gate ON -> CUSTOM, reload from disk
    c2 = mgr.update_config(ConvexCallLiveConfigUpdate(c1_ratio_gate=True, c1_variant="FREEROLL_35D"))
    assert c2.profile == "CUSTOM"
    assert c2.c1_variant == "FREEROLL_35D"
    mgr_reloaded = ConvexCallLiveConfigManager(cfg_path)
    assert mgr_reloaded.get_config().profile == "CUSTOM"
    assert mgr_reloaded.get_config().c1_variant == "FREEROLL_35D"
    assert mgr_reloaded.get_config().c1_ratio_gate is True

    # Verify Legacy Baseline allows shallow C1 (ratio 1.04) & missing day_open while CRO_V3 blocks it
    snap_shallow = _make_1dte_snapshot(hour_cst=14, minute_cst=45, vix=20.0, vix1d=20.8)
    ks = ConvexCallKillSwitchManager(tmp_path / "ks.json").get_status()
    r_v3 = evaluate_convex_call_1dte_live(snap_shallow, False, [], [], ks, day_open_spot=None)
    assert r_v3.config_profile == "CRO_V3"
    assert r_v3.tranches[1].state == "SCANNING"

    r_leg = evaluate_convex_call_1dte_live(snap_shallow, False, [], [], ks, day_open_spot=None, **kw_leg)
    assert r_leg.config_profile == "LEGACY_BASELINE"
    assert r_leg.tranches[1].state == "ARMED"

    # 2. REST API GET/PUT /api/convex-call-1dte/config
    app = create_app(
        Settings(
            mock_mode=True,
            database_path=str(tmp_path / "test.db"),
            thetadata_cache_dir=str(tmp_path / "cache"),
            live_ticks_dir=str(tmp_path / "ticks"),
        )
    )
    with TestClient(app) as client:
        g0 = client.get("/api/convex-call-1dte/config")
        assert g0.status_code == 200
        assert g0.json()["profile"] == "CRO_V3"

        p1 = client.put("/api/convex-call-1dte/config", json={"preset": "LEGACY_BASELINE"})
        assert p1.status_code == 200
        assert p1.json()["profile"] == "LEGACY_BASELINE"

        p2 = client.put("/api/convex-call-1dte/config", json={"c2_sma50_gate": True, "c1_variant": "FREEROLL_35D"})
        assert p2.status_code == 200
        assert p2.json()["profile"] == "CUSTOM"
        assert p2.json()["c2_sma50_gate"] is True
        assert p2.json()["c1_variant"] == "FREEROLL_35D"

        p3 = client.put("/api/convex-call-1dte/config", json={"preset": "CRO_V3"})
        assert p3.status_code == 200
        assert p3.json()["profile"] == "CRO_V3"
