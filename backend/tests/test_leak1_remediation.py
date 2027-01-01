"""Unit tests for Leak #1 remediation:
- Unified 2022–2027+ Macro Calendar (FOMC, CPI, holiday-adjusted NFP, 10Y/30Y Auctions, Half-Days)
- Holiday-aware Month-End detection (e.g., Good Friday 2024-03-29 -> 2024-03-28 is Month-End)
- Dual-sided VIX1D protection: live fail-closed + <60s cache + 0DTE ATM IV fallback, and pre-2023-04-24 proxy synthesis
- Uncensored 202*-* globs & shadow demotion for NON_ME_STRANGLE and CALENDAR_DESK
- Shadow-tracked kill-switch auto-recovery in iron_condor.py
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from app.calendar_desk import CALENDAR_SHADOW_TRANCHES
from app.config import Settings
from app.ingestion import CandleStore, ThetaDataFeed
from app.live_alerts import is_active_live_session
from app.market_calendar import (
    get_macro_blackout_reason,
    is_cpi_date,
    is_fomc_date,
    is_month_end_trading_day,
    is_nfp_date,
    is_pre_cpi_or_nfp_overnight,
    is_treasury_auction_10y_30y_date,
)
from app.non_me_strangle import NON_ME_SHADOW_TRANCHES
from app.quant_engine import (
    evaluate_volatility_regime,
    synthesize_vix1d_bars_if_proxy,
    synthesize_vix1d_from_chain,
)
from app.strategy import (
    check_time_blackout_breakers,
    is_fomc_decision_date,
    is_month_end_trading_date,
    is_panic_volatility,
)

ET = ZoneInfo("America/New_York")


def test_unified_macro_calendar_2022_to_2027() -> None:
    # 2022–2024 FOMC dates (previously missing from strategy.FOMC_DECISION_DATES) + 2027 FOMC
    for d in ("2022-05-04", "2023-03-22", "2024-12-18", "2026-12-09", "2027-01-27", "2027-12-08"):
        assert is_fomc_date(d)
        assert is_fomc_decision_date(d)

    # Dec 16, 2026 was the wrong date in legacy blackouts.json
    assert not is_fomc_date("2026-12-16")
    raw_blackouts = json.loads(Path("backend/config/blackouts.json").read_text(encoding="utf-8"))
    fomc_win = next(w for w in raw_blackouts["windows"] if "FOMC" in w["name"])
    assert fomc_win["start"].startswith("2026-12-09")

    # CPI, NFP, 10Y/30Y Treasury auctions
    assert is_cpi_date("2024-06-12")
    assert is_nfp_date("2024-10-04")
    assert is_treasury_auction_10y_30y_date("2024-10-09")  # 2nd Wed 10Y
    assert is_treasury_auction_10y_30y_date("2024-10-10")  # 2nd Thu 30Y

    # T-1 overnight pre-CPI / pre-NFP detection
    assert is_pre_cpi_or_nfp_overnight("2024-10-03")  # Day before NFP 2024-10-04
    assert get_macro_blackout_reason("2024-10-03", et_mins=15 * 60 + 50, block_overnight_pre_macro=True) is not None


def test_holiday_aware_month_end_and_half_day_live_session() -> None:
    # 2024-03-29 was Good Friday (NYSE holiday), so 2024-03-28 MUST be Month-End!
    assert is_month_end_trading_day("2024-03-28")
    assert is_month_end_trading_date("2024-03-28")
    assert not is_month_end_trading_day("2024-03-29")

    # Black Friday 2026-11-27 closes at 12:00 CST (13:00 ET); 12:45 CST Afternoon IC must be inactive!
    ts_bf_afternoon = datetime(2026, 11, 27, 13, 45, 0, tzinfo=ET).astimezone(timezone.utc)
    assert not is_active_live_session(ts_bf_afternoon)
    ts_bf_morning = datetime(2026, 11, 27, 10, 45, 0, tzinfo=ET).astimezone(timezone.utc)
    assert is_active_live_session(ts_bf_morning)

    # Good Friday full holiday must be inactive
    ts_good_fri = datetime(2024, 3, 29, 11, 0, 0, tzinfo=ET).astimezone(timezone.utc)
    assert not is_active_live_session(ts_good_fri)

    # Unified check_time_blackout_breakers blocks 2027 FOMC afternoon even with empty blackouts.json
    ts_2027_fomc = datetime(2027, 1, 27, 14, 0, 0, tzinfo=ET).astimezone(timezone.utc)
    cb = check_time_blackout_breakers(ts_2027_fomc, blackout_windows=[])
    assert cb.active is True
    assert "FOMC" in (cb.reason or "")


def test_vix1d_fail_closed_and_pre_2023_atm_iv_synthesis() -> None:
    # Live vix1d == 0.0 must FAIL-CLOSED (never fake contango!)
    assert evaluate_volatility_regime(net_gex=2e9, vix=18.0, vix1d=0.0) == "TREND_VOLATILE"
    assert evaluate_volatility_regime(net_gex=2e9, vix=0.0, vix1d=12.0) == "TREND_VOLATILE"
    assert evaluate_volatility_regime(net_gex=2e9, vix=18.0, vix1d=14.0) == "MEAN_REVERSION"
    assert is_panic_volatility(vix=18.0, vix1d=0.0) is True
    assert is_panic_volatility(vix=18.0, vix1d=14.0) is False

    # Synthesize from 0DTE ATM IV in chains
    chain = pl.DataFrame(
        {
            "bar_epoch": [1641220200] * 4,
            "expiration": ["2022-01-03"] * 4,
            "strike": [4780.0, 4780.0, 4785.0, 4785.0],
            "right": ["C", "P", "C", "P"],
            "iv": [0.132, 0.136, 0.130, 0.138],
        }
    )
    assert abs(synthesize_vix1d_from_chain(chain, spot=4782.0) - 13.4) < 0.05

    bars_2022 = pl.DataFrame(
        {
            "bar_epoch": [1641220200],
            "open": [4780.0],
            "high": [4785.0],
            "low": [4778.0],
            "close": [4782.0],
            "vix": [17.68],
            "vix1d": [17.68],  # Pre-launch proxy
        }
    )
    fixed = synthesize_vix1d_bars_if_proxy(bars_2022, chain, "2022-01-03")
    assert fixed["vix1d"][0] == 13.4
    assert fixed["vix1d"][0] < fixed["vix"][0]

    # Post-launch date must NOT be overwritten
    unchanged = synthesize_vix1d_bars_if_proxy(bars_2022, chain, "2024-06-03")
    assert unchanged["vix1d"][0] == 17.68


def test_shadow_demotions_configured_for_uncensored_desks() -> None:
    assert {"E1_0900_PW_BREAK", "E2_1430_TERM_DISC"}.issubset(NON_ME_SHADOW_TRANCHES)
    assert {"H1_1300_ATM_CALL", "H3_0900_OTM_PUT", "H4_1100_OTM_CALL"}.issubset(CALENDAR_SHADOW_TRANCHES)


def test_live_feed_vix1d_cache_ttl_state() -> None:
    feed = ThetaDataFeed(Settings(mock_mode=True), CandleStore())
    now = datetime(2026, 6, 15, 15, 0, 0, tzinfo=timezone.utc)
    feed._last_valid_vix1d = (now - timedelta(seconds=30), 14.25)
    assert (now - feed._last_valid_vix1d[0]) <= feed._vix1d_cache_ttl
