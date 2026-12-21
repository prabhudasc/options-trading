from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import polars as pl

from app.bs_math import bs_theta_per_min, time_to_expiry_years
from app.models import BlackoutWindow, GexMetrics, TrackedPosition
from app.quant_engine import evaluate_volatility_regime
from app.strategy import (
    IntradaySignalSnapshot,
    check_circuit_breakers,
    evaluate_mechanical_exit,
    filter_liquid_options,
    format_ticket_alert_copy,
    is_calm_contango_regime,
    is_long_otm_regime_allowed,
    is_panic_volatility,
    is_pos_gex_regime,
    is_sweet_spot_regime,
    select_credit_spread,
    select_long_otm_option,
)

ET = ZoneInfo("America/New_York")


def test_circuit_breaker_blocks_when_vix1d_exceeds_vix() -> None:
    net_gex = 2_000_000_000.0
    vix = 14.0
    vix1d = 15.8  # backwardation -> TREND_VOLATILE
    regime = evaluate_volatility_regime(net_gex, vix, vix1d)
    assert regime == "TREND_VOLATILE"

    # Safe mid-day timestamp (11:30 AM ET)
    ts = datetime(2026, 11, 28, 11, 30, 0, tzinfo=ET).astimezone(timezone.utc)
    cb = check_circuit_breakers(ts, regime, vix, vix1d, net_gex, blackout_windows=[])
    assert cb.active is True
    assert cb.reason is not None
    assert "VIX1D" in cb.reason or "TREND_VOLATILE" in cb.reason


def test_circuit_breaker_opening_volatility_window() -> None:
    # 09:45 AM ET (08:45 AM CST) must be blocked
    ts_blocked = datetime(2026, 11, 28, 9, 45, 0, tzinfo=ET).astimezone(timezone.utc)
    cb_blocked = check_circuit_breakers(
        ts_blocked, "MEAN_REVERSION", vix=14.5, vix1d=12.5, net_gex=1e9, blackout_windows=[]
    )
    assert cb_blocked.active is True
    assert "08:30" in (cb_blocked.reason or "")
    assert "CST" in (cb_blocked.reason or "")

    # 10:00 AM ET must be allowed
    ts_open = datetime(2026, 11, 28, 10, 0, 0, tzinfo=ET).astimezone(timezone.utc)
    cb_open = check_circuit_breakers(
        ts_open, "MEAN_REVERSION", vix=14.5, vix1d=12.5, net_gex=1e9, blackout_windows=[]
    )
    assert cb_open.active is False
    assert cb_open.reason is None


def test_circuit_breaker_macro_blackout_window() -> None:
    windows = [
        BlackoutWindow(
            name="FOMC Rate Decision",
            start="2026-12-16T13:45:00-05:00",
            end="2026-12-16T15:15:00-05:00",
            enabled=True,
        )
    ]
    ts = datetime(2026, 12, 16, 14, 0, 0, tzinfo=ET).astimezone(timezone.utc)
    cb = check_circuit_breakers(
        ts, "MEAN_REVERSION", vix=14.5, vix1d=12.5, net_gex=1e9, blackout_windows=windows
    )
    assert cb.active is True
    assert "FOMC Rate Decision" in (cb.reason or "")


def test_liquidity_filter_rejects_wide_spread_and_zero_bid() -> None:
    chain = pl.DataFrame(
        {
            "expiration": ["2026-11-28"] * 3,
            "strike": [5945.0, 5940.0, 5935.0],
            "right": ["P", "P", "P"],
            "bid": [1.80, 0.00, 1.00],       # 5940 has bid=0 (reject)
            "ask": [2.00, 0.50, 1.40],       # 5935 has (0.40/1.20)=0.333 > 0.15 (reject)
            "mid": [1.90, 0.25, 1.20],       # 5945 has (0.20/1.90)=0.105 <= 0.15 (keep)
            "delta": [-0.12, -0.09, -0.07],
            "gamma": [0.005, 0.004, 0.003],
            "iv": [0.14] * 3,
            "open_interest": [1000.0] * 3,
        }
    )
    filtered = filter_liquid_options(chain, max_spread_ratio=0.15)
    assert filtered.height == 1
    assert filtered.get_column("strike").to_list() == [5945.0]


def test_select_credit_spread_respects_walls_expected_move_and_liquidity() -> None:
    spot = 5985.50
    gex = GexMetrics(
        net_gex=2_450_000_000.0,
        call_wall=6025.0,
        put_wall=5950.0,
        gamma_flip=5965.0,
        expected_move=28.5,  # lower EM = 5957.0, upper EM = 6014.0 -> put ceiling = 5950.0
        profile=[],
    )
    # 5955 put is ABOVE put wall (must be ignored)
    # 5945/5940 bull put spread is strictly below 5950 & liquid -> valid!
    # 6030/6035 bear call spread has illiquid long leg (bid=0) -> must be rejected!
    chain = pl.DataFrame(
        {
            "expiration": ["2026-11-28"] * 6,
            "strike": [5955.0, 5950.0, 5945.0, 5940.0, 6030.0, 6035.0],
            "right": ["P", "P", "P", "P", "C", "C"],
            "bid": [3.00, 2.10, 1.85, 0.90, 1.70, 0.00],
            "ask": [3.20, 2.30, 2.05, 1.00, 1.80, 0.40],
            "mid": [3.10, 2.20, 1.95, 0.95, 1.75, 0.20],
            "delta": [-0.14, -0.13, -0.12, -0.08, 0.13, 0.08],
            "gamma": [0.006] * 6,
            "iv": [0.14] * 6,
            "open_interest": [1500.0] * 6,
        }
    )

    ticket = select_credit_spread(chain, spot=spot, gex=gex, spread_width=5.0)
    assert ticket is not None
    assert ticket.strategy == "BULL_PUT_SPREAD"
    assert ticket.short_strike == 5945.0
    assert ticket.long_strike == 5940.0
    assert ticket.credit == 1.00
    assert ticket.max_risk == 4.00
    assert ticket.take_profit == 0.50
    assert ticket.stop_loss == 2.00
    assert ticket.status == "ACTIONABLE"


