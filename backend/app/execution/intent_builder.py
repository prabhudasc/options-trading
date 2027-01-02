"""AlertEvent -> ExecutionIntentRecord translator using live ThetaData OPRA chains."""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

import polars as pl

from app.execution.alpaca_client import (
    cboe_tick_size,
    format_occ_symbol,
    round_cboe_tick,
    snap_xsp_strikes,
)
from app.models import (
    AlertEvent,
    ExecutionAccountLane,
    ExecutionConfig,
    ExecutionDeskRule,
    ExecutionInstrument,
    ExecutionIntentRecord,
    ExecutionLegSpec,
    ExecutionOrderSide,
    ExecutionPreset,
    ExecutionStructureRecord,
    RawMarketSnapshot,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")

FIVE_K_PRESET_DESKS: list[str] = [
    "MIDDAY_BUTTERFLY",
    "LONG_STRANGLE_ME",
    "VERTICAL_DESK",
    "WALL_BREAK",
    "LAST_30_MINS",
    "MID_MORNING_GEX",
    "GAMMA_FLIP",
]

THREE_K_PRESET_DESKS: list[str] = [
    "VERTICAL_DESK",
    "MIDDAY_BUTTERFLY",
    "WALL_BREAK",
    "LAST_30_MINS",
    "GAMMA_FLIP",
    "LONG_STRANGLE_ME",
]

DESK_CATALOG: list[tuple[str, str]] = [
    ("MIDDAY_BUTTERFLY", "5K #1 · Midday Butterfly (12:00 ATM Iron Fly)"),
    ("LONG_STRANGLE_ME", "5K #2 · Month-End Long Strangle"),
    ("VERTICAL_DESK", "5K #3 · Vertical Spread Desk (V3/V4 + Bull V1)"),
    ("WALL_BREAK", "5K #4 · GEX Wall-Break Debit Vertical"),
    ("LAST_30_MINS", "5K #5 · Last 30 Mins Credit Vertical"),
    ("MID_MORNING_GEX", "5K #6 · Mid-Morning GEX Credit Vertical"),
    ("VWAP_THETA", "VWAP Theta (Strict Sniper + Thesis-Death Stop)"),
    ("LONG_OTM", "Long OTM (09:00–11:00 Pack L-Balanced)"),
    ("GAMMA_FLIP", "3K #5 · Gamma-Flip Intraday Scalp"),
    ("POST_MOC", "14:51 Post-MOC Imbalance Credit Spread"),
    ("OPENING_BELL_SCALP", "08:30 Opening Bell Scalp"),
    ("OPENING_DIP_FADE", "Opening Dip Fade Credit Spread"),
    ("GAP_UP_TRAP", "Gap-Up Trap Bear Call"),
    ("OVERNIGHT_FEAR_DIP", "Overnight Fear Dip Bull Put (1DTE)"),
    ("CONVEX_CALL_1DTE", "1DTE Convex Call (VIX1D Inv / 3d Down)"),
    ("CROWDED_FLOW", "Crowded Flow Fade"),
    ("LAST_5_MINS", "Last 5 Mins Pin Credit Spread"),
]

_IRON_FLY_RE = re.compile(
    r"(?:Buy\s+)?(\d+(?:\.\d+)?)P\s*/\s*(?:Sell\s+)?(\d+(?:\.\d+)?)P\+C\s*/\s*(?:Buy\s+)?(\d+(?:\.\d+)?)C",
    re.IGNORECASE,
)
_STD_FLY_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*([CP])\b",
    re.IGNORECASE,
)
_VERT_PAIR_RE = re.compile(
    r"(?:(Sell|Buy)\s+)?(\d{3,5}(?:\.\d+)?)\s*([CP])?\s*/\s*(?:(Sell|Buy)\s+)?(\d{3,5}(?:\.\d+)?)\s*([CP])\b",
    re.IGNORECASE,
)
_SINGLE_OPT_RE = re.compile(r"\b(\d{3,5}(?:\.\d+)?)\s*([CP])\b", re.IGNORECASE)


class RawLegBlueprint:
    __slots__ = ("side", "right", "spx_strike", "ratio_qty", "role", "expiration")

    def __init__(
        self,
        side: Literal["buy", "sell"],
        right: Literal["C", "P"],
        spx_strike: float,
        ratio_qty: int = 1,
        role: str = "",
        expiration: Optional[str] = None,
    ) -> None:
        self.side: Literal["buy", "sell"] = side
        self.right: Literal["C", "P"] = right
        self.spx_strike = float(spx_strike)
        self.ratio_qty = int(ratio_qty)
        self.role = role
        self.expiration: Optional[str] = expiration


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _extract_iso_expiration(details: dict[str, Any], *keys: str) -> Optional[str]:
    """Return the first valid YYYY-MM-DD expiration string found in `details` for `keys`."""
    for k in keys:
        val = str(details.get(k) or "").strip()
        m = _ISO_DATE_RE.match(val)
        if m:
            return m.group(0)
    return None


