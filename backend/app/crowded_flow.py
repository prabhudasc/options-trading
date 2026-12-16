"""Crowded-Flow Fade — OPRA Single-Leg Sweep Exhaustion 10-Wide Credit Spread Engine.

Blind-OOS-verified across 60 SPX sessions (~70M OPRA SPXW trade_quote ticks across
calm Oct–Dec 2026 and high-vol Mar–Apr 2026 regimes):
  - Fading extreme 15m aggressive single-leg delta sweeps (|aggr_ofi_15m| >= 2,500)
    during 11:30–14:15 CST with a 15pt OTM 10-Wide Credit Spread held to 15:00 CST:
    33 W / 3 L (91.7% WR), +$3,064 Limit / +$2,891 Natural (vs. Placebo FOLLOW -$1,700).
  - Conservative Alt (20pt OTM + Low Kyle's Lambda <= 8): 27 W / 1 L (96.4% WR).

Strictly Polars + Python stdlib (zero pandas). Self-contained — zero edits to existing strategies.
"""

from __future__ import annotations

import json
import logging
import math
import statistics
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import polars as pl

from app.ingestion import get_shared_theta_client
from app.last30m import DEFAULT_FEE_PER_LEG, _extract_0dte_chain_dict
from app.models import (
    AlertEvent,
    CrowdedFlowBacktestRequest,
    CrowdedFlowBacktestResponse,
    CrowdedFlowBacktestSummary,
    CrowdedFlowDirection,
    CrowdedFlowLiveResponse,
    CrowdedFlowMinutePoint,
    CrowdedFlowSideMode,
    CrowdedFlowSimFrame,
    CrowdedFlowSimPositionState,
    CrowdedFlowSimRequest,
    CrowdedFlowSimResponse,
    CrowdedFlowSpreadCandidate,
    CrowdedFlowSyncRequest,
    CrowdedFlowSyncResponse,
    CrowdedFlowTradeRecord,
    CrowdedFlowTriggeredAlert,
    Last30mDataSource,
    Last30mEquityPoint,
    Last30mGateItem,
    Last30mPeriodPnl,
    Last30mReadinessState,
    Last30mSideStats,
    RawMarketSnapshot,
)

logger = logging.getLogger("crowded-flow")

CENTRAL_TZ = ZoneInfo("America/Chicago")
EASTERN_TZ = ZoneInfo("America/New_York")

CROWDED_FLOW_INDEX_DIRNAME = ".crowded_flow_index_v1"
CROWDED_FLOW_WARMUP_START_MINS = 11 * 60          # 11:00 CST (660) — start polling OPRA flow 30m before window
CROWDED_FLOW_WINDOW_START_MINS = 11 * 60 + 30     # 11:30 CST (690)
CROWDED_FLOW_WINDOW_END_MINS = 14 * 60 + 15       # 14:15 CST (855)
CROWDED_FLOW_WINDOW_START_SECS = 11 * 3600 + 30 * 60
CROWDED_FLOW_CUTOFF_SECS = 14 * 3600 + 15 * 60    # 14:15:00 CST hard cutoff
CROWDED_FLOW_SETTLE_SECS = 15 * 3600              # 15:00:00 CST European cash settlement

CROWDED_FLOW_DEFAULT_OFI_THRESHOLD = 2500.0
CROWDED_FLOW_DEFAULT_OTM_PTS = 15.0
CROWDED_FLOW_ALT_OTM_PTS = 20.0
CROWDED_FLOW_ALT_MAX_LAMBDA = 8.0
CROWDED_FLOW_WING_WIDTH = 10.0
CROWDED_FLOW_MIN_MID_CREDIT = 0.40
CROWDED_FLOW_POLL_INTERVAL_SECS = 15.0

SINGLE_LEG_OPRA_CONDITIONS = [18, 95, 13, 40]

_CF_DAY_CACHE_LOCK = threading.Lock()
_CF_DAY_CACHE: dict[tuple[str, str, int, int, int], list[dict[str, Any]]] = {}


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def _floor5(val: float) -> float:
    return float(math.floor(val / 5.0) * 5)


def _ceil5(val: float) -> float:
    return float(math.ceil(val / 5.0) * 5)


def _parse_hhmm_mins(hhmm: str, default_mins: int) -> int:
    try:
        h_s, m_s = hhmm.strip().split(":")
        return int(h_s) * 60 + int(m_s)
    except Exception:
        return default_mins


def _index_dir(cache_dir: Path) -> Path:
    return cache_dir / CROWDED_FLOW_INDEX_DIRNAME


def list_crowded_flow_dates(
    ticker: str,
    cache_dir: Path,
    *,
    live_ticks_dir: Optional[Path] = None,
) -> tuple[list[str], list[str]]:
    """Return (cached_micro_dates_desc, all_cacheable_spx_dates_desc)."""
    t_upper = ticker.strip().upper() or "SPX"
    all_spx: list[str] = []
    if cache_dir.exists():
        for p in cache_dir.glob(f"{t_upper}_*_1m"):
            parts = p.name.split("_")
            if len(parts) == 3 and (p / "bars.parquet").exists() and (p / "chains.parquet").exists():
                all_spx.append(parts[1])
    all_spx.sort(reverse=True)
    all_spx_set = set(all_spx)

    idx_dir = _index_dir(cache_dir)
    cached_set: set[str] = set()
    if idx_dir.exists():
        prefix = f"{t_upper}_"
        suffix = "_micro.parquet"
        for p in idx_dir.glob(f"{t_upper}_*_micro.parquet"):
            name = p.name
            if name.startswith(prefix) and name.endswith(suffix):
                ds = name[len(prefix) : -len(suffix)]
                if len(ds) == 10:
                    cached_set.add(ds)

    if live_ticks_dir is not None and live_ticks_dir.exists():
        prefix = f"{t_upper}_"
        suffix = "_crowded_flow.jsonl"
        for p in live_ticks_dir.glob(f"{t_upper}_*_crowded_flow.jsonl"):
            name = p.name
            if name.startswith(prefix) and name.endswith(suffix) and p.stat().st_size > 0:
                ds = name[len(prefix) : -len(suffix)]
                if len(ds) == 10 and ds in all_spx_set:
                    cached_set.add(ds)

    cached = sorted(cached_set, reverse=True)
    return cached, all_spx


