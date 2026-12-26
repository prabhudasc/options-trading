"""Centralized US Stock Market (NYSE / CBOE SPX) Trading Calendar & Hours Guard.

Covers:
  - Weekends (Saturday / Sunday)
  - All official NYSE/CBOE full-day holidays (algorithmic for any year, including
    observed Monday/Friday shifts): New Year's Day, MLK Day, Presidents' Day,
    Good Friday, Memorial Day, Juneteenth, Independence Day, Labor Day,
    Thanksgiving Day, Christmas Day.
  - Known unscheduled / ad-hoc NYSE closures (e.g. 2025-01-09 National Day of Mourning).
  - Official NYSE 12:00 CST (1:00 PM ET) Early-Close half-days (July 3, Day After
    Thanksgiving / Black Friday, Christmas Eve).
  - Defense-in-depth live 0DTE chain expiration check for unscheduled closures.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Optional
from zoneinfo import ZoneInfo

import polars as pl

CENTRAL_TZ = ZoneInfo("America/Chicago")

RTH_OPEN_MINS_CST = 8 * 60 + 30        # 08:30 CST (09:30 ET)
RTH_CLOSE_MINS_CST = 15 * 60           # 15:00 CST (16:00 ET)
HALF_DAY_CLOSE_MINS_CST = 12 * 60      # 12:00 CST (13:00 ET)

# Historical / known unscheduled full-day NYSE closures (e.g. National Days of Mourning)
ADHOC_NYSE_CLOSURES: dict[date, str] = {
    date(2018, 12, 5): "National Day of Mourning (George H.W. Bush)",
    date(2025, 1, 9): "National Day of Mourning (Jimmy Carter)",
}


def _observed(d: date) -> date:
    """Apply NYSE Saturday->Friday, Sunday->Monday observation rule."""
    if d.weekday() == 5:  # Saturday -> Friday
        return d - timedelta(days=1)
    if d.weekday() == 6:  # Sunday -> Monday
        return d + timedelta(days=1)
    return d


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """Return the n-th (1-indexed) occurrence of `weekday` (0=Mon..6=Sun) in (year, month)."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """Return the last occurrence of `weekday` in (year, month)."""
    if month == 12:
        nxt = date(year + 1, 1, 1)
    else:
        nxt = date(year, month + 1, 1)
    last = nxt - timedelta(days=1)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm for Easter Sunday."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


@lru_cache(maxsize=64)
def get_nyse_holidays(year: int) -> dict[date, str]:
    """Return mapping of {holiday_date: holiday_name} for the given calendar year."""
    hols: dict[date, str] = {}

    # New Year's Day (Jan 1; note if Jan 1 is Saturday, observed Dec 31 of PRIOR year —
    # NYSE historically does NOT close Dec 31 for Jan 1 Saturday, only Mon if Sunday)
    ny = date(year, 1, 1)
    if ny.weekday() == 6:
        hols[date(year, 1, 2)] = "New Year's Day (Observed)"
    elif ny.weekday() != 5:
        hols[ny] = "New Year's Day"

    # MLK Day: 3rd Monday of January
    hols[_nth_weekday(year, 1, 0, 3)] = "Martin Luther King Jr. Day"

    # Presidents' Day: 3rd Monday of February
    hols[_nth_weekday(year, 2, 0, 3)] = "Presidents' Day"

    # Good Friday: 2 days before Easter Sunday
    hols[_easter_sunday(year) - timedelta(days=2)] = "Good Friday"

    # Memorial Day: last Monday of May
    hols[_last_weekday(year, 5, 0)] = "Memorial Day"

    # Juneteenth (official NYSE holiday since 2022): June 19 observed
    if year >= 2022:
        hols[_observed(date(year, 6, 19))] = "Juneteenth National Independence Day"

    # Independence Day: July 4 observed
    hols[_observed(date(year, 7, 4))] = "Independence Day"

    # Labor Day: 1st Monday of September
    hols[_nth_weekday(year, 9, 0, 1)] = "Labor Day"

    # Thanksgiving: 4th Thursday of November
    hols[_nth_weekday(year, 11, 3, 4)] = "Thanksgiving Day"

    # Christmas Day: Dec 25 observed
    hols[_observed(date(year, 12, 25))] = "Christmas Day"

    # Ad-hoc closures in this year
    for d, name in ADHOC_NYSE_CLOSURES.items():
        if d.year == year:
            hols[d] = name

    return hols


@lru_cache(maxsize=64)
def get_nyse_half_days(year: int) -> dict[date, str]:
    """Return mapping of official NYSE 12:00 CST (1:00 PM ET) early-close half-days."""
    hols = get_nyse_holidays(year)
    half: dict[date, str] = {}

    # July 3 (if Mon-Thu and not already the observed July 4 holiday)
    j3 = date(year, 7, 3)
    if j3.weekday() < 5 and j3 not in hols:
        half[j3] = "Independence Day Eve (12:00 CST Early Close)"

    # Day after Thanksgiving (Black Friday)
    bf = _nth_weekday(year, 11, 3, 4) + timedelta(days=1)
    if bf.weekday() < 5 and bf not in hols:
        half[bf] = "Day After Thanksgiving (12:00 CST Early Close)"

    # Christmas Eve (Dec 24, if Mon-Thu and not already the observed Christmas holiday)
    ce = date(year, 12, 24)
    if ce.weekday() < 5 and ce not in hols:
        half[ce] = "Christmas Eve (12:00 CST Early Close)"

    return half


def _coerce_date(d: date | datetime | str) -> date:
    if isinstance(d, datetime):
        dt_c = d.replace(tzinfo=timezone.utc).astimezone(CENTRAL_TZ) if d.tzinfo is None else d.astimezone(CENTRAL_TZ)
        return dt_c.date()
    if isinstance(d, str):
        return date.fromisoformat(d.strip()[:10])
    return d


def is_us_market_holiday(d: date | datetime | str) -> bool:
    day = _coerce_date(d)
    return day in get_nyse_holidays(day.year)


def get_us_market_holiday_name(d: date | datetime | str) -> Optional[str]:
    day = _coerce_date(d)
    return get_nyse_holidays(day.year).get(day)


def is_us_trading_day(d: date | datetime | str) -> bool:
    day = _coerce_date(d)
    if day.weekday() >= 5:
        return False
    return day not in get_nyse_holidays(day.year)


def is_us_half_day(d: date | datetime | str) -> bool:
    day = _coerce_date(d)
    return day in get_nyse_half_days(day.year)


def market_close_cst_minutes(d: date | datetime | str) -> int:
    day = _coerce_date(d)
    if is_us_half_day(day):
        return HALF_DAY_CLOSE_MINS_CST
    return RTH_CLOSE_MINS_CST


def market_closed_reason(dt_or_utc: datetime, *, grace_after_close_mins: int = 0) -> Optional[str]:
    """Return a human-readable closure reason if US equity/SPX RTH is closed, else None."""
    dt_cst = (
        dt_or_utc.replace(tzinfo=timezone.utc).astimezone(CENTRAL_TZ)
        if dt_or_utc.tzinfo is None
        else dt_or_utc.astimezone(CENTRAL_TZ)
    )
    day = dt_cst.date()
    if day.weekday() >= 5:
        return f"Weekend ({day.strftime('%A')} {day.isoformat()})"
    hol = get_nyse_holidays(day.year).get(day)
    if hol is not None:
        return f"NYSE Holiday: {hol} ({day.isoformat()})"

    cur_mins = dt_cst.hour * 60 + dt_cst.minute
    close_mins = market_close_cst_minutes(day)
    if cur_mins < RTH_OPEN_MINS_CST:
        return f"Pre-market ({dt_cst.strftime('%H:%M CST')} < 08:30 CST)"
    if cur_mins > close_mins + grace_after_close_mins:
        lbl = "12:00 CST Early Close" if close_mins == HALF_DAY_CLOSE_MINS_CST else "15:00 CST Close"
        return f"Market closed ({dt_cst.strftime('%H:%M CST')} > {lbl})"
    return None


def is_us_market_open(dt_or_utc: datetime, *, grace_after_close_mins: int = 0) -> bool:
    return market_closed_reason(dt_or_utc, grace_after_close_mins=grace_after_close_mins) is None


def has_live_0dte_expiration(chain: Optional[pl.DataFrame], session_date: str) -> bool:
    """Defense-in-depth check: on any true SPX trading day, CBOE lists a 0DTE expiration == session_date."""
    if chain is None or chain.is_empty() or "expiration" not in chain.columns:
        return False
    try:
        exps = chain["expiration"].cast(pl.Utf8).unique().to_list()
        return session_date in exps
    except Exception:
        return False