def default_config_for_lane(lane: ExecutionAccountLane) -> ExecutionConfig:
    """Return locked production default ExecutionConfig for `5K` or `3K` Challenge lane."""
    if lane == "3K":
        return ExecutionConfig(
            account_lane="3K",
            mode="OFF",
            preset="THREE_K_CHALLENGE",
            default_instrument="SPXW",
            default_qty=1,
            starting_capital_usd=3000.0,
            max_deployed_pct=60.0,
            max_risk_per_trade_usd=1550.0,
            max_daily_loss_usd=750.0,
            max_concurrent_positions=2,
            max_quote_age_seconds=15.0,
            resting_tp_enabled=True,
            urgent_exit_max_retries=3,
            enabled_desks=list(THREE_K_PRESET_DESKS),
        )
    return ExecutionConfig(
        account_lane="5K",
        mode="OFF",
        preset="FIVE_K_CHALLENGE",
        default_instrument="SPXW",
        default_qty=1,
        starting_capital_usd=5000.0,
        max_deployed_pct=60.0,
        max_risk_per_trade_usd=1600.0,
        max_daily_loss_usd=1200.0,
        max_concurrent_positions=3,
        max_quote_age_seconds=15.0,
        resting_tp_enabled=True,
        urgent_exit_max_retries=3,
        enabled_desks=list(FIVE_K_PRESET_DESKS),
    )


def is_preset_tranche_excluded(
    preset: ExecutionPreset,
    event: AlertEvent,
) -> Optional[str]:
    """Enforce exact 1:1 tranche parity with `/5k-challenge` and `/3k-challenge` rules.

    - Both `FIVE_K_CHALLENGE` and `THREE_K_CHALLENGE` exclude `VERTICAL_DESK` `V1` (09:30 Bull Call Debit; only V3/V4 at 13:30 CST trade).
    - `THREE_K_CHALLENGE` additionally excludes `LONG_STRANGLE_ME` `PRIMARY_1030` (only `BONUS_1445` trades in 3K).
    """
    if preset not in ("FIVE_K_CHALLENGE", "THREE_K_CHALLENGE"):
        return None
    d = event.details or {}
    tag = str(d.get("source_tag") or "").strip().upper()
    tranche = str(d.get("tranche") or "").strip().upper()
    combined = f"{event.title} {event.message} {d.get('contract', '')}".upper()

    if tag == "VERTICAL_DESK":
        is_v1 = (
            tranche.startswith("V1")
            or "V1_" in combined
            or "V1 ·" in combined
            or "09:30 BULL CALL DEBIT" in combined
        )
        if is_v1:
            return (
                f"VERTICAL_DESK V1 (09:30 Bull Call Debit) is excluded under {preset} "
                "(only 13:30 CST V3/V4 tranches trade)."
            )

    if preset == "THREE_K_CHALLENGE" and tag == "LONG_STRANGLE_ME":
        is_bonus = (
            "BONUS" in tranche
            or "1445" in tranche
            or ("PRIMARY" not in tranche and "1030" not in tranche and ("BONUS" in combined or "14:45" in combined or "1445" in combined))
        )
        if not is_bonus:
            return (
                "LONG_STRANGLE_ME PRIMARY_1030 is excluded under THREE_K_CHALLENGE "
                "(only 14:45 CST Bonus tranche trades in 3K)."
            )

    return None


def build_available_desk_rules(cfg: ExecutionConfig) -> list[ExecutionDeskRule]:
    enabled_set = {s.upper() for s in cfg.enabled_desks}
    out: list[ExecutionDeskRule] = []
    for tag, label in DESK_CATALOG:
        ov = cfg.desk_overrides.get(tag)
        out.append(
            ExecutionDeskRule(
                source_tag=tag,
                label=label,
                enabled=(tag in enabled_set) if ov is None else (tag in enabled_set),
                qty=ov.qty if ov is not None else cfg.default_qty,
                instrument_override=ov.instrument_override if ov is not None else None,
                require_approval_override=ov.require_approval_override if ov is not None else None,
            )
        )
    return out


def resolve_desk_settings(
    cfg: ExecutionConfig,
    source_tag: str,
) -> tuple[bool, ExecutionInstrument, int, bool]:
    """Return `(enabled, instrument, qty, require_approval)` for `source_tag`."""
    tag = source_tag.strip().upper()
    enabled = tag in {s.strip().upper() for s in cfg.enabled_desks}
    ov = cfg.desk_overrides.get(tag)
    inst: ExecutionInstrument = (
        ov.instrument_override
        if (ov is not None and ov.instrument_override is not None)
        else cfg.default_instrument
    )
    qty = ov.qty if ov is not None else cfg.default_qty
    req_app = (
        ov.require_approval_override
        if (ov is not None and ov.require_approval_override is not None)
        else cfg.require_approval
    )
    return enabled, inst, max(1, int(qty)), bool(req_app)


def extract_alert_tranche_key(event: AlertEvent) -> str:
    d = event.details or {}
    for k in ("tranche", "setup_type", "sub_strategy", "slot"):
        val = str(d.get(k) or "").strip()
        if val:
            return re.sub(r"[^A-Za-z0-9_-]", "_", val.upper())[:24]
    return "PRIMARY"