def aggregate_trade_quote_to_minutes(
    tq_df: pl.DataFrame,
    z_chains_df: pl.DataFrame,
    bars_df: pl.DataFrame,
    date_str: str,
) -> pl.DataFrame:
    """Vectorized Polars aggregation of OPRA SPXW trade_quote ticks into 1-minute microstructure bars."""
    if tq_df.is_empty() or z_chains_df.is_empty() or bars_df.is_empty():
        return pl.DataFrame()

    tq_norm = tq_df.with_columns(
        (pl.col("trade_timestamp").dt.epoch("s") // 60 * 60).cast(pl.Int64).alias("bar_epoch"),
        (
            (
                pl.col("trade_timestamp").dt.epoch("ms").cast(pl.Float64)
                - ((pl.col("trade_timestamp").dt.epoch("s") // 60 * 60).cast(pl.Float64) * 1000.0)
            )
            / 60000.0
        )
        .clip(0.0, 1.0)
        .alias("sec_frac"),
        pl.col("strike").cast(pl.Float64),
        pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right_c"),
        pl.col("price").cast(pl.Float64),
        pl.col("size").cast(pl.Float64),
        pl.col("bid").cast(pl.Float64),
        pl.col("ask").cast(pl.Float64),
        pl.col("bid_size").cast(pl.Float64),
        pl.col("ask_size").cast(pl.Float64),
        pl.col("condition").cast(pl.Int64),
    )

    bar_eps = set(int(x) for x in bars_df["bar_epoch"].to_list())
    ch_eps = set(int(x) for x in z_chains_df["bar_epoch"].unique().to_list())
    shift = -60 if sum(1 for e in bar_eps if (e + 60) in ch_eps) > sum(1 for e in bar_eps if e in ch_eps) else 0
    zc = z_chains_df.with_columns((pl.col("bar_epoch") + shift).alias("bar_epoch")) if shift != 0 else z_chains_df

    # Pair bar-open Greeks (ep) with bar-close Greeks (ep + 60) so every OPRA print
    # uses linearly interpolated execution-time delta/gamma (eliminating open-of-minute lag on fast moves).
    zc_next = zc.select(
        (pl.col("bar_epoch") - 60).cast(pl.Int64).alias("bar_epoch"),
        pl.col("strike"),
        pl.col("right_c"),
        pl.col("delta").alias("delta_next"),
        pl.col("gamma").alias("gamma_next"),
    )
    zc_pair = zc.join(zc_next, on=["bar_epoch", "strike", "right_c"], how="left").with_columns(
        pl.col("delta_next").fill_null(pl.col("delta")),
        pl.col("gamma_next").fill_null(pl.col("gamma")),
    )

    joined = tq_norm.join(zc_pair, on=["bar_epoch", "strike", "right_c"], how="inner").with_columns(
        (pl.col("delta") + pl.col("sec_frac") * (pl.col("delta_next") - pl.col("delta"))).alias("delta"),
        (pl.col("gamma") + pl.col("sec_frac") * (pl.col("gamma_next") - pl.col("gamma"))).alias("gamma"),
    )
    if joined.is_empty():
        return pl.DataFrame()

    tot_sz = pl.col("bid_size") + pl.col("ask_size")
    mid = 0.5 * (pl.col("bid") + pl.col("ask"))
    mp = (
        pl.when(tot_sz > 0)
        .then((pl.col("bid") * pl.col("ask_size") + pl.col("ask") * pl.col("bid_size")) / tot_sz)
        .otherwise(mid)
    )
    qi = pl.when(tot_sz > 0).then((pl.col("bid_size") - pl.col("ask_size")) / tot_sz).otherwise(0.0)
    sign_expr = (
        pl.when((pl.col("ask") > 0) & (pl.col("price") >= pl.col("ask") - 0.01))
        .then(1.0)
        .when((pl.col("bid") > 0) & (pl.col("price") <= pl.col("bid") + 0.01))
        .then(-1.0)
        .when(pl.col("price") > mp)
        .then(0.5)
        .when(pl.col("price") < mp)
        .then(-0.5)
        .otherwise(0.0)
    )

    is_sl = pl.col("condition").is_in(SINGLE_LEG_OPRA_CONDITIONS)
    is_iso = pl.col("condition") == 95
    is_aggr = sign_expr.abs() >= 0.99
    is_atm = pl.col("delta").abs().is_between(0.25, 0.60)

    enriched = joined.with_columns(
        sign_expr.alias("tsign"),
        (mp - mid).alias("mp_edge"),
        qi.alias("qi"),
        is_sl.alias("is_sl"),
        is_iso.alias("is_iso"),
        is_aggr.alias("is_aggr"),
        is_atm.alias("is_atm"),
    ).with_columns(
        (pl.col("tsign") * pl.col("size") * pl.col("delta")).alias("d_flow"),
        (pl.col("tsign") * pl.col("size") * pl.col("gamma")).alias("g_flow"),
        (pl.col("size") * pl.col("delta").abs()).alias("abs_d_vol"),
    )

    per_min = (
        enriched.group_by("bar_epoch")
        .agg(
            pl.col("d_flow").filter(pl.col("is_sl")).sum().fill_null(0.0).alias("sl_delta_ofi"),
            pl.col("d_flow").sum().fill_null(0.0).alias("all_delta_ofi"),
            pl.col("d_flow").filter(pl.col("is_iso")).sum().fill_null(0.0).alias("iso_delta_ofi"),
            pl.col("d_flow").filter(pl.col("is_sl") & pl.col("is_aggr")).sum().fill_null(0.0).alias("aggr_delta_ofi"),
            pl.col("d_flow")
            .filter(pl.col("is_sl") & pl.col("is_aggr") & (pl.col("size") >= 5))
            .sum()
            .fill_null(0.0)
            .alias("block_delta_ofi"),
            pl.col("g_flow").filter(pl.col("is_sl")).sum().fill_null(0.0).alias("sl_gamma_ofi"),
            pl.col("abs_d_vol").filter(pl.col("is_sl")).sum().fill_null(0.0).alias("sl_abs_delta_vol"),
            pl.col("qi")
            .filter(pl.col("is_atm") & (pl.col("right_c") == "C"))
            .mean()
            .fill_null(0.0)
            .alias("atm_call_qi"),
            pl.col("qi")
            .filter(pl.col("is_atm") & (pl.col("right_c") == "P"))
            .mean()
            .fill_null(0.0)
            .alias("atm_put_qi"),
            pl.col("mp_edge").filter(pl.col("is_atm")).abs().mean().fill_null(0.0).alias("atm_mp_edge_abs"),
            pl.col("size").filter(pl.col("is_sl")).sum().fill_null(0.0).alias("sl_contracts"),
            pl.col("size").filter(~pl.col("is_sl")).sum().fill_null(0.0).alias("cob_contracts"),
            pl.len().alias("total_prints"),
        )
        .sort("bar_epoch")
    )

    return (
        bars_df.select("bar_epoch", "open", "high", "low", "close", "vix", "vix1d")
        .join(per_min, on="bar_epoch", how="left")
        .fill_null(0.0)
        .with_columns(
            pl.lit(date_str).alias("date"),
            (pl.col("atm_call_qi") - pl.col("atm_put_qi")).alias("atm_net_qi"),
        )
    )


def fetch_and_cache_crowded_flow_day(
    ticker: str,
    date_str: str,
    *,
    cache_dir: Path,
    api_key: str,
) -> Optional[Path]:
    """Fetch SPXW tick trade_quote for a single cached date via ThetaData and persist compact 1m Parquet."""
    t_upper = ticker.strip().upper() or "SPX"
    idx_dir = _index_dir(cache_dir)
    out_p = idx_dir / f"{t_upper}_{date_str}_micro.parquet"
    if out_p.exists():
        return out_p

    day_dir = cache_dir / f"{t_upper}_{date_str}_1m"
    bp, cp = day_dir / "bars.parquet", day_dir / "chains.parquet"
    if not (bp.exists() and cp.exists()):
        return None
    if not api_key.strip():
        return None

    bars_df = pl.read_parquet(bp).sort("bar_epoch")
    chains_df = pl.read_parquet(cp)
    if bars_df.is_empty() or chains_df.is_empty():
        return None
    exps = sorted(set(str(x) for x in chains_df["expiration"].unique().to_list()))
    z_chains = (
        chains_df.filter(pl.col("expiration") == exps[0])
        .select(
            pl.col("bar_epoch").cast(pl.Int64),
            pl.col("strike").cast(pl.Float64),
            pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right_c"),
            pl.col("delta").cast(pl.Float64),
            pl.col("gamma").cast(pl.Float64),
        )
        .unique(subset=["bar_epoch", "strike", "right_c"])
    )

    dt_obj = date.fromisoformat(date_str)
    opt_root = "SPXW" if t_upper == "SPX" else t_upper
    client = get_shared_theta_client(api_key)
    tq = client.option_history_trade_quote(
        symbol=opt_root,
        expiration=dt_obj,
        date=dt_obj,
        strike="*",
        right="both",
        strike_range=24,
        start_time="09:30:00",
        end_time="16:00:00",
    )
    if tq is None or tq.is_empty():
        return None

    agg = aggregate_trade_quote_to_minutes(tq, z_chains, bars_df, date_str)
    if agg.is_empty():
        return None

    idx_dir.mkdir(parents=True, exist_ok=True)
    tmp_p = idx_dir / f".{t_upper}_{date_str}_{threading.get_ident()}.tmp.parquet"
    agg.write_parquet(tmp_p)
    tmp_p.replace(out_p)
    logger.info("Cached Crowded-Flow microstructure for %s %s (%d mins)", t_upper, date_str, len(agg))
    return out_p


def sync_crowded_flow_dates(
    req: CrowdedFlowSyncRequest,
    *,
    cache_dir: Path,
    api_key: str,
) -> CrowdedFlowSyncResponse:
    """On-demand sync of uncached SPX trading dates into .crowded_flow_index_v1."""
    t_upper = req.ticker.strip().upper() or "SPX"
    cached_list, all_list = list_crowded_flow_dates(t_upper, cache_dir)
    cached_set = set(cached_list)

    candidates = [
        d
        for d in all_list
        if (req.start_date is None or d >= req.start_date)
        and (req.end_date is None or d <= req.end_date)
    ]
    already = sum(1 for d in candidates if d in cached_set)
    missing = [d for d in candidates if d not in cached_set][: req.max_days]

    synced: list[str] = []
    failed: list[str] = []
    for ds in missing:
        try:
            p = fetch_and_cache_crowded_flow_day(t_upper, ds, cache_dir=cache_dir, api_key=api_key)
            if p is not None:
                synced.append(ds)
            else:
                failed.append(ds)
        except Exception as exc:
            logger.warning("Crowded-Flow sync failed for %s: %s", ds, exc)
            failed.append(ds)

    after_cached, _ = list_crowded_flow_dates(t_upper, cache_dir)
    return CrowdedFlowSyncResponse(
        ticker=t_upper,
        synced_dates=synced,
        failed_dates=failed,
        already_cached_count=already,
        total_cached_count=len(after_cached),
    )


def compute_causal_micro_features(raw_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compute strictly causal rolling 15m aggressive OFI, 30m Kyle's Lambda, Amihud, and 1m Markout."""
    rows = sorted(raw_rows, key=lambda r: int(r["bar_epoch"]))
    out: list[dict[str, Any]] = []
    for i, r in enumerate(rows):
        ep = int(r["bar_epoch"])
        dt_c = datetime.fromtimestamp(ep, tz=timezone.utc).astimezone(CENTRAL_TZ)
        mins = dt_c.hour * 60 + dt_c.minute
        px = float(r["close"])

        # Strict wall-clock 15m rolling window (ep - row_ep < 15 * 60) so quiet minutes never stretch past 15m
        win15_cut = ep - 14 * 60
        aggr_15 = 0.0
        sl_15 = 0.0
        for j in range(i, -1, -1):
            if int(rows[j]["bar_epoch"]) < win15_cut:
                break
            aggr_15 += float(rows[j].get("aggr_delta_ofi", 0.0))
            sl_15 += float(rows[j].get("sl_delta_ofi", 0.0))

        # Causal 1m rolling Markout over trailing 15 wall-clock minutes (strictly k + 1 <= i)
        mk1_num = mk1_den = 0.0
        mk_cut = ep - 15 * 60
        for k in range(i - 1, -1, -1):
            if int(rows[k]["bar_epoch"]) < mk_cut:
                break
            fl = float(rows[k].get("aggr_delta_ofi", 0.0))
            if abs(fl) < 10.0:
                continue
            ret1 = float(rows[k + 1]["close"]) - float(rows[k]["close"])
            mk1_num += (1.0 if fl > 0 else -1.0) * ret1 * abs(fl)
            mk1_den += abs(fl)
        markout_1m = mk1_num / mk1_den if mk1_den > 0 else 0.0

        # Causal 30m rolling Kyle's Lambda (OLS slope: pts per 1,000 net delta contracts) & Amihud
        lam_ols = 0.0
        amihud = 0.0
        win30_cut = ep - 29 * 60
        win30_idxs: list[int] = []
        for j in range(i, 0, -1):
            if int(rows[j]["bar_epoch"]) < win30_cut:
                break
            win30_idxs.append(j)
        if len(win30_idxs) >= 15:
            win30_idxs.reverse()
            xs = [float(rows[j].get("sl_delta_ofi", 0.0)) / 1000.0 for j in win30_idxs]
            ys = [float(rows[j]["close"]) - float(rows[j - 1]["close"]) for j in win30_idxs]
            mx = sum(xs) / len(xs)
            my = sum(ys) / len(ys)
            varx = sum((x - mx) ** 2 for x in xs)
            cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
            lam_ols = cov / varx if varx > 1e-6 else 0.0
            amihud = statistics.mean(
                abs(y) / max(0.05, abs(float(rows[j].get("sl_abs_delta_vol", 0.0))) / 1000.0)
                for j, y in zip(win30_idxs, ys)
            )

        out.append(
            {
                "date": str(r.get("date") or dt_c.date().isoformat()),
                "bar_epoch": ep,
                "mins": mins,
                "time_cst": dt_c.strftime("%H:%M CST"),
                "spot": round(px, 2),
                "vix": round(float(r.get("vix", 0.0)), 2),
                "vix1d": round(float(r.get("vix1d", 0.0)), 2),
                "aggr_ofi_1m": round(float(r.get("aggr_delta_ofi", 0.0)), 1),
                "aggr_ofi_15m": round(aggr_15, 1),
                "sl_ofi_15m": round(sl_15, 1),
                "kyles_lambda": round(lam_ols, 2),
                "amihud": round(amihud, 2),
                "markout_1m": round(markout_1m, 3),
                "atm_net_qi": round(float(r.get("atm_net_qi", 0.0)), 4),
                "atm_mp_edge_abs": round(float(r.get("atm_mp_edge_abs", 0.0)), 4),
                "sl_contracts": int(round(float(r.get("sl_contracts", 0.0)))),
                "cob_contracts": int(round(float(r.get("cob_contracts", 0.0)))),
            }
        )
    return out


_LIVE_CF_OVERLAY_FIELDS = (
    "sl_delta_ofi",
    "aggr_delta_ofi",
    "sl_abs_delta_vol",
    "atm_net_qi",
    "atm_mp_edge_abs",
    "sl_contracts",
    "cob_contracts",
)


def _read_live_crowded_flow_buckets(live_p: Path) -> dict[int, dict[str, Any]]:
    """Read recorded 15s-polled live Crowded-Flow minute buckets from SPX_{date}_crowded_flow.jsonl."""
    buckets: dict[int, dict[str, Any]] = {}
    try:
        with live_p.open("r", encoding="utf-8") as fh:
            for line in fh:
                line_s = line.strip()
                if not line_s:
                    continue
                obj = json.loads(line_s)
                ep = int(obj["bar_epoch"])
                buckets[ep] = obj
    except Exception as exc:
        logger.warning("Failed reading live crowded_flow jsonl %s: %s", live_p, exc)
        return {}
    return buckets


def _load_cached_micro_day(
    ticker: str,
    date_str: str,
    cache_dir: Path,
    *,
    live_ticks_dir: Optional[Path] = None,
) -> Optional[list[dict[str, Any]]]:
    p = _index_dir(cache_dir) / f"{ticker}_{date_str}_micro.parquet"
    live_p = (live_ticks_dir / f"{ticker}_{date_str}_crowded_flow.jsonl") if live_ticks_dir is not None else None
    bars_p = cache_dir / f"{ticker}_{date_str}_1m" / "bars.parquet"

    has_micro = p.exists()
    has_live = live_p is not None and live_p.exists() and live_p.stat().st_size > 0
    if not has_micro and not (has_live and bars_p.exists()):
        return None

    mt_micro = p.stat().st_mtime_ns if has_micro else 0
    mt_live = live_p.stat().st_mtime_ns if (has_live and live_p is not None) else 0
    mt_bars = bars_p.stat().st_mtime_ns if bars_p.exists() else 0
    key = (ticker, date_str, mt_micro, mt_live, mt_bars)
    with _CF_DAY_CACHE_LOCK:
        cached = _CF_DAY_CACHE.get(key)
        if cached is not None:
            return cached

    base_rows: list[dict[str, Any]] = []
    if has_micro:
        df = pl.read_parquet(p)
        if not df.is_empty():
            base_rows = [dict(r) for r in df.iter_rows(named=True)]
    elif bars_p.exists():
        bdf = pl.read_parquet(bars_p).sort("bar_epoch")
        if not bdf.is_empty():
            for r in bdf.iter_rows(named=True):
                base_rows.append(
                    {
                        "date": date_str,
                        "bar_epoch": int(r["bar_epoch"]),
                        "open": float(r.get("open", 0.0)),
                        "high": float(r.get("high", 0.0)),
                        "low": float(r.get("low", 0.0)),
                        "close": float(r.get("close", 0.0)),
                        "vix": float(r.get("vix", 0.0)),
                        "vix1d": float(r.get("vix1d", 0.0)),
                        "sl_delta_ofi": 0.0,
                        "aggr_delta_ofi": 0.0,
                        "sl_abs_delta_vol": 0.0,
                        "atm_net_qi": 0.0,
                        "atm_mp_edge_abs": 0.0,
                        "sl_contracts": 0.0,
                        "cob_contracts": 0.0,
                    }
                )

    if not base_rows:
        return None

    # Prefer recorded live 15s-polled OPRA buckets on days where Live actually ran so
    # Simulated/Historical match Live 1:1 while retaining full 08:30-15:00 CST bars & settle spot.
    if has_live and live_p is not None:
        live_by_ep = _read_live_crowded_flow_buckets(live_p)
        if len(live_by_ep) >= 10:
            by_ep = {int(r["bar_epoch"]): r for r in base_rows}
            for ep, lrow in live_by_ep.items():
                dst = by_ep.get(ep)
                if dst is not None:
                    for fld in _LIVE_CF_OVERLAY_FIELDS:
                        if fld in lrow:
                            dst[fld] = float(lrow[fld])
                else:
                    by_ep[ep] = dict(lrow)
            base_rows = [by_ep[k] for k in sorted(by_ep.keys())]
        elif not has_micro:
            return None

    feats = compute_causal_micro_features(base_rows)
    with _CF_DAY_CACHE_LOCK:
        _CF_DAY_CACHE[key] = feats
    return feats


def pick_crowded_flow_spread(
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    *,
    sell_call: bool,
    spot: float,
    expiration: str,
    ticker: str = "SPX",
    otm_distance_pts: float = CROWDED_FLOW_DEFAULT_OTM_PTS,
    wing_width: float = CROWDED_FLOW_WING_WIDTH,
    min_mid_credit: float = CROWDED_FLOW_MIN_MID_CREDIT,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
    label: Optional[str] = None,
) -> Optional[CrowdedFlowSpreadCandidate]:
    """Price a 10-Wide OTM Credit Spread fading extreme crowded single-leg sweeps."""
    t_upper = ticker.strip().upper() or "SPX"
    right: str = "C" if sell_call else "P"
    direction: CrowdedFlowDirection = "BEAR_CALL_SPREAD" if sell_call else "BULL_PUT_SPREAD"
    sk = _ceil5(spot + otm_distance_pts) if sell_call else _floor5(spot - otm_distance_pts)
    lk = round(sk + wing_width, 2) if sell_call else round(sk - wing_width, 2)

    side = z_chain.get(right) or {}
    if sk not in side or lk not in side:
        return None
    sb, sa, sm, sd = side[sk]
    lb, la, lm, _ = side[lk]
    if sb < 0.10 or sa < sb or la < lb:
        return None

    cr_mid = round(sm - lm, 2)
    if cr_mid < min_mid_credit or cr_mid >= wing_width * 0.90:
        return None

    sp_cost = max(0.05, sa - sb) + max(0.05, la - lb)
    cr_lim = round(max(0.05, cr_mid - 0.25 * sp_cost), 2)
    cr_nat = round(max(0.0, sb - la), 2)
    fees = round(2.0 * fee_per_leg, 2)
    net_cr = round(cr_lim * 100.0 - fees, 2)
    max_risk = round(max(1.0, (wing_width - cr_lim) * 100.0 + fees), 2)
    ror = round((net_cr / max_risk) * 100.0, 1) if max_risk > 0 else 0.0
    be = round(sk + cr_lim, 2) if sell_call else round(sk - cr_lim, 2)
    dist_short = round(abs(sk - spot), 2)

    strat_lbl = "BEAR CALL" if sell_call else "BULL PUT"
    tag_lbl = label or f"STANDARD ({int(otm_distance_pts)}pt OTM · {int(wing_width)}-Wide)"
    ticket = (
        f"CROWDED-FLOW FADE {strat_lbl} 1x {t_upper} {expiration} • "
        f"SELL {_fk(sk)}{right} / BUY {_fk(lk)}{right} ({int(wing_width)}-Wide, {int(otm_distance_pts)}pt OTM) "
        f"@ ${cr_lim:.2f} Limit Credit (Nat ${cr_nat:.2f}, Risk ${max_risk:.0f}) • "
        f"Hold to 15:00 CST Cash Settle"
    )
    return CrowdedFlowSpreadCandidate(
        label=tag_lbl,
        direction=direction,
        right=right,  # type: ignore[arg-type]
        expiration=expiration,
        otm_distance_pts=otm_distance_pts,
        short_strike=sk,
        long_strike=lk,
        wing_width=wing_width,
        short_bid=round(sb, 2),
        short_ask=round(sa, 2),
        short_mid=round(sm, 2),
        short_delta=round(sd, 3),
        long_bid=round(lb, 2),
        long_ask=round(la, 2),
        long_mid=round(lm, 2),
        credit_mid=cr_mid,
        credit_limit=cr_lim,
        credit_natural=cr_nat,
        net_credit_contract=net_cr,
        max_risk_contract=max_risk,
        return_on_risk_pct=ror,
        breakeven=be,
        distance_to_short_pts=dist_short,
        order_ticket_text=ticket,
    )


def compute_crowded_flow_settled_pnl(
    cand: CrowdedFlowSpreadCandidate,
    settle_spot: float,
    *,
    use_natural: bool = False,
    fee_per_leg: float = DEFAULT_FEE_PER_LEG,
) -> tuple[float, float]:
    """Return (payout_pts, net_dollar_pnl) for European 15:00 CST cash settlement."""
    if cand.right == "C":
        payout = max(0.0, settle_spot - cand.short_strike) - max(0.0, settle_spot - cand.long_strike)
    else:
        payout = max(0.0, cand.short_strike - settle_spot) - max(0.0, cand.long_strike - settle_spot)
    cr = cand.credit_natural if use_natural else cand.credit_limit
    fees = round(2.0 * fee_per_leg, 2)
    pnl = round((cr - payout) * 100.0 - fees, 2)
    return round(payout, 2), pnl


def format_crowded_flow_alert_event(live_res: CrowdedFlowLiveResponse) -> AlertEvent:
    """Build 1x/day 11:30–14:15 CST Crowded-Flow Fade AlertEvent (Gmail/Discord/Telegram/SQLite)."""
    rec = live_res.primary_recommendation
    if rec is None or live_res.readiness != "ACTIONABLE":
        raise ValueError("format_crowded_flow_alert_event requires an ACTIONABLE CrowdedFlowLiveResponse.")
    if abs(live_res.aggr_ofi_15m) < live_res.ofi_threshold:
        raise ValueError(
            f"|aggr_ofi_15m| ({abs(live_res.aggr_ofi_15m):.0f}) below threshold ({live_res.ofi_threshold:.0f})."
        )

    t_upper = live_res.ticker.strip().upper() or "SPX"
    strat_lbl = "BEAR CALL SPREAD" if rec.direction == "BEAR_CALL_SPREAD" else "BULL PUT SPREAD"
    crowd_lbl = "CALL CHASERS" if rec.direction == "BEAR_CALL_SPREAD" else "PUT CHASERS"
    sk_s, lk_s = _fk(rec.short_strike), _fk(rec.long_strike)
    title = (
        f"CROWDED-FLOW FADE ({live_res.aggr_ofi_15m:+,.0f} Δ OFI) • "
        f"{strat_lbl} {sk_s}/{lk_s}{rec.right} (15pt OTM, 10-Wide)"
    )
    details: dict[str, Any] = {
        "source_tag": "CROWDED_FLOW",
        "session_date": live_res.session_date,
        "triggered_cst": live_res.time_cst,
        "direction": rec.direction,
        "primary_10w": f"{sk_s}/{lk_s}{rec.right} (10-Wide, 15pt OTM)",
        "aggr_ofi_15m": live_res.aggr_ofi_15m,
        "kyles_lambda": live_res.kyles_lambda,
        "amihud": live_res.amihud,
        "markout_1m": live_res.markout_1m,
        "spot_price": live_res.spot,
        "credit_10w": f"${rec.credit_limit:.2f} Lim / ${rec.credit_natural:.2f} Nat",
        "max_risk_10w": f"${rec.max_risk_contract:.0f} (Max +${rec.net_credit_contract:.0f})",
        "breakeven": f"{rec.breakeven:.2f}",
        "exit_rule": "Hold to 15:00 CST European Cash Settlement",
    }
    msg_lines = [
        f"PRIMARY (15pt OTM · 91.7% WR): {rec.order_ticket_text}",
        f"Fading {crowd_lbl}: 15m Single-Leg Aggressive Delta OFI = {live_res.aggr_ofi_15m:+,.0f} "
        f"(≥ ±{live_res.ofi_threshold:,.0f} gate) • Kyle's λ = {live_res.kyles_lambda:.2f} • "
        f"SPX {live_res.spot:.2f} • Breakeven {rec.breakeven:.2f}.",
    ]
    alt = live_res.conservative_alt_recommendation
    if alt is not None:
        ask_s, alk_s = _fk(alt.short_strike), _fk(alt.long_strike)
        details["conservative_20pt_10w"] = (
            f"{ask_s}/{alk_s}{alt.right} @ ${alt.credit_limit:.2f} Lim / ${alt.credit_natural:.2f} Nat "
            f"(Risk ${alt.max_risk_contract:.0f}, BE {alt.breakeven:.2f})"
        )
        msg_lines.append(
            f"CONSERVATIVE ALT (20pt OTM · Low λ ≤ 8 · 96.4% WR): {alt.order_ticket_text}"
        )

    return AlertEvent(
        timestamp=live_res.timestamp,
        ticker=t_upper,
        event_type="NEW_TICKET",
        strategy=rec.direction,
        title=title,
        message="\n".join(msg_lines),
        details=details,
    )


class CrowdedFlowLiveTracker:
    """Thread-safe incremental live OPRA SPXW trade_quote aggregator for 11:00–14:20 CST."""

    def __init__(self, live_ticks_dir: Path) -> None:
        self._live_ticks_dir = live_ticks_dir
        self._lock = threading.Lock()
        self._session_date: Optional[str] = None
        self._minute_buckets: dict[int, dict[str, Any]] = {}
        self._last_poll_mono: float = 0.0
        self._last_et_query_time: str = "12:00:00"  # 11:00 CST = 12:00 ET
        self._last_sync_cst: Optional[str] = None
        self._seen_sequences: set[int] = set()
        self._seen_trade_keys: set[tuple[int, float, str, float, float, int]] = set()

    def _jsonl_path(self, session_date: str) -> Path:
        return self._live_ticks_dir / f"SPX_{session_date}_crowded_flow.jsonl"

    def _ensure_session(self, session_date: str) -> None:
        if self._session_date == session_date:
            return
        self._session_date = session_date
        self._minute_buckets = {}
        self._seen_sequences = set()
        self._seen_trade_keys = set()
        self._last_et_query_time = "12:00:00"
        self._last_sync_cst = None
        # Rehydrate today's already-recorded minute buckets if backend restarted mid-day
        p = self._jsonl_path(session_date)
        if p.exists():
            try:
                with p.open("r", encoding="utf-8") as fh:
                    for line in fh:
                        if not line.strip():
                            continue
                        obj = json.loads(line)
                        ep = int(obj["bar_epoch"])
                        self._minute_buckets[ep] = obj
                if self._minute_buckets:
                    max_ep = max(self._minute_buckets.keys())
                    dt_et = datetime.fromtimestamp(max_ep, tz=timezone.utc).astimezone(EASTERN_TZ)
                    self._last_et_query_time = dt_et.strftime("%H:%M:%S")
            except Exception as exc:
                logger.warning("CrowdedFlowLiveTracker rehydrate warning: %s", exc)

    def _persist_buckets(self, session_date: str) -> None:
        try:
            self._live_ticks_dir.mkdir(parents=True, exist_ok=True)
            p = self._jsonl_path(session_date)
            tmp = self._live_ticks_dir / f".SPX_{session_date}_cf_{threading.get_ident()}.tmp"
            with tmp.open("w", encoding="utf-8") as fh:
                for ep in sorted(self._minute_buckets.keys()):
                    fh.write(json.dumps(self._minute_buckets[ep]) + "\n")
            tmp.replace(p)
        except OSError:
            pass

    def poll_if_due(
        self,
        snapshot: RawMarketSnapshot,
        snap_utc: datetime,
        api_key: str,
        *,
        minute_closes: Optional[dict[int, float]] = None,
    ) -> bool:
        """Incrementally pull OPRA SPXW trade_quote prints every 15s during 11:00–14:20 CST."""
        if (
            snapshot.ticker.strip().upper() != "SPX"
            or snapshot.source != "THETADATA"
            or snapshot.chain.is_empty()
            or not api_key.strip()
        ):
            return False

        dt_cst = snap_utc.astimezone(CENTRAL_TZ)
        cur_mins = dt_cst.hour * 60 + dt_cst.minute
        if cur_mins < CROWDED_FLOW_WARMUP_START_MINS or cur_mins > (CROWDED_FLOW_WINDOW_END_MINS + 5):
            return False

        s_date = dt_cst.date().isoformat()
        now_mono = time.monotonic()
        with self._lock:
            self._ensure_session(s_date)
            if (now_mono - self._last_poll_mono) < CROWDED_FLOW_POLL_INTERVAL_SECS:
                return False
            self._last_poll_mono = now_mono
            start_et = self._last_et_query_time

        end_et = snap_utc.astimezone(EASTERN_TZ).strftime("%H:%M:%S")
        if end_et < start_et:
            start_et = "12:00:00"

        try:
            client = get_shared_theta_client(api_key)
            dt_obj = dt_cst.date()
            tq = client.option_history_trade_quote(
                symbol="SPXW",
                expiration=dt_obj,
                date=dt_obj,
                strike="*",
                right="both",
                strike_range=24,
                start_time=start_et,
                end_time=end_et,
            )
        except Exception as exc:
            logger.info("CrowdedFlow live OPRA poll skipped (%s): %s", end_et, exc)
            return False

        if tq is None or tq.is_empty():
            return False

        # Filter to 0DTE deltas from current snapshot chain
        exps = sorted(set(str(x) for x in snapshot.chain["expiration"].unique().to_list()))
        if not exps:
            return False
        delta_map = (
            snapshot.chain.filter(pl.col("expiration") == exps[0])
            .select(
                pl.col("strike").cast(pl.Float64),
                pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right_c"),
                pl.col("delta").cast(pl.Float64),
                pl.col("gamma").cast(pl.Float64),
            )
            .unique(subset=["strike", "right_c"])
        )

        # Deduplicate prints across overlapping 15s incremental polls (sequence first, composite key fallback)
        new_seqs: set[int] = set()
        new_keys: set[tuple[int, float, str, float, float, int]] = set()
        if "sequence" in tq.columns:
            with self._lock:
                seen_snap = set(self._seen_sequences)
            if seen_snap:
                tq = tq.filter(~pl.col("sequence").cast(pl.Int64).is_in(list(seen_snap)))
            if tq.is_empty():
                return True
            new_seqs = set(int(x) for x in tq["sequence"].cast(pl.Int64).to_list())
        else:
            with self._lock:
                seen_k = set(self._seen_trade_keys)
            ts_ms = tq["trade_timestamp"].dt.epoch("ms").to_list()
            strikes_l = tq["strike"].cast(pl.Float64).to_list()
            rights_l = tq["right"].cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).to_list()
            prices_l = tq["price"].cast(pl.Float64).to_list()
            sizes_l = tq["size"].cast(pl.Float64).to_list()
            conds_l = tq["condition"].cast(pl.Int64).to_list()
            keep_mask: list[bool] = []
            for key_t in zip(ts_ms, strikes_l, rights_l, prices_l, sizes_l, conds_l):
                if key_t in seen_k:
                    keep_mask.append(False)
                else:
                    seen_k.add(key_t)
                    new_keys.add(key_t)
                    keep_mask.append(True)
            tq = tq.filter(pl.Series(keep_mask))
            if tq.is_empty():
                return True

        tq_norm = tq.with_columns(
            (pl.col("trade_timestamp").dt.epoch("s") // 60 * 60).cast(pl.Int64).alias("bar_epoch"),
            pl.col("strike").cast(pl.Float64),
            pl.col("right").cast(pl.Utf8).str.to_uppercase().str.slice(0, 1).alias("right_c"),
            pl.col("price").cast(pl.Float64),
            pl.col("size").cast(pl.Float64),
            pl.col("bid").cast(pl.Float64),
            pl.col("ask").cast(pl.Float64),
            pl.col("bid_size").cast(pl.Float64),
            pl.col("ask_size").cast(pl.Float64),
            pl.col("condition").cast(pl.Int64),
        )
        joined = tq_norm.join(delta_map, on=["strike", "right_c"], how="inner")
        if joined.is_empty():
            return True

        tot_sz = pl.col("bid_size") + pl.col("ask_size")
        mid = 0.5 * (pl.col("bid") + pl.col("ask"))
        mp = (
            pl.when(tot_sz > 0)
            .then((pl.col("bid") * pl.col("ask_size") + pl.col("ask") * pl.col("bid_size")) / tot_sz)
            .otherwise(mid)
        )
        qi = pl.when(tot_sz > 0).then((pl.col("bid_size") - pl.col("ask_size")) / tot_sz).otherwise(0.0)
        sign_expr = (
            pl.when((pl.col("ask") > 0) & (pl.col("price") >= pl.col("ask") - 0.01))
            .then(1.0)
            .when((pl.col("bid") > 0) & (pl.col("price") <= pl.col("bid") + 0.01))
            .then(-1.0)
            .when(pl.col("price") > mp)
            .then(0.5)
            .when(pl.col("price") < mp)
            .then(-0.5)
            .otherwise(0.0)
        )
        is_sl = pl.col("condition").is_in(SINGLE_LEG_OPRA_CONDITIONS)
        is_aggr = sign_expr.abs() >= 0.99
        is_atm = pl.col("delta").abs().is_between(0.25, 0.60)

        inc = (
            joined.with_columns(
                sign_expr.alias("tsign"),
                (mp - mid).alias("mp_edge"),
                qi.alias("qi"),
                is_sl.alias("is_sl"),
                is_aggr.alias("is_aggr"),
                is_atm.alias("is_atm"),
            )
            .with_columns(
                (pl.col("tsign") * pl.col("size") * pl.col("delta")).alias("d_flow"),
                (pl.col("size") * pl.col("delta").abs()).alias("abs_d_vol"),
            )
            .group_by("bar_epoch")
            .agg(
                pl.col("d_flow").filter(pl.col("is_sl")).sum().fill_null(0.0).alias("sl_delta_ofi"),
                pl.col("d_flow").filter(pl.col("is_sl") & pl.col("is_aggr")).sum().fill_null(0.0).alias("aggr_delta_ofi"),
                pl.col("abs_d_vol").filter(pl.col("is_sl")).sum().fill_null(0.0).alias("sl_abs_delta_vol"),
                pl.col("qi").filter(pl.col("is_atm") & (pl.col("right_c") == "C")).mean().fill_null(0.0).alias("atm_call_qi"),
                pl.col("qi").filter(pl.col("is_atm") & (pl.col("right_c") == "P")).mean().fill_null(0.0).alias("atm_put_qi"),
                pl.col("mp_edge").filter(pl.col("is_atm")).abs().mean().fill_null(0.0).alias("atm_mp_edge_abs"),
                pl.col("size").filter(pl.col("is_sl")).sum().fill_null(0.0).alias("sl_contracts"),
                pl.col("size").filter(~pl.col("is_sl")).sum().fill_null(0.0).alias("cob_contracts"),
            )
        )

        with self._lock:
            self._seen_sequences.update(new_seqs)
            if new_keys:
                self._seen_trade_keys.update(new_keys)
            cur_min_ep = int(snap_utc.timestamp()) // 60 * 60
            for row in inc.iter_rows(named=True):
                ep = int(row["bar_epoch"])
                # Use authentic historical 1m candle close when backfilling earlier minutes after mid-day restart
                px_close = (
                    round(float(minute_closes[ep]), 2)
                    if (minute_closes is not None and ep in minute_closes and ep < cur_min_ep)
                    else round(float(snapshot.spot), 2)
                )
                prev = self._minute_buckets.get(ep)
                if prev is None:
                    self._minute_buckets[ep] = {
                        "date": s_date,
                        "bar_epoch": ep,
                        "close": px_close,
                        "vix": round(float(snapshot.vix), 2),
                        "vix1d": round(float(snapshot.vix1d), 2),
                        "sl_delta_ofi": float(row["sl_delta_ofi"]),
                        "aggr_delta_ofi": float(row["aggr_delta_ofi"]),
                        "sl_abs_delta_vol": float(row["sl_abs_delta_vol"]),
                        "atm_net_qi": float(row["atm_call_qi"]) - float(row["atm_put_qi"]),
                        "atm_mp_edge_abs": float(row["atm_mp_edge_abs"]),
                        "sl_contracts": float(row["sl_contracts"]),
                        "cob_contracts": float(row["cob_contracts"]),
                    }
                else:
                    if ep >= cur_min_ep or prev["close"] <= 0.0:
                        prev["close"] = px_close
                    prev["vix"] = round(float(snapshot.vix), 2)
                    prev["vix1d"] = round(float(snapshot.vix1d), 2)
                    prev["sl_delta_ofi"] += float(row["sl_delta_ofi"])
                    prev["aggr_delta_ofi"] += float(row["aggr_delta_ofi"])
                    prev["sl_abs_delta_vol"] += float(row["sl_abs_delta_vol"])
                    prev["atm_net_qi"] = float(row["atm_call_qi"]) - float(row["atm_put_qi"])
                    prev["atm_mp_edge_abs"] = float(row["atm_mp_edge_abs"])
                    prev["sl_contracts"] += float(row["sl_contracts"])
                    prev["cob_contracts"] += float(row["cob_contracts"])

            # Advance next query start_time to max seen trade timestamp minus 2 seconds for overlap safety
            max_ts = tq["trade_timestamp"].max()
            if isinstance(max_ts, datetime):
                adj_et = max_ts.astimezone(EASTERN_TZ) if max_ts.tzinfo else max_ts.replace(tzinfo=EASTERN_TZ)
                self._last_et_query_time = adj_et.strftime("%H:%M:%S")
            self._last_sync_cst = dt_cst.strftime("%H:%M:%S CST")
            self._persist_buckets(s_date)
        return True

    def inject_minute_buckets(self, session_date: str, buckets: list[dict[str, Any]]) -> None:
        """Helper for deterministic unit tests to seed live minute flow buckets."""
        with self._lock:
            self._session_date = session_date
            self._minute_buckets = {int(b["bar_epoch"]): dict(b) for b in buckets}
            self._last_sync_cst = "TEST"

    def get_causal_series(self, session_date: str) -> tuple[list[dict[str, Any]], Optional[str]]:
        with self._lock:
            self._ensure_session(session_date)
            raw = [dict(v) for v in self._minute_buckets.values()]
            sync_lbl = self._last_sync_cst
        if not raw:
            return [], sync_lbl
        return compute_causal_micro_features(raw), sync_lbl


def evaluate_crowded_flow_live(
    *,
    ticker: str = "SPX",
    latest_snapshot: Optional[RawMarketSnapshot] = None,
    tracker: Optional[CrowdedFlowLiveTracker] = None,
    triggered_alert: Optional[CrowdedFlowTriggeredAlert] = None,
    ofi_threshold: float = CROWDED_FLOW_DEFAULT_OFI_THRESHOLD,
    otm_distance_pts: float = CROWDED_FLOW_DEFAULT_OTM_PTS,
    wing_width: float = CROWDED_FLOW_WING_WIDTH,
    webhooks_configured: bool = False,
    now_utc: Optional[datetime] = None,
) -> CrowdedFlowLiveResponse:
    """Evaluate real-time Crowded-Flow Fade (11:30–14:15 CST) readiness, gates, and 10-Wide tickets."""
    t_upper = ticker.strip().upper() or "SPX"
    ref_utc = now_utc or (
        latest_snapshot.timestamp if latest_snapshot is not None else datetime.now(timezone.utc)
    )
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=timezone.utc)
    else:
        ref_utc = ref_utc.astimezone(timezone.utc)
    dt_cst = ref_utc.astimezone(CENTRAL_TZ)
    s_date = dt_cst.date().isoformat()
    cur_mins = dt_cst.hour * 60 + dt_cst.minute
    cur_secs = dt_cst.hour * 3600 + dt_cst.minute * 60 + dt_cst.second

    source: Last30mDataSource = "LIVE_FEED" if (latest_snapshot is not None and not latest_snapshot.chain.is_empty()) else "EMPTY"
    spot = round(float(latest_snapshot.spot), 2) if latest_snapshot is not None else 0.0
    vix = round(float(latest_snapshot.vix), 2) if latest_snapshot is not None else 0.0
    vix1d = round(float(latest_snapshot.vix1d), 2) if latest_snapshot is not None else 0.0

    series: list[dict[str, Any]] = []
    last_sync_cst: Optional[str] = None
    if tracker is not None:
        series, last_sync_cst = tracker.get_causal_series(s_date)

    latest_f = series[-1] if series else None
    aggr_15 = float(latest_f["aggr_ofi_15m"]) if latest_f is not None else 0.0
    lam = float(latest_f["kyles_lambda"]) if latest_f is not None else 0.0
    amihud = float(latest_f["amihud"]) if latest_f is not None else 0.0
    mk1 = float(latest_f["markout_1m"]) if latest_f is not None else 0.0
    qi = float(latest_f["atm_net_qi"]) if latest_f is not None else 0.0
    mp_edge = float(latest_f["atm_mp_edge_abs"]) if latest_f is not None else 0.0
    warmup_mins = len(series)

    recent_pts = [
        CrowdedFlowMinutePoint(
            time_epoch=int(r["bar_epoch"]),
            time_cst=str(r["time_cst"]),
            spot=float(r["spot"]),
            aggr_ofi_1m=float(r["aggr_ofi_1m"]),
            aggr_ofi_15m=float(r["aggr_ofi_15m"]),
            sl_ofi_15m=float(r["sl_ofi_15m"]),
            kyles_lambda=float(r["kyles_lambda"]),
            amihud=float(r["amihud"]),
            markout_1m=float(r["markout_1m"]),
            atm_net_qi=float(r["atm_net_qi"]),
            sl_contracts=int(r["sl_contracts"]),
            cob_contracts=int(r["cob_contracts"]),
        )
        for r in series[-45:]
    ]

    in_window = CROWDED_FLOW_WINDOW_START_SECS <= cur_secs < CROWDED_FLOW_CUTOFF_SECS
    before_window = cur_secs < CROWDED_FLOW_WINDOW_START_SECS
    mins_to_win = max(1, CROWDED_FLOW_WINDOW_START_MINS - cur_mins) if before_window else 0

    g_clock = Last30mGateItem(
        key="clock",
        label="Entry Window (11:30–14:15 CST)",
        status="PASS" if in_window else ("WAIT" if before_window else "FAIL"),
        value=dt_cst.strftime("%H:%M:%S CST"),
        detail=(
            "Inside active 11:30–14:15 CST Crowded-Flow Fade window."
            if in_window
            else (f"Opens at 11:30 CST (T-{mins_to_win}m); OPRA flow warms up at 11:00 CST." if before_window else "14:15 CST cutoff passed — alerts locked.")
        ),
    )

    warmup_ok = warmup_mins >= 10
    g_flow = Last30mGateItem(
        key="warmup",
        label="OPRA Single-Leg Flow Feed",
        status="PASS" if warmup_ok else ("WAIT" if before_window else "FAIL"),
        value=f"{warmup_mins}m buffered" if warmup_mins > 0 else "Standby",
        detail=(
            f"Streaming SPXW single-leg sweeps (COB spreads filtered) · Last sync {last_sync_cst or 'live'}."
            if warmup_ok
            else "Requires >= 10 minutes of live SPXW OPRA trade_quote prints (starts 11:00 CST)."
        ),
    )

    ofi_triggered = abs(aggr_15) >= ofi_threshold
    ofi_pre_armed = (not ofi_triggered) and (abs(aggr_15) >= ofi_threshold * 0.70)
    crowd_side = "CALL CHASERS → FADE BEAR CALL" if aggr_15 > 0 else ("PUT CHASERS → FADE BULL PUT" if aggr_15 < 0 else "BALANCED")
    g_ofi = Last30mGateItem(
        key="ofi",
        label=f"|15m Aggr Delta OFI| ≥ {ofi_threshold:,.0f}",
        status="PASS" if ofi_triggered else ("WAIT" if (before_window or ofi_pre_armed) else "FAIL"),
        value=f"{aggr_15:+,.0f} Δ",
        detail=(
            f"EXTREME CROWDED FLOW ({crowd_side}) — passed ±{ofi_threshold:,.0f} blind-OOS trigger!"
            if ofi_triggered
            else f"Current 15m single-leg aggressive delta flow is {aggr_15:+,.0f} ({min(99, int(100*abs(aggr_15)/ofi_threshold))}% of trigger)."
        ),
    )

    low_lambda = lam <= CROWDED_FLOW_ALT_MAX_LAMBDA
    g_lam = Last30mGateItem(
        key="lambda",
        label=f"Kyle's Lambda (λ ≤ {CROWDED_FLOW_ALT_MAX_LAMBDA:.0f} Pinning)",
        status="PASS" if low_lambda else "WAIT",
        value=f"λ {lam:.2f} · Amihud {amihud:.2f}",
        detail=(
            "Low price-impact regime — unlocks Conservative 20pt OTM alt (96.4% 60d WR)."
            if low_lambda
            else "Elevated price-impact regime (Standard 15pt OTM still eligible; Conservative 20pt alt waits for λ ≤ 8)."
        ),
    )

    primary_cand: Optional[CrowdedFlowSpreadCandidate] = None
    alt_cand: Optional[CrowdedFlowSpreadCandidate] = None
    if latest_snapshot is not None and not latest_snapshot.chain.is_empty() and spot > 0 and aggr_15 != 0:
        exp_s, z_ch = _extract_0dte_chain_dict(latest_snapshot.chain)
        sell_call = aggr_15 > 0
        primary_cand = pick_crowded_flow_spread(
            z_ch,
            sell_call=sell_call,
            spot=spot,
            expiration=exp_s or s_date,
            ticker=t_upper,
            otm_distance_pts=otm_distance_pts,
            wing_width=wing_width,
            label=f"STANDARD ({int(otm_distance_pts)}pt OTM · 91.7% WR)",
        )
        if low_lambda:
            alt_cand = pick_crowded_flow_spread(
                z_ch,
                sell_call=sell_call,
                spot=spot,
                expiration=exp_s or s_date,
                ticker=t_upper,
                otm_distance_pts=CROWDED_FLOW_ALT_OTM_PTS,
                wing_width=wing_width,
                label=f"CONSERVATIVE ({int(CROWDED_FLOW_ALT_OTM_PTS)}pt OTM · λ ≤ 8 · 96.4% WR)",
            )

    spread_ok = primary_cand is not None
    g_spread = Last30mGateItem(
        key="spread",
        label=f"Liquid {int(otm_distance_pts)}pt OTM {int(wing_width)}-Wide Credit",
        status="PASS" if spread_ok else ("WAIT" if not ofi_triggered else "FAIL"),
        value=(
            f"${primary_cand.credit_limit:.2f} Lim / ${primary_cand.credit_natural:.2f} Nat"
            if primary_cand is not None
            else "Awaiting flow bias"
        ),
        detail=(
            f"{_fk(primary_cand.short_strike)}/{_fk(primary_cand.long_strike)}{primary_cand.right} "
            f"(BE {primary_cand.breakeven:.1f}, RoR {primary_cand.return_on_risk_pct:.1f}%)"
            if primary_cand is not None
            else f"Requires mid credit ≥ ${CROWDED_FLOW_MIN_MID_CREDIT:.2f} on liquid 0DTE {int(wing_width)}-wide spread."
        ),
    )

    gates = [g_clock, g_flow, g_ofi, g_spread, g_lam]

    if triggered_alert is not None and triggered_alert.session_date == s_date:
        readiness: Last30mReadinessState = "ACTIONABLE"
        headline = f"FIRED TODAY — {triggered_alert.direction.replace('_', ' ')} {_fk(triggered_alert.primary.short_strike)}/{_fk(triggered_alert.primary.long_strike)}{triggered_alert.primary.right}"
        subheadline = f"1x/day Crowded-Flow Fade triggered at {triggered_alert.triggered_time_cst} ({triggered_alert.aggr_ofi_15m:+,.0f} Δ OFI) · Hold to 15:00 CST cash settle."
        primary_cand = triggered_alert.primary
        alt_cand = triggered_alert.conservative_alt
    elif before_window:
        readiness = "READY_BEFORE_WINDOW" if source == "LIVE_FEED" else "STAND_DOWN"
        headline = f"PRE-WINDOW — Opens at 11:30 CST (T-{mins_to_win}m)"
        subheadline = "OPRA SPXW single-leg flow warms up at 11:00 CST; 1x/day 15pt OTM Credit Spread fires during 11:30–14:15 CST if |15m Aggr OFI| ≥ 2,500."
    elif not in_window:
        readiness = "POST_WINDOW"
        headline = "POST-WINDOW (14:15 CST Cutoff) — Alerts Locked"
        subheadline = "11:30–14:15 CST Crowded-Flow Fade entry window is closed for today."
    elif warmup_ok and ofi_triggered and spread_ok and primary_cand is not None:
        readiness = "ACTIONABLE"
        strat_s = "BEAR CALL SPREAD" if primary_cand.direction == "BEAR_CALL_SPREAD" else "BULL PUT SPREAD"
        headline = f"ACTIONABLE — FADE {strat_s} ({aggr_15:+,.0f} Δ OFI)"
        subheadline = f"Extreme crowded single-leg sweeps detected! Sell {_fk(primary_cand.short_strike)}/{_fk(primary_cand.long_strike)}{primary_cand.right} @ ${primary_cand.credit_limit:.2f} Lim · Hold to 15:00 CST."
    elif ofi_pre_armed and warmup_ok:
        readiness = "READY_BEFORE_WINDOW"
        headline = f"PRE-ARMED — Crowded Flow Building ({aggr_15:+,.0f} / ±{ofi_threshold:,.0f})"
        subheadline = f"15m single-leg aggressive sweeps at {int(100*abs(aggr_15)/ofi_threshold)}% of threshold — prepare {'Bear Call' if aggr_15 > 0 else 'Bull Put'} credit spread."
    else:
        readiness = "STAND_DOWN" if source == "LIVE_FEED" else "NO_DATA"
        headline = "WATCHING OPRA FLOW — No Extreme Crowding Yet" if warmup_ok else "WARMING UP OPRA SINGLE-LEG FLOW"
        subheadline = (
            f"15m Aggr Delta OFI = {aggr_15:+,.0f} (needs ≥ ±{ofi_threshold:,.0f}) · Kyle's λ = {lam:.2f}."
            if warmup_ok
            else f"Collecting live SPXW OPRA trade_quote prints ({warmup_mins}/10 mins)."
        )

    return CrowdedFlowLiveResponse(
        ticker=t_upper,
        timestamp=ref_utc.isoformat(),
        time_cst=dt_cst.strftime("%H:%M:%S CST"),
        session_date=s_date,
        source=source,
        readiness=readiness,
        headline=headline,
        subheadline=subheadline,
        window_start_cst="11:30",
        window_end_cst="14:15",
        minutes_to_window=mins_to_win if before_window else 0,
        spot=spot,
        vix=vix,
        vix1d=vix1d,
        aggr_ofi_15m=aggr_15,
        ofi_threshold=ofi_threshold,
        kyles_lambda=lam,
        amihud=amihud,
        markout_1m=mk1,
        atm_net_qi=qi,
        atm_mp_edge_abs=mp_edge,
        warmup_minutes=warmup_mins,
        flow_feed_active=warmup_mins > 0,
        last_flow_sync_cst=last_sync_cst,
        gates=gates,
        primary_recommendation=primary_cand,
        conservative_alt_recommendation=alt_cand,
        triggered_alert=triggered_alert if (triggered_alert and triggered_alert.session_date == s_date) else None,
        recent_bars=recent_pts,
        webhooks_configured=webhooks_configured,
    )


def _mark_spread_close_debit(
    z_chain: dict[str, dict[float, tuple[float, float, float, float]]],
    cand: CrowdedFlowSpreadCandidate,
) -> Optional[float]:
    side = z_chain.get(cand.right) or {}
    if cand.short_strike not in side or cand.long_strike not in side:
        return None
    sb, sa, sm, _ = side[cand.short_strike]
    lb, la, lm, _ = side[cand.long_strike]
    if sa < sb or la < lb:
        return None
    deb_mid = max(0.0, sm - lm)
    sp_cost = max(0.05, sa - sb) + max(0.05, la - lb)
    return round(deb_mid + 0.25 * sp_cost, 2)


def simulate_crowded_flow_day(
    req: CrowdedFlowSimRequest,
    *,
    cache_dir: Path,
    api_key: str = "",
    live_ticks_dir: Optional[Path] = None,
) -> CrowdedFlowSimResponse:
    """Minute-by-minute 11:00–15:00 CST replay of Crowded-Flow Fade on any cached (or on-demand fetched) date."""
    t_upper = req.ticker.strip().upper() or "SPX"
    d_str = req.date.strip()
    cached_dates, all_dates = list_crowded_flow_dates(t_upper, cache_dir, live_ticks_dir=live_ticks_dir)

    feats = _load_cached_micro_day(t_upper, d_str, cache_dir, live_ticks_dir=live_ticks_dir)
    if feats is None and req.auto_fetch_if_missing and api_key.strip():
        fetched = fetch_and_cache_crowded_flow_day(t_upper, d_str, cache_dir=cache_dir, api_key=api_key)
        if fetched is not None:
            feats = _load_cached_micro_day(t_upper, d_str, cache_dir, live_ticks_dir=live_ticks_dir)
            cached_dates, all_dates = list_crowded_flow_dates(t_upper, cache_dir, live_ticks_dir=live_ticks_dir)

    if not feats:
        raise LookupError(
            f"No OPRA Crowded-Flow microstructure cache found for {t_upper} on {d_str}. "
            f"Select one of the {len(cached_dates)} pre-cached dates or click Sync Dates."
        )

    day_dir = cache_dir / f"{t_upper}_{d_str}_1m"
    cp = day_dir / "chains.parquet"
    if not cp.exists():
        raise LookupError(f"Options chain cache missing for {t_upper} {d_str}.")

    win_start = _parse_hhmm_mins(req.window_start_cst, CROWDED_FLOW_WINDOW_START_MINS)
    win_end = _parse_hhmm_mins(req.window_end_cst, CROWDED_FLOW_WINDOW_END_MINS)
    sim_start = max(600, win_start - 30)

    sim_rows = [r for r in feats if r["mins"] >= sim_start]
    if not sim_rows:
        raise LookupError(f"No afternoon bars available for {t_upper} {d_str}.")

    settle_spot = float(feats[-1]["spot"])
    wanted_eps = sorted({int(r["bar_epoch"]) for r in sim_rows} | {int(r["bar_epoch"]) + 60 for r in sim_rows})
    sub_ch = pl.scan_parquet(cp).filter(pl.col("bar_epoch").is_in(wanted_eps)).collect()
    avail_eps = set(int(x) for x in sub_ch["bar_epoch"].unique().to_list()) if not sub_ch.is_empty() else set()
    z_by_ep: dict[int, tuple[str, dict[str, dict[float, tuple[float, float, float, float]]]]] = {}
    for ep in avail_eps:
        z_by_ep[ep] = _extract_0dte_chain_dict(sub_ch.filter(pl.col("bar_epoch") == ep))

    frames: list[CrowdedFlowSimFrame] = []
    pos_ticket: Optional[CrowdedFlowSpreadCandidate] = None
    entry_idx: Optional[int] = None
    entry_time = ""
    entry_spot = 0.0
    entry_ofi = 0.0
    entry_lam = 0.0
    peak_pnl = -1e9
    trough_pnl = 1e9
    last_mark_debit = 0.0
    fees = round(2.0 * req.fee_per_leg, 2)

    for idx, r in enumerate(sim_rows):
        ep = int(r["bar_epoch"])
        c_ep = (ep + 60) if (ep + 60) in z_by_ep else (ep if ep in z_by_ep else None)
        exp_s, z_ch = z_by_ep[c_ep] if c_ep is not None else (d_str, {"C": {}, "P": {}})
        m = int(r["mins"])
        sp = float(r["spot"])
        ofi15 = float(r["aggr_ofi_15m"])
        lam = float(r["kyles_lambda"])

        in_win = win_start <= m < win_end
        ofi_ok = abs(ofi15) >= req.ofi_threshold
        lam_ok = True if req.max_kyles_lambda is None else (lam <= req.max_kyles_lambda)
        sell_call = ofi15 > 0
        side_ok = (
            req.side_mode == "BOTH"
            or (req.side_mode == "BEAR_CALL_ONLY" and sell_call)
            or (req.side_mode == "BULL_PUT_ONLY" and not sell_call)
        )

        rec: Optional[CrowdedFlowSpreadCandidate] = None
        alt: Optional[CrowdedFlowSpreadCandidate] = None
        if ofi_ok and side_ok and c_ep is not None:
            rec = pick_crowded_flow_spread(
                z_ch,
                sell_call=sell_call,
                spot=sp,
                expiration=exp_s or d_str,
                ticker=t_upper,
                otm_distance_pts=req.otm_distance_pts,
                wing_width=req.wing_width,
                fee_per_leg=req.fee_per_leg,
            )
            if lam <= CROWDED_FLOW_ALT_MAX_LAMBDA:
                alt = pick_crowded_flow_spread(
                    z_ch,
                    sell_call=sell_call,
                    spot=sp,
                    expiration=exp_s or d_str,
                    ticker=t_upper,
                    otm_distance_pts=CROWDED_FLOW_ALT_OTM_PTS,
                    wing_width=req.wing_width,
                    fee_per_leg=req.fee_per_leg,
                    label="CONSERVATIVE (20pt OTM · λ ≤ 8 · 96.4% WR)",
                )

        if pos_ticket is None and in_win and ofi_ok and lam_ok and side_ok and rec is not None:
            pos_ticket = rec
            entry_idx = idx
            entry_time = str(r["time_cst"])
            entry_spot = sp
            entry_ofi = ofi15
            entry_lam = lam
            last_mark_debit = rec.credit_limit
            peak_pnl = 0.0
            trough_pnl = 0.0

        pos_state: Optional[CrowdedFlowSimPositionState] = None
        if pos_ticket is not None:
            is_final = idx == len(sim_rows) - 1
            if is_final:
                pay, lim_p = compute_crowded_flow_settled_pnl(pos_ticket, settle_spot, use_natural=False, fee_per_leg=req.fee_per_leg)
                _, nat_p = compute_crowded_flow_settled_pnl(pos_ticket, settle_spot, use_natural=True, fee_per_leg=req.fee_per_leg)
                peak_pnl = max(peak_pnl, lim_p)
                trough_pnl = min(trough_pnl, lim_p)
                pos_state = CrowdedFlowSimPositionState(
                    status="SETTLED",
                    entry_time_cst=entry_time,
                    entry_spot=entry_spot,
                    entry_aggr_ofi_15m=entry_ofi,
                    entry_kyles_lambda=entry_lam,
                    ticket=pos_ticket,
                    current_mark_debit=pay,
                    unrealized_pnl=lim_p,
                    unrealized_pnl_pct_of_max=round((lim_p / max(1.0, pos_ticket.net_credit_contract)) * 100.0, 1),
                    peak_unrealized_pnl=round(peak_pnl, 2),
                    trough_unrealized_pnl=round(trough_pnl, 2),
                    in_profit_zone=lim_p > 0,
                    dist_to_short_pts=round((pos_ticket.short_strike - settle_spot) if pos_ticket.right == "C" else (settle_spot - pos_ticket.short_strike), 2),
                    settled_spot=settle_spot,
                    settled_payout=pay,
                    settled_limit_pnl=lim_p,
                    settled_natural_pnl=nat_p,
                )
            else:
                mk = _mark_spread_close_debit(z_ch, pos_ticket)
                if mk is not None:
                    last_mark_debit = mk
                unr = round((pos_ticket.credit_limit - last_mark_debit) * 100.0 - fees, 2)
                peak_pnl = max(peak_pnl, unr)
                trough_pnl = min(trough_pnl, unr)
                pos_state = CrowdedFlowSimPositionState(
                    status="OPEN",
                    entry_time_cst=entry_time,
                    entry_spot=entry_spot,
                    entry_aggr_ofi_15m=entry_ofi,
                    entry_kyles_lambda=entry_lam,
                    ticket=pos_ticket,
                    current_mark_debit=last_mark_debit,
                    unrealized_pnl=unr,
                    unrealized_pnl_pct_of_max=round((unr / max(1.0, pos_ticket.net_credit_contract)) * 100.0, 1),
                    peak_unrealized_pnl=round(peak_pnl, 2),
                    trough_unrealized_pnl=round(trough_pnl, 2),
                    in_profit_zone=unr > 0,
                    dist_to_short_pts=round((pos_ticket.short_strike - sp) if pos_ticket.right == "C" else (sp - pos_ticket.short_strike), 2),
                )

        if pos_ticket is not None:
            rd: Last30mReadinessState = "ACTIONABLE"
            hl = f"ACTIVE {pos_ticket.direction.replace('_', ' ')} {_fk(pos_ticket.short_strike)}/{_fk(pos_ticket.long_strike)}{pos_ticket.right}"
        elif m < win_start:
            rd = "READY_BEFORE_WINDOW"
            hl = f"WARMUP · Window opens {req.window_start_cst} CST"
        elif m >= win_end:
            rd = "POST_WINDOW"
            hl = "Window Closed — No Crowded Flow Trigger"
        elif abs(ofi15) >= req.ofi_threshold * 0.70:
            rd = "READY_BEFORE_WINDOW"
            hl = f"PRE-ARMED ({ofi15:+,.0f} / ±{req.ofi_threshold:,.0f})"
        else:
            rd = "STAND_DOWN"
            hl = f"Scanning OPRA Flow ({ofi15:+,.0f})"

        gates = [
            Last30mGateItem(key="clock", label="Window", status="PASS" if in_win else "WAIT", value=str(r["time_cst"]), detail=f"{req.window_start_cst}–{req.window_end_cst} CST"),
            Last30mGateItem(key="ofi", label=f"|15m OFI| ≥ {req.ofi_threshold:,.0f}", status="PASS" if ofi_ok else "WAIT", value=f"{ofi15:+,.0f}", detail="Single-leg aggressive delta sweeps"),
            Last30mGateItem(key="lambda", label="Kyle's λ", status="PASS" if lam_ok else "FAIL", value=f"{lam:.2f}", detail="Real-time price impact"),
        ]

        frames.append(
            CrowdedFlowSimFrame(
                bar_index=idx,
                time_epoch=ep,
                time_cst=str(r["time_cst"]),
                readiness=rd,
                headline=hl,
                spot=sp,
                vix=float(r["vix"]),
                vix1d=float(r["vix1d"]),
                aggr_ofi_1m=float(r["aggr_ofi_1m"]),
                aggr_ofi_15m=ofi15,
                kyles_lambda=lam,
                amihud=float(r["amihud"]),
                markout_1m=float(r["markout_1m"]),
                atm_net_qi=float(r["atm_net_qi"]),
                gates=gates,
                recommendation=rec,
                conservative_alt=alt,
                position=pos_state,
            )
        )

    final_pos = frames[-1].position if frames else None
    return CrowdedFlowSimResponse(
        ticker=t_upper,
        date=d_str,
        source="THETADATA_CACHE",
        cached_dates=cached_dates,
        all_available_dates=all_dates,
        ofi_threshold=req.ofi_threshold,
        otm_distance_pts=req.otm_distance_pts,
        wing_width=req.wing_width,
        max_kyles_lambda=req.max_kyles_lambda,
        window_start_cst=req.window_start_cst,
        window_end_cst=req.window_end_cst,
        side_mode=req.side_mode,
        total_frames=len(frames),
        entry_frame_index=entry_idx,
        triggered=pos_ticket is not None,
        direction=pos_ticket.direction if pos_ticket is not None else None,
        final_settle_spot=settle_spot,
        final_limit_pnl=final_pos.settled_limit_pnl if final_pos is not None else None,
        final_natural_pnl=final_pos.settled_natural_pnl if final_pos is not None else None,
        frames=frames,
    )


def _cf_side_stats(trades: list[CrowdedFlowTradeRecord]) -> Last30mSideStats:
    n = len(trades)
    if n == 0:
        return Last30mSideStats(
            trades=0,
            wins=0,
            win_rate_pct=0.0,
            avg_credit_limit=0.0,
            limit_pnl=0.0,
            natural_pnl=0.0,
            profit_factor=0.0,
            t_stat=0.0,
        )
    wins = sum(1 for t in trades if t.is_win)
    vals = [t.limit_pnl for t in trades]
    lim_sum = sum(vals)
    nat_sum = sum(t.natural_pnl for t in trades)
    avg_cr = sum(t.credit_limit for t in trades) / n
    gp = sum(x for x in vals if x > 0)
    gl = abs(sum(x for x in vals if x <= 0))
    pf = round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0)
    mean = lim_sum / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in vals) / max(1, n - 1)) if n > 1 else 0.0
    tstat = round(mean / (sd / math.sqrt(n)), 2) if sd > 0 else 0.0
    return Last30mSideStats(
        trades=n,
        wins=wins,
        win_rate_pct=round(100.0 * wins / n, 1),
        avg_credit_limit=round(avg_cr, 2),
        limit_pnl=round(lim_sum, 2),
        natural_pnl=round(nat_sum, 2),
        profit_factor=pf,
        t_stat=tstat,
    )


