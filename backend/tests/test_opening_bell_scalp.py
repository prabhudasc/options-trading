from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from app.alerts import (
    FIVE_K_GMAIL_SOURCE_TAGS,
    LIVE_GMAIL_SOURCE_TAGS,
    THREE_K_GMAIL_SOURCE_TAGS,
)
from app.consolidated_alerts import normalize_opening_bell_scalp_alert
from app.consolidated_replay import ALL_CONSOLIDATED_STRATEGIES, STRATEGY_DISPLAY_META
from app.models import OpeningBellScalpConfig, RawMarketSnapshot
from app.opening_bell_scalp import (
    SPX_FEE_RT,
    XSP_FEE_RT,
    OpeningBellScalpKillSwitchManager,
    OpeningBellScalpLiveTracker,
    _build_bracket_prices,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")


def _make_chain(
    exp: str,
    spot: float,
    call_bid: float = 10.20,
    call_ask: float = 10.40,
    put_bid: float = 10.10,
    put_ask: float = 10.30,
    put_wall_strike: float = 5975.0,
    held_strike: float | None = None,
) -> pl.DataFrame:
    k = held_strike if held_strike is not None else round(spot / 5.0) * 5.0
    return pl.DataFrame(
        {
            "expiration": [exp] * 4,
            "strike": [k, k, put_wall_strike, k + 25.0],
            "right": ["C", "P", "P", "C"],
            "bid": [call_bid, put_bid, 3.00, 2.00],
            "ask": [call_ask, put_ask, 3.10, 2.10],
            "mid": [
                round((call_bid + call_ask) / 2, 2),
                round((put_bid + put_ask) / 2, 2),
                3.05,
                2.05,
            ],
            "delta": [0.50, -0.50, -0.20, 0.20],
            "gamma": [0.02, 0.02, 0.08, 0.06],
            "open_interest": [1200.0, 1200.0, 18000.0, 15000.0],
            "iv": [0.17, 0.17, 0.19, 0.16],
        }
    )


def _snap(y: int, m: int, d: int, hh: int, mm: int, spot: float, vix: float = 18.2, **chain_kw) -> RawMarketSnapshot:
    dt = datetime(y, m, d, hh, mm, 5, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    exp = f"{y:04d}-{m:02d}-{d:02d}"
    return RawMarketSnapshot(
        ticker="SPX",
        timestamp=dt,
        spot=spot,
        vix=vix,
        vix1d=vix,
        chain=_make_chain(exp, spot, **chain_kw),
        source="THETADATA",
    )


def test_opening_bell_scalp_consolidated_routing_and_strict_3k_5k_exclusion():
    assert "OPENING_BELL_SCALP" in LIVE_GMAIL_SOURCE_TAGS
    assert "OPENING_BELL_SCALP" in ALL_CONSOLIDATED_STRATEGIES
    assert "OPENING_BELL_SCALP" in STRATEGY_DISPLAY_META
    assert "OPENING_BELL_SCALP" not in THREE_K_GMAIL_SOURCE_TAGS
    assert "OPENING_BELL_SCALP" not in FIVE_K_GMAIL_SOURCE_TAGS


def test_spx_vs_xsp_bracket_scaling_and_fees():
    spx_b = _build_bracket_prices("OPTION_A", "SPX", 6000.0, "C", 10.00, 8 * 60 + 35)
    xsp_b = _build_bracket_prices("OPTION_A", "XSP", 600.0, "C", 10.00, 8 * 60 + 35)

    assert spx_b.entry_ask == 10.00
    assert spx_b.entry_outlay_usd == 1000.00
    assert spx_b.tp_price == 13.50
    assert spx_b.sl_price == 7.50
    assert spx_b.hard_flat_cst == "08:50 CST"

    # XSP scales 1/10th + $0.01 spread cushion and uses realistic $1.30 RT fee
    assert xsp_b.entry_ask == 1.01
    assert xsp_b.entry_outlay_usd == 101.00
    assert SPX_FEE_RT == 2.60
    assert XSP_FEE_RT == 1.30


def test_pdh_velocity_call_entry_and_pro_trail_exit_lifecycle(tmp_path: Path):
    tracker = OpeningBellScalpLiveTracker()
    ks = OpeningBellScalpKillSwitchManager(tmp_path / "obs_ks.json")
    cfg = OpeningBellScalpConfig(active_bracket="OPTION_B", delta_tier=50, instrument="SPX")
    pdh, pdl = 6005.0, 5960.0

    # 08:30 CST lockout bar: 6000 -> 6002
    r0, e0 = tracker.evaluate_and_step(_snap(2026, 6, 10, 8, 30, 6000.0), pdh, pdl, cfg, ks.get_status(), True)
    tracker.evaluate_and_step(_snap(2026, 6, 10, 8, 30, 6002.0), pdh, pdl, cfg, ks.get_status(), True)
    assert r0.state == "WAITING_WINDOW"
    assert e0 == []

    # 08:31 CST lockout bar: 6002.5 -> 6004.5 (still <= PDH 6005.0)
    tracker.evaluate_and_step(_snap(2026, 6, 10, 8, 31, 6002.5), pdh, pdl, cfg, ks.get_status(), True)
    tracker.evaluate_and_step(_snap(2026, 6, 10, 8, 31, 6004.5), pdh, pdl, cfg, ks.get_status(), True)

    # 08:32 CST bar sweeps cleanly above PDH: 6004.6 -> 6008.0
    tracker.evaluate_and_step(_snap(2026, 6, 10, 8, 32, 6004.6), pdh, pdl, cfg, ks.get_status(), True)
    tracker.evaluate_and_step(_snap(2026, 6, 10, 8, 32, 6008.0), pdh, pdl, cfg, ks.get_status(), True)

    # 08:33 CST evaluates completed 08:31 (<= PDH) -> 08:32 (> PDH) impulse with high KER -> fires NEW_TICKET!
    r_ent, e_ent = tracker.evaluate_and_step(
        _snap(2026, 6, 10, 8, 33, 6008.5, call_bid=10.20, call_ask=10.40),
        pdh,
        pdl,
        cfg,
        ks.get_status(),
        allow_auto_fire=True,
    )
    assert r_ent.state == "TRIGGERED"
    assert len(e_ent) == 1
    assert e_ent[0].event_type == "NEW_TICKET"
    assert e_ent[0].strategy == "LONG_CALL"
    assert e_ent[0].details.get("source_tag") == "OPENING_BELL_SCALP"
    assert r_ent.active_ticket is not None

    norm_entry = normalize_opening_bell_scalp_alert(r_ent.active_ticket)
    assert norm_entry.strategy_id == "OPENING_BELL_SCALP"
    assert norm_entry.direction == "BULLISH"
    assert norm_entry.status == "ACTIVE"

    # 08:36 CST option bid on 6010C hits +50% Option B target ($10.40 * 1.50 = $15.60) -> fires EXIT_TAKE_PROFIT!
    r_ex, e_ex = tracker.evaluate_and_step(
        _snap(2026, 6, 10, 8, 36, 6019.0, call_bid=15.80, call_ask=16.00, held_strike=6010.0),
        pdh,
        pdl,
        cfg,
        ks.get_status(),
        allow_auto_fire=True,
    )
    assert r_ex.state == "CLOSED"
    assert len(e_ex) == 1
    assert e_ex[0].event_type == "EXIT_TAKE_PROFIT"
    assert e_ex[0].details.get("source_tag") == "OPENING_BELL_SCALP"
    assert r_ex.active_ticket is not None
    assert r_ex.active_ticket.exit_reason == "TAKE_PROFIT"
    assert r_ex.active_ticket.spx_net_pnl > 500.0
    assert normalize_opening_bell_scalp_alert(r_ex.active_ticket).status == "CLOSED"


def test_pdl_coiled_put_entry_and_hard_0859_flat(tmp_path: Path):
    tracker = OpeningBellScalpLiveTracker()
    ks = OpeningBellScalpKillSwitchManager(tmp_path / "obs_ks2.json")
    cfg = OpeningBellScalpConfig(active_bracket="OPTION_A", delta_tier=50, instrument="XSP")
    pdh, pdl = 6040.0, 5997.0

    # Coiled open at 6000, Put Wall down at 5975 (20 pts of air pocket below 5995)
    tracker.evaluate_and_step(_snap(2026, 6, 11, 8, 44, 6000.0), pdh, pdl, cfg, ks.get_status(), True)
    tracker.evaluate_and_step(_snap(2026, 6, 11, 8, 45, 5999.0), pdh, pdl, cfg, ks.get_status(), True)
    tracker.evaluate_and_step(_snap(2026, 6, 11, 8, 45, 5998.0), pdh, pdl, cfg, ks.get_status(), True)
    tracker.evaluate_and_step(_snap(2026, 6, 11, 8, 46, 5997.5), pdh, pdl, cfg, ks.get_status(), True)
    tracker.evaluate_and_step(_snap(2026, 6, 11, 8, 46, 5995.0), pdh, pdl, cfg, ks.get_status(), True)

    # 08:47 CST triggers Long Put (deadline min(08:59, 08:47+15=09:02) -> capped at 08:59 CST!)
    r_ent, e_ent = tracker.evaluate_and_step(
        _snap(2026, 6, 11, 8, 47, 5994.8, put_bid=10.10, put_ask=10.30, put_wall_strike=5975.0),
        pdh,
        pdl,
        cfg,
        ks.get_status(),
        allow_auto_fire=True,
    )
    assert r_ent.state == "TRIGGERED"
    assert len(e_ent) == 1
    assert e_ent[0].event_type == "NEW_TICKET"
    assert e_ent[0].strategy == "LONG_PUT"
    assert r_ent.active_ticket is not None
    assert r_ent.active_ticket.deadline_cst == "08:59 CST"

    # At 08:59 CST (before 15m elapsed, because 08:59 hard pre-ISM spread-cliff cutoff wins!), forces EXIT_TIME_STOP
    r_flat, e_flat = tracker.evaluate_and_step(
        _snap(2026, 6, 11, 8, 59, 5993.0, put_bid=11.20, put_ask=11.40, put_wall_strike=5975.0),
        pdh,
        pdl,
        cfg,
        ks.get_status(),
        allow_auto_fire=True,
    )
    assert r_flat.state == "CLOSED"
    assert len(e_flat) == 1
    assert e_flat[0].event_type == "EXIT_TIME_STOP"
    assert r_flat.active_ticket is not None
    assert r_flat.active_ticket.exit_reason == "TIME_0859"