def parse_entry_blueprint(
    event: AlertEvent,
) -> Optional[tuple[str, str, ExecutionOrderSide, list[RawLegBlueprint]]]:
    """Extract `(session_date, tranche_key, order_side, raw_legs)` from a `NEW_TICKET` AlertEvent."""
    if event.event_type != "NEW_TICKET":
        return None
    d = event.details or {}
    tag = str(d.get("source_tag") or "").strip().upper()
    if not tag:
        return None

    now_cst = datetime.now(timezone.utc).astimezone(CENTRAL_TZ)
    session_date = str(d.get("session_date") or d.get("trade_date") or now_cst.strftime("%Y-%m-%d")).strip()[:10]
    tranche_key = extract_alert_tranche_key(event)
    default_exp = _extract_iso_expiration(d, "expiration", "option_expiration", "target_expiration")
    short_exp = _extract_iso_expiration(d, "short_expiration", "near_expiration") or default_exp
    long_exp = _extract_iso_expiration(d, "long_expiration", "far_expiration") or default_exp

    def _stamp_exp(legs: list[RawLegBlueprint]) -> list[RawLegBlueprint]:
        for lg in legs:
            if lg.expiration is None:
                lg.expiration = (long_exp if lg.side == "buy" else short_exp) or default_exp or session_date
        return legs

    # 0. Calendar / Diagonal multi-expiration structures (explicit short_expiration != long_expiration)
    if tag in ("CALENDAR_DESK", "MIDDAY_DIAGONAL") or (
        short_exp and long_exp and short_exp != long_exp
    ):
        ks = float(d.get("short_strike") or d.get("strike") or 0.0)
        kl = float(d.get("long_strike") or d.get("strike") or 0.0)
        if ks > 0 and kl > 0:
            side_txt = f"{d.get('option_type') or ''} {event.strategy} {event.title}".upper()
            r_ch_cd: Literal["C", "P"] = "C" if ("CALL" in side_txt or "C " in side_txt) else "P"
            return (
                session_date,
                tranche_key,
                "DEBIT",
                [
                    RawLegBlueprint("sell", r_ch_cd, ks, 1, "Short near leg", expiration=short_exp or session_date),
                    RawLegBlueprint("buy", r_ch_cd, kl, 1, "Long far leg", expiration=long_exp or session_date),
                ],
            )

    # 1. VERTICAL_DESK
    if tag == "VERTICAL_DESK":
        opt_r: Literal["C", "P"] = "C" if str(d.get("option_type") or "CALL").upper().startswith("C") else "P"
        o_side: ExecutionOrderSide = "CREDIT" if str(d.get("order_side") or "DEBIT").upper() == "CREDIT" else "DEBIT"
        kl = float(d.get("long_strike") or 0.0)
        ks = float(d.get("short_strike") or 0.0)
        if kl > 0 and ks > 0:
            legs = (
                [
                    RawLegBlueprint("sell", opt_r, ks, 1, "Short leg"),
                    RawLegBlueprint("buy", opt_r, kl, 1, "Long wing"),
                ]
                if o_side == "CREDIT"
                else [
                    RawLegBlueprint("buy", opt_r, kl, 1, "Long leg"),
                    RawLegBlueprint("sell", opt_r, ks, 1, "Short cap wing"),
                ]
            )
            return session_date, tranche_key, o_side, _stamp_exp(legs)

    # 2. MIDDAY_BUTTERFLY (20-wide Iron Butterfly 1:1:1:1 CREDIT or 1:2:1 Standard Fly DEBIT)
    if tag == "MIDDAY_BUTTERFLY":
        spec = f"{d.get('primary_20w') or ''} {event.title} {event.message}"
        m_ifly = _IRON_FLY_RE.search(spec)
        if m_ifly:
            lp, ctr, hc = float(m_ifly.group(1)), float(m_ifly.group(2)), float(m_ifly.group(3))
            return (
                session_date,
                tranche_key,
                "CREDIT",
                [
                    RawLegBlueprint("buy", "P", lp, 1, "Lower put wing"),
                    RawLegBlueprint("sell", "P", ctr, 1, "ATM short put"),
                    RawLegBlueprint("sell", "C", ctr, 1, "ATM short call"),
                    RawLegBlueprint("buy", "C", hc, 1, "Upper call wing"),
                ],
            )
        m_sfly = _STD_FLY_RE.search(spec)
        if m_sfly:
            k1, k2, k3 = float(m_sfly.group(1)), float(m_sfly.group(2)), float(m_sfly.group(3))
            r_ch: Literal["C", "P"] = "C" if m_sfly.group(4).upper() == "C" else "P"
            return (
                session_date,
                tranche_key,
                "DEBIT",
                [
                    RawLegBlueprint("buy", r_ch, k1, 1, "Lower wing"),
                    RawLegBlueprint("sell", r_ch, k2, 2, "2x short body"),
                    RawLegBlueprint("buy", r_ch, k3, 1, "Upper wing"),
                ],
            )

    # 3. LONG_STRANGLE_ME / NON_ME_STRANGLE
    if tag in ("LONG_STRANGLE_ME", "NON_ME_STRANGLE"):
        kc = float(d.get("call_strike") or 0.0)
        kp = float(d.get("put_strike") or 0.0)
        if kc > 0 and kp > 0:
            return (
                session_date,
                tranche_key,
                "DEBIT",
                [
                    RawLegBlueprint("buy", "C", kc, 1, "Long OTM call"),
                    RawLegBlueprint("buy", "P", kp, 1, "Long OTM put"),
                ],
            )

    # 4. MID_MORNING_GEX & VWAP_THETA (Credit Verticals with explicit short_strike & long_strike)
    if tag in ("MID_MORNING_GEX", "VWAP_THETA"):
        ks = float(d.get("short_strike") or 0.0)
        kl = float(d.get("long_strike") or 0.0)
        if ks > 0 and kl == 0.0:
            # Try extracting long strike from title e.g. "Sell SPX 7300P / Buy 7290P"
            m_pair = _VERT_PAIR_RE.search(f"{event.title} {event.message}")
            if m_pair:
                kl = float(m_pair.group(5))
        side_txt = f"{d.get('side') or ''} {event.strategy} {event.title}".upper()
        r_ch = "C" if ("CALL" in side_txt or "BEAR_CALL" in side_txt) else "P"
        if ks > 0 and kl > 0:
            return (
                session_date,
                tranche_key,
                "CREDIT",
                [
                    RawLegBlueprint("sell", r_ch, ks, 1, "Short credit leg"),
                    RawLegBlueprint("buy", r_ch, kl, 1, "Long protective wing"),
                ],
            )

    # 5. LONG_OTM, GAMMA_FLIP & CONVEX_CALL_1DTE (Single-leg Long Call / Long Put, 0DTE or 1DTE)
    if tag in ("LONG_OTM", "GAMMA_FLIP", "CONVEX_CALL_1DTE"):
        k_single = float(d.get("strike") or 0.0)
        dir_txt = f"{d.get('direction') or ''} {event.strategy} {event.title}".upper()
        r_ch = "C" if ("CALL" in dir_txt or tag == "CONVEX_CALL_1DTE") else "P"
        if k_single <= 0:
            m_s = _SINGLE_OPT_RE.search(f"{d.get('primary_ticket') or ''} {event.title}")
            if m_s:
                k_single = float(m_s.group(1))
                r_ch = "C" if m_s.group(2).upper() == "C" else "P"
        if k_single > 0:
            return (
                session_date,
                tranche_key,
                "DEBIT",
                _stamp_exp([RawLegBlueprint("buy", r_ch, k_single, 1, f"Long {r_ch}", expiration=default_exp)]),
            )

    # 6. WALL_BREAK (15-Wide Debit Vertical e.g. "7325/7340C")
    if tag == "WALL_BREAK":
        spec = f"{d.get('primary_ticket') or ''} {event.title}"
        m_v = _VERT_PAIR_RE.search(spec)
        if m_v:
            k_long, k_short = float(m_v.group(2)), float(m_v.group(5))
            r_ch = "C" if m_v.group(6).upper() == "C" else "P"
            return (
                session_date,
                tranche_key,
                "DEBIT",
                [
                    RawLegBlueprint("buy", r_ch, k_long, 1, "Long breakout leg"),
                    RawLegBlueprint("sell", r_ch, k_short, 1, "Short cap wing"),
                ],
            )

    # 7. LAST_30_MINS / POST_MOC / CROWDED_FLOW / LAST_5_MINS / Generic Vertical or Single-Leg Fallback
    spec_all = f"{d.get('primary_10w') or ''} {d.get('primary_ticket') or ''} {event.title} {event.message}"
    m_vp = _VERT_PAIR_RE.search(spec_all)
    if m_vp:
        act1 = (m_vp.group(1) or "").strip().lower()
        k1 = float(m_vp.group(2))
        act2 = (m_vp.group(4) or "").strip().lower()
        k2 = float(m_vp.group(5))
        r_ch = "C" if m_vp.group(6).upper() == "C" else "P"
        is_debit = act1 == "buy" or "DEBIT" in spec_all.upper()
        if is_debit:
            return (
                session_date,
                tranche_key,
                "DEBIT",
                _stamp_exp(
                    [
                        RawLegBlueprint("buy", r_ch, k1, 1, "Long leg"),
                        RawLegBlueprint("sell" if act2 != "buy" else "buy", r_ch, k2, 1, "Wing leg"),
                    ]
                ),
            )
        return (
            session_date,
            tranche_key,
            "CREDIT",
            _stamp_exp(
                [
                    RawLegBlueprint("sell", r_ch, k1, 1, "Short credit leg"),
                    RawLegBlueprint("buy", r_ch, k2, 1, "Protective wing"),
                ]
            ),
        )

    m_so = _SINGLE_OPT_RE.search(spec_all)
    if m_so:
        k1 = float(m_so.group(1))
        r_ch = "C" if m_so.group(2).upper() == "C" else "P"
        return (
            session_date,
            tranche_key,
            "DEBIT",
            _stamp_exp([RawLegBlueprint("buy", r_ch, k1, 1, f"Long {r_ch}", expiration=default_exp)]),
        )

    return None


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _lookup_chain_quote(
    chain: pl.DataFrame,
    expiration_iso: str,
    right: str,
    strike: float,
) -> tuple[float, float, float]:
    """Return `(bid, ask, mid)` for the closest matching strike on `(expiration_iso, right)`."""
    if chain is None or chain.is_empty():
        return 0.0, 0.0, 0.0
    r_u = "C" if right.upper().startswith("C") else "P"
    sub = chain.filter(pl.col("right") == r_u)
    if "expiration" in sub.columns:
        exp_sub = sub.filter(pl.col("expiration") == expiration_iso)
        if not exp_sub.is_empty():
            sub = exp_sub
    if sub.is_empty():
        return 0.0, 0.0, 0.0
    exact = sub.filter((pl.col("strike") - float(strike)).abs() < 0.01)
    if exact.is_empty():
        return 0.0, 0.0, 0.0
    row = exact.row(0, named=True)
    bid = max(0.0, _safe_float(row.get("bid"), 0.0))
    ask = max(bid, _safe_float(row.get("ask"), 0.0))
    mid_raw = _safe_float(row.get("mid"), 0.0)
    mid = mid_raw if mid_raw > 0 else round((bid + ask) / 2.0, 4)
    return round(bid, 4), round(ask, 4), round(mid, 4)