def test_mechanical_exit_triggers_50pct_tp_and_2x_sl() -> None:
    position = TrackedPosition(
        id=1,
        ticker="SPX",
        strategy="BULL_PUT_SPREAD",
        expiration="2026-11-28",
        short_strike=5945.0,
        long_strike=5940.0,
        short_delta=-0.12,
        entry_credit=1.00,
        max_risk=4.00,
        take_profit=0.50,
        stop_loss=2.00,
        current_mark=1.00,
        unrealized_pnl=0.0,
        pnl_pct_of_max=0.0,
        status="OPEN",
        opened_at="2026-11-28T15:00:00Z",
    )

    def _chain_for_mids(short_mid: float, long_mid: float) -> pl.DataFrame:
        return pl.DataFrame(
            {
                "expiration": ["2026-11-28", "2026-11-28"],
                "strike": [5945.0, 5940.0],
                "right": ["P", "P"],
                "bid": [short_mid - 0.02, max(0.01, long_mid - 0.02)],
                "ask": [short_mid + 0.02, long_mid + 0.02],
                "mid": [short_mid, long_mid],
                "delta": [-0.12, -0.08],
                "gamma": [0.005, 0.004],
                "iv": [0.14, 0.14],
                "open_interest": [1000.0, 1000.0],
            }
        )

    # Neutral mark = 0.80 -> stay open
    mark, trigger = evaluate_mechanical_exit(position, _chain_for_mids(1.30, 0.50))
    assert mark == 0.80
    assert trigger is None

    # 50% Max Profit hit: spread debit drops to 0.50 (<= take_profit 0.50)
    mark_tp, trigger_tp = evaluate_mechanical_exit(position, _chain_for_mids(0.90, 0.40))
    assert mark_tp == 0.50
    assert trigger_tp == "EXIT_TAKE_PROFIT"

    # 2x Credit Stop-Loss hit: spread debit rises to 2.05 (>= stop_loss 2.00)
    mark_sl, trigger_sl = evaluate_mechanical_exit(position, _chain_for_mids(3.55, 1.50))
    assert mark_sl == 2.05
    assert trigger_sl == "EXIT_STOP_LOSS"


def test_select_long_otm_call_and_put_in_trend_volatile() -> None:
    gex = GexMetrics(
        net_gex=-1_500_000_000.0,
        call_wall=6025.0,
        put_wall=5950.0,
        gamma_flip=5985.0,
        expected_move=30.0,
        profile=[],
    )
    chain = pl.DataFrame(
        {
            "expiration": ["2026-11-28"] * 5,
            "strike": [5970.0, 5975.0, 6005.0, 6010.0, 6015.0],
            "right": ["P", "P", "C", "C", "C"],
            "bid": [4.90, 6.20, 5.10, 3.80, 0.00],  # 6015 has bid=0 (reject)
            "ask": [5.10, 8.00, 5.30, 4.00, 1.20],  # 5975 spread = 1.80/7.10 = 0.25 > 0.15 (reject)
            "mid": [5.00, 7.10, 5.20, 3.90, 0.60],
            "delta": [-0.28, -0.32, 0.28, 0.22, 0.18],
            "gamma": [0.008] * 5,
            "iv": [0.18] * 5,
            "open_interest": [1000.0] * 5,
        }
    )

    # 1. Bullish breakout: spot > gamma_flip AND momentum > 0 -> LONG_CALL (6005 C, 0.28 delta)
    # C6-SL30 defaults: uncapped take_profit (0.0 sentinel) + -30% stop_loss (0.70x)
    call_ticket = select_long_otm_option(chain, spot=5992.0, gex=gex, momentum=4.5)
    assert call_ticket is not None
    assert call_ticket.strategy == "LONG_CALL"
    assert call_ticket.long_strike == 6005.0
    assert call_ticket.credit == 0.0
    assert call_ticket.max_risk == 5.20
    assert call_ticket.take_profit == 0.0
    assert call_ticket.stop_loss == 3.64  # 5.20 * 0.70

    # Alert copy renders uncapped TP & -30% SL cleanly
    _, msg_uncapped, details_uncapped = format_ticket_alert_copy(call_ticket)
    assert "Buy 6005.0 Call" in msg_uncapped
    assert details_uncapped["take_profit"].startswith("Uncapped (Trail @")
    assert details_uncapped["stop_loss"] == "$3.64"

    # Explicit capped TP multiplier (> 1.0) remains supported when requested
    capped_call = select_long_otm_option(
        chain, spot=5992.0, gex=gex, momentum=4.5, take_profit_multiplier=1.50
    )
    assert capped_call is not None
    assert capped_call.take_profit == 7.80  # 5.20 * 1.50

    # 2. Conflicting momentum (spot > gamma_flip but momentum <= 0) -> None
    assert select_long_otm_option(chain, spot=5992.0, gex=gex, momentum=-2.0) is None

    # 3. Bearish breakdown: spot < gamma_flip AND momentum < 0 -> LONG_PUT (5970 P, skips illiquid 5975 P)
    put_ticket = select_long_otm_option(chain, spot=5980.0, gex=gex, momentum=-3.5)
    assert put_ticket is not None
    assert put_ticket.strategy == "LONG_PUT"
    assert put_ticket.long_strike == 5970.0
    assert put_ticket.max_risk == 5.00
    assert put_ticket.take_profit == 0.0
    assert put_ticket.stop_loss == 3.50  # 5.00 * 0.70


