"""Deterministic non-AI pre-trade risk circuit breakers & OCC strike-collision guard."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from typing import Optional
from zoneinfo import ZoneInfo

from app.models import (
    AlpacaAccountSnapshot,
    ExecutionConfig,
    ExecutionIntentRecord,
    ExecutionStructureRecord,
)

_CENTRAL_TZ = ZoneInfo("America/Chicago")


@dataclass(frozen=True, slots=True)
class RiskVerdict:
    passed: bool
    code: str
    detail: str


def collect_open_leg_sides(
    open_structures: list[ExecutionStructureRecord],
    broker_positions: Optional[list[dict]] = None,
) -> dict[str, set[str]]:
    """Map `occ_symbol -> {'buy' | 'sell'}` across active tracked structures and live broker positions.

    `'buy'` means currently LONG that OCC contract; `'sell'` means currently SHORT that OCC contract.
    """
    held: dict[str, set[str]] = {}
    for st in open_structures:
        if st.status not in ("OPEN", "CLOSING"):
            continue
        for lg in st.legs:
            sym = lg.occ_symbol.strip().upper()
            held.setdefault(sym, set()).add(lg.side)

    for pos in broker_positions or []:
        sym = str(pos.get("symbol") or "").strip().upper()
        if len(sym) < 15:
            continue
        try:
            qty_val = float(pos.get("qty") or 0.0)
        except (TypeError, ValueError):
            qty_val = 0.0
        side_str = str(pos.get("side") or "").strip().lower()
        if qty_val < 0 or side_str == "short":
            held.setdefault(sym, set()).add("sell")
        elif qty_val > 0 or side_str == "long":
            held.setdefault(sym, set()).add("buy")
    return held


def evaluate_pre_trade_risk(
    intent: ExecutionIntentRecord,
    cfg: ExecutionConfig,
    *,
    desk_enabled: bool,
    existing_open_intent_ids: set[str],
    open_structures: list[ExecutionStructureRecord],
    today_total_pnl_usd: float,
    daily_halt_tripped: bool,
    account: Optional[AlpacaAccountSnapshot] = None,
    broker_positions: Optional[list[dict]] = None,
    enforce_quote_freshness: bool = False,
    max_deployed_cap_usd: Optional[float] = None,
    current_deployed_risk_usd: float = 0.0,
) -> RiskVerdict:
    """Run all deterministic pre-trade checks (including 15s OPRA freshness & 60% Challenge Ledger deployed cap).

    Closing orders (`intent.action == "CLOSE"`) bypass exposure caps so stops and
    flattening orders are never blocked by risk limits.
    """
    if cfg.mode == "OFF":
        return RiskVerdict(False, "BLOCKED_MODE_OFF", "Execution mode is OFF.")

    if intent.action == "CLOSE":
        if cfg.mode in ("PAPER", "LIVE") and (account is None or not account.connected):
            err = account.error if account else "Account unavailable"
            return RiskVerdict(False, "BLOCKED_ACCOUNT_DISCONNECTED", f"Alpaca {cfg.mode} disconnected: {err}")
        return RiskVerdict(True, "PASSED", "Closing order bypasses entry risk caps.")

    # 1. Desk allowlist
    if not desk_enabled:
        return RiskVerdict(
            False,
            "BLOCKED_DESK_DISABLED",
            f"Desk {intent.source_tag} is not enabled in active allowlist.",
        )

    # 1b. Alpaca index mleg single-expiration constraint (calendar/diagonal spreads cannot be atomic mleg)
    if intent.order_class == "mleg":
        unique_exps = {lg.expiration.strip()[:10] for lg in intent.legs if lg.expiration}
        if len(unique_exps) > 1:
            return RiskVerdict(
                False,
                "BLOCKED_MLEG_MIXED_EXPIRATION",
                (
                    f"Alpaca index mleg orders require all legs to share one expiration date "
                    f"(got {sorted(unique_exps)}); cross-expiration calendar/diagonal spreads are unsupported."
                ),
            )

    # 2. Idempotency
    if intent.intent_id in existing_open_intent_ids:
        return RiskVerdict(
            False,
            "BLOCKED_DUPLICATE_INTENT",
            f"Duplicate signal {intent.intent_id} already processed today.",
        )

    # 3. Daily loss circuit breaker
    if daily_halt_tripped or today_total_pnl_usd <= -abs(cfg.max_daily_loss_usd):
        return RiskVerdict(
            False,
            "BLOCKED_DAILY_LOSS_BREAKER",
            f"Daily P&L (${today_total_pnl_usd:+,.0f}) breached -${abs(cfg.max_daily_loss_usd):,.0f} stop.",
        )

    # 4. Max concurrent open structures
    active_count = sum(1 for s in open_structures if s.status in ("OPEN", "CLOSING"))
    if active_count >= cfg.max_concurrent_positions:
        return RiskVerdict(
            False,
            "BLOCKED_MAX_CONCURRENT",
            f"Open structures ({active_count}) at cap ({cfg.max_concurrent_positions}).",
        )

    # 5. Per-trade max risk cap (scaled 1/10th automatically only if user set SPXW cap, or strict cap)
    if not math.isfinite(intent.max_risk_usd) or intent.max_risk_usd <= 0.0:
        return RiskVerdict(
            False,
            "BLOCKED_INVALID_QUOTES",
            "Computed max_risk_usd is non-finite or <= $0 (missing live OPRA quotes).",
        )
    if intent.max_risk_usd > cfg.max_risk_per_trade_usd:
        return RiskVerdict(
            False,
            "BLOCKED_MAX_RISK_PER_TRADE",
            f"Trade max risk ${intent.max_risk_usd:,.0f} exceeds cap ${cfg.max_risk_per_trade_usd:,.0f}.",
        )

    # 5b. 60% Challenge Ledger total concurrent deployed capital cap (open structures + working entry orders)
    if max_deployed_cap_usd is not None:
        projected_deployed = round(current_deployed_risk_usd + intent.max_risk_usd, 2)
        if projected_deployed > max_deployed_cap_usd + 1e-6:
            return RiskVerdict(
                False,
                "BLOCKED_MAX_DEPLOYED_CAPITAL",
                (
                    f"Total deployed risk (${current_deployed_risk_usd:,.0f} active + "
                    f"${intent.max_risk_usd:,.0f} new = ${projected_deployed:,.0f}) exceeds "
                    f"{cfg.max_deployed_pct:.0f}% {cfg.account_lane} Challenge cap (${max_deployed_cap_usd:,.0f})."
                ),
            )

    # 5c. Two-tier OPRA quote freshness gate (chain-wide 0DTE <= 15s AND per-leg <= 60s)
    if enforce_quote_freshness:
        if intent.quote_age_seconds is None or intent.quote_age_seconds > cfg.max_quote_age_seconds:
            age_lbl = (
                "missing timestamp"
                if intent.quote_age_seconds is None
                else f"{intent.quote_age_seconds:.1f}s old"
            )
            return RiskVerdict(
                False,
                "BLOCKED_STALE_OPRA_QUOTES",
                f"ThetaData OPRA chain quotes ({age_lbl}) exceed {cfg.max_quote_age_seconds:.0f}s freshness limit.",
            )
        if (
            intent.max_leg_quote_age_seconds is not None
            and intent.max_leg_quote_age_seconds > cfg.max_leg_quote_age_seconds
        ):
            return RiskVerdict(
                False,
                "BLOCKED_STALE_LEG_QUOTE",
                f"Order leg OPRA quote ({intent.max_leg_quote_age_seconds:.1f}s old) exceeds {cfg.max_leg_quote_age_seconds:.0f}s leg freshness cap.",
            )

    # 5d. Optional configurable 0DTE broker entry cutoff (e.g., 14:25 CST for 15:30 ET cutoff accounts)
    if cfg.zero_dte_entry_cutoff_cst and intent.legs:
        is_0dte = any((lg.expiration or intent.session_date).strip()[:10] == intent.session_date for lg in intent.legs)
        if is_0dte:
            try:
                ch, cm = cfg.zero_dte_entry_cutoff_cst.strip().split(":", 1)
                cutoff_mins = int(ch) * 60 + int(cm)
                now_cst = datetime.now(timezone.utc).astimezone(_CENTRAL_TZ)
                if now_cst.date().isoformat() == intent.session_date and (now_cst.hour * 60 + now_cst.minute) >= cutoff_mins:
                    return RiskVerdict(
                        False,
                        "BLOCKED_0DTE_CUTOFF",
                        f"0DTE entry blocked at {now_cst.strftime('%H:%M CST')} (>= configured {cfg.zero_dte_entry_cutoff_cst} CST broker cutoff).",
                    )
            except ValueError:
                pass

    # 6. Opposite-side OCC strike collision guard (prevents un-winging an open spread/butterfly)
    held_map = collect_open_leg_sides(open_structures, broker_positions)
    for lg in intent.legs:
        sym = lg.occ_symbol.strip().upper()
        existing_sides = held_map.get(sym)
        if not existing_sides:
            continue
        opposite = "sell" if lg.side == "buy" else "buy"
        if opposite in existing_sides:
            return RiskVerdict(
                False,
                "BLOCKED_STRIKE_COLLISION",
                f"Leg {lg.side.upper()} {sym} collides with an open {opposite.upper()} leg (would alter existing spread).",
            )

    # 7. OPRA Bid-Ask quote sanity check & net price / natural credit validation
    if (
        not math.isfinite(intent.net_mid)
        or intent.net_mid <= 0.0
        or not math.isfinite(intent.initial_limit_price)
        or intent.initial_limit_price <= 0.0
    ):
        return RiskVerdict(
            False,
            "BLOCKED_INVALID_NET_PRICE",
            f"Non-positive net_mid (${intent.net_mid:.2f}) or limit price (${intent.initial_limit_price:.2f}).",
        )
    for lg in intent.legs:
        if (
            not math.isfinite(lg.bid)
            or not math.isfinite(lg.ask)
            or lg.ask <= 0.0
            or lg.ask < lg.bid
        ):
            return RiskVerdict(
                False,
                "BLOCKED_BAD_OPRA_QUOTE",
                f"Invalid OPRA quote on {lg.occ_symbol} (bid={lg.bid:.2f}, ask={lg.ask:.2f}).",
            )
        if lg.side == "sell" and lg.bid <= 0.0:
            return RiskVerdict(
                False,
                "BLOCKED_ZERO_SHORT_BID",
                f"Short leg {lg.occ_symbol} has $0.00 bid.",
            )
    if intent.order_side == "CREDIT":
        raw_nat_credit = sum(lg.bid * lg.ratio_qty for lg in intent.legs if lg.side == "sell") - sum(
            lg.ask * lg.ratio_qty for lg in intent.legs if lg.side == "buy"
        )
        if not math.isfinite(raw_nat_credit) or raw_nat_credit <= 0.0:
            return RiskVerdict(
                False,
                "BLOCKED_NEGATIVE_NATURAL_CREDIT",
                f"Raw natural credit (${raw_nat_credit:.2f}) <= $0.00; spread is too wide or inverted.",
            )
    leg_spread_sum = sum(max(0.0, lg.ask - lg.bid) * lg.ratio_qty for lg in intent.legs)
    spread_pct = (leg_spread_sum / max(0.05, intent.net_mid)) * 100.0
    if spread_pct > cfg.max_spread_pct:
        return RiskVerdict(
            False,
            "BLOCKED_WIDE_SPREAD",
            f"Net spread width ({spread_pct:.1f}% of mid) exceeds {cfg.max_spread_pct:.1f}% sanity cap.",
        )

    # 8. Broker account level & buying power gate (PAPER / LIVE only; skipped in SHADOW)
    if cfg.mode in ("PAPER", "LIVE"):
        if account is None or not account.connected:
            err = account.error if account else "Not connected"
            return RiskVerdict(
                False,
                "BLOCKED_ACCOUNT_DISCONNECTED",
                f"Alpaca {cfg.mode} account not connected: {err}",
            )
        req_level = 3 if intent.order_class == "mleg" else 2
        if account.options_approved_level < req_level:
            return RiskVerdict(
                False,
                "BLOCKED_OPTIONS_LEVEL",
                f"Alpaca account options level {account.options_approved_level} < required Level {req_level}.",
            )
        if account.options_buying_power < intent.max_risk_usd:
            return RiskVerdict(
                False,
                "BLOCKED_BUYING_POWER",
                f"Options buying power (${account.options_buying_power:,.0f}) < trade risk (${intent.max_risk_usd:,.0f}).",
            )

    return RiskVerdict(True, "PASSED", "All pre-trade risk & strike-collision checks passed.")