def price_legs_from_snapshot(
    legs: list[ExecutionLegSpec],
    order_side: ExecutionOrderSide,
    instrument: ExecutionInstrument,
    snapshot: Optional[RawMarketSnapshot],
    *,
    fallback_spx_snapshot: Optional[RawMarketSnapshot] = None,
) -> tuple[list[ExecutionLegSpec], float, float]:
    """Refresh each leg's `(bid, ask, mid)` from live ThetaData OPRA snapshot and compute `(net_mid, net_natural)`.

    Both `net_mid` and `net_natural` are returned as positive dollar option prices:
    - For `DEBIT`: `net_natural` = sum(buy_ask * ratio) - sum(sell_bid * ratio) (higher than `net_mid`).
    - For `CREDIT`: `net_natural` = sum(sell_bid * ratio) - sum(buy_ask * ratio) (lower than `net_mid`).
    """
    is_mleg = len(legs) > 1
    updated: list[ExecutionLegSpec] = []
    signed_mid = 0.0
    signed_nat_debit = 0.0  # cost if paying natural
    signed_nat_credit = 0.0  # proceeds if taking natural
    any_missing_quote = False

    for lg in legs:
        bid, ask, mid = (0.0, 0.0, 0.0)
        if snapshot is not None:
            bid, ask, mid = _lookup_chain_quote(snapshot.chain, lg.expiration, lg.right, lg.strike)
        if ask <= 0.0 and instrument == "XSP" and fallback_spx_snapshot is not None:
            sb, sa, sm = _lookup_chain_quote(
                fallback_spx_snapshot.chain,
                lg.expiration,
                lg.right,
                lg.strike * 10.0,
            )
            bid, ask, mid = round(sb / 10.0, 2), round(sa / 10.0, 2), round(sm / 10.0, 2)
        if ask <= 0.0 and lg.ask > 0.0:
            bid, ask, mid = lg.bid, lg.ask, lg.mid
        if ask <= 0.0:
            any_missing_quote = True

        nl = lg.model_copy(update={"bid": bid, "ask": ask, "mid": mid})
        updated.append(nl)
        r = nl.ratio_qty
        if nl.side == "buy":
            signed_mid += mid * r
            signed_nat_debit += ask * r
            signed_nat_credit -= ask * r
        else:
            signed_mid -= mid * r
            signed_nat_debit -= bid * r
            signed_nat_credit += bid * r

    if any_missing_quote:
        return updated, 0.0, 0.0

    raw_mid = signed_mid if order_side == "DEBIT" else -signed_mid
    if raw_mid <= 0.0:
        return updated, 0.0, 0.0

    tick = cboe_tick_size(raw_mid, instrument, is_mleg=is_mleg)
    if order_side == "DEBIT":
        net_mid = max(tick, raw_mid)
        net_nat = max(net_mid, signed_nat_debit)
    else:
        net_mid = max(tick, raw_mid)
        net_nat = max(tick, min(net_mid, signed_nat_credit))

    return (
        updated,
        round_cboe_tick(net_mid, instrument, is_mleg=is_mleg, order_side=order_side),
        round_cboe_tick(net_nat, instrument, is_mleg=is_mleg, order_side=order_side, favor_fill=True),
    )