def test_mechanical_exit_triggers_for_long_otm_option() -> None:
    position = TrackedPosition(
        id=2,
        ticker="SPX",
        strategy="LONG_CALL",
        expiration="2026-11-28",
        short_strike=6005.0,
        long_strike=6005.0,
        short_delta=0.28,
        entry_credit=5.00,  # entry debit stored in entry_credit
        max_risk=5.00,
        take_profit=0.0,    # C6-SL30 uncapped convexity
        stop_loss=3.50,     # -30%
        current_mark=5.00,
        unrealized_pnl=0.0,
        pnl_pct_of_max=0.0,
        status="OPEN",
        opened_at="2026-11-28T15:00:00Z",
    )

    def _call_chain(mid: float) -> pl.DataFrame:
        return pl.DataFrame(
            {
                "expiration": ["2026-11-28"],
                "strike": [6005.0],
                "right": ["C"],
                "bid": [mid - 0.05],
                "ask": [mid + 0.05],
                "mid": [mid],
                "delta": [0.35],
                "gamma": [0.008],
                "iv": [0.18],
                "open_interest": [1000.0],
            }
        )

    # Hold inside band (and even at +120% when uncapped take_profit == 0.0 -> never caps winner!)
    mark, trigger = evaluate_mechanical_exit(position, _call_chain(6.00))
    assert mark == 6.00 and trigger is None
    mark_big, trigger_big = evaluate_mechanical_exit(position, _call_chain(11.00), peak_mark=11.00)
    assert mark_big == 11.00 and trigger_big is None

    # Explicit capped position (take_profit > 0) still fires EXIT_TAKE_PROFIT cleanly
    capped_pos = position.model_copy(update={"take_profit": 7.50})
    mark_tp, trigger_tp = evaluate_mechanical_exit(capped_pos, _call_chain(7.60))
    assert mark_tp == 7.60 and trigger_tp == "EXIT_TAKE_PROFIT"

    # -30% Stop Loss hit (3.45 <= 3.50)
    mark_sl, trigger_sl = evaluate_mechanical_exit(position, _call_chain(3.45))
    assert mark_sl == 3.45 and trigger_sl == "EXIT_STOP_LOSS"

    # Trailing profit lock NOT armed below +45% (peak 7.10 < 7.25 -> holds pullback to 5.80)
    mark_unarmed, trigger_unarmed = evaluate_mechanical_exit(
        position, _call_chain(5.80), peak_mark=7.10, held_minutes=12.0
    )
    assert mark_unarmed == 5.80 and trigger_unarmed is None

    # Trailing profit lock ARMED at +45% (peak 7.40 >= 7.25 -> floor max(1.20*5=6.00, 0.80*7.40=5.92) = 6.00)
    mark_trail, trigger_trail = evaluate_mechanical_exit(
        position, _call_chain(5.95), peak_mark=7.40, held_minutes=12.0
    )
    assert mark_trail == 5.95 and trigger_trail == "EXIT_TRAILING_STOP"

    # Higher runner peak (10.00 -> 20% pullback stop = 8.00): 8.10 holds, 7.95 triggers
    assert evaluate_mechanical_exit(position, _call_chain(8.10), peak_mark=10.00, held_minutes=18.0)[1] is None
    assert (
        evaluate_mechanical_exit(position, _call_chain(7.95), peak_mark=10.00, held_minutes=18.0)[1]
        == "EXIT_TRAILING_STOP"
    )

    # 30-min underwater time stop (held >= 30 min and mark 4.60 < entry 5.00 triggers)
    mark_time, trigger_time = evaluate_mechanical_exit(
        position, _call_chain(4.60), peak_mark=5.10, held_minutes=30.0
    )
    assert mark_time == 4.60 and trigger_time == "EXIT_TIME_STOP"


def test_bs_theta_per_min_increases_near_expiration() -> None:
    morning = datetime(2026, 11, 24, 10, 0, 0, tzinfo=ET).astimezone(timezone.utc)
    afternoon = datetime(2026, 11, 24, 15, 0, 0, tzinfo=ET).astimezone(timezone.utc)
    exp_dt = morning.astimezone(ET).date()
    t_morning = time_to_expiry_years(int(morning.timestamp()), exp_dt)
    t_afternoon = time_to_expiry_years(int(afternoon.timestamp()), exp_dt)

    theta_am = bs_theta_per_min(7200.0, 7220.0, t_morning, 0.22, "C")
    theta_pm = bs_theta_per_min(7200.0, 7220.0, t_afternoon, 0.22, "C")
    assert theta_am > 0.0
    assert theta_pm > theta_am


