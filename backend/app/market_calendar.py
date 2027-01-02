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


# ==============================================================================
# Unified 2022–2027+ Macro Event Blackout Calendar (Single Source of Truth)
# ==============================================================================

FOMC_DECISION_DATES: frozenset[str] = frozenset(
    {
        # 2022
        "2022-01-26", "2022-03-16", "2022-05-04", "2022-06-15",
        "2022-07-27", "2022-09-21", "2022-11-02", "2022-12-14",
        # 2023
        "2023-02-01", "2023-03-22", "2023-05-03", "2023-06-14",
        "2023-07-26", "2023-09-20", "2023-11-01", "2023-12-13",
        # 2024
        "2024-01-31", "2024-03-20", "2024-05-01", "2024-06-12",
        "2024-07-31", "2024-09-18", "2024-11-07", "2024-12-18",
        # 2025
        "2025-01-29", "2025-03-19", "2025-05-07", "2025-06-18",
        "2025-07-30", "2025-09-17", "2025-10-29", "2025-12-10",
        # 2026
        "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17",
        "2026-07-29", "2026-09-16", "2026-10-28", "2026-12-09",
        # 2027 (official Federal Reserve scheduled FOMC meeting conclusion dates)
        "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09",
        "2027-07-28", "2027-09-15", "2027-10-27", "2027-12-08",
    }
)

CPI_RELEASE_DATES: frozenset[str] = frozenset(
    {
        # 2022
        "2022-01-12", "2022-02-10", "2022-03-10", "2022-04-12", "2022-05-11", "2022-06-10",
        "2022-07-13", "2022-08-10", "2022-09-13", "2022-10-13", "2022-11-10", "2022-12-13",
        # 2023
        "2023-01-12", "2023-02-14", "2023-03-14", "2023-04-12", "2023-05-10", "2023-06-13",
        "2023-07-12", "2023-08-10", "2023-09-13", "2023-10-12", "2023-11-14", "2023-12-12",
        # 2024
        "2024-01-11", "2024-02-13", "2024-03-12", "2024-04-10", "2024-05-15", "2024-06-12",
        "2024-07-11", "2024-08-14", "2024-09-11", "2024-10-10", "2024-11-13", "2024-12-11",
        # 2025
        "2025-01-15", "2025-02-12", "2025-03-12", "2025-04-10", "2025-05-13", "2025-06-11",
        "2025-07-15", "2025-08-12", "2025-09-11", "2025-10-15", "2025-11-13", "2025-12-10",
        # 2026
        "2026-01-14", "2026-02-11", "2026-03-11", "2026-04-14", "2026-05-12", "2026-06-10",
        "2026-07-14", "2026-08-12", "2026-09-11", "2026-10-14", "2026-11-12", "2026-12-10",
        # 2027 (scheduled 2nd Tue/Wed BLS CPI release dates)
        "2027-01-13", "2027-02-10", "2027-03-10", "2027-04-13", "2027-05-12", "2027-06-10",
        "2027-07-14", "2027-08-11", "2027-09-14", "2027-10-13", "2027-11-10", "2027-12-10",
    }
)

# BLS Producer Price Index (PPI) scheduled release dates (typically 1 business day after CPI)
PPI_RELEASE_DATES: frozenset[str] = frozenset(
    {
        # 2026
        "2026-01-15", "2026-02-12", "2026-03-12", "2026-04-15", "2026-05-13", "2026-06-11",
        "2026-07-15", "2026-08-13", "2026-09-14", "2026-10-15", "2026-11-13", "2026-12-11",
        # 2027
        "2027-01-14", "2027-02-11", "2027-03-11", "2027-04-14", "2027-05-13", "2027-06-11",
        "2027-07-15", "2027-08-12", "2027-09-15", "2027-10-14", "2027-11-12", "2027-12-13",
    }
)


def is_ppi_date(d: date | datetime | str) -> bool:
    """Return True if d is a scheduled US PPI release day (2026–2027+)."""
    try:
        return _coerce_date(d).isoformat() in PPI_RELEASE_DATES
    except ValueError:
        return False


def is_fomc_date(d: date | datetime | str) -> bool:
    """Return True if d is a scheduled FOMC rate decision day (2022–2027+)."""
    try:
        return _coerce_date(d).isoformat() in FOMC_DECISION_DATES
    except ValueError:
        return False


def is_cpi_date(d: date | datetime | str) -> bool:
    """Return True if d is a scheduled US CPI release day (2022–2027+)."""
    try:
        return _coerce_date(d).isoformat() in CPI_RELEASE_DATES
    except ValueError:
        return False