def compute_structure_max_risk_usd(
    legs: list[ExecutionLegSpec],
    order_side: ExecutionOrderSide,
    qty: int,
    net_mid: float,
    net_natural: float,
) -> tuple[float, float]:
    """Return `(spread_width_pts, max_risk_usd)` for single-leg, vertical, strangle, or butterfly."""
    if order_side == "DEBIT":
        strikes = sorted({lg.strike for lg in legs})
        width = (strikes[-1] - strikes[0]) if len(strikes) == 2 else (
            (strikes[1] - strikes[0]) if len(strikes) == 3 else 0.0
        )
        return round(width, 2), round(max(net_mid, net_natural) * 100.0 * max(1, qty), 2)

    # CREDIT structure (Vertical credit spread or Iron Butterfly):
    calls = sorted([lg.strike for lg in legs if lg.right == "C"])
    puts = sorted([lg.strike for lg in legs if lg.right == "P"])
    call_w = (calls[-1] - calls[0]) if len(calls) >= 2 else 0.0
    put_w = (puts[-1] - puts[0]) if len(puts) >= 2 else 0.0
    max_wing = max(call_w, put_w)
    conservative_credit = min(net_mid, net_natural)
    per_ct_risk = max(0.0, (max_wing - conservative_credit) * 100.0)
    return round(max_wing, 2), round(per_ct_risk * max(1, qty), 2)