def test_high_conviction_greeks_gates_filter_noise() -> None:
    ts_ok = datetime(2026, 11, 24, 11, 0, 0, tzinfo=ET).astimezone(timezone.utc)
    ts_late = datetime(2026, 11, 24, 12, 5, 0, tzinfo=ET).astimezone(timezone.utc)  # Past 12:00 ET (11:00 CST) launch cutoff

    gex = GexMetrics(
        net_gex=-4_000_000_000.0,
        call_wall=7300.0,
        put_wall=7100.0,
        gamma_flip=7250.0,
        expected_move=50.0,
        profile=[],
    )
    chain = pl.DataFrame(
        {
            "expiration": ["2026-11-24"] * 2,
            "strike": [7150.0, 7220.0],
            "right": ["P", "C"],
            "bid": [14.80, 12.80],
            "ask": [15.20, 13.20],
            "mid": [15.00, 13.00],
            "delta": [-0.30, 0.30],
            "gamma": [0.004, 0.004],
            "iv": [0.22, 0.20],
            "open_interest": [2000.0, 2000.0],
        }
    )

    strong_put_ctx = IntradaySignalSnapshot(
        ema9=7185.0,
        ema21=7192.0,
        ema50=7200.0,
        twap=7188.0,  # |7180 - 7188| = 8 pts = 0.16 EM <= 0.25 EM launch window
        atr14=7.0,
        momentum=-11.0,  # -1.57 ATR (ideal sweet spot)
        bar_body=-3.5,
        atm_iv=0.22,
        atm_iv_avg=0.215,
        skew_25d=0.04,
        skew_change=0.005,
        vix1d_change=0.35,
        bar_count=25,
    )

    # 1. Strong aligned LONG_PUT setup passes with populated Conviction Score & reasons
    ticket = select_long_otm_option(
        chain, spot=7180.0, gex=gex, momentum=-11.0, context=strong_put_ctx, timestamp_utc=ts_ok
    )
    assert ticket is not None
    assert ticket.strategy == "LONG_PUT"
    assert ticket.conviction_score is not None and ticket.conviction_score >= 70
    assert len(ticket.signal_reasons) >= 1

    # 2. Entry cutoff >= 12:00 ET (11:00 CST) blocked
    assert (
        select_long_otm_option(
            chain, spot=7180.0, gex=gex, momentum=-11.0, context=strong_put_ctx, timestamp_utc=ts_late
        )
        is None
    )

    # 2b. Extended TWAP chasing (> 0.25 EM from TWAP) blocked
    chased_ctx = replace(strong_put_ctx, twap=7198.0)  # |7180 - 7198| = 18 pts = 0.36 EM > 0.25 EM
    assert (
        select_long_otm_option(
            chain, spot=7180.0, gex=gex, momentum=-11.0, context=chased_ctx, timestamp_utc=ts_ok
        )
        is None
    )

    # 3. Put wall clearance blocked (spot=7105 is only 5 pts above 7100 put wall < 14 pt min_room)
    assert (
        select_long_otm_option(
            chain, spot=7105.0, gex=gex, momentum=-11.0, context=strong_put_ctx, timestamp_utc=ts_ok
        )
        is None
    )

    # 4. Wall breakout allowed (spot=7092 < 7100 put wall) -> passes!
    chain_break = chain.with_columns(pl.Series("strike", [7060.0, 7130.0]))
    break_ctx = IntradaySignalSnapshot(
        ema9=7096.0,
        ema21=7105.0,
        ema50=7115.0,
        twap=7100.0,  # |7092 - 7100| = 8 pts = 0.16 EM <= 0.25 EM
        atr14=7.0,
        momentum=-11.0,
        bar_body=-3.5,
        atm_iv=0.22,
        atm_iv_avg=0.215,
        skew_25d=0.04,
        skew_change=0.005,
        vix1d_change=0.35,
        bar_count=25,
    )
    break_ticket = select_long_otm_option(
        chain_break, spot=7092.0, gex=gex, momentum=-11.0, context=break_ctx, timestamp_utc=ts_ok
    )
    assert break_ticket is not None and "Wall-Break" in break_ticket.signal_reasons

    # 5. Climax exhaustion (> 2.2 ATR) & weak chop (< 1.0 ATR) both rejected
    climax_ctx = replace(strong_put_ctx, momentum=-16.5)  # -2.36 ATR > 2.2 ATR
    chop_ctx = replace(strong_put_ctx, momentum=-3.0)
    assert select_long_otm_option(chain, 7180.0, gex, -16.5, context=climax_ctx, timestamp_utc=ts_ok) is None
    assert select_long_otm_option(chain, 7180.0, gex, -3.0, context=chop_ctx, timestamp_utc=ts_ok) is None

    # 6. ATM IV panic spike (> 1.12x average) rejected
    iv_spike_ctx = replace(strong_put_ctx, atm_iv=0.28, atm_iv_avg=0.21)
    assert select_long_otm_option(chain, 7180.0, gex, -11.0, context=iv_spike_ctx, timestamp_utc=ts_ok) is None

    # 7. High 15-min Theta burn rejected (deep afternoon + extreme IV + tiny option mid; cutoff widened to isolate theta gate)
    theta_trap_chain = chain.with_columns(
        pl.Series("bid", [1.60, 12.80]),
        pl.Series("ask", [1.70, 13.20]),
        pl.Series("mid", [1.65, 13.00]),
        pl.Series("iv", [0.85, 0.20]),
    )
    ts_burn = datetime(2026, 11, 24, 15, 0, 0, tzinfo=ET).astimezone(timezone.utc)
    assert (
        select_long_otm_option(
            theta_trap_chain,
            spot=7180.0,
            gex=gex,
            momentum=-11.0,
            context=strong_put_ctx,
            timestamp_utc=ts_burn,
            entry_cutoff_et="15:15",
        )
        is None
    )