def is_nfp_date(d: date | datetime | str) -> bool:
    """Return True if d is a US Non-Farm Payrolls release day (1st Friday, or 1st Thu if Fri is NYSE holiday)."""
    try:
        day = _coerce_date(d)
    except ValueError:
        return False
    if day.weekday() == 4 and 1 <= day.day <= 7:
        return is_us_trading_day(day)
    if day.weekday() == 3:
        nxt = day + timedelta(days=1)
        if 1 <= nxt.day <= 7 and not is_us_trading_day(nxt):
            return True
    return False


def is_treasury_auction_10y_30y_date(d: date | datetime | str) -> bool:
    """Return True if d is a monthly 10Y Note (2nd Wed) or 30Y Bond (2nd Thu) 13:00 ET Treasury auction day."""
    try:
        day = _coerce_date(d)
    except ValueError:
        return False
    if not is_us_trading_day(day):
        return False
    if day.weekday() == 2 and 8 <= day.day <= 14:
        return True
    if day.weekday() == 3 and 9 <= day.day <= 15:
        return True
    return False


def next_trading_day_iso(d: date | datetime | str) -> str:
    """Return the ISO YYYY-MM-DD of the next official NYSE trading day strictly after d."""
    day = _coerce_date(d) + timedelta(days=1)
    while not is_us_trading_day(day):
        day += timedelta(days=1)
    return day.isoformat()


def is_month_end_trading_day(d: date | datetime | str) -> bool:
    """Return True iff d is the final official NYSE trading day of its calendar month (holiday-aware)."""
    try:
        day = _coerce_date(d)
    except ValueError:
        return False
    if not is_us_trading_day(day):
        return False
    nxt = date.fromisoformat(next_trading_day_iso(day))
    return nxt.month != day.month


def is_pre_cpi_or_nfp_overnight(d: date | datetime | str) -> bool:
    """Return True if the next NYSE trading morning (T+1 08:30 ET) has a CPI or NFP release."""
    try:
        nxt = next_trading_day_iso(d)
    except ValueError:
        return False
    return is_cpi_date(nxt) or is_nfp_date(nxt)


def get_macro_blackout_reason(
    d: date | datetime | str,
    *,
    et_mins: Optional[int] = None,
    block_fomc_full_day: bool = True,
    block_cpi_nfp_morning: bool = True,
    block_auction_midday: bool = True,
    block_half_day_afternoon: bool = True,
    block_overnight_pre_macro: bool = False,
) -> Optional[str]:
    """Evaluate unified macro blackout windows for a trading date and optional ET minute-of-day.

    Windows (all ET = CST + 60m):
    - FOMC: Full-day block when ``block_fomc_full_day=True`` (else 13:30–16:00 ET).
    - CPI / NFP morning: 08:30–10:15 ET (510..615).
    - 10Y / 30Y Treasury auctions: 12:45–13:30 ET (765..810).
    - NYSE Half-Day afternoon: >= 13:00 ET (780, i.e. 12:00 CST early close).
    - Overnight 1DTE pre-macro: T+1 morning is CPI or NFP when ``block_overnight_pre_macro=True``.
    """
    try:
        day = _coerce_date(d)
    except ValueError:
        return None
    ds = day.isoformat()

    if is_fomc_date(ds):
        if block_fomc_full_day or et_mins is None or et_mins >= 13 * 60 + 30:
            return f"FOMC Rate Decision blackout ({ds})"

    if block_half_day_afternoon and is_us_half_day(day):
        if et_mins is None or et_mins >= 13 * 60:
            return f"NYSE Half-Day early-close blackout ({ds})"

    if block_cpi_nfp_morning and (is_cpi_date(ds) or is_nfp_date(ds) or is_ppi_date(ds)):
        if et_mins is None or (8 * 60 + 30 <= et_mins <= 10 * 60 + 15):
            ev = "CPI" if is_cpi_date(ds) else ("NFP" if is_nfp_date(ds) else "PPI")
            return f"US {ev} morning volatility blackout (08:30–10:15 ET, {ds})"

    if block_auction_midday and is_treasury_auction_10y_30y_date(ds):
        if et_mins is None or (12 * 60 + 45 <= et_mins <= 13 * 60 + 30):
            ev = "10Y Note" if day.weekday() == 2 else "30Y Bond"
            return f"US Treasury {ev} auction blackout (12:45–13:30 ET, {ds})"

    if block_overnight_pre_macro and is_pre_cpi_or_nfp_overnight(ds):
        nxt = next_trading_day_iso(ds)
        ev = "CPI" if is_cpi_date(nxt) else "NFP"
        return f"T-1 Overnight pre-{ev} blackout (next session {nxt})"

    return None
