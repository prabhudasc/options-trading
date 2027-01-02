from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import polars as pl

from app.ingestion import CHAIN_SCHEMA

logger = logging.getLogger(__name__)
_SAFE_TICKER_RE = re.compile(r"^[A-Z0-9]{1,10}$")
_SAFE_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_CHAIN_COLS = tuple(CHAIN_SCHEMA.keys())
_QUOTE_COLS = ("expiration", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "iv")
_QUOTE_SCHEMA = {
    "expiration": pl.Utf8,
    "strike": pl.Float64,
    "right": pl.Utf8,
    "bid": pl.Float64,
    "ask": pl.Float64,
    "mid": pl.Float64,
    "delta": pl.Float64,
    "gamma": pl.Float64,
    "iv": pl.Float64,
}


def _tick_paths(base_dir: Path, ticker: str, date_str: str) -> tuple[Path, Path]:
    t_upper = ticker.strip().upper()
    d_clean = date_str.strip()
    if not _SAFE_TICKER_RE.match(t_upper):
        raise ValueError(f"Invalid ticker format: {ticker!r}")
    if not _SAFE_DATE_RE.match(d_clean):
        raise ValueError(f"Invalid date format: {date_str!r}")
    base_resolved = base_dir.resolve()
    ticks_p = (base_dir / f"{t_upper}_{d_clean}_ticks.jsonl").resolve()
    chains_p = (base_dir / f"{t_upper}_{d_clean}_chains.jsonl").resolve()
    if not ticks_p.is_relative_to(base_resolved) or not chains_p.is_relative_to(base_resolved):
        raise ValueError("Path escapes live_ticks directory")
    return ticks_p, chains_p


def has_recorded_live_day(base_dir: Path, ticker: str, date_str: str) -> bool:
    """Return True when non-empty recorded live tick & chain logs exist for (ticker, date)."""
    ticks_path, chains_path = _tick_paths(base_dir, ticker, date_str)
    return (
        ticks_path.exists()
        and chains_path.exists()
        and ticks_path.stat().st_size > 0
        and chains_path.stat().st_size > 0
    )