def compute_max_leg_quote_age_seconds(
    legs: list[ExecutionLegSpec],
    instrument: ExecutionInstrument,
    target_snap: Optional[RawMarketSnapshot],
    spx_snapshot: Optional[RawMarketSnapshot],
    now_ref: datetime,
) -> Optional[float]:
    """Return oldest per-leg OPRA quote age in seconds when `quote_epoch` column is present."""
    ref_snap = target_snap if target_snap is not None else spx_snapshot
    if ref_snap is None or ref_snap.chain.is_empty() or "quote_epoch" not in ref_snap.chain.columns:
        return None
    leg_ages: list[float] = []
    now_ep = now_ref.timestamp()
    for lg in legs:
        q_k = lg.strike * 10.0 if (instrument == "XSP" and ref_snap is spx_snapshot) else lg.strike
        sub_q = ref_snap.chain.filter(
            (pl.col("right").str.to_uppercase().str.slice(0, 1) == lg.right)
            & ((pl.col("strike") - float(q_k)).abs() < 0.01)
            & (pl.col("expiration") == lg.expiration)
        )
        if not sub_q.is_empty():
            q_ep = _safe_float(sub_q.select(pl.col("quote_epoch").max()).item(), 0.0)
            if q_ep > 0.0:
                leg_ages.append(max(0.0, now_ep - q_ep))
    return round(max(leg_ages), 2) if leg_ages else None


