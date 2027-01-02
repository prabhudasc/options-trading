from __future__ import annotations

import math
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.market_calendar import is_us_half_day

EASTERN_TZ = ZoneInfo("America/New_York")
TRADING_MINS_PER_YEAR = 252.0 * 390.0  # 98,280 US RTH trading minutes/year
MIN_T_YEARS = 1.0 / TRADING_MINS_PER_YEAR  # 1 trading minute floor for 0DTE expiry stability


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def time_to_expiry_years(bar_epoch_utc: int, expiration: date) -> float:
    """Compute remaining time in years from UTC epoch to market close ET (13:00 half-day, 16:00 normal)."""
    close_hour = 13 if is_us_half_day(expiration) else 16
    close_et = datetime(expiration.year, expiration.month, expiration.day, close_hour, 0, 0, tzinfo=EASTERN_TZ)
    close_epoch = int(close_et.timestamp())
    remaining_sec = max(60.0, float(close_epoch - bar_epoch_utc))
    return max(MIN_T_YEARS, remaining_sec / (365.0 * 86400.0))


def bs_price_delta_gamma(
    spot: float,
    strike: float,
    t_years: float,
    sigma: float,
    right: str,
    r: float = 0.045,
) -> tuple[float, float, float]:
    """Deterministic analytic Black-Scholes price, delta, and gamma."""
    if not (
        math.isfinite(spot)
        and math.isfinite(strike)
        and math.isfinite(t_years)
        and math.isfinite(sigma)
        and math.isfinite(r)
    ) or spot <= 0.0 or strike <= 0.0:
        return 0.01, 0.0, 0.0
    t_eff = max(t_years, MIN_T_YEARS)
    vol = max(sigma, 0.02)
    sqrt_t = math.sqrt(t_eff)
    d1 = (math.log(spot / strike) + (r + 0.5 * vol * vol) * t_eff) / (vol * sqrt_t)
    d2 = d1 - vol * sqrt_t
    disc = math.exp(-r * t_eff)

    if right.upper().startswith("C"):
        price = max(0.01, spot * norm_cdf(d1) - strike * disc * norm_cdf(d2))
        delta = norm_cdf(d1)
    else:
        price = max(0.01, strike * disc * norm_cdf(-d2) - spot * norm_cdf(-d1))
        delta = norm_cdf(d1) - 1.0

    gamma = norm_pdf(d1) / (spot * vol * sqrt_t)
    return price, delta, gamma


def bs_gamma_from_iv(
    spot: float,
    strike: float,
    t_years: float,
    sigma: float,
    r: float = 0.045,
) -> float:
    """Compute exact Black-Scholes gamma from spot, strike, time-to-expiry, and implied vol."""
    if not (
        math.isfinite(spot)
        and math.isfinite(strike)
        and math.isfinite(t_years)
        and math.isfinite(sigma)
        and math.isfinite(r)
    ) or spot <= 0.0 or strike <= 0.0 or sigma <= 0.0:
        return 0.0
    t_eff = max(t_years, MIN_T_YEARS)
    vol = max(sigma, 0.02)
    sqrt_t = math.sqrt(t_eff)
    d1 = (math.log(spot / strike) + (r + 0.5 * vol * vol) * t_eff) / (vol * sqrt_t)
    return norm_pdf(d1) / (spot * vol * sqrt_t)


def bs_implied_vol_and_greeks(
    mid_price: float,
    spot: float,
    strike: float,
    t_years: float,
    right: str,
    r: float = 0.045,
) -> tuple[float, float, float]:
    """Invert implied volatility via deterministic bisection and return (iv, delta, gamma)."""
    if not (
        math.isfinite(mid_price)
        and math.isfinite(spot)
        and math.isfinite(strike)
        and math.isfinite(t_years)
        and math.isfinite(r)
    ) or spot <= 0.0 or strike <= 0.0 or mid_price <= 0.0:
        return 0.15, 0.0, 0.0

    t_eff = max(t_years, MIN_T_YEARS)
    disc = math.exp(-r * t_eff)
    is_call = right.upper().startswith("C")
    intrinsic = max(0.0, spot - strike * disc) if is_call else max(0.0, strike * disc - spot)

    if mid_price <= intrinsic + 1e-4:
        # Deep ITM/expired with negligible time value
        _, delta, gamma = bs_price_delta_gamma(spot, strike, t_eff, 0.05, right, r=r)
        return 0.05, delta, gamma

    lo, hi = 0.02, 3.0
    for _ in range(28):
        mid_vol = 0.5 * (lo + hi)
        theo, _, _ = bs_price_delta_gamma(spot, strike, t_eff, mid_vol, right, r=r)
        if theo < mid_price:
            lo = mid_vol
        else:
            hi = mid_vol

    iv = 0.5 * (lo + hi)
    _, delta, gamma = bs_price_delta_gamma(spot, strike, t_eff, iv, right, r=r)
    return iv, delta, gamma


def bs_theta_per_min(
    spot: float,
    strike: float,
    t_years: float,
    sigma: float,
    right: str = "C",
    r: float = 0.045,
) -> float:
    """Compute positive Black-Scholes time decay per RTH trading minute ($/option/min).

    Converts intraday calendar-year `t_years` into RTH trading-time years without inflating
    multi-day overnight/weekend periods beyond actual trading-day fractions.
    """
    if not (
        math.isfinite(spot)
        and math.isfinite(strike)
        and math.isfinite(t_years)
        and math.isfinite(sigma)
        and math.isfinite(r)
    ) or spot <= 0.0 or strike <= 0.0 or sigma <= 0.0:
        return 0.0
    intraday_cal_cap = 390.0 / (365.0 * 24.0 * 60.0)
    cal_to_rth = (365.0 * 24.0 * 60.0) / TRADING_MINS_PER_YEAR
    if t_years <= intraday_cal_cap:
        t_eff = max(t_years * cal_to_rth, MIN_T_YEARS)
    else:
        # Beyond one RTH session, calendar years already approximate trading years (~252/365)
        t_eff = max(t_years, MIN_T_YEARS)
    vol = max(sigma, 0.02)
    sqrt_t = math.sqrt(t_eff)
    d1 = (math.log(spot / strike) + (r + 0.5 * vol * vol) * t_eff) / (vol * sqrt_t)
    d2 = d1 - vol * sqrt_t
    disc = math.exp(-r * t_eff)

    decay_term = -(spot * norm_pdf(d1) * vol) / (2.0 * sqrt_t)
    if right.upper().startswith("C"):
        theta_annual = decay_term - r * strike * disc * norm_cdf(d2)
    else:
        theta_annual = decay_term + r * strike * disc * norm_cdf(-d2)

    return abs(min(0.0, theta_annual)) / TRADING_MINS_PER_YEAR


def bs_vega(
    spot: float,
    strike: float,
    t_years: float,
    sigma: float,
    r: float = 0.045,
) -> float:
    """Compute Black-Scholes vega ($ price change per +1.0% implied volatility)."""
    if not (
        math.isfinite(spot)
        and math.isfinite(strike)
        and math.isfinite(t_years)
        and math.isfinite(sigma)
        and math.isfinite(r)
    ) or spot <= 0.0 or strike <= 0.0 or sigma <= 0.0:
        return 0.0
    t_eff = max(t_years, MIN_T_YEARS)
    vol = max(sigma, 0.02)
    sqrt_t = math.sqrt(t_eff)
    d1 = (math.log(spot / strike) + (r + 0.5 * vol * vol) * t_eff) / (vol * sqrt_t)
    return (spot * norm_pdf(d1) * sqrt_t) / 100.0