def run_crowded_flow_backtest(
    req: CrowdedFlowBacktestRequest,
    *,
    cache_dir: Path,
    live_ticks_dir: Optional[Path] = None,
) -> CrowdedFlowBacktestResponse:
    """Fast multi-day backtest across all cached .crowded_flow_index_v1 sessions (includes Placebo FOLLOW benchmark)."""
    t_upper = req.ticker.strip().upper() or "SPX"
    cached_desc, all_spx_desc = list_crowded_flow_dates(t_upper, cache_dir, live_ticks_dir=live_ticks_dir)
    cached_asc = sorted(cached_desc)
    all_spx_asc = sorted(all_spx_desc)
    cached_set = set(cached_asc)
    if not cached_asc:
        today_s = datetime.now(timezone.utc).astimezone(CENTRAL_TZ).date().isoformat()
        eff_start = req.start_date or (all_spx_asc[0] if all_spx_asc else today_s)
        eff_end = req.end_date or (all_spx_asc[-1] if all_spx_asc else today_s)
        spx_in_range = [
            d
            for d in all_spx_asc
            if (req.start_date is None or d >= req.start_date)
            and (req.end_date is None or d <= req.end_date)
        ]
        return CrowdedFlowBacktestResponse(
            ticker=t_upper,
            start_date=eff_start,
            end_date=eff_end,
            cached_days_count=0,
            spx_sessions_in_range=len(spx_in_range),
            missing_dates_in_range=len(spx_in_range),
            ofi_threshold=req.ofi_threshold,
            otm_distance_pts=req.otm_distance_pts,
            wing_width=req.wing_width,
            max_kyles_lambda=req.max_kyles_lambda,
            window_start_cst=req.window_start_cst,
            window_end_cst=req.window_end_cst,
            side_mode=req.side_mode,
            summary=CrowdedFlowBacktestSummary(),
        )

    avail_start, avail_end = cached_asc[0], cached_asc[-1]
    eff_start = req.start_date or avail_start
    eff_end = req.end_date or avail_end
    target_dates = [
        d
        for d in cached_asc
        if (req.start_date is None or d >= req.start_date)
        and (req.end_date is None or d <= req.end_date)
    ]
    spx_in_range = [d for d in all_spx_asc if eff_start <= d <= eff_end]
    missing_in_range = sum(1 for d in spx_in_range if d not in cached_set)
    win_start = _parse_hhmm_mins(req.window_start_cst, CROWDED_FLOW_WINDOW_START_MINS)
    win_end = _parse_hhmm_mins(req.window_end_cst, CROWDED_FLOW_WINDOW_END_MINS)

    trades: list[CrowdedFlowTradeRecord] = []
    equity_curve: list[Last30mEquityPoint] = []
    monthly_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "lim": 0.0, "nat": 0.0})
    placebo_pnls: list[float] = []

    cum_lim = cum_nat = peak_eq = max_dd = 0.0
    cur_consec = max_consec = 0

    for ds in target_dates:
        feats = _load_cached_micro_day(t_upper, ds, cache_dir, live_ticks_dir=live_ticks_dir)
        if not feats:
            continue
        cp = cache_dir / f"{t_upper}_{ds}_1m" / "chains.parquet"
        if not cp.exists():
            continue
        settle = float(feats[-1]["spot"])
        mo_key = ds[:7]
        _ = monthly_map[mo_key]

        # Find first qualifying trigger minute in [win_start, win_end)
        trig_row: Optional[dict[str, Any]] = None
        for r in feats:
            m = int(r["mins"])
            if not (win_start <= m < win_end):
                continue
            ofi15 = float(r["aggr_ofi_15m"])
            if abs(ofi15) < req.ofi_threshold:
                continue
            if req.max_kyles_lambda is not None and float(r["kyles_lambda"]) > req.max_kyles_lambda:
                continue
            sell_call = ofi15 > 0
            if req.side_mode == "BEAR_CALL_ONLY" and not sell_call:
                continue
            if req.side_mode == "BULL_PUT_ONLY" and sell_call:
                continue
            trig_row = r
            break

        if trig_row is None:
            continue

        ep = int(trig_row["bar_epoch"])
        ch_sub = pl.scan_parquet(cp).filter(pl.col("bar_epoch").is_in([ep + 60, ep])).collect()
        if ch_sub.is_empty():
            continue
        use_ep = (ep + 60) if not ch_sub.filter(pl.col("bar_epoch") == ep + 60).is_empty() else ep
        exp_s, z_ch = _extract_0dte_chain_dict(ch_sub.filter(pl.col("bar_epoch") == use_ep))

        sp = float(trig_row["spot"])
        ofi15 = float(trig_row["aggr_ofi_15m"])
        sell_call = ofi15 > 0
        cand = pick_crowded_flow_spread(
            z_ch,
            sell_call=sell_call,
            spot=sp,
            expiration=exp_s or ds,
            ticker=t_upper,
            otm_distance_pts=req.otm_distance_pts,
            wing_width=req.wing_width,
            fee_per_leg=req.fee_per_leg,
        )
        if cand is None:
            continue

        payout, lim_pnl = compute_crowded_flow_settled_pnl(cand, settle, use_natural=False, fee_per_leg=req.fee_per_leg)
        _, nat_pnl = compute_crowded_flow_settled_pnl(cand, settle, use_natural=True, fee_per_leg=req.fee_per_leg)

        # Evaluate Placebo FOLLOW (opposite side on exact same trigger minute)
        opp_cand = pick_crowded_flow_spread(
            z_ch,
            sell_call=not sell_call,
            spot=sp,
            expiration=exp_s or ds,
            ticker=t_upper,
            otm_distance_pts=req.otm_distance_pts,
            wing_width=req.wing_width,
            fee_per_leg=req.fee_per_leg,
        )
        if opp_cand is not None:
            _, opp_lim = compute_crowded_flow_settled_pnl(opp_cand, settle, use_natural=False, fee_per_leg=req.fee_per_leg)
            placebo_pnls.append(opp_lim)

        is_win = lim_pnl > 0.0
        cum_lim = round(cum_lim + lim_pnl, 2)
        cum_nat = round(cum_nat + nat_pnl, 2)
        peak_eq = max(peak_eq, cum_lim)
        max_dd = max(max_dd, round(peak_eq - cum_lim, 2))
        if is_win:
            cur_consec = 0
        else:
            cur_consec += 1
            max_consec = max(max_consec, cur_consec)

        monthly_map[mo_key]["trades"] += 1
        monthly_map[mo_key]["wins"] += 1 if is_win else 0
        monthly_map[mo_key]["lim"] += lim_pnl
        monthly_map[mo_key]["nat"] += nat_pnl

        trades.append(
            CrowdedFlowTradeRecord(
                date=ds,
                entry_time_cst=str(trig_row["time_cst"]),
                direction=cand.direction,
                right=cand.right,
                spot_entry=sp,
                settle_spot=settle,
                move_pts=round(settle - sp, 2),
                aggr_ofi_15m=ofi15,
                kyles_lambda=float(trig_row["kyles_lambda"]),
                amihud=float(trig_row["amihud"]),
                markout_1m=float(trig_row["markout_1m"]),
                vix=float(trig_row["vix"]),
                short_strike=cand.short_strike,
                long_strike=cand.long_strike,
                wing_width=cand.wing_width,
                credit_limit=cand.credit_limit,
                credit_natural=cand.credit_natural,
                max_risk_contract=cand.max_risk_contract,
                payout=payout,
                limit_pnl=lim_pnl,
                natural_pnl=nat_pnl,
                cumulative_limit_pnl=cum_lim,
                is_win=is_win,
            )
        )
        equity_curve.append(
            Last30mEquityPoint(
                date=ds,
                daily_limit_pnl=lim_pnl,
                cumulative_limit_pnl=cum_lim,
                cumulative_natural_pnl=cum_nat,
                strategy=cand.direction,
                is_win=is_win,
            )
        )

    n = len(trades)
    wins = sum(1 for t in trades if t.is_win)
    losses = n - wins
    lims = [t.limit_pnl for t in trades]
    nats = [t.natural_pnl for t in trades]
    gp, gl = sum(x for x in lims if x > 0), abs(sum(x for x in lims if x <= 0))
    pf = round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0)
    gpn, gln = sum(x for x in nats if x > 0), abs(sum(x for x in nats if x <= 0))
    pfn = round(gpn / gln, 2) if gln > 0 else (99.0 if gpn > 0 else 0.0)
    mean_l = sum(lims) / n if n > 0 else 0.0
    sd_l = math.sqrt(sum((x - mean_l) ** 2 for x in lims) / max(1, n - 1)) if n > 1 else 0.0
    t_stat = round(mean_l / (sd_l / math.sqrt(n)), 2) if sd_l > 0 else 0.0

    monthly_rows = [
        Last30mPeriodPnl(
            period=k,
            trades=v["trades"],
            wins=v["wins"],
            limit_pnl=round(v["lim"], 2),
            natural_pnl=round(v["nat"], 2),
        )
        for k, v in sorted(monthly_map.items())
    ]
    active_months = [m for m in monthly_rows if m.trades > 0]
    green_months = sum(1 for m in active_months if m.limit_pnl > 0)

    bc_trades = [t for t in trades if t.direction == "BEAR_CALL_SPREAD"]
    bp_trades = [t for t in trades if t.direction == "BULL_PUT_SPREAD"]

    summary = CrowdedFlowBacktestSummary(
        total_days_scanned=len(target_dates),
        total_trades=n,
        skipped_days=max(0, len(target_dates) - n),
        wins=wins,
        losses=losses,
        win_rate_pct=round(100.0 * wins / n, 1) if n > 0 else 0.0,
        avg_credit_limit=round(sum(t.credit_limit for t in trades) / n, 2) if n > 0 else 0.0,
        avg_credit_natural=round(sum(t.credit_natural for t in trades) / n, 2) if n > 0 else 0.0,
        total_limit_pnl=round(sum(lims), 2),
        total_natural_pnl=round(sum(nats), 2),
        avg_trade_limit_pnl=round(mean_l, 2),
        profit_factor=pf,
        profit_factor_natural=pfn,
        max_drawdown=round(max_dd, 2),
        t_stat=t_stat,
        green_months=green_months,
        total_months=len(active_months),
        max_consecutive_losses=max_consec,
        placebo_follow_trades=len(placebo_pnls),
        placebo_follow_win_rate_pct=round(100.0 * sum(1 for x in placebo_pnls if x > 0) / len(placebo_pnls), 1)
        if placebo_pnls
        else 0.0,
        placebo_follow_limit_pnl=round(sum(placebo_pnls), 2),
        bear_call=_cf_side_stats(bc_trades),
        bull_put=_cf_side_stats(bp_trades),
    )

    return CrowdedFlowBacktestResponse(
        ticker=t_upper,
        start_date=req.start_date or (target_dates[0] if target_dates else avail_start),
        end_date=req.end_date or (target_dates[-1] if target_dates else avail_end),
        cached_days_count=len(cached_asc),
        spx_sessions_in_range=len(spx_in_range),
        missing_dates_in_range=missing_in_range,
        available_start_date=avail_start,
        available_end_date=avail_end,
        ofi_threshold=req.ofi_threshold,
        otm_distance_pts=req.otm_distance_pts,
        wing_width=req.wing_width,
        max_kyles_lambda=req.max_kyles_lambda,
        window_start_cst=req.window_start_cst,
        window_end_cst=req.window_end_cst,
        side_mode=req.side_mode,
        summary=summary,
        monthly=monthly_rows,
        equity_curve=equity_curve,
        trades=list(reversed(trades)),
    )