def build_entry_intent(
    event: AlertEvent,
    cfg: ExecutionConfig,
    *,
    instrument: ExecutionInstrument,
    qty: int,
    spx_snapshot: Optional[RawMarketSnapshot],
    xsp_snapshot: Optional[RawMarketSnapshot],
    listed_contracts: dict[tuple[str, float], str],
    require_approval: bool,
    now_utc: Optional[datetime] = None,
) -> Optional[ExecutionIntentRecord]:
    parsed = parse_entry_blueprint(event)
    if parsed is None:
        return None
    session_date, tranche_key, order_side, raw_legs = parsed
    tag = str((event.details or {}).get("source_tag") or "").strip().upper()
    root_sym = "SPXW" if instrument == "SPXW" else "XSP"

    # Strike mapping for XSP vs SPXW
    if instrument == "XSP":
        avail_xsp = sorted({k for (_, k) in listed_contracts.keys()})
        if not avail_xsp and xsp_snapshot is not None and not xsp_snapshot.chain.is_empty():
            avail_xsp = sorted({round(float(v), 2) for v in xsp_snapshot.chain["strike"].to_list()})
        strike_map = snap_xsp_strikes([lg.spx_strike for lg in raw_legs], avail_xsp)
    else:
        strike_map = {lg.spx_strike: lg.spx_strike for lg in raw_legs}

    exec_legs: list[ExecutionLegSpec] = []
    for lg in raw_legs:
        mapped_k = strike_map[lg.spx_strike]
        leg_exp = (lg.expiration or session_date).strip()[:10]
        # Only reuse the session_date listed_contracts map when this leg's expiration matches session_date;
        # otherwise format the OCC symbol with the leg's true expiration (e.g. 1DTE) so it is never overwritten to 0DTE.
        occ = (
            listed_contracts.get((lg.right, round(mapped_k, 3)))
            if leg_exp == session_date
            else None
        ) or format_occ_symbol(root_sym, leg_exp, lg.right, mapped_k)
        pos_intent: Literal["buy_to_open", "sell_to_open"] = (
            "buy_to_open" if lg.side == "buy" else "sell_to_open"
        )
        exec_legs.append(
            ExecutionLegSpec(
                occ_symbol=occ,
                root_symbol=root_sym,
                expiration=leg_exp,
                strike=mapped_k,
                right=lg.right,
                side=lg.side,
                position_intent=pos_intent,
                ratio_qty=lg.ratio_qty,
                role=lg.role,
            )
        )

    target_snap = xsp_snapshot if instrument == "XSP" else spx_snapshot
    priced_legs, net_mid, net_nat = price_legs_from_snapshot(
        exec_legs,
        order_side,
        instrument,
        target_snap,
        fallback_spx_snapshot=spx_snapshot,
    )
    width_pts, max_risk = compute_structure_max_risk_usd(
        priced_legs, order_side, qty, net_mid, net_nat
    )

    now_ref = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if now_ref.tzinfo is None:
        now_ref = now_ref.replace(tzinfo=timezone.utc)
    ref_snap = target_snap if target_snap is not None else spx_snapshot
    quote_age: Optional[float] = None
    if ref_snap is not None and ref_snap.timestamp is not None:
        snap_ts = (
            ref_snap.timestamp.replace(tzinfo=timezone.utc)
            if ref_snap.timestamp.tzinfo is None
            else ref_snap.timestamp.astimezone(timezone.utc)
        )
        quote_age = round(max(0.0, (now_ref - snap_ts).total_seconds()), 2)

    created_iso = now_ref.strftime("%Y-%m-%dT%H:%M:%SZ")
    exp_iso = (
        (now_ref + timedelta(seconds=cfg.approval_ttl_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if require_approval
        else None
    )
    intent_id = f"{cfg.account_lane}:{session_date}:{tag}:{tranche_key}:OPEN"
    order_class: Literal["simple", "mleg"] = "simple" if len(priced_legs) == 1 else "mleg"

    # Compute per-leg max OPRA quote age when ThetaData quote_epoch is available
    max_leg_age = compute_max_leg_quote_age_seconds(
        priced_legs, instrument, target_snap, spx_snapshot, now_ref
    )

    # Persist broker-independent failsafe stop/deadline ONLY for actively managed stop/time-stop desks
    # (never attach premature stops to defined-risk hold-to-15:00-CST cash-settled spreads).
    failsafe_stop_px: Optional[float] = None
    failsafe_deadline_iso: Optional[str] = None
    d_ev = event.details or {}
    if tag in ("GAMMA_FLIP", "LONG_OTM", "OPENING_BELL_SCALP", "VWAP_THETA", "LONG_STRANGLE_ME", "CONVEX_CALL_1DTE"):
        for sk in ("stop_loss_price", "stop_loss_px", "sl_price"):
            raw_sl = _safe_float(d_ev.get(sk), 0.0)
            if raw_sl > 0.0:
                scaled_sl = (raw_sl / 10.0) if instrument == "XSP" else raw_sl
                failsafe_stop_px = round_cboe_tick(
                    scaled_sl,
                    instrument,
                    is_mleg=(order_class == "mleg"),
                    order_side="CREDIT" if order_side == "DEBIT" else "DEBIT",
                )
                break
        if tag == "GAMMA_FLIP":
            # 14:45 CST EOD flatten deadline (or min of entry + time_stop_minutes)
            try:
                y, m, d_i = (int(x) for x in session_date.split("-"))
                eod_dt = datetime(y, m, d_i, 14, 45, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
                ts_mins = int(_safe_float(d_ev.get("time_stop_minutes"), 45.0))
                ts_dt = now_ref + timedelta(minutes=max(10, ts_mins))
                failsafe_deadline_iso = min(eod_dt, ts_dt).strftime("%Y-%m-%dT%H:%M:%SZ")
            except Exception:
                pass
        elif tag == "OPENING_BELL_SCALP":
            dl_txt = str(d_ev.get("deadline_cst") or "08:59").strip()
            m_dl = re.search(r"(\d{1,2}):(\d{2})", dl_txt)
            if m_dl:
                try:
                    y, m, d_i = (int(x) for x in session_date.split("-"))
                    dl_dt = datetime(y, m, d_i, int(m_dl.group(1)), int(m_dl.group(2)), 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
                    failsafe_deadline_iso = dl_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                except Exception:
                    pass
        elif tag == "CONVEX_CALL_1DTE" and "C1" in tranche_key.upper():
            leg_exp0 = priced_legs[0].expiration if priced_legs else session_date
            try:
                y, m, d_i = (int(x) for x in leg_exp0.split("-"))
                c1_dt = datetime(y, m, d_i, 9, 30, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
                failsafe_deadline_iso = c1_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            except Exception:
                pass

    return ExecutionIntentRecord(
        intent_id=intent_id,
        account_lane=cfg.account_lane,
        session_date=session_date,
        created_at=created_iso,
        expires_at=exp_iso,
        source_tag=tag,
        tranche_key=tranche_key,
        action="OPEN",
        mode=cfg.mode,
        instrument=instrument,
        order_class=order_class,
        order_side=order_side,
        qty=qty,
        legs=priced_legs,
        net_mid=net_mid,
        net_natural=net_nat,
        initial_limit_price=net_mid,
        max_risk_usd=max_risk,
        spread_width_pts=width_pts,
        quote_age_seconds=quote_age,
        max_leg_quote_age_seconds=max_leg_age,
        failsafe_stop_price=failsafe_stop_px,
        failsafe_deadline_utc=failsafe_deadline_iso,
        urgent_marketable=False,
        headline=event.title,
    )


def build_resting_tp_legs_and_price(
    structure: ExecutionStructureRecord,
    *,
    tp_multiple: float = 3.0,
) -> tuple[list[ExecutionLegSpec], float]:
    """Build `sell_to_close` legs and Cboe-tick-rounded `+200%` (`3.0x` fill) resting TP price for a long structure."""
    close_legs: list[ExecutionLegSpec] = []
    for lg in structure.legs:
        inv_side: Literal["buy", "sell"] = "sell" if lg.side == "buy" else "buy"
        inv_intent: Literal["buy_to_close", "sell_to_close"] = (
            "sell_to_close" if lg.side == "buy" else "buy_to_close"
        )
        close_legs.append(
            lg.model_copy(
                update={
                    "side": inv_side,
                    "position_intent": inv_intent,
                }
            )
        )
    is_mleg = len(close_legs) > 1
    raw_tp = max(0.10, float(structure.entry_price) * float(tp_multiple))
    tp_px = round_cboe_tick(
        raw_tp,
        structure.instrument,
        is_mleg=is_mleg,
        order_side="CREDIT",
        favor_fill=False,
    )
    return close_legs, tp_px


def build_close_intent_for_structure(
    structure: ExecutionStructureRecord,
    cfg: ExecutionConfig,
    *,
    reason: str,
    urgent_marketable: bool,
    spx_snapshot: Optional[RawMarketSnapshot],
    xsp_snapshot: Optional[RawMarketSnapshot],
    extra_ticks_past_natural: int = 0,
) -> ExecutionIntentRecord:
    """Invert an open `ExecutionStructureRecord` into an exact closing `ExecutionIntentRecord`."""
    close_legs: list[ExecutionLegSpec] = []
    for lg in structure.legs:
        inv_side: Literal["buy", "sell"] = "sell" if lg.side == "buy" else "buy"
        inv_intent: Literal["buy_to_close", "sell_to_close"] = (
            "sell_to_close" if lg.side == "buy" else "buy_to_close"
        )
        close_legs.append(
            lg.model_copy(
                update={
                    "side": inv_side,
                    "position_intent": inv_intent,
                }
            )
        )

    # Closing a CREDIT structure requires paying a DEBIT (buy back short spread);
    # closing a DEBIT structure receives a CREDIT (or simple sell_to_close on 1-leg).
    if len(close_legs) == 1:
        close_order_side: ExecutionOrderSide = "CREDIT" if close_legs[0].side == "sell" else "DEBIT"
    else:
        close_order_side = "DEBIT" if structure.order_side == "CREDIT" else "CREDIT"

    target_snap = xsp_snapshot if structure.instrument == "XSP" else spx_snapshot
    is_live_broker = cfg.mode in ("PAPER", "LIVE") or structure.env in ("PAPER", "LIVE")
    if target_snap is None and spx_snapshot is None:
        if is_live_broker:
            raise ValueError(
                f"Missing live OPRA snapshot for closing {structure.structure_id}; aborting to prevent mispriced exit."
            )
        priced_legs = close_legs
        fallback_px = max(
            0.05,
            float(structure.current_mark or 0.0),
            float(structure.entry_price or 0.0),
        )
        net_mid = round_cboe_tick(
            fallback_px,
            structure.instrument,
            is_mleg=len(priced_legs) > 1,
            order_side=close_order_side,
        )
        net_nat = net_mid
    else:
        # Force fresh lookup from live snapshot (do not reuse stale entry quotes if current chain lacks the strike)
        fresh_legs = [lg.model_copy(update={"bid": 0.0, "ask": 0.0, "mid": 0.0}) for lg in close_legs]
        priced_legs, net_mid, net_nat = price_legs_from_snapshot(
            fresh_legs,
            close_order_side,
            structure.instrument,
            target_snap,
            fallback_spx_snapshot=spx_snapshot,
        )
        if any(lg.ask <= 0.0 for lg in priced_legs) or net_mid <= 0.0:
            if is_live_broker:
                raise ValueError(
                    f"Missing live OPRA leg quotes for closing {structure.structure_id}; aborting to prevent mispriced exit."
                )
            fallback_px = max(
                0.05,
                float(structure.current_mark or 0.0),
                float(structure.entry_price or 0.0),
            )
            net_mid = round_cboe_tick(
                fallback_px,
                structure.instrument,
                is_mleg=len(priced_legs) > 1,
                order_side=close_order_side,
            )
            net_nat = net_mid
    is_mleg = len(priced_legs) > 1
    tick = cboe_tick_size(net_nat, structure.instrument, is_mleg=is_mleg)

    # Fire-sale price-collar guard on CREDIT closes (selling to close a long spread/strangle/option):
    # If a transient ThetaData quote glitch (e.g. $0.00 bid on a leg or blown-out spread) collapses `net_nat`
    # below 50% of `ref_mark`, anchor the floor to `0.50 * ref_mark` so we never submit a $0.05 fire-sale limit.
    ref_mark = max(
        float(net_mid or 0.0),
        float(structure.current_mark or 0.0),
        float(structure.entry_price or 0.0) * 0.5,
    )
    has_broken_sell_quote = any(lg.side == "sell" and lg.bid <= 0.0 for lg in priced_legs)
    effective_nat = net_nat
    if close_order_side == "CREDIT" and ref_mark >= 0.50:
        collar_floor = max(tick, round(0.50 * ref_mark, 2))
        if has_broken_sell_quote or effective_nat < collar_floor:
            effective_nat = max(effective_nat, collar_floor)

    if urgent_marketable:
        step_mult = max(1, 1 + int(extra_ticks_past_natural))
        raw_lim = (
            (effective_nat + step_mult * tick)
            if close_order_side == "DEBIT"
            else max(tick, effective_nat - step_mult * tick)
        )
        if close_order_side == "CREDIT" and ref_mark >= 0.50:
            raw_lim = max(raw_lim, max(tick, round(0.50 * ref_mark, 2)))
        init_limit = round_cboe_tick(
            raw_lim,
            structure.instrument,
            is_mleg=is_mleg,
            order_side=close_order_side,
            favor_fill=True,
        )
    else:
        init_limit = net_mid

    now_utc = datetime.now(timezone.utc)
    ts_tag = now_utc.strftime("%H%M%S")
    return ExecutionIntentRecord(
        intent_id=f"{structure.structure_id}:CLOSE:{ts_tag}",
        account_lane=structure.account_lane,
        session_date=structure.session_date,
        created_at=now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        source_tag=structure.source_tag,
        tranche_key=structure.tranche_key,
        action="CLOSE",
        mode=cfg.mode,
        instrument=structure.instrument,
        order_class=structure.order_class,
        order_side=close_order_side,
        qty=structure.qty,
        legs=priced_legs,
        net_mid=net_mid,
        net_natural=net_nat,
        initial_limit_price=init_limit,
        max_risk_usd=0.0,
        spread_width_pts=0.0,
        urgent_marketable=urgent_marketable,
        headline=f"CLOSE {structure.source_tag} ({reason})",
        structure_id=structure.structure_id,
    )