class LiveTickRecorder:
    """Passive append-only JSONL recorder for live ThetaData snapshots (Polars-only, zero strategy impact)."""

    def __init__(self, base_dir: Path) -> None:
        self._base_dir = base_dir
        self._last_chain_minute: dict[tuple[str, str], int] = {}

    def record_snapshot(
        self,
        *,
        ticker: str,
        trade_date_cst: str,
        snap_utc: datetime,
        spot: float,
        vix: float,
        vix1d: float,
        chain: pl.DataFrame,
        active_contracts: Sequence[tuple[str, float, str]] = (),
    ) -> None:
        t_upper = ticker.strip().upper()
        aware = (
            snap_utc.replace(tzinfo=timezone.utc)
            if snap_utc.tzinfo is None
            else snap_utc.astimezone(timezone.utc)
        )
        snap_epoch = float(aware.timestamp())
        bar_min = int(snap_epoch // 60)

        self._base_dir.mkdir(parents=True, exist_ok=True)
        ticks_path, chains_path = _tick_paths(self._base_dir, t_upper, trade_date_cst)

        if not chain.is_empty():
            key = (t_upper, trade_date_cst)
            if self._last_chain_minute.get(key) != bar_min:
                band = max(250.0, 0.05 * float(spot))
                trimmed = (
                    chain.with_columns(pl.col("right").str.to_uppercase().str.slice(0, 1).alias("right"))
                    .filter((pl.col("strike") - float(spot)).abs() <= band)
                    .select(list(_CHAIN_COLS))
                )
                if trimmed.is_empty():
                    trimmed = chain.with_columns(
                        pl.col("right").str.to_uppercase().str.slice(0, 1).alias("right")
                    ).select(list(_CHAIN_COLS))
                with chains_path.open("a", encoding="utf-8") as cf:
                    cf.write(
                        json.dumps(
                            {
                                "min_epoch": bar_min * 60,
                                "rows": trimmed.to_dicts(),
                            },
                            separators=(",", ":"),
                        )
                        + "\n"
                    )
                self._last_chain_minute[key] = bar_min
                if len(self._last_chain_minute) > 32:
                    for old_k in sorted(self._last_chain_minute.keys(), key=lambda x: x[1])[:-16]:
                        self._last_chain_minute.pop(old_k, None)

        quote_rows: list[dict[str, Any]] = []
        if not chain.is_empty():
            nearest_exp = chain.select(pl.col("expiration").min()).item()
            cond = (pl.col("expiration") == nearest_exp) & (pl.col("delta").abs().is_between(0.18, 0.42))
            for exp_s, strike_f, right_s in active_contracts:
                cond = cond | (
                    (pl.col("expiration") == exp_s)
                    & (pl.col("strike") == float(strike_f))
                    & (pl.col("right").str.to_uppercase().str.slice(0, 1) == right_s.upper()[:1])
                )
            sub_q = (
                chain.with_columns(pl.col("right").str.to_uppercase().str.slice(0, 1).alias("right"))
                .filter(cond)
                .select(list(_QUOTE_COLS))
                .unique(subset=["expiration", "strike", "right"], keep="last")
            )
            if not sub_q.is_empty():
                quote_rows = sub_q.to_dicts()

        with ticks_path.open("a", encoding="utf-8") as tf:
            tf.write(
                json.dumps(
                    {
                        "epoch": round(snap_epoch, 3),
                        "spot": round(float(spot), 2),
                        "vix": round(float(vix), 2),
                        "vix1d": round(float(vix1d), 2),
                        "quotes": quote_rows,
                    },
                    separators=(",", ":"),
                )
                + "\n"
            )


def load_recorded_live_slices(
    base_dir: Path,
    ticker: str,
    date_str: str,
    reprice_fn: Optional[Callable[[pl.DataFrame, float], pl.DataFrame]] = None,
) -> Optional[list[tuple[datetime, float, float, float, pl.DataFrame]]]:
    """Reconstruct exact recorded tick slices with per-tick live option quote overlays."""
    if not has_recorded_live_day(base_dir, ticker, date_str):
        return None

    ticks_path, chains_path = _tick_paths(base_dir, ticker, date_str)
    chains_by_min: dict[int, pl.DataFrame] = {}
    with chains_path.open("r", encoding="utf-8") as cf:
        for line in cf:
            text = line.strip()
            if not text:
                continue
            try:
                rec = json.loads(text)
                rows = rec.get("rows") or []
                if rows:
                    chains_by_min[int(rec["min_epoch"])] = pl.DataFrame(rows, schema=CHAIN_SCHEMA)
            except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                logger.warning("Skipping malformed chain JSONL line in %s: %s", chains_path.name, exc)
                continue

    raw_ticks: list[dict[str, Any]] = []
    with ticks_path.open("r", encoding="utf-8") as tf:
        for line in tf:
            text = line.strip()
            if not text:
                continue
            try:
                tick_obj = json.loads(text)
                if isinstance(tick_obj, dict) and "epoch" in tick_obj and "spot" in tick_obj:
                    raw_ticks.append(tick_obj)
            except (json.JSONDecodeError, TypeError, ValueError) as exc:
                logger.warning("Skipping malformed tick JSONL line in %s: %s", ticks_path.name, exc)
                continue

    if not raw_ticks:
        return None
    raw_ticks.sort(key=lambda r: float(r["epoch"]))

    empty_chain = pl.DataFrame(schema=CHAIN_SCHEMA)
    last_chain = empty_chain
    min_open_spot: dict[int, float] = {}
    slices: list[tuple[datetime, float, float, float, pl.DataFrame]] = []

    for tick in raw_ticks:
        ep = float(tick["epoch"])
        min_ep = (int(ep) // 60) * 60
        spot = round(float(tick["spot"]), 2)
        vix = round(float(tick["vix"]), 2)
        vix1d = round(float(tick["vix1d"]), 2)

        if min_ep not in min_open_spot:
            min_open_spot[min_ep] = spot

        base_chain = chains_by_min.get(min_ep, last_chain)
        if not base_chain.is_empty():
            last_chain = base_chain

        chain_df = (
            reprice_fn(base_chain, spot - min_open_spot[min_ep])
            if (reprice_fn is not None and not base_chain.is_empty())
            else base_chain
        )

        quotes = tick.get("quotes") or []
        if quotes and not chain_df.is_empty():
            q_df = pl.DataFrame(quotes, schema=_QUOTE_SCHEMA)
            chain_df = (
                chain_df.join(q_df, on=["expiration", "strike", "right"], how="left", suffix="_rec")
                .with_columns(
                    pl.coalesce([pl.col("bid_rec"), pl.col("bid")]).alias("bid"),
                    pl.coalesce([pl.col("ask_rec"), pl.col("ask")]).alias("ask"),
                    pl.coalesce([pl.col("mid_rec"), pl.col("mid")]).alias("mid"),
                    pl.coalesce([pl.col("delta_rec"), pl.col("delta")]).alias("delta"),
                    pl.coalesce([pl.col("gamma_rec"), pl.col("gamma")]).alias("gamma"),
                    pl.coalesce([pl.col("iv_rec"), pl.col("iv")]).alias("iv"),
                )
                .select(list(_CHAIN_COLS))
            )

        slices.append((datetime.fromtimestamp(ep, tz=timezone.utc), spot, vix, vix1d, chain_df))

    return slices