def test_entry_start_gate_and_adaptive_panic_volatility_mode() -> None:
    ts_early = datetime(2026, 11, 24, 10, 2, 0, tzinfo=ET).astimezone(timezone.utc)
    ts_ok = datetime(2026, 11, 24, 10, 5, 0, tzinfo=ET).astimezone(timezone.utc)

    assert is_panic_volatility(22.0, 18.0) is False
    assert is_panic_volatility(22.0, 22.5) is True
    assert is_panic_volatility(35.0, 30.5) is True
    assert is_calm_contango_regime(22.0, 18.0) is True
    assert is_calm_contango_regime(22.0, 22.5) is False
    assert is_calm_contango_regime(35.0, 30.5) is False
    assert is_sweet_spot_regime(-5_000_000_000.0, 22.0, 18.0) is True
    assert is_sweet_spot_regime(5_000_000_000.0, 22.0, 18.0) is False
    assert is_sweet_spot_regime(-5_000_000_000.0, 34.0, 31.0) is False
    assert is_pos_gex_regime(1_000_000_000.0) is True
    assert is_pos_gex_regime(0.0) is False
    assert is_pos_gex_regime(-1_000_000_000.0) is False

    # Single-source-of-truth Long OTM regime gate checks
    assert is_long_otm_regime_allowed("POS_GEX_ONLY", "MEAN_REVERSION", 2e9, 18.0, 15.0) is True
    assert is_long_otm_regime_allowed("POS_GEX_ONLY", "TREND_VOLATILE", 2e9, 24.0, 26.0) is True
    assert is_long_otm_regime_allowed("POS_GEX_ONLY", "TREND_VOLATILE", -2e9, 18.0, 15.0) is False
    assert is_long_otm_regime_allowed("CALM_CONTANGO_ONLY", "MEAN_REVERSION", 2e9, 18.0, 15.0) is True
    assert is_long_otm_regime_allowed("CALM_CONTANGO_ONLY", "TREND_VOLATILE", 2e9, 24.0, 26.0) is False
    assert is_long_otm_regime_allowed("ALL_REGIMES", "TREND_VOLATILE", -2e9, 34.0, 31.0) is True

    gex = GexMetrics(
        net_gex=-4_000_000_000.0,
        call_wall=7300.0,
        put_wall=7100.0,
        gamma_flip=7250.0,
        expected_move=50.0,
        profile=[],
    )
    chain = pl.DataFrame(
        {
            "expiration": ["2026-11-24"] * 2,
            "strike": [7150.0, 7220.0],
            "right": ["P", "C"],
            "bid": [14.80, 12.80],
            "ask": [15.20, 13.20],
            "mid": [15.00, 13.00],
            "delta": [-0.30, 0.30],
            "gamma": [0.004, 0.004],
            "iv": [0.22, 0.20],
            "open_interest": [2000.0, 2000.0],
        }
    )

    # Strong Score 90+ context
    high_ctx = IntradaySignalSnapshot(
        ema9=7185.0,
        ema21=7192.0,
        ema50=7200.0,
        twap=7188.0,  # 0.16 EM <= 0.25 EM
        atr14=7.0,
        momentum=-11.0,
        bar_body=-3.5,
        atm_iv=0.22,
        atm_iv_avg=0.215,
        skew_25d=0.04,
        skew_change=0.005,
        vix1d_change=0.35,
        bar_count=25,
    )

    # 1. Before 10:05 AM ET -> blocked
    assert (
        select_long_otm_option(
            chain, spot=7180.0, gex=gex, momentum=-11.0, context=high_ctx, timestamp_utc=ts_early, vix=22.0, vix1d=18.0
        )
        is None
    )

    # 2. Score = 75 (fails >= 85 in panic vol, passes >= 70 in calm contango)
    mid_ctx = replace(
        high_ctx,
        ema50=7180.0,  # loses +10 EMA50 stack -> score 75
        momentum=-8.0,  # loses +8 sweet-spot momentum -> inside 1.14 ATR
        skew_change=0.0,
        vix1d_change=0.0,
    )
    calm_tkt = select_long_otm_option(
        chain, spot=7180.0, gex=gex, momentum=-8.0, context=mid_ctx, timestamp_utc=ts_ok, vix=22.0, vix1d=18.0
    )
    assert calm_tkt is not None and calm_tkt.panic_mode is False
    assert calm_tkt.take_profit == 0.0
    assert calm_tkt.stop_loss == round(15.0 * 0.70, 2)

    assert (
        select_long_otm_option(
            chain, spot=7180.0, gex=gex, momentum=-8.0, context=mid_ctx, timestamp_utc=ts_ok, vix=34.0, vix1d=31.0
        )
        is None
    )

    # 3. High conviction (>= 85) in panic vol passes with PANIC-VOL tag and uniform C6-SL30 -30% SL
    panic_tkt = select_long_otm_option(
        chain, spot=7180.0, gex=gex, momentum=-11.0, context=high_ctx, timestamp_utc=ts_ok, vix=34.0, vix1d=31.0
    )
    assert panic_tkt is not None
    assert panic_tkt.panic_mode is True
    assert "PANIC-VOL" in panic_tkt.signal_reasons
    assert panic_tkt.stop_loss == round(15.0 * 0.70, 2)

    # Explicit panic_stop_loss_multiplier override still honored when configured
    panic_wide = select_long_otm_option(
        chain,
        spot=7180.0,
        gex=gex,
        momentum=-11.0,
        context=high_ctx,
        timestamp_utc=ts_ok,
        vix=34.0,
        vix1d=31.0,
        panic_stop_loss_multiplier=0.55,
    )
    assert panic_wide is not None and panic_wide.stop_loss == round(15.0 * 0.55, 2)


