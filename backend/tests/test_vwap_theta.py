from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from app.alerts import (
    FIVE_K_GMAIL_SOURCE_TAGS,
    LIVE_GMAIL_SOURCE_TAGS,
    THREE_K_GMAIL_SOURCE_TAGS,
)
from app.consolidated_alerts import normalize_vwap_theta_alert
from app.consolidated_replay import ALL_CONSOLIDATED_STRATEGIES, STRATEGY_DISPLAY_META
from app.models import RawMarketSnapshot, VwapThetaConfig, VwapThetaConfigUpdate
from app.vwap_theta import (
    VwapThetaConfigManager,
    VwapThetaKillSwitchManager,
    VwapThetaLiveTracker,
    _live_xsp_width,
    check_vwap_theta_guardrails,
    load_saved_vwap_theta_config,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")


def _make_chain(exp: str, spot: float) -> pl.DataFrame:
    # 15Δ Put around spot-30, 15Δ Call around spot+30, with 10w/15w/20w protective wings
    kp = round((spot - 30.0) / 5.0) * 5.0
    kc = round((spot + 30.0) / 5.0) * 5.0
    return pl.DataFrame(
        {
            "expiration": [exp] * 8,
            "strike": [kp, kp - 10.0, kp - 15.0, kp - 20.0, kc, kc + 10.0, kc + 15.0, kc + 20.0],
            "right": ["P", "P", "P", "P", "C", "C", "C", "C"],
            "bid": [2.20, 1.30, 0.95, 0.70, 2.10, 1.20, 0.85, 0.60],
            "ask": [2.35, 1.45, 1.10, 0.85, 2.25, 1.35, 1.00, 0.75],
            "mid": [2.28, 1.38, 1.03, 0.78, 2.18, 1.28, 0.93, 0.68],
            "delta": [-0.15, -0.09, -0.07, -0.05, 0.15, 0.09, 0.07, 0.05],
            "gamma": [0.01] * 8,
            "open_interest": [1000.0] * 8,
            "iv": [0.16] * 8,
        }
    )


def _snap(y: int, m: int, d: int, hh: int, mm: int, spot: float, vix: float = 17.5) -> RawMarketSnapshot:
    dt = datetime(y, m, d, hh, mm, 10, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    exp = f"{y:04d}-{m:02d}-{d:02d}"
    return RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt,
        spot=spot,
        vix=vix,
        vix1d=vix,
        chain=_make_chain(exp, spot),
        source="THETADATA",
    )


def test_vwap_theta_consolidated_routing_and_strict_3k_5k_exclusion():
    assert "VWAP_THETA" in LIVE_GMAIL_SOURCE_TAGS
    assert "VWAP_THETA" in ALL_CONSOLIDATED_STRATEGIES
    assert "VWAP_THETA" in STRATEGY_DISPLAY_META
    assert "VWAP_THETA" not in THREE_K_GMAIL_SOURCE_TAGS
    assert "VWAP_THETA" not in FIVE_K_GMAIL_SOURCE_TAGS


def test_xsp_live_width_integer_mapping():
    assert _live_xsp_width(10) == 1.0
    assert _live_xsp_width(15) == 2.0
    assert _live_xsp_width(20) == 2.0


def test_vwap_theta_config_persists_guardrail_and_exit_modes(tmp_path: Path):
    cfg_path = tmp_path / "vwap_theta_config.json"
    mgr = VwapThetaConfigManager(cfg_path)
    default_cfg = mgr.get_config()
    assert default_cfg.guardrail_mode == "STRICT_SNIPER"
    assert default_cfg.exit_mode == "THESIS_DEATH_STOP"

    updated = mgr.update_config(
        VwapThetaConfigUpdate(guardrail_mode="CORE", exit_mode="DEEP_BREACH_8PT", width_pts=15)
    )
    assert updated.guardrail_mode == "CORE"
    assert updated.exit_mode == "DEEP_BREACH_8PT"
    reloaded = load_saved_vwap_theta_config(tmp_path)
    assert reloaded.guardrail_mode == "CORE"
    assert reloaded.exit_mode == "DEEP_BREACH_8PT"
    assert reloaded.width_pts == 15


def test_vwap_theta_dual_tranche_live_and_settlement(tmp_path: Path):
    tracker = VwapThetaLiveTracker()
    ks = VwapThetaKillSwitchManager(tmp_path / "vt_ks.json")
    cfg = VwapThetaConfig(instrument="SPX", width_pts=20, delta_tier=15, enable_0935=True, enable_1300=True)

    # Seed morning open at 6000 -> rises to 6012 by 09:35 (Spot > VWAP & +VWAP slope -> Bull Put!)
    tracker.evaluate_and_step(_snap(2026, 7, 15, 8, 30, 6000.0), cfg, ks.get_status(), False, True)
    r1, ev1, sk1 = tracker.evaluate_and_step(_snap(2026, 7, 15, 9, 35, 6012.0), cfg, ks.get_status(), False, True)
    assert len(ev1) == 1
    assert ev1[0].event_type == "NEW_TICKET"
    assert ev1[0].strategy == "BULL_PUT_SPREAD"
    assert ev1[0].details.get("source_tag") == "VWAP_THETA"
    assert r1.tranche_0935.triggered is not None
    assert r1.tranche_0935.triggered.side == "BULL_PUT"
    assert r1.tranche_0935.triggered.order_ticket_text.startswith("BP SPX ")
    assert "/ Buy " in r1.tranche_0935.triggered.order_ticket_text
    assert sk1 == []

    # At 13:00 CST, Spot 6015 > VWAP -> Tranche 2 Bull Put fires!
    r2, ev2, _ = tracker.evaluate_and_step(_snap(2026, 7, 15, 13, 0, 6015.0), cfg, ks.get_status(), False, True)
    assert len(ev2) == 1
    assert ev2[0].strategy == "BULL_PUT_SPREAD"
    assert r2.tranche_1300.triggered is not None
    norm = normalize_vwap_theta_alert(r2.tranche_1300.triggered)
    assert norm.strategy_id == "VWAP_THETA"
    assert norm.direction == "BULLISH"

    # At 15:00 CST, settles both tranches to cash settlement and emits KS records
    r3, _, sk3 = tracker.evaluate_and_step(_snap(2026, 7, 15, 15, 0, 6020.0), cfg, ks.get_status(), False, True)
    assert len(sk3) == 2
    assert r3.tranche_0935.triggered is not None and r3.tranche_0935.triggered.settled is True
    assert r3.tranche_1300.triggered is not None and r3.tranche_1300.triggered.settled is True


def test_vwap_theta_bear_call_with_gap_up_trap_overlap_advisory(tmp_path: Path):
    tracker = VwapThetaLiveTracker()
    ks = VwapThetaKillSwitchManager(tmp_path / "vt_ks2.json")
    cfg = VwapThetaConfig(instrument="SPX", width_pts=20, delta_tier=15, enable_0935=True, enable_1300=True)

    # Open 6020, drops to 6005 by 09:35 (Spot < VWAP & negative VWAP slope -> Bear Call!) with Gap-Up Trap active
    tracker.evaluate_and_step(_snap(2026, 7, 16, 8, 30, 6020.0), cfg, ks.get_status(), True, True)
    r1, ev1, _ = tracker.evaluate_and_step(_snap(2026, 7, 16, 9, 35, 6005.0), cfg, ks.get_status(), True, True)
    assert len(ev1) == 1
    assert ev1[0].strategy == "BEAR_CALL_SPREAD"
    assert r1.tranche_0935.triggered is not None
    assert r1.tranche_0935.triggered.gap_up_trap_overlap is True
    assert r1.tranche_0935.triggered.order_ticket_text.startswith("BC SPX ")
    assert "/ Buy " in r1.tranche_0935.triggered.order_ticket_text
    assert "Gap-Up Trap Bear Call Active" in ev1[0].title

    # At 13:00 CST, still below VWAP -> Tranche 2 (Bull Put Only) must NOT fire!
    r2, ev2, _ = tracker.evaluate_and_step(_snap(2026, 7, 16, 13, 0, 6002.0), cfg, ks.get_status(), True, True)
    assert ev2 == []
    assert r2.tranche_1300.triggered is None


def test_vwap_theta_core_pareto_blocks_vix_surge_while_unfiltered_allows(tmp_path: Path):
    ks = VwapThetaKillSwitchManager(tmp_path / "vt_ks3.json")

    # VIX surges +1.25 from 08:30 Open (17.0 -> 18.25 > +0.80 cap)
    tracker_core = VwapThetaLiveTracker()
    cfg_core = VwapThetaConfig(guardrail_mode="CORE")
    tracker_core.evaluate_and_step(_snap(2026, 7, 17, 8, 30, 6000.0, vix=17.0), cfg_core, ks.get_status(), False, True)
    r_core, ev_core, _ = tracker_core.evaluate_and_step(
        _snap(2026, 7, 17, 9, 35, 6010.0, vix=18.25), cfg_core, ks.get_status(), False, True
    )
    assert ev_core == []
    assert r_core.tranche_0935.triggered is None
    assert "Blocked by CORE" in r_core.tranche_0935.state_label

    # Exact same path under UNFILTERED fires
    tracker_unfilt = VwapThetaLiveTracker()
    cfg_unfilt = VwapThetaConfig(guardrail_mode="UNFILTERED")
    tracker_unfilt.evaluate_and_step(
        _snap(2026, 7, 17, 8, 30, 6000.0, vix=17.0), cfg_unfilt, ks.get_status(), False, True
    )
    _, ev_unfilt, _ = tracker_unfilt.evaluate_and_step(
        _snap(2026, 7, 17, 9, 35, 6010.0, vix=18.25), cfg_unfilt, ks.get_status(), False, True
    )
    assert len(ev_unfilt) == 1


def test_vwap_theta_strict_sniper_blocks_1300_red_vs_open(tmp_path: Path):
    ks = VwapThetaKillSwitchManager(tmp_path / "vt_ks4.json")
    tracker = VwapThetaLiveTracker()
    cfg_strict = VwapThetaConfig(guardrail_mode="STRICT_SNIPER")

    # Open 6020 -> crashes to 5980 -> bounces to 6005 by 13:00 (Spot 6005 > VWAP ~5995, but RED vs 08:30 Open 6020!)
    tracker.evaluate_and_step(_snap(2026, 7, 20, 8, 30, 6020.0, vix=17.0), cfg_strict, ks.get_status(), False, True)
    tracker.evaluate_and_step(_snap(2026, 7, 20, 10, 0, 5980.0, vix=17.2), cfg_strict, ks.get_status(), False, True)
    tracker.evaluate_and_step(_snap(2026, 7, 20, 12, 45, 6002.0, vix=17.1), cfg_strict, ks.get_status(), False, True)
    r_1300, ev_1300, _ = tracker.evaluate_and_step(
        _snap(2026, 7, 20, 13, 0, 6005.0, vix=17.1), cfg_strict, ks.get_status(), False, True
    )
    assert ev_1300 == []
    assert r_1300.tranche_1300.triggered is None
    assert "Blocked by STRICT_SNIPER" in r_1300.tranche_1300.state_label


def test_vwap_theta_deep_breach_8pt_live_stop_emits_exit_stop_loss(tmp_path: Path):
    ks = VwapThetaKillSwitchManager(tmp_path / "vt_ks5.json")
    tracker = VwapThetaLiveTracker()
    cfg = VwapThetaConfig(guardrail_mode="CORE", exit_mode="DEEP_BREACH_8PT")

    tracker.evaluate_and_step(_snap(2026, 7, 21, 8, 30, 6000.0), cfg, ks.get_status(), False, True)
    r_ent, ev_ent, _ = tracker.evaluate_and_step(_snap(2026, 7, 21, 9, 35, 6010.0), cfg, ks.get_status(), False, True)
    assert len(ev_ent) == 1
    tk = r_ent.tranche_0935.triggered
    assert tk is not None
    short_k = tk.spx_short_strike  # ~5980

    # Intraday plunge to short_k - 9.0 (breaches by >= 8.0 pts before 15:00 CST) -> emits EXIT_STOP_LOSS!
    r_stop, ev_stop, sk_stop = tracker.evaluate_and_step(
        _snap(2026, 7, 21, 11, 15, short_k - 9.0), cfg, ks.get_status(), False, True
    )
    assert len(ev_stop) == 1
    assert ev_stop[0].event_type == "EXIT_STOP_LOSS"
    assert ev_stop[0].details.get("source_tag") == "VWAP_THETA"
    assert len(sk_stop) == 1
    assert r_stop.tranche_0935.triggered is not None
    assert r_stop.tranche_0935.triggered.settled is True
    assert r_stop.tranche_0935.triggered.exit_reason == "-8pt Breach Stop"

    # At 15:00 CST, must NOT double-settle
    _, ev_eod, sk_eod = tracker.evaluate_and_step(
        _snap(2026, 7, 21, 15, 0, short_k - 25.0), cfg, ks.get_status(), False, True
    )
    assert ev_eod == []
    assert sk_eod == []


def test_vwap_theta_strict_sniper_blocks_0935_bear_call_on_green_open(tmp_path: Path):
    ks = VwapThetaKillSwitchManager(tmp_path / "vt_ks6.json")

    # Open 7686 -> rallies to 7716 -> pulls back to 7699 at 09:35 (Spot < VWAP ~7705, but +13 pts above Open > +0.10*EM ~7.2p)
    tracker_strict = VwapThetaLiveTracker()
    cfg_strict = VwapThetaConfig(guardrail_mode="STRICT_SNIPER")
    tracker_strict.evaluate_and_step(_snap(2026, 9, 3, 8, 30, 7686.0, vix=15.0), cfg_strict, ks.get_status(), False, True)
    tracker_strict.evaluate_and_step(_snap(2026, 9, 3, 8, 45, 7716.0, vix=15.0), cfg_strict, ks.get_status(), False, True)
    tracker_strict.evaluate_and_step(_snap(2026, 9, 3, 9, 20, 7703.0, vix=15.0), cfg_strict, ks.get_status(), False, True)
    r_s, ev_s, _ = tracker_strict.evaluate_and_step(
        _snap(2026, 9, 3, 9, 35, 7699.0, vix=15.0), cfg_strict, ks.get_status(), False, True
    )
    assert ev_s == []
    assert r_s.tranche_0935.triggered is None
    assert "Blocked by STRICT_SNIPER" in r_s.tranche_0935.state_label

    # Same path under CORE still fires the Bear Call (CORE stays pure)
    tracker_core = VwapThetaLiveTracker()
    cfg_core = VwapThetaConfig(guardrail_mode="CORE")
    tracker_core.evaluate_and_step(_snap(2026, 9, 3, 8, 30, 7686.0, vix=15.0), cfg_core, ks.get_status(), False, True)
    tracker_core.evaluate_and_step(_snap(2026, 9, 3, 8, 45, 7716.0, vix=15.0), cfg_core, ks.get_status(), False, True)
    tracker_core.evaluate_and_step(_snap(2026, 9, 3, 9, 20, 7703.0, vix=15.0), cfg_core, ks.get_status(), False, True)
    _, ev_c, _ = tracker_core.evaluate_and_step(
        _snap(2026, 9, 3, 9, 35, 7699.0, vix=15.0), cfg_core, ks.get_status(), False, True
    )
    assert len(ev_c) == 1
    assert ev_c[0].strategy == "BEAR_CALL_SPREAD"


def test_strict_sniper_v2_gates_g1_through_g6():
    # Base healthy T1_0935 Bull Put on a normal non-ME, non-NFP, non-half-day session (2026-07-15)
    base_kwargs = dict(
        tranche="T1_0935",
        right="P",
        mode="STRICT_SNIPER",
        spot=6866.0,
        vwap=6850.0,
        open_0830=6865.0,
        dvix_open=-0.50,
        vw_slope15=1.50,
        mom15=5.0,
        em_pts=80.0,
        session_date="2026-07-15",
        delta_tier=15,
        mom5=1.0,
        prev_close=6860.0,
        prev_vix_close=18.5,
        vix_0830=18.5,
        vix_cur=18.0,
        straddle_vs_vix_em=0.50,
        short_strike=6825.0,
        t1_stressed=False,
    )
    ok_base, _ = check_vwap_theta_guardrails(**base_kwargs)
    assert ok_base is True

    # G1: Gap-Shock Underpriced Gamma Bull Put (Gap < -30% EM, VIX Gap >= +1.50, Strad/RemEM < 0.42)
    ok_g1, gates_g1 = check_vwap_theta_guardrails(
        **{**base_kwargs, "prev_close": 6940.0, "prev_vix_close": 16.0, "vix_0830": 20.0, "straddle_vs_vix_em": 0.40}
    )
    assert ok_g1 is False
    assert any(g.key == "t1_gap_shock_gamma" and not g.passed for g in gates_g1)

    # G2: 13:00 Afternoon VWAP Air-Pocket (VIX >= 17 & (VWAP - KS)/EM < 0.10 for 15Δ, < 0.14 for 12Δ)
    t2_kwargs = {
        **base_kwargs,
        "tranche": "T2_1300",
        "spot": 6831.0,
        "vwap": 6813.0,
        "open_0830": 6797.0,
        "vix_cur": 22.0,
        "em_pts": 95.0,
        "short_strike": 6805.0,  # VWAP-KS = 8.0p = 8.4% EM < 10%
    }
    ok_g2, gates_g2 = check_vwap_theta_guardrails(**t2_kwargs)
    assert ok_g2 is False
    assert any(g.key == "t2_vwap_air_pocket" and not g.passed for g in gates_g2)

    # G2 for 12Δ requires >= 14% EM cushion (12% EM passes 15Δ, fails 12Δ)
    ok_g2_15d, _ = check_vwap_theta_guardrails(**{**t2_kwargs, "short_strike": 6801.5, "delta_tier": 15})
    ok_g2_12d, _ = check_vwap_theta_guardrails(**{**t2_kwargs, "short_strike": 6801.5, "delta_tier": 12})
    assert ok_g2_15d is True
    assert ok_g2_12d is False

    # G3: 09:35 Bull Put Short Strike > 08:30 Open + 5m Rollover <= -2.0p
    ok_g3, gates_g3 = check_vwap_theta_guardrails(
        **{**base_kwargs, "open_0830": 6820.0, "short_strike": 6825.0, "mom5": -3.5}
    )
    assert ok_g3 is False
    assert any(g.key == "t1_bp_open_rollover" and not g.passed for g in gates_g3)

    # G4: Compressed 0DTE Vol-Spring (VIX >= 20 & Straddle/Rem_VIX_EM < 0.30)
    ok_g4, gates_g4 = check_vwap_theta_guardrails(
        **{**base_kwargs, "vix_cur": 21.0, "straddle_vs_vix_em": 0.28}
    )
    assert ok_g4 is False
    assert any(g.key == "t1_vol_spring" and not g.passed for g in gates_g4)

    # G5: Surgical Calendar Hygiene (Half-Day, FOMC 13:00, Month-End 09:35, NFP 09:35)
    ok_hd, _ = check_vwap_theta_guardrails(**{**base_kwargs, "session_date": "2026-11-27"})
    ok_fomc_t2, _ = check_vwap_theta_guardrails(**{**t2_kwargs, "short_strike": 6790.0, "session_date": "2026-03-18"})
    ok_me_t1, _ = check_vwap_theta_guardrails(**{**base_kwargs, "session_date": "2026-04-30"})
    ok_nfp_t1, _ = check_vwap_theta_guardrails(**{**base_kwargs, "session_date": "2026-05-01"})
    assert ok_hd is False
    assert ok_fomc_t2 is False
    assert ok_me_t1 is False
    assert ok_nfp_t1 is False

    # G6: Cross-Tranche T1 -> T2 Stress Circuit Breaker
    ok_g6, gates_g6 = check_vwap_theta_guardrails(
        **{**t2_kwargs, "short_strike": 6790.0, "t1_stressed": True}
    )
    assert ok_g6 is False
    assert any(g.key == "t2_cross_tranche_cb" and not g.passed for g in gates_g6)


def test_thesis_death_stop_fires_in_neg_gex_and_spares_pos_gex(tmp_path: Path):
    def _chain_with_gex(exp: str, spot: float, put_debit: float, neg_gex: bool) -> pl.DataFrame:
        kp = 5970.0
        kl = 5950.0
        # For neg_gex=True: large Put OI at 6000 + smaller Call OI at 6050 -> total Net GEX < 0 & Gamma Flip ~6033 > spot (6005)
        # For neg_gex=False: large Call OI at 6000 & 6050 -> total Net GEX > 0
        p6000_oi = 80000.0 if neg_gex else 100.0
        c6000_oi = 100.0 if neg_gex else 80000.0
        p6050_oi = 100.0
        c6050_oi = 40000.0
        # Ensure short put bid/ask yields exact `put_debit` natural exit cost (as_ - bl = put_debit)
        bl = 1.00
        as_ = round(bl + put_debit, 2)
        bs = max(0.10, round(as_ - 0.15, 2))
        al = round(bl + 0.15, 2)
        return pl.DataFrame(
            {
                "expiration": [exp] * 6,
                "strike": [kp, kl, 6000.0, 6000.0, 6050.0, 6050.0],
                "right": ["P", "P", "P", "C", "P", "C"],
                "bid": [bs, bl, 14.0, 14.0, 50.0, 5.0],
                "ask": [as_, al, 14.5, 14.5, 51.0, 5.5],
                "mid": [(bs + as_) / 2, (bl + al) / 2, 14.25, 14.25, 50.5, 5.25],
                "delta": [-0.15, -0.05, -0.50, 0.50, -0.80, 0.20],
                "gamma": [0.01, 0.005, 0.02, 0.02, 0.02, 0.02],
                "open_interest": [1000.0, 1000.0, p6000_oi, c6000_oi, p6050_oi, c6050_oi],
                "iv": [0.18] * 6,
            }
        )

    def _run_scenario(neg_gex: bool):
        ks = VwapThetaKillSwitchManager(tmp_path / f"vt_td_{neg_gex}.json")
        tracker = VwapThetaLiveTracker()
        cfg = VwapThetaConfig(guardrail_mode="CORE", exit_mode="THESIS_DEATH_STOP")
        exp = "2026-07-22"

        # 08:30 open 6000 -> 09:35 entry at 6005 (Spot > VWAP, credit ~1.50)
        def mk(hh: int, mm: int, sp: float, vx: float, deb: float) -> RawMarketSnapshot:
            dt = datetime(2026, 7, 22, hh, mm, 10, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
            return RawMarketSnapshot(
                ticker="SPX", timestamp=dt, spot=sp, vix=vx, vix1d=vx,
                chain=_chain_with_gex(exp, sp, deb, neg_gex), source="THETADATA"
            )

        tracker.evaluate_and_step(mk(8, 30, 6000.0, 17.0, 1.50), cfg, ks.get_status(), False, True)
        r_ent, ev_ent, _ = tracker.evaluate_and_step(mk(9, 35, 6005.0, 17.0, 1.50), cfg, ks.get_status(), False, True)
        assert len(ev_ent) == 1
        assert r_ent.tranche_0935.triggered is not None

        # Push Spot below VWAP for 65 consecutive 1-minute bars (09:40..10:44) with VIX expanding +1.0
        for offset in range(65):
            tot_m = 9 * 60 + 40 + offset
            hh, mm = tot_m // 60, tot_m % 60
            deb_now = 3.00 if offset < 64 else 7.20  # First enters [6.50, 10.20] danger zone on bar 65!
            r_step, ev_step, _ = tracker.evaluate_and_step(
                mk(hh, mm, 5982.0, 18.0, deb_now), cfg, ks.get_status(), False, True
            )
            if ev_step:
                return r_step, ev_step
        return r_step, []

    r_neg, ev_neg = _run_scenario(neg_gex=True)
    assert len(ev_neg) == 1
    assert ev_neg[0].event_type == "EXIT_STOP_LOSS"
    assert r_neg.tranche_0935.triggered is not None
    assert r_neg.tranche_0935.triggered.exit_reason == "Thesis-Death Stop"

    r_pos, ev_pos = _run_scenario(neg_gex=False)
    assert ev_pos == []
    assert r_pos.tranche_0935.triggered is not None
    assert r_pos.tranche_0935.triggered.settled is False