def test_tier1_fair_scoring_and_neg_gex_call_ema50_guard() -> None:
    ts_ok = datetime(2026, 11, 24, 11, 0, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = pl.DataFrame(
        {
            "expiration": ["2026-11-24"] * 2,
            "strike": [7150.0, 7220.0],
            "right": ["P", "C"],
            "bid": [12.80, 12.80],
            "ask": [13.20, 13.20],
            "mid": [13.00, 13.00],
            "delta": [-0.30, 0.30],
            "gamma": [0.004, 0.004],
            "iv": [0.22, 0.18],
            "open_interest": [2000.0, 2000.0],
        }
    )
    neg_gex = GexMetrics(
        net_gex=-3_000_000_000.0,
        call_wall=7300.0,
        put_wall=7100.0,
        gamma_flip=7180.0,
        expected_move=50.0,
        profile=[],
    )
    pos_gex = neg_gex.model_copy(update={"net_gex": 3_000_000_000.0})

    # Strong bullish Call impulse with realistic positive SPX 25Δ skew (+4%) flattening
    call_ctx = IntradaySignalSnapshot(
        ema9=7195.0,
        ema21=7190.0,
        ema50=7180.0,
        twap=7192.0,  # |7200 - 7192| = 8 pts = 0.16 EM <= 0.25 EM
        atr14=7.0,
        momentum=11.0,
        bar_body=3.5,
        atm_iv=0.19,
        atm_iv_avg=0.20,
        skew_25d=0.04,
        skew_change=-0.006,
        vix1d_change=-0.25,
        bar_count=25,
        skew_avg=0.045,
    )

    # 1. Negative GEX LONG_CALL blocked when ema21 <= ema50 (dead-cat bounce guard)
    weak_trend_call = replace(call_ctx, ema50=7195.0)
    assert (
        select_long_otm_option(
            chain, spot=7200.0, gex=neg_gex, momentum=11.0, context=weak_trend_call, timestamp_utc=ts_ok, vix=20.0, vix1d=17.0
        )
        is None
    )

    # 2. Negative GEX LONG_CALL allowed once ema21 > ema50
    tkt_neg = select_long_otm_option(
        chain, spot=7200.0, gex=neg_gex, momentum=11.0, context=call_ctx, timestamp_utc=ts_ok, vix=20.0, vix1d=17.0
    )
    assert tkt_neg is not None and tkt_neg.strategy == "LONG_CALL"

    # 3. Positive GEX + Calm Contango LONG_CALL receives fair Calm Contango + Skew-flattening score (>= 70)
    tkt_pos = select_long_otm_option(
        chain, spot=7200.0, gex=pos_gex, momentum=11.0, context=call_ctx, timestamp_utc=ts_ok, vix=20.0, vix1d=17.0
    )
    assert tkt_pos is not None
    assert tkt_pos.strategy == "LONG_CALL"
    assert tkt_pos.conviction_score == tkt_neg.conviction_score

    # Without skew flattening (skew_change >= 0 and skew_25d > skew_avg), Call loses the +8 Skew bonus
    no_flatten_ctx = replace(call_ctx, skew_change=0.002, skew_avg=0.030)
    tkt_no_flat = select_long_otm_option(
        chain, spot=7200.0, gex=pos_gex, momentum=11.0, context=no_flatten_ctx, timestamp_utc=ts_ok, vix=20.0, vix1d=17.0
    )
    assert tkt_no_flat is not None
    assert (tkt_pos.conviction_score or 0) - (tkt_no_flat.conviction_score or 0) == 8


def test_iron_condor_selection_settlement_parsing_and_fomc() -> None:
    from app.strategy import (
        compute_iron_condor_settlement,
        format_iron_condor_alert_copy,
        is_fomc_decision_date,
        parse_iron_condor_strikes,
        select_iron_condor,
    )

    assert is_fomc_decision_date("2026-01-28") is True
    assert is_fomc_decision_date("2026-03-18") is True
    assert is_fomc_decision_date("2026-02-10") is False

    # Construct 0DTE SPX chain with 10-wide wings around spot=6900
    chain = pl.DataFrame(
        {
            "expiration": ["2026-02-10"] * 6,
            "strike": [6850.0, 6860.0, 6870.0, 6930.0, 6940.0, 6950.0],
            "right": ["P", "P", "P", "C", "C", "C"],
            "bid": [0.75, 1.45, 2.50, 2.20, 1.30, 0.65],
            "ask": [0.85, 1.55, 2.60, 2.30, 1.40, 0.75],
            "mid": [0.80, 1.50, 2.55, 2.25, 1.35, 0.70],
            "delta": [-0.08, -0.125, -0.22, 0.21, 0.125, 0.07],
            "gamma": [0.002] * 6,
            "iv": [0.16] * 6,
            "open_interest": [2000.0] * 6,
        }
    )

    setup = select_iron_condor(
        chain=chain,
        spot=6900.0,
        ticker="SPX",
        tranche="MORNING",
        wing_width=10.0,
        delta_min=0.10,
        delta_max=0.15,
        min_side_credit=0.25,
        entry_label="09:45",
    )
    assert setup is not None
    assert setup.put_short_strike == 6860.0
    assert setup.put_long_strike == 6850.0
    assert setup.call_short_strike == 6940.0
    assert setup.call_long_strike == 6950.0
    assert setup.contract == "SPX 6860/6850P · 6940/6950C"
    # Put mid credit = 1.50 - 0.80 = 0.70; Call mid credit = 1.35 - 0.70 = 0.65 -> Total 1.35
    assert setup.total_credit_mid == 1.35
    # Quarter-spread slippage across 4 legs (each spread=0.10 -> 0.025*4 = 0.10) -> Limit credit = 1.25
    assert setup.total_credit_limit == 1.25
    assert setup.max_risk == 8.65

    parsed = parse_iron_condor_strikes(setup.contract)
    assert parsed == (6860.0, 6850.0, 6940.0, 6950.0)

    # Settlement payout checks
    assert compute_iron_condor_settlement(*parsed, 6900.0) == 0.0  # Full win
    assert compute_iron_condor_settlement(*parsed, 6857.0) == 3.0  # Partial put breach
    assert compute_iron_condor_settlement(*parsed, 6800.0) == 10.0  # Max put loss capped at wing width
    assert compute_iron_condor_settlement(*parsed, 6945.5) == 5.5  # Partial call breach
    assert compute_iron_condor_settlement(*parsed, 7000.0) == 10.0  # Max call loss capped at wing width

    title, msg, details = format_iron_condor_alert_copy(setup)
    assert "Iron Condor" in title
    assert "6860/6850P" in msg
    assert details["credit_mid"] == "$1.35"


def test_pack_l_balanced_level_conquest_and_two_stage_trail() -> None:
    ts_ok = datetime(2026, 11, 24, 10, 15, 0, tzinfo=ET).astimezone(timezone.utc)
    gex = GexMetrics(
        net_gex=2_000_000_000.0,
        call_wall=7050.0,
        put_wall=6950.0,
        gamma_flip=7000.0,
        expected_move=35.0,
        profile=[],
    )
    # High-convexity 30d call: gamma * spot^2 / mid = 0.008 * 7020^2 / 6.00 = 65,707 >= 45,000
    chain = pl.DataFrame(
        {
            "expiration": ["2026-11-24"] * 2,
            "strike": [7035.0, 6995.0],
            "right": ["C", "P"],
            "bid": [5.90, 5.90],
            "ask": [6.10, 6.10],
            "mid": [6.00, 6.00],
            "delta": [0.30, -0.30],
            "gamma": [0.008, 0.008],
            "iv": [0.16, 0.16],
            "open_interest": [2000.0, 2000.0],
        }
    )

    base_ctx = IntradaySignalSnapshot(
        ema9=7015.0,
        ema21=7010.0,
        ema50=7005.0,
        twap=7012.0,  # |7020 - 7012| = 8 <= 0.35 * 35 = 12.25 (coiled!)
        atr14=4.5,
        momentum=6.0,
        bar_body=3.5,
        atm_iv=0.16,
        atm_iv_avg=0.16,
        skew_25d=0.03,
        skew_change=-0.002,
        vix1d_change=-0.2,
        bar_count=35,
        bar_high=7020.5,
        bar_low=7016.5,  # close=7020 -> close_str = 3.5 / 4.0 = 0.875 >= 0.70
        prev_session_high=7018.0,
        prev_session_low=6998.0,
        or30_high=7018.0,
        or30_low=6998.0,
        ker15=0.52,
    )

    # 1. Coiled ORB30 + Pre-Bar Session HOD conquered on completed 1m close -> ACTIONABLE
    tkt = select_long_otm_option(
        chain,
        spot=7020.0,
        gex=gex,
        momentum=6.0,
        stop_loss_multiplier=0.52,
        max_twap_em_ratio=0.35,
        entry_start_et="10:00",
        context=base_ctx,
        timestamp_utc=ts_ok,
        vix=17.0,
        vix1d=14.5,
        require_level_conquest=True,
        prev_day_high=7040.0,
        prev_day_low=6960.0,
    )
    assert tkt is not None
    assert tkt.strategy == "LONG_CALL"
    assert tkt.stop_loss == round(6.00 * 0.52, 2)
    assert any("Coiled-ORB30" in r for r in tkt.signal_reasons)

    # 2. Prior-Day High (PDH) conquered -> tagged Pack L · PDH even if > 0.35 EM from TWAP
    tkt_pdh = select_long_otm_option(
        chain,
        spot=7020.0,
        gex=gex,
        momentum=6.0,
        stop_loss_multiplier=0.52,
        max_twap_em_ratio=0.35,
        entry_start_et="10:00",
        context=replace(base_ctx, twap=7000.0),
        timestamp_utc=ts_ok,
        vix=17.0,
        vix1d=14.5,
        require_level_conquest=True,
        prev_day_high=7019.0,
        prev_day_low=6960.0,
    )
    assert tkt_pdh is not None and any("PDH" in r for r in tkt_pdh.signal_reasons)

    # 3. Mid-range chop (NOT conquering prev_session_high) -> BLOCKED
    assert (
        select_long_otm_option(
            chain,
            spot=7020.0,
            gex=gex,
            momentum=6.0,
            context=replace(base_ctx, prev_session_high=7022.0),
            timestamp_utc=ts_ok,
            vix=17.0,
            vix1d=14.5,
            require_level_conquest=True,
        )
        is None
    )

    # 4. Upper rejection wick (close_str < 0.70) -> BLOCKED
    assert (
        select_long_otm_option(
            chain,
            spot=7020.0,
            gex=gex,
            momentum=6.0,
            context=replace(base_ctx, bar_high=7025.0, bar_low=7018.0),
            timestamp_utc=ts_ok,
            vix=17.0,
            vix1d=14.5,
            require_level_conquest=True,
        )
        is None
    )

    # 5. Choppy KER15 (< 0.35) -> BLOCKED
    assert (
        select_long_otm_option(
            chain,
            spot=7020.0,
            gex=gex,
            momentum=6.0,
            context=replace(base_ctx, ker15=0.22),
            timestamp_utc=ts_ok,
            vix=17.0,
            vix1d=14.5,
            require_level_conquest=True,
        )
        is None
    )

    # 6. Backwardation (VIX1D >= VIX) -> BLOCKED
    assert (
        select_long_otm_option(
            chain,
            spot=7020.0,
            gex=gex,
            momentum=6.0,
            context=base_ctx,
            timestamp_utc=ts_ok,
            vix=17.0,
            vix1d=18.5,
            require_level_conquest=True,
        )
        is None
    )

    # 7. 2-Stage Wide Profit-Lock exit physics:
    pos = TrackedPosition(
        id=99,
        ticker="SPX",
        strategy="LONG_CALL",
        expiration="2026-11-24",
        short_strike=7035.0,
        long_strike=7035.0,
        short_delta=0.30,
        entry_credit=6.00,
        max_risk=6.00,
        take_profit=0.0,
        stop_loss=3.12,  # -48%
        current_mark=6.00,
        unrealized_pnl=0.0,
        pnl_pct_of_max=0.0,
        status="OPEN",
        opened_at="2026-11-24T15:15:00Z",
    )

    def _c(mid: float) -> pl.DataFrame:
        return chain.filter(pl.col("right") == "C").with_columns(
            pl.lit(mid).alias("mid"), pl.lit(mid - 0.05).alias("bid"), pl.lit(mid + 0.05).alias("ask")
        )

    # Stage-1 armed at peak=8.40 (+40% >= +30%): stop = max(1.10*6=6.60, 0.76*8.40=6.38) = 6.60
    assert (
        evaluate_mechanical_exit(
            pos, _c(6.70), peak_mark=8.40,
            trailing_arm_multiplier=1.30, trailing_floor_multiplier=1.10, trailing_pullback_pct=0.24,
            trailing_stage2_arm_multiplier=1.75, trailing_stage2_pullback_pct=0.20, time_stop_minutes=0,
        )[1]
        is None
    )
    assert (
        evaluate_mechanical_exit(
            pos, _c(6.55), peak_mark=8.40,
            trailing_arm_multiplier=1.30, trailing_floor_multiplier=1.10, trailing_pullback_pct=0.24,
            trailing_stage2_arm_multiplier=1.75, trailing_stage2_pullback_pct=0.20, time_stop_minutes=0,
        )[1]
        == "EXIT_TRAILING_STOP"
    )
    # Stage-2 armed at peak=11.00 (+83% >= +75%): tightens pullback to 20% -> stop = 0.80*11.00 = 8.80
    assert (
        evaluate_mechanical_exit(
            pos, _c(8.85), peak_mark=11.00,
            trailing_arm_multiplier=1.30, trailing_floor_multiplier=1.10, trailing_pullback_pct=0.24,
            trailing_stage2_arm_multiplier=1.75, trailing_stage2_pullback_pct=0.20, time_stop_minutes=0,
        )[1]
        is None
    )
    assert (
        evaluate_mechanical_exit(
            pos, _c(8.75), peak_mark=11.00,
            trailing_arm_multiplier=1.30, trailing_floor_multiplier=1.10, trailing_pullback_pct=0.24,
            trailing_stage2_arm_multiplier=1.75, trailing_stage2_pullback_pct=0.20, time_stop_minutes=0,
        )[1]
        == "EXIT_TRAILING_STOP"
    )

