"""Read-only Consolidated Live Alerts aggregator across all 6 live alert desks.

Zero mutation of existing strategy desks: consumes existing live alert records,
triggered-alert snapshots, live readiness evaluations, and SQLite alert rows
to present one unified, Robinhood-ready execution feed.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Literal, Optional
from zoneinfo import ZoneInfo

from app.last30m import _fmt_gex
from app.models import (
    AlertEvent,
    ConsolidatedAlertItem,
    ConsolidatedAlertStatus,
    ConsolidatedDeskState,
    ConsolidatedDeskStatus,
    ConsolidatedDirection,
    ConsolidatedLiveAlertsResponse,
    ConsolidatedLiveAlertsSummary,
    ConsolidatedOrderLeg,
    ConsolidatedOrderSide,
    CrowdedFlowLiveResponse,
    CrowdedFlowTriggeredAlert,
    GammaFlipLiveResponse,
    GammaFlipTriggeredAlert,
    GapUpTrapLiveResponse,
    GapUpTrapTriggeredAlert,
    OpeningBellScalpActiveTicket,
    OpeningBellScalpLiveResponse,
    OvernightFearDipLiveResponse,
    OvernightFearDipTriggeredAlert,
    IronCondorKillSwitchState,
    Last10mKillSwitchState,
    Last5mLiveResponse,
    Last5mTriggeredAlert,
    Last30mLiveResponse,
    Last30mTriggeredAlert,
    LiveAlertRecord,
    LiveSessionStatus,
    LongOtmLiveResponse,
    LongOtmTriggeredTicket,
    LongStrangleLiveResponse,
    LongStrangleTriggeredAlert,
    MiddayButterflyLiveResponse,
    MiddayButterflyTriggeredAlert,
    MiddayDiagonalLiveResponse,
    MiddayDiagonalTriggeredAlert,
    BwbLiveResponse,
    BwbTriggeredAlert,
    NonMeStrangleLiveResponse,
    NonMeStrangleTriggeredAlert,
    CallCondorLiveResponse,
    CallCondorTriggeredAlert,
    CalendarDeskLiveResponse,
    CalendarDeskTriggeredAlert,
    VerticalDeskLiveResponse,
    VerticalDeskTriggeredAlert,
    OpeningDipFadeLiveResponse,
    OpeningDipFadeTriggeredAlert,
    MidMorningGexLiveResponse,
    MidMorningTriggeredAlert,
    ConvexCallLiveResponse,
    ConvexCallTriggeredAlert,
    PostMocSignal,
    PostMocTriggeredAlert,
    WallBreakLiveResponse,
    WallBreakTriggeredAlert,
    VwapThetaLiveResponse,
    VwapThetaTriggeredTicket,
)
from app.strategy import parse_iron_condor_strikes

CENTRAL_TZ = ZoneInfo("America/Chicago")

_FLY_RE = re.compile(
    r"(?:Buy\s+)?(\d+(?:\.\d+)?)P\s*/\s*(?:Sell\s+)?(\d+(?:\.\d+)?)P\+C\s*/\s*(?:Buy\s+)?(\d+(?:\.\d+)?)C",
    re.IGNORECASE,
)
_VERT_RE = re.compile(r"(\d+(?:\.\d+)?)[CP]?/(\d+(?:\.\d+)?)([CP])", re.IGNORECASE)
_SINGLE_RE = re.compile(r"\b(\d{3,5}(?:\.\d+)?)([CP])\b", re.IGNORECASE)


def _fk(val: float) -> str:
    return f"{int(val)}" if float(val).is_integer() else f"{val:.1f}"


def _format_cst_time(iso_ts: str, fallback: str = "") -> str:
    if fallback:
        return fallback
    raw = (iso_ts or "").strip()
    if not raw:
        return "--:-- CST"
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(CENTRAL_TZ).strftime("%H:%M:%S CST")
    except ValueError:
        return fallback or raw


def _parse_iso_epoch(iso_ts: str) -> float:
    raw = (iso_ts or "").strip()
    if not raw:
        return 0.0
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def _fmt_exit_reason(reason: Optional[str]) -> str:
    mapping = {
        "TAKE_PROFIT": "TP HIT",
        "STOP_LOSS": "SL HIT",
        "TRAILING_STOP": "TRAIL STOP",
        "TIME_STOP": "TIME STOP",
        "EOD_FLATTEN": "EOD FLATTEN",
        "EOD_CLOSE": "EOD CLOSE",
        "CASH_SETTLED": "CASH SETTLED",
    }
    if not reason:
        return "CLOSED"
    return mapping.get(reason, reason.replace("_", " "))


# ---------------------------------------------------------------------------
# Normalizers — 1 per live desk (in-memory / SQLite live records)
# ---------------------------------------------------------------------------


def normalize_live_alert_record(row: LiveAlertRecord) -> ConsolidatedAlertItem:
    t_upper = row.ticker.strip().upper()
    is_closed = row.status == "CLOSED"
    status: ConsolidatedAlertStatus = "CLOSED" if is_closed else "OPEN"

    legs: list[ConsolidatedOrderLeg] = []
    if row.strategy == "IRON_CONDOR":
        direction: ConsolidatedDirection = "NEUTRAL"
        order_side: ConsolidatedOrderSide = "CREDIT"
        robinhood_name = "Short Iron Condor"
        structure_label = "10-Wide Iron Condor"
        strikes = parse_iron_condor_strikes(row.contract)
        if strikes is not None:
            put_short, put_long, call_short, call_long = strikes
            width = max(1.0, abs(put_short - put_long))
            structure_label = f"{int(round(width))}-Wide Iron Condor"
            legs = [
                ConsolidatedOrderLeg(action="BUY", option_type="PUT", strike=put_long, role="Lower protective put wing"),
                ConsolidatedOrderLeg(action="SELL", option_type="PUT", strike=put_short, role="Short put (inner floor)"),
                ConsolidatedOrderLeg(action="SELL", option_type="CALL", strike=call_short, role="Short call (inner ceiling)"),
                ConsolidatedOrderLeg(action="BUY", option_type="CALL", strike=call_long, role="Upper protective call wing"),
            ]
            ticket_text = (
                f"IRON CONDOR 1x {t_upper} {row.expiration} • "
                f"BUY {_fk(put_long)}P / SELL {_fk(put_short)}P • "
                f"SELL {_fk(call_short)}C / BUY {_fk(call_long)}C "
                f"@ ${row.entry_price:.2f} Credit • Hold to 15:00 CST Cash Settle"
            )
            max_risk_ct = max(0.0, (width - row.entry_price) * 100.0)
        else:
            ticket_text = f"IRON CONDOR 1x {row.contract} {row.expiration} @ ${row.entry_price:.2f} Credit"
            max_risk_ct = max(0.0, (row.stop_loss - row.entry_price) * 100.0)
        entry_label = f"${row.entry_price:.2f} Credit"
        max_risk_label = f"${max_risk_ct:,.0f} / ct"
        exit_rule_label = "Hold to 15:00 CST Cash Settle"
        headline = f"{t_upper} IC · {row.contract.replace(t_upper, '').strip()}"
    else:
        is_call = row.strategy == "LONG_CALL"
        direction = "BULLISH" if is_call else "BEARISH"
        order_side = "DEBIT"
        robinhood_name = "Long Call" if is_call else "Long Put"
        opt_type = "CALL" if is_call else "PUT"
        opt_letter = "C" if is_call else "P"
        structure_label = f"Long OTM {'Call' if is_call else 'Put'} ({abs(row.delta) * 100:.0f}Δ)"
        legs = [
            ConsolidatedOrderLeg(
                action="BUY",
                option_type=opt_type,
                strike=float(row.strike),
                role=f"Single-leg OTM {'call' if is_call else 'put'}",
            )
        ]
        ticket_text = (
            f"BUY 1x {t_upper} {row.expiration} {_fk(row.strike)}{opt_letter} "
            f"@ ${row.entry_price:.2f} • TP ${row.take_profit:.2f} · SL ${row.stop_loss:.2f}"
        )
        entry_label = f"${row.entry_price:.2f} Debit"
        max_risk_ct = max(0.0, row.entry_price * 100.0)
        max_risk_label = f"${max_risk_ct:,.0f} / ct"
        exit_rule_label = f"TP ${row.take_profit:.2f} · SL ${row.stop_loss:.2f}"
        headline = f"BUY {t_upper} {_fk(row.strike)}{opt_letter} ({row.sub_regime})"

    exit_price_label = f"${row.exit_price:.2f}" if row.exit_price is not None else None
    status_detail = _fmt_exit_reason(row.exit_reason) if is_closed else exit_rule_label
    live_pnl = row.profit_loss_contract if is_closed else None
    live_pnl_pct = row.profit_loss_pct if is_closed else None

    tags = [
        f"{t_upper} {row.ticker_price_at_alert:.2f}",
        row.macro_regime,
        row.sub_regime,
    ]
    if row.conviction_score is not None:
        tags.append(f"Conviction {row.conviction_score}")

    is_ic = row.strategy == "IRON_CONDOR"
    return ConsolidatedAlertItem(
        uid=f"iron_condor:{row.id}" if is_ic else f"live_alerts:{row.id}",
        strategy_id="IRON_CONDOR" if is_ic else "LIVE_ALERTS",
        strategy_label="Iron Condor" if is_ic else "Live Alerts",
        strategy_href="/iron-condor" if is_ic else "/live-alerts",
        session_date=row.trade_date,
        triggered_at=row.triggered_at,
        triggered_time_cst=_format_cst_time(row.triggered_at),
        ticker=t_upper,
        direction=direction,
        structure_label=structure_label,
        status=status,
        status_detail=status_detail,
        spot_at_trigger=row.ticker_price_at_alert,
        headline=headline,
        order_ticket_text=ticket_text,
        order_side=order_side,
        robinhood_strategy_name=robinhood_name,
        entry_price_label=entry_label,
        max_risk_label=max_risk_label,
        exit_rule_label=exit_rule_label,
        exit_price_label=exit_price_label,
        live_pnl=live_pnl,
        live_pnl_pct=live_pnl_pct,
        legs=legs,
        context_tags=tags,
    )


def normalize_last30m_alert(tr: Last30mTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.primary_10w
    is_call = c.right == "C"
    opt_type = "CALL" if is_call else "PUT"
    direction: ConsolidatedDirection = "BEARISH" if is_call else "BULLISH"
    robinhood_name = "Bear Call Credit Spread" if is_call else "Bull Put Credit Spread"
    structure_label = f"{int(c.wing_width)}-Wide {'Bear Call' if is_call else 'Bull Put'} Credit Spread"
    settled = tr.settled_limit_pnl is not None
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    status_detail = (
        f"Cash Settled @ {tr.settled_spot:.2f}" if settled and tr.settled_spot is not None else "Hold to 15:00 CST Cash Settle"
    )

    legs = [
        ConsolidatedOrderLeg(
            action="SELL",
            option_type=opt_type,
            strike=float(c.short_strike),
            role=f"Short {abs(c.short_delta) * 100:.0f}Δ credit leg",
        ),
        ConsolidatedOrderLeg(
            action="BUY",
            option_type=opt_type,
            strike=float(c.long_strike),
            role=f"Outer {int(c.wing_width)}-pt protective wing",
        ),
    ]

    return ConsolidatedAlertItem(
        uid=f"last_30_mins:{tr.session_date}",
        strategy_id="LAST_30_MINS",
        strategy_label="Last 30 Mins",
        strategy_href="/last-30-mins",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction=direction,
        structure_label=structure_label,
        status=status,
        status_detail=status_detail,
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"{'BEAR CALL' if is_call else 'BULL PUT'} {_fk(c.short_strike)}/{_fk(c.long_strike)}{c.right} ({int(c.wing_width)}w)",
        order_ticket_text=c.order_ticket_text,
        order_side="CREDIT",
        robinhood_strategy_name=robinhood_name,
        entry_price_label=f"${c.credit_limit:.2f} Limit Credit (Nat ${c.credit_natural:.2f})",
        max_risk_label=f"${c.max_risk_contract:,.0f} / ct",
        exit_rule_label="Hold to 15:00 CST Cash Settle",
        exit_price_label=f"Settle {tr.settled_spot:.2f}" if tr.settled_spot is not None else None,
        live_pnl=tr.settled_limit_pnl,
        live_pnl_pct=(
            round((tr.settled_limit_pnl / c.max_risk_contract) * 100.0, 1)
            if (tr.settled_limit_pnl is not None and c.max_risk_contract > 0)
            else None
        ),
        legs=legs,
        context_tags=[
            f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
            f"GEX {_fmt_gex(tr.net_gex)}",
            f"Day {tr.day_change_pts:+.1f} pts",
            f"Wall {tr.wall_level:.0f} ({tr.wall_distance_pts:.1f} pts)",
        ],
    )


def normalize_bwb_alert(tr: BwbTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.candidate
    opt_c = c.option_type[0]
    settled = tr.settled_cob_pnl is not None
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    side: ConsolidatedOrderSide = "CREDIT" if c.net_debit_cob <= 0.0 else "DEBIT"
    px_lbl = (
        f"${abs(c.net_debit_cob):.2f} Net Credit (Zero {c.zero_risk_side.title()} Risk)"
        if c.net_debit_cob <= 0.0
        else f"${c.net_debit_cob:.2f} Net Debit"
    )
    legs = [
        ConsolidatedOrderLeg(action="BUY", option_type=c.option_type, strike=float(c.long_inner_strike), role="Long inner wing (1x)"),
        ConsolidatedOrderLeg(action="SELL", option_type=c.option_type, strike=float(c.short_center_strike), role="Short center body (2x)"),
        ConsolidatedOrderLeg(action="BUY", option_type=c.option_type, strike=float(c.long_outer_strike), role="Long broken outer wing (1x)"),
    ]
    return ConsolidatedAlertItem(
        uid=f"bwb_desk:{tr.session_date}:{tr.tranche}",
        strategy_id="BWB_DESK",
        strategy_label="Broken-Wing Fly (BWB)",
        strategy_href="/bwb",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction=c.direction,
        structure_label=c.tranche_label,
        status=status,
        status_detail=f"Cash Settled @ {tr.settled_spot:.2f}" if (settled and tr.settled_spot is not None) else "Hold to 15:00 CST Cash Settle",
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"{c.tranche_label} · Buy {_fk(c.long_inner_strike)} / Sell 2x {_fk(c.short_center_strike)} / Buy {_fk(c.long_outer_strike)}{opt_c}",
        order_ticket_text=c.order_ticket_text,
        order_side=side,
        robinhood_strategy_name=f"Broken-Wing {c.option_type.title()} Butterfly",
        entry_price_label=px_lbl,
        max_risk_label=f"${c.max_risk_contract:,.0f} / ct (Max +${c.max_reward_contract:,.0f})",
        exit_rule_label="Hold to 15:00 CST Cash Settle ($0 exit fee/slip)",
        exit_price_label=f"Settle {tr.settled_spot:.2f}" if tr.settled_spot is not None else None,
        live_pnl=tr.settled_cob_pnl,
        live_pnl_pct=(
            round((tr.settled_cob_pnl / c.max_risk_contract) * 100.0, 1)
            if (tr.settled_cob_pnl is not None and c.max_risk_contract > 0)
            else None
        ),
        legs=legs,
        context_tags=[
            f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
            f"VIX {tr.vix:.1f} (Δ{tr.dvix_am:+.1f})",
            f"PutSlope {tr.put_skew_slope:+.1f}v",
            f"Smile {tr.smile_bfly:+.1f}v · RV {tr.rv_intra:.0f}%",
        ],
        webhook_dispatched=tr.webhook_dispatched,
    )


def normalize_non_me_strangle_alert(tr: NonMeStrangleTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.candidate
    settled = tr.settled_nat_pnl is not None
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    preset_tag = "Retail-Cap" if tr.preset == "RETAIL_CAP" else "Apex"
    legs = [
        ConsolidatedOrderLeg(action="BUY", option_type="PUT", strike=float(c.put_strike), role="Long 0DTE Put"),
        ConsolidatedOrderLeg(action="BUY", option_type="CALL", strike=float(c.call_strike), role="Long 0DTE Call"),
    ]
    return ConsolidatedAlertItem(
        uid=f"non_me_strangle:{tr.session_date}:{tr.tranche}",
        strategy_id="NON_ME_STRANGLE",
        strategy_label="Long Strangles (Non-ME)",
        strategy_href="/non-me-strangles",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction="NEUTRAL",
        structure_label=f"{c.tranche_label} · {c.structure_label}",
        status=status,
        status_detail=(
            f"{_fmt_exit_reason(tr.exit_reason)} @ {tr.exit_time_cst or '15:00 CST'}"
            if settled
            else c.exit_rule_label
        ),
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"NON-ME ({preset_tag}) · Buy {_fk(c.put_strike)}P / Buy {_fk(c.call_strike)}C ({c.structure_label})",
        order_ticket_text=c.order_ticket_text,
        order_side="DEBIT",
        robinhood_strategy_name="Long Straddle" if c.put_strike == c.call_strike else "Long Strangle",
        entry_price_label=f"${c.debit_nat_usd / 100.0:.2f} Nat (${c.debit_nat_usd:,.0f})",
        max_risk_label=f"${c.debit_nat_usd:,.0f} / ct (Defined Debit)",
        exit_rule_label=c.exit_rule_label,
        exit_price_label=f"Settle {tr.settled_spot:.2f}" if tr.settled_spot is not None else None,
        live_pnl=tr.settled_nat_pnl,
        live_pnl_pct=(
            round((tr.settled_nat_pnl / c.debit_nat_usd) * 100.0, 1)
            if (tr.settled_nat_pnl is not None and c.debit_nat_usd > 0)
            else None
        ),
        legs=legs,
        context_tags=[
            f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
            f"HV5/20 {tr.hv5_hv20_ratio:.2f}x",
            f"PW {_fk(tr.put_wall)}",
            f"Term {tr.term_slope:+.1f}v · Pre30 {tr.pre30m_range_pts:.1f}p",
        ],
        webhook_dispatched=tr.webhook_dispatched,
    )


def normalize_calendar_desk_alert(tr: CalendarDeskTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.candidate
    r_ch = c.option_type[0]
    settled = tr.settled_cob_pnl is not None
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    legs = [
        ConsolidatedOrderLeg(action="SELL", option_type=c.option_type, strike=float(c.strike), role=f"Short 0DTE ({c.short_expiration})"),
        ConsolidatedOrderLeg(action="BUY", option_type=c.option_type, strike=float(c.strike), role=f"Long 1DTE ({c.long_expiration})"),
    ]
    return ConsolidatedAlertItem(
        uid=f"calendar_desk:{tr.session_date}:{tr.tranche}",
        strategy_id="CALENDAR_DESK",
        strategy_label="Horizontal Calendar",
        strategy_href="/calendar-desk",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction="NEUTRAL",
        structure_label=c.tranche_label,
        status=status,
        status_detail=f"{_fmt_exit_reason(tr.exit_reason)} @ {tr.exit_time_cst or '14:50 CST'}" if settled else c.exit_rule_label,
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"{c.tranche_label} · Sell {c.short_expiration} {_fk(c.strike)}{r_ch} / Buy {c.long_expiration} {_fk(c.strike)}{r_ch}",
        order_ticket_text=c.order_ticket_text,
        order_side="DEBIT",
        robinhood_strategy_name=f"0DTE/1DTE {c.option_type.title()} Calendar Spread",
        entry_price_label=f"${c.debit_cob_usd / 100.0:.2f} COB Debit (${c.debit_cob_usd:,.0f})",
        max_risk_label=f"${c.debit_cob_usd:,.0f} / ct (Defined Debit)",
        exit_rule_label=c.exit_rule_label,
        exit_price_label=tr.exit_time_cst,
        live_pnl=tr.settled_cob_pnl,
        live_pnl_pct=(
            round((tr.settled_cob_pnl / c.debit_cob_usd) * 100.0, 1)
            if (tr.settled_cob_pnl is not None and c.debit_cob_usd > 0)
            else None
        ),
        legs=legs,
        context_tags=[
            f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
            f"RV {tr.rv_intra:.1f}% · ΔVIX {tr.dvix_am:+.1f}",
            f"PutSlp {tr.put_skew_slope:+.1f}v",
            f"Skew {tr.skew_25d:+.1f}v · Bfly {tr.smile_bfly:+.1f}v",
        ],
        webhook_dispatched=tr.webhook_dispatched,
    )


def normalize_opening_dip_fade_alert(tr: OpeningDipFadeTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.candidate
    settled = tr.settled_cob_pnl is not None
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    legs = [
        ConsolidatedOrderLeg(action="SELL", option_type="PUT", strike=float(c.short_strike), role=f"Short ~25Δ Put ({c.expiration})"),
        ConsolidatedOrderLeg(action="BUY", option_type="PUT", strike=float(c.long_strike), role=f"Long Protective Wing ({c.expiration})"),
    ]
    leg_str = f"Sell {_fk(c.short_strike)}P / Buy {_fk(c.long_strike)}P"
    return ConsolidatedAlertItem(
        uid=f"opening_dip_fade:{tr.session_date}",
        strategy_id="OPENING_DIP_FADE",
        strategy_label="Opening Dip Fade",
        strategy_href="/opening-dip-fade",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction="BULLISH",
        structure_label=f"0DTE Bull Put ({int(c.width_pts)}w)",
        status=status,
        status_detail=f"{tr.exit_reason or 'CASH_SETTLE'} @ 15:00 CST" if settled else "Hold to 15:00 CST Cash Settle ($0 exit fee)",
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"Opening GEX-Pin Dip Fade · {leg_str}",
        order_ticket_text=c.order_ticket_text,
        order_side="CREDIT",
        robinhood_strategy_name="0DTE Bull Put Credit Spread",
        entry_price_label=f"${c.credit_cob:.2f} CR COB (${c.credit_nat:.2f} Nat)",
        max_risk_label=f"${c.max_risk_nat_usd:,.0f} / ct (10pt Wing)",
        exit_rule_label="Hold to 15:00 CST Cash Settlement ($0 exit spread & fee)",
        exit_price_label="15:00 CST" if settled else None,
        live_pnl=tr.settled_cob_pnl,
        live_pnl_pct=(
            round((tr.settled_cob_pnl / c.max_risk_nat_usd) * 100.0, 1)
            if (tr.settled_cob_pnl is not None and c.max_risk_nat_usd > 0)
            else None
        ),
        legs=legs,
        context_tags=[
            f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
            f"Dip {tr.ret_open_pct:+.2f}% vs Open {tr.open_spot:.2f}",
            f"Net GEX {_fmt_gex(tr.net_gex)}",
            f"VIX {tr.vix:.1f}",
        ],
        webhook_dispatched=True,
    )


def normalize_long_otm_alert(tr: LongOtmTriggeredTicket) -> ConsolidatedAlertItem:
    opt_type: Literal["CALL", "PUT"] = "CALL" if tr.right == "C" else "PUT"
    direction: ConsolidatedDirection = "BULLISH" if tr.direction == "LONG_CALL" else "BEARISH"
    side_lbl = "Long Call" if tr.direction == "LONG_CALL" else "Long Put"
    status: ConsolidatedAlertStatus = "CLOSED" if tr.settled else "OPEN"
    legs = [
        ConsolidatedOrderLeg(
            action="BUY",
            option_type=opt_type,
            strike=float(tr.spx_strike),
            role=f"Long ~{int(round(abs(tr.delta) * 100))}Δ 0DTE {opt_type.title()} ({tr.setup_label})",
        )
    ]
    tags = [
        f"SPX {tr.spot_at_trigger:.2f}",
        f"{tr.setup_label} ({tr.guardrail_mode})",
        f"VIX1D {tr.vix1d_at_trigger:.1f} / VIX {tr.vix_at_trigger:.1f}",
        f"XSP {_fk(tr.xsp_strike)}{tr.right}",
    ]
    if tr.settled:
        st_detail = f"{tr.exit_reason or 'CLOSED'} @ ${tr.exit_bid_spx or 0.0:.2f} ({tr.exit_time_cst or ''})"
    elif tr.stage2_armed:
        st_detail = f"Stage 2 Trail Armed (+75%) · Stop ${tr.active_stop_px:.2f}"
    elif tr.stage1_armed:
        st_detail = f"Stage 1 Trail Armed (+30%) · Stop ${tr.active_stop_px:.2f}"
    else:
        st_detail = f"Active · Hard SL ${tr.stop_loss_px:.2f} (-48%) · Trail +30%/+75%"
    return ConsolidatedAlertItem(
        uid=f"long_otm:{tr.session_date}",
        strategy_id="LIVE_ALERTS",
        strategy_label="Long OTM",
        strategy_href="/long-otm",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker="SPX",
        direction=direction,
        structure_label=f"0DTE {side_lbl} ({tr.setup_label})",
        status=status,
        status_detail=st_detail,
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"Long OTM ({tr.setup_label}) · BUY SPX {_fk(tr.spx_strike)}{tr.right} @ ${tr.spx_entry_ask:.2f}",
        order_ticket_text=tr.order_ticket_text,
        robinhood_strategy_name=f"Buy {opt_type.title()}",
        legs=legs,
        order_side="DEBIT",
        entry_price_label=f"${tr.spx_entry_ask:.2f} Ask (Mid ${tr.spx_entry_mid:.2f})",
        max_risk_label=f"${round(tr.spx_entry_ask * 100.0, 2):,.0f} (1 ct)",
        exit_rule_label="2-Stage Trail (+30%/+75%) · -48% Hard SL · 15:00 EOD",
        live_pnl=tr.spx_nat_pnl,
        context_tags=tags,
    )


def normalize_vwap_theta_alert(tr: VwapThetaTriggeredTicket) -> ConsolidatedAlertItem:
    opt_type: Literal["CALL", "PUT"] = "PUT" if tr.right == "P" else "CALL"
    direction: ConsolidatedDirection = "BULLISH" if tr.side == "BULL_PUT" else "BEARISH"
    side_lbl = "Bull Put" if tr.side == "BULL_PUT" else "Bear Call"
    is_stopped = tr.settled and tr.exit_reason in ("-8pt Breach Stop", "Thesis-Death Stop")
    status: ConsolidatedAlertStatus = "CLOSED" if is_stopped else ("SETTLED" if tr.settled else "ACTIVE")
    legs = [
        ConsolidatedOrderLeg(
            action="SELL",
            option_type=opt_type,
            strike=float(tr.spx_short_strike),
            role=f"Short ~{int(round(abs(tr.short_delta) * 100))}Δ {opt_type.title()} ({tr.tranche_label})",
        ),
        ConsolidatedOrderLeg(
            action="BUY",
            option_type=opt_type,
            strike=float(tr.spx_long_strike),
            role=f"Outer {int(tr.width_pts)}-pt protective wing",
        ),
    ]
    tags = [
        f"SPX {tr.spot_at_trigger:.2f} vs VWAP {tr.vwap_at_trigger:.2f}",
        f"{tr.tranche_label} ({tr.guardrail_mode})",
        f"VIX {tr.vix_at_trigger:.1f}",
        f"XSP {_fk(tr.xsp_short_strike)}/{_fk(tr.xsp_long_strike)}{tr.right} (${int(tr.xsp_width_pts)}w)",
    ]
    if tr.gap_up_trap_overlap:
        tags.append("Advisory: Gap-Up Trap Bear Call Active")
    if tr.exit_mode == "THESIS_DEATH_STOP":
        exit_rule_lbl = "Hold to 15:00 CST or Neg-GEX Thesis-Death Stop"
    elif tr.exit_mode == "DEEP_BREACH_8PT":
        exit_rule_lbl = "Hold to 15:00 CST or -8pt Short-Strike Breach Stop"
    else:
        exit_rule_lbl = "Hold to 15:00 CST Cash Settle ($0 exit slippage)"
    if is_stopped:
        st_detail = f"{tr.exit_reason} @ {tr.settled_spot or 0.0:.2f} ({tr.exit_time_cst or ''})"
    elif tr.settled and tr.settled_spot is not None:
        st_detail = f"Cash Settled @ {tr.settled_spot:.2f}"
    else:
        st_detail = exit_rule_lbl
    return ConsolidatedAlertItem(
        uid=f"vwap_theta:{tr.session_date}:{tr.tranche}",
        strategy_id="VWAP_THETA",
        strategy_label="VWAP Theta Desk",
        strategy_href="/vwap-theta",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker="SPX",
        direction=direction,
        structure_label=f"0DTE {int(tr.width_pts)}w {side_lbl} ({tr.tranche_label})",
        status=status,
        status_detail=st_detail,
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"VWAP Theta ({tr.tranche_label}) · {'BP' if tr.side == 'BULL_PUT' else 'BC'} SPX {_fk(tr.spx_short_strike)}{tr.right} / Buy {_fk(tr.spx_long_strike)}{tr.right} ({int(tr.width_pts)}w)",
        order_ticket_text=tr.order_ticket_text,
        order_side="CREDIT",
        robinhood_strategy_name=f"{side_lbl} Credit Spread",
        entry_price_label=f"${tr.spx_credit_cob:.2f} COB (Nat ${tr.spx_credit_nat:.2f} · XSP ${tr.xsp_credit_cob:.2f})",
        max_risk_label=f"${tr.max_risk_spx_usd:,.0f} / ct",
        exit_rule_label=exit_rule_lbl,
        exit_price_label=(
            f"Stop ${(tr.exit_debit_nat or 0.0):.2f} ({tr.exit_time_cst})"
            if is_stopped
            else (f"Settle {tr.settled_spot:.2f}" if tr.settled_spot is not None else None)
        ),
        live_pnl=tr.spx_nat_pnl,
        live_pnl_pct=(
            round((tr.spx_nat_pnl / tr.max_risk_spx_usd) * 100.0, 1)
            if (tr.spx_nat_pnl is not None and tr.max_risk_spx_usd > 0)
            else None
        ),
        legs=legs,
        context_tags=tags,
    )


def normalize_opening_bell_scalp_alert(tr: OpeningBellScalpActiveTicket) -> ConsolidatedAlertItem:
    rc = "C" if tr.side == "CALL" else "P"
    opt_type: Literal["CALL", "PUT"] = "CALL" if tr.side == "CALL" else "PUT"
    closed = tr.status == "CLOSED"
    status: ConsolidatedAlertStatus = "CLOSED" if closed else "ACTIVE"
    live_pnl = (
        tr.spx_net_pnl
        if closed
        else round((tr.current_spx_bid - tr.spx_entry_ask) * 100.0 - 2.60, 2)
    )
    risk_usd = round(tr.spx_entry_ask * (0.25 if tr.active_bracket == "OPTION_A" else 0.28) * 100.0, 2)
    legs = [
        ConsolidatedOrderLeg(
            action="BUY",
            option_type=opt_type,
            strike=float(tr.spx_strike),
            role=f"0DTE ~{int(round(abs(tr.delta_at_entry) * 100))}Δ {opt_type.title()} (Flat <= {tr.deadline_cst})",
        )
    ]
    return ConsolidatedAlertItem(
        uid=f"opening_bell_scalp:{tr.session_date}",
        strategy_id="OPENING_BELL_SCALP",
        strategy_label="08:30 Opening Scalp",
        strategy_href="/opening-bell-scalp",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker="SPX",
        direction="BULLISH" if tr.side == "CALL" else "BEARISH",
        structure_label=f"0DTE Long {opt_type.title()} ({tr.active_bracket})",
        status=status,
        status_detail=(
            f"EXIT {tr.exit_reason} @ {tr.exit_time_cst}"
            if closed
            else f"OPEN · Bid ${tr.current_spx_bid:.2f} · Stop ${tr.active_stop_spx:.2f} · TP ${tr.tp_target_spx:.2f}"
        ),
        spot_at_trigger=tr.spot_at_entry,
        headline=f"08:30 Opening Scalp · Buy {_fk(tr.spx_strike)}{rc} ({tr.active_bracket})",
        order_ticket_text=(
            f"Buy 1 SPX {_fk(tr.spx_strike)}{rc} @ ${tr.spx_entry_ask:.2f} "
            f"(XSP {_fk(tr.xsp_strike)}{rc} @ ${tr.xsp_entry_ask:.2f}) | "
            f"TP ${tr.tp_target_spx:.2f} · Stop ${tr.active_stop_spx:.2f} · Flat by {tr.deadline_cst}"
        ),
        order_side="DEBIT",
        robinhood_strategy_name=f"0DTE Long {opt_type.title()} Scalp",
        entry_price_label=f"${tr.spx_entry_ask:.2f} Ask (XSP ${tr.xsp_entry_ask:.2f})",
        max_risk_label=f"~${risk_usd:,.0f} Stop Risk (${tr.spx_entry_ask * 100:,.0f} Outlay)",
        exit_rule_label=(
            "Option A: +35% TP / -25% SL / 15m (<= 08:59 CST)"
            if tr.active_bracket == "OPTION_A"
            else "Option B: +50% TP / -28% SL / Arm +28% → +15% Floor / 18m (<= 08:59 CST)"
        ),
        exit_price_label=f"${(tr.spx_exit_bid or 0.0):.2f} ({tr.exit_time_cst})" if closed else None,
        live_pnl=live_pnl,
        live_pnl_pct=(
            round((live_pnl / (tr.spx_entry_ask * 100.0)) * 100.0, 1)
            if (live_pnl is not None and tr.spx_entry_ask > 0)
            else None
        ),
        legs=legs,
        context_tags=[
            f"SPX {tr.spot_at_entry:.2f}",
            f"{tr.active_bracket}",
            f"Flat <= {tr.deadline_cst}",
            f"XSP {_fk(tr.xsp_strike)}{rc}",
        ],
    )


def normalize_gap_up_trap_alert(tr: GapUpTrapTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.candidate
    settled = tr.settled
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    legs = [
        ConsolidatedOrderLeg(
            action="SELL",
            option_type="CALL",
            strike=float(c.short_strike),
            role=f"Short ~{int(round(abs(c.short_delta) * 100))}Δ Call ({c.expiration})",
        ),
        ConsolidatedOrderLeg(
            action="BUY",
            option_type="CALL",
            strike=float(c.long_strike),
            role=f"Long Protective Wing ({c.expiration})",
        ),
    ]
    leg_str = f"Sell {_fk(c.short_strike)}C / Buy {_fk(c.long_strike)}C ({int(c.width_pts)}w)"
    return ConsolidatedAlertItem(
        uid=f"gap_up_trap:{tr.session_date}",
        strategy_id="GAP_UP_TRAP",
        strategy_label="Gap-Up Trap",
        strategy_href="/gap-up-trap",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction="BEARISH",
        structure_label=f"0DTE Bear Call ({int(c.width_pts)}w)",
        status=status,
        status_detail="CASH_SETTLE @ 15:00 CST" if settled else "Hold to 15:00 CST Cash Settle ($0 exit fee)",
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"Gap-Up Trap (09:30) · {leg_str}",
        order_ticket_text=c.order_ticket_text,
        order_side="CREDIT",
        robinhood_strategy_name="0DTE Bear Call Credit Spread",
        entry_price_label=f"${c.credit_cob:.2f} CR COB (${c.credit_nat:.2f} Nat)",
        max_risk_label=f"${c.max_risk_nat_usd:,.0f} / ct ({int(c.width_pts)}pt Wing)",
        exit_rule_label="Hold to 15:00 CST Cash Settlement ($0 exit spread & fee)",
        exit_price_label="15:00 CST" if settled else None,
        live_pnl=tr.settled_nat_pnl,
        live_pnl_pct=(
            round((tr.settled_nat_pnl / c.max_risk_nat_usd) * 100.0, 1)
            if (tr.settled_nat_pnl is not None and c.max_risk_nat_usd > 0)
            else None
        ),
        legs=legs,
        context_tags=[
            f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
            f"Gap {tr.gap_pct:+.2f}%",
            f"IB VWAP {tr.ib_vwap:,.1f}",
            f"CW {tr.call_wall:,.0f}",
        ],
    )


def normalize_overnight_fear_dip_alert(tr: OvernightFearDipTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.candidate
    settled = tr.settled
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    legs = [
        ConsolidatedOrderLeg(
            action="SELL",
            option_type="PUT",
            strike=float(c.short_strike),
            role=f"Short ~{int(round(abs(c.short_delta) * 100))}Δ Put ({c.expiration})",
        ),
        ConsolidatedOrderLeg(
            action="BUY",
            option_type="PUT",
            strike=float(c.long_strike),
            role=f"Long Protective Wing ({c.expiration})",
        ),
    ]
    leg_str = f"Sell {tr.expiration} {_fk(c.short_strike)}P / Buy {_fk(c.long_strike)}P ({int(c.width_pts)}w · 1DTE)"
    return ConsolidatedAlertItem(
        uid=f"overnight_fear_dip:{tr.session_date}",
        strategy_id="OVERNIGHT_FEAR_DIP",
        strategy_label="Overnight Fear-Dip 1DTE",
        strategy_href="/overnight-fear-dip",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction="BULLISH",
        structure_label=f"1DTE Bull Put ({int(c.width_pts)}w)",
        status=status,
        status_detail=f"T+1 CASH_SETTLE ({tr.expiration})" if settled else f"Hold to {tr.expiration} 15:00 CST Cash Settle",
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"Overnight Fear-Dip 1DTE (14:50) · {leg_str}",
        order_ticket_text=c.order_ticket_text,
        order_side="CREDIT",
        robinhood_strategy_name="1DTE Bull Put Credit Spread",
        entry_price_label=f"${c.credit_cob:.2f} CR COB (${c.credit_nat:.2f} Nat)",
        max_risk_label=f"${c.max_risk_nat_usd:,.0f} / ct ({int(c.width_pts)}pt Wing)",
        exit_rule_label=f"Hold overnight to {tr.expiration} 15:00 CST Cash Settlement ($0 exit fee)",
        exit_price_label=f"{tr.expiration} 15:00" if settled else None,
        live_pnl=tr.settled_nat_pnl,
        live_pnl_pct=(
            round((tr.settled_nat_pnl / c.max_risk_nat_usd) * 100.0, 1)
            if (tr.settled_nat_pnl is not None and c.max_risk_nat_usd > 0)
            else None
        ),
        legs=legs,
        context_tags=[
            f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
            f"Ret {tr.day_ret_pct:+.2f}%",
            f"SMA200 {tr.sma200:,.1f}",
            f"VIX {tr.vix:.1f}",
        ],
    )


def normalize_mid_morning_gex_alert(tr: MidMorningTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.candidate
    settled = tr.settled_cob_pnl is not None
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    r_ch = "C" if c.option_type == "CALL" else "P"
    opt_word = "Call" if c.option_type == "CALL" else "Put"
    struct_name = (
        f"0DTE Bear Call ({int(c.width_pts)}w)"
        if c.option_type == "CALL"
        else f"0DTE Bull Put ({int(c.width_pts)}w)"
    )
    rh_name = (
        "0DTE Bear Call Credit Spread"
        if c.option_type == "CALL"
        else "0DTE Bull Put Credit Spread"
    )
    legs = [
        ConsolidatedOrderLeg(
            action="SELL",
            option_type=c.option_type,
            strike=float(c.short_strike),
            role=f"Short ~{int(round(abs(c.short_delta) * 100))}Δ {opt_word} ({c.expiration})",
        ),
        ConsolidatedOrderLeg(
            action="BUY",
            option_type=c.option_type,
            strike=float(c.long_strike),
            role=f"Long Protective Wing ({c.expiration})",
        ),
    ]
    leg_str = f"Sell {_fk(c.short_strike)}{r_ch} / Buy {_fk(c.long_strike)}{r_ch}"
    ctx = [
        f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
        f"Tranche {tr.tranche}",
        f"Net GEX {_fmt_gex(tr.net_gex)}",
        f"VIX {tr.vix:.1f}",
    ]
    if tr.tranche == "M1_1000_BCS":
        ctx.append(f"RetOpen {tr.ret_open_pct:+.2f}%")
    elif tr.dvix_3d is not None:
        ctx.append(f"3d VIX Δ {tr.dvix_3d:+.2f}")
    return ConsolidatedAlertItem(
        uid=f"mid_morning_gex:{tr.session_date}:{tr.tranche}",
        strategy_id="MID_MORNING_GEX",
        strategy_label="Mid-Morning GEX",
        strategy_href="/mid-morning-gex",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction=c.direction,
        structure_label=struct_name,
        status=status,
        status_detail=f"{tr.exit_reason or 'CASH_SETTLE'} @ 15:00 CST" if settled else "Hold to 15:00 CST Cash Settle ($0 exit fee)",
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"{c.tranche_label} · {leg_str}",
        order_ticket_text=c.order_ticket_text,
        order_side="CREDIT",
        robinhood_strategy_name=rh_name,
        entry_price_label=f"${c.credit_cob:.2f} CR COB (${c.credit_nat:.2f} Nat)",
        max_risk_label=f"${c.max_risk_nat_usd:,.0f} / ct ({int(c.width_pts)}pt Wing)",
        exit_rule_label="Hold to 15:00 CST Cash Settlement ($0 exit spread & fee)",
        exit_price_label="15:00 CST" if settled else None,
        live_pnl=tr.settled_cob_pnl,
        live_pnl_pct=(
            round((tr.settled_cob_pnl / c.max_risk_nat_usd) * 100.0, 1)
            if (tr.settled_cob_pnl is not None and c.max_risk_nat_usd > 0)
            else None
        ),
        legs=legs,
        context_tags=ctx,
        webhook_dispatched=True,
    )


def normalize_convex_call_1dte_alert(tr: ConvexCallTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.candidate
    settled = tr.settled_nat_pnl is not None
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    legs = [
        ConsolidatedOrderLeg(
            action="BUY",
            option_type="CALL",
            strike=float(c.strike),
            role=f"Long 1DTE ~{int(round(abs(c.delta) * 100))}Δ Call ({c.expiration})",
        ),
    ]
    ctx = [
        f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
        f"Tranche {tr.tranche}",
        f"VIX1D {tr.vix1d:.2f} / VIX {tr.vix:.2f}",
        f"XSP Ref ~${c.xsp_est_cost_usd:,.0f}",
        "$25K+ SPX / $3K+ XSP Sleeve",
    ]
    return ConsolidatedAlertItem(
        uid=f"convex_call_1dte:{tr.session_date}:{tr.tranche}",
        strategy_id="CONVEX_CALL_1DTE",
        strategy_label="1DTE Convex Calls",
        strategy_href="/convex-call-1dte",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction="BULLISH",
        structure_label=f"1DTE Naked Call ({c.expiration})",
        status=status,
        status_detail=f"{tr.exit_reason or 'SETTLED'} @ {tr.exit_time_cst or 'T+1'}" if settled else c.exit_rule_label,
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"{c.tranche_label} · Buy {_fk(c.strike)}C ({c.expiration})",
        order_ticket_text=f"{c.order_ticket_text} | {c.xsp_ticket_text}",
        order_side="DEBIT",
        robinhood_strategy_name="1DTE Long Call (Convex Sleeve)",
        entry_price_label=f"${c.ask:.2f} Ask (${c.mid:.2f} Mid · XSP ~${c.xsp_est_cost_usd:,.0f})",
        max_risk_label=f"${c.ask_usd:,.0f} / SPX ct (XSP ~${c.xsp_est_cost_usd:,.0f})",
        exit_rule_label=c.exit_rule_label,
        exit_price_label=tr.exit_time_cst if settled else None,
        live_pnl=tr.settled_nat_pnl,
        live_pnl_pct=(
            round((tr.settled_nat_pnl / c.ask_usd) * 100.0, 1)
            if (tr.settled_nat_pnl is not None and c.ask_usd > 0)
            else None
        ),
        legs=legs,
        context_tags=ctx,
        webhook_dispatched=True,
    )


def normalize_vertical_desk_alert(tr: VerticalDeskTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.candidate
    r_ch = c.option_type[0]
    settled = tr.settled_cob_pnl is not None
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    direction = (
        "BULLISH"
        if c.family in ("CALL_DEBIT", "PUT_CREDIT")
        else "BEARISH"
    )
    if c.order_side == "CREDIT":
        legs = [
            ConsolidatedOrderLeg(action="SELL", option_type=c.option_type, strike=float(c.short_strike), role=f"Short {c.option_type.title()} ({c.expiration})"),
            ConsolidatedOrderLeg(action="BUY", option_type=c.option_type, strike=float(c.long_strike), role=f"Long Protective Wing ({c.expiration})"),
        ]
        leg_str = f"Sell {_fk(c.short_strike)}{r_ch} / Buy {_fk(c.long_strike)}{r_ch}"
        rh_name = "Bear Call Credit Spread" if c.option_type == "CALL" else "Bull Put Credit Spread"
        entry_lbl = f"${c.entry_cob_usd / 100.0:.2f} CR COB (${c.entry_cob_usd:,.0f})"
    else:
        legs = [
            ConsolidatedOrderLeg(action="BUY", option_type=c.option_type, strike=float(c.long_strike), role=f"Long {c.option_type.title()} ({c.expiration})"),
            ConsolidatedOrderLeg(action="SELL", option_type=c.option_type, strike=float(c.short_strike), role=f"Short Cap Wing ({c.expiration})"),
        ]
        leg_str = f"Buy {_fk(c.long_strike)}{r_ch} / Sell {_fk(c.short_strike)}{r_ch}"
        rh_name = "Bull Call Debit Spread" if c.option_type == "CALL" else "Bear Put Debit Spread"
        entry_lbl = f"${c.entry_cob_usd / 100.0:.2f} DB COB (${c.entry_cob_usd:,.0f})"

    return ConsolidatedAlertItem(
        uid=f"vertical_desk:{tr.session_date}:{tr.tranche}",
        strategy_id="VERTICAL_DESK",
        strategy_label="Vertical Spread Desk",
        strategy_href="/vertical-desk",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction=direction,
        structure_label=c.tranche_label,
        status=status,
        status_detail=f"{_fmt_exit_reason(tr.exit_reason)} @ {tr.exit_time_cst or '15:00 CST'}" if settled else c.exit_rule_label,
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"{c.tranche_label} · {leg_str}",
        order_ticket_text=c.order_ticket_text,
        order_side=c.order_side,
        robinhood_strategy_name=f"0DTE {rh_name}",
        entry_price_label=entry_lbl,
        max_risk_label=f"${c.max_risk_nat_usd:,.0f} / ct (Max Risk ≤ $1,000)",
        exit_rule_label=c.exit_rule_label,
        exit_price_label=tr.exit_time_cst,
        live_pnl=tr.settled_cob_pnl,
        live_pnl_pct=(
            round((tr.settled_cob_pnl / c.max_risk_nat_usd) * 100.0, 1)
            if (tr.settled_cob_pnl is not None and c.max_risk_nat_usd > 0)
            else None
        ),
        legs=legs,
        context_tags=[
            f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
            f"PrevRet {tr.prev_day_ret_pct:+.2f}% · ΔVIX {tr.dvix_am:+.1f}",
            f"P/C OI {tr.pc_oi_ratio:.2f}",
            f"PutSlp {tr.put_skew_slope:+.1f}v · CW {tr.call_wall:.0f}",
        ],
        webhook_dispatched=tr.webhook_dispatched,
    )


def normalize_call_condor_alert(tr: CallCondorTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.candidate
    settled = tr.settled_cob_pnl is not None
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    legs = [
        ConsolidatedOrderLeg(action="BUY", option_type="CALL", strike=float(c.k1_long_low), role="Long lower wing"),
        ConsolidatedOrderLeg(action="SELL", option_type="CALL", strike=float(c.k2_short_low), role="Short lower body"),
        ConsolidatedOrderLeg(action="SELL", option_type="CALL", strike=float(c.k3_short_high), role="Short upper body"),
        ConsolidatedOrderLeg(action="BUY", option_type="CALL", strike=float(c.k4_long_high), role="Long upper wing"),
    ]
    return ConsolidatedAlertItem(
        uid=f"call_condor_pin:{tr.session_date}:{tr.tranche}",
        strategy_id="CALL_CONDOR_PIN",
        strategy_label="Call Condor Pin",
        strategy_href="/call-condor",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction="NEUTRAL",
        structure_label=c.tranche_label,
        status=status,
        status_detail=f"Cash Settled @ {tr.settled_spot:.2f}" if (settled and tr.settled_spot is not None) else "Hold to 15:00 CST Cash Settle",
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"{c.tranche_label} · Buy {_fk(c.k1_long_low)} / Sell {_fk(c.k2_short_low)} / Sell {_fk(c.k3_short_high)} / Buy {_fk(c.k4_long_high)}C",
        order_ticket_text=c.order_ticket_text,
        order_side="DEBIT",
        robinhood_strategy_name="Long Call Condor",
        entry_price_label=f"${c.debit_cob_usd / 100.0:.2f} COB Debit (${c.debit_cob_usd:,.0f})",
        max_risk_label=f"${c.max_risk_contract:,.0f} / ct (Max +${c.max_reward_contract:,.0f})",
        exit_rule_label="Hold to 15:00 CST Cash Settle ($0 exit fee/slip)",
        exit_price_label=f"Settle {tr.settled_spot:.2f}" if tr.settled_spot is not None else None,
        live_pnl=tr.settled_cob_pnl,
        live_pnl_pct=(
            round((tr.settled_cob_pnl / c.max_risk_contract) * 100.0, 1)
            if (tr.settled_cob_pnl is not None and c.max_risk_contract > 0)
            else None
        ),
        legs=legs,
        context_tags=[
            f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
            f"HV5/20 {tr.hv5_hv20_ratio:.2f}x",
            f"Skew {tr.skew_25d:+.1f}v · Bfly {tr.smile_bfly:+.1f}v",
            f"Term {tr.term_slope:+.1f}v · Pre30 {tr.pre30m_range_pts:.1f}p",
        ],
        webhook_dispatched=tr.webhook_dispatched,
    )


def normalize_midday_diagonal_alert(tr: MiddayDiagonalTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.candidate
    opt_c = c.option_type[0]
    is_closed = tr.exit_reason is not None
    status: ConsolidatedAlertStatus = "CLOSED" if is_closed else "ACTIVE"
    status_detail = (
        f"{_fmt_exit_reason(tr.exit_reason)} @ {tr.exit_time_cst or '14:50 CST'}"
        if is_closed
        else f"TP +{int(round(c.tp_pct * 100))}% / SL -{int(round(c.sl_pct * 100))}% · EOD 14:50 CST"
    )
    legs = [
        ConsolidatedOrderLeg(action="SELL", option_type=c.option_type, strike=float(c.short_strike), role=f"Short 0DTE ({c.short_expiration})"),
        ConsolidatedOrderLeg(action="BUY", option_type=c.option_type, strike=float(c.long_strike), role=f"Long 1DTE ({c.long_expiration})"),
    ]
    return ConsolidatedAlertItem(
        uid=f"midday_diagonal:{tr.session_date}",
        strategy_id="MIDDAY_DIAGONAL",
        strategy_label="Midday Diagonal",
        strategy_href="/midday-diagonal",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction=c.direction,
        structure_label=c.regime_label,
        status=status,
        status_detail=status_detail,
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"{c.regime_label} · Sell {_fk(c.short_strike)}{opt_c} / Buy {_fk(c.long_strike)}{opt_c}",
        order_ticket_text=c.order_ticket_text,
        order_side="DEBIT",
        robinhood_strategy_name=f"0DTE/1DTE {c.option_type.title()} Diagonal Spread",
        entry_price_label=f"${c.debit_cob:.2f} COB Limit Debit (Mid ${c.debit_mid:.2f})",
        max_risk_label=f"${c.debit_contract:,.0f} debit (Risk ${c.risk_basis_contract:,.0f})",
        exit_rule_label=f"TP ${c.tp_target_value:.2f} (+{int(round(c.tp_pct * 100))}%) / SL ${c.sl_stop_value:.2f} (-{int(round(c.sl_pct * 100))}%) or 14:50 CST",
        exit_price_label=f"Exit ${tr.exit_value_mid:.2f}" if tr.exit_value_mid is not None else None,
        live_pnl=tr.settled_cob_pnl,
        live_pnl_pct=(
            round((tr.settled_cob_pnl / c.debit_contract) * 100.0, 1)
            if (tr.settled_cob_pnl is not None and c.debit_contract > 0)
            else None
        ),
        legs=legs,
        context_tags=[
            f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
            f"GEX {_fmt_gex(tr.net_gex)}",
            f"VIX {tr.vix:.1f} (Δ{tr.dvix_am:+.1f})",
            f"0DTE {c.short_expiration} / 1DTE {c.long_expiration}",
        ],
        webhook_dispatched=tr.webhook_dispatched,
    )


def normalize_midday_butterfly_alert(tr: MiddayButterflyTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.primary_20w
    settled = tr.settled_limit_pnl is not None
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    status_detail = (
        f"Cash Settled @ {tr.settled_spot:.2f}" if settled and tr.settled_spot is not None else "Hold to 15:00 CST Cash Settle"
    )
    legs = [
        ConsolidatedOrderLeg(action="BUY", option_type="PUT", strike=float(c.long_put_strike), role="Lower protective put wing"),
        ConsolidatedOrderLeg(action="SELL", option_type="PUT", strike=float(c.center_strike), role="ATM short put body"),
        ConsolidatedOrderLeg(action="SELL", option_type="CALL", strike=float(c.center_strike), role="ATM short call body"),
        ConsolidatedOrderLeg(action="BUY", option_type="CALL", strike=float(c.long_call_strike), role="Upper protective call wing"),
    ]

    return ConsolidatedAlertItem(
        uid=f"midday_butterfly:{tr.session_date}",
        strategy_id="MIDDAY_BUTTERFLY",
        strategy_label="Midday Butterfly",
        strategy_href="/midday-butterfly",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction="NEUTRAL",
        structure_label=f"{int(c.wing_width)}-Wide ATM Iron Butterfly",
        status=status,
        status_detail=status_detail,
        spot_at_trigger=tr.spot_at_trigger,
        headline=(
            f"IRON FLY Buy {_fk(c.long_put_strike)}P / Sell {_fk(c.center_strike)}P+C / "
            f"Buy {_fk(c.long_call_strike)}C ({int(c.wing_width)}w)"
        ),
        order_ticket_text=c.order_ticket_text,
        order_side="CREDIT",
        robinhood_strategy_name="Short Iron Butterfly",
        entry_price_label=f"${c.credit_limit:.2f} Limit Credit (Nat ${c.credit_natural:.2f})",
        max_risk_label=f"${c.max_risk_contract:,.0f} / ct (Max +${c.net_credit_contract:,.0f})",
        exit_rule_label=f"BE {c.lower_breakeven:.1f}–{c.upper_breakeven:.1f} · Hold to 15:00 CST",
        exit_price_label=f"Settle {tr.settled_spot:.2f}" if tr.settled_spot is not None else None,
        live_pnl=tr.settled_limit_pnl,
        live_pnl_pct=(
            round((tr.settled_limit_pnl / c.max_risk_contract) * 100.0, 1)
            if (tr.settled_limit_pnl is not None and c.max_risk_contract > 0)
            else None
        ),
        legs=legs,
        context_tags=[
            f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
            f"GEX {_fmt_gex(tr.net_gex)}",
            f"VIX1D {tr.vix1d:.2f} < VIX {tr.vix:.2f}",
        ],
    )


def normalize_wall_break_alert(tr: WallBreakTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.primary_15w
    is_call = c.right == "C"
    opt_type = "CALL" if is_call else "PUT"
    direction: ConsolidatedDirection = "BULLISH" if is_call else "BEARISH"
    robinhood_name = "Bull Call Debit Spread" if is_call else "Bear Put Debit Spread"
    structure_label = f"{int(c.wing_width)}-Wide {'Bull Call' if is_call else 'Bear Put'} Debit Vertical"
    settled = tr.settled_limit_pnl is not None
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    status_detail = (
        f"Cash Settled @ {tr.settled_spot:.2f}" if settled and tr.settled_spot is not None else "Hold to 15:00 CST Cash Settle"
    )
    legs = [
        ConsolidatedOrderLeg(action="BUY", option_type=opt_type, strike=float(c.long_strike), role="ATM long directional leg"),
        ConsolidatedOrderLeg(action="SELL", option_type=opt_type, strike=float(c.short_strike), role=f"OTM {int(c.wing_width)}-pt cap leg"),
    ]

    return ConsolidatedAlertItem(
        uid=f"wall_break:{tr.session_date}",
        strategy_id="WALL_BREAK",
        strategy_label="Wall-Break",
        strategy_href="/wall-break",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction=direction,
        structure_label=structure_label,
        status=status,
        status_detail=status_detail,
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"Buy {_fk(c.long_strike)}{c.right} / Sell {_fk(c.short_strike)}{c.right} ({int(c.wing_width)}w)",
        order_ticket_text=c.order_ticket_text,
        order_side="DEBIT",
        robinhood_strategy_name=robinhood_name,
        entry_price_label=f"${c.debit_limit:.2f} Limit Debit (Nat ${c.debit_natural:.2f})",
        max_risk_label=f"${c.max_risk_contract:,.0f} / ct (Max +${c.max_profit_contract:,.0f})",
        exit_rule_label=f"BE {c.breakeven:.1f} · Hold to 15:00 CST",
        exit_price_label=f"Settle {tr.settled_spot:.2f}" if tr.settled_spot is not None else None,
        live_pnl=tr.settled_limit_pnl,
        live_pnl_pct=(
            round((tr.settled_limit_pnl / c.max_risk_contract) * 100.0, 1)
            if (tr.settled_limit_pnl is not None and c.max_risk_contract > 0)
            else None
        ),
        legs=legs,
        context_tags=[
            f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
            f"Wall {tr.wall_level:.0f} Broken",
            f"GEX {_fmt_gex(tr.net_gex)}",
        ],
    )


def normalize_gamma_flip_alert(tr: GammaFlipTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.primary
    is_call = c.right == "C"
    opt_type = "CALL" if is_call else "PUT"
    direction: ConsolidatedDirection = "BULLISH" if is_call else "BEARISH"
    robinhood_name = "Long Call" if is_call else "Long Put"
    structure_label = f"45Δ Core Scalp {'Call' if is_call else 'Put'}"

    is_closed = tr.status == "CLOSED"
    status: ConsolidatedAlertStatus = "CLOSED" if is_closed else "OPEN"
    if is_closed:
        status_detail = _fmt_exit_reason(tr.exit_reason)
        live_pnl = tr.exit_natural_pnl
        live_pnl_pct = tr.exit_roi_pct
        exit_price_label = f"${tr.exit_bid:.2f} ({tr.exit_time_cst or 'closed'})" if tr.exit_bid is not None else None
    else:
        stop_px = tr.active_stop_price if tr.active_stop_price is not None else c.stop_loss_price
        if tr.trail_armed:
            status_detail = f"TRAIL ARMED · Stop ${stop_px:.2f} · {tr.minutes_remaining}m left"
        else:
            status_detail = f"OPEN · SL ${stop_px:.2f} · {tr.minutes_remaining}m left"
        live_pnl = tr.unrealized_pnl
        live_pnl_pct = tr.unrealized_roi_pct
        exit_price_label = f"Mark ${tr.current_bid:.2f}" if tr.current_bid is not None else None

    legs = [
        ConsolidatedOrderLeg(
            action="BUY",
            option_type=opt_type,
            strike=float(c.strike),
            role=f"Single-leg {abs(c.delta) * 100:.0f}Δ Core Scalp {'call' if is_call else 'put'}",
        )
    ]

    return ConsolidatedAlertItem(
        uid=f"gamma_flip:{tr.session_date}",
        strategy_id="GAMMA_FLIP",
        strategy_label="Gamma-Flip Cross",
        strategy_href="/gamma-flip",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction=direction,
        structure_label=structure_label,
        status=status,
        status_detail=status_detail,
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"Buy {_fk(c.strike)}{c.right} (45Δ)",
        order_ticket_text=c.order_ticket_text,
        order_side="DEBIT",
        robinhood_strategy_name=robinhood_name,
        entry_price_label=f"${c.ask:.2f} Ask (Lim ${c.limit_entry:.2f})",
        max_risk_label=f"SL Risk ~${c.stop_loss_risk_contract:,.0f} (Max ${c.max_risk_contract:,.0f})",
        exit_rule_label=f"SL ${c.stop_loss_price:.2f} (-35%) · Trail ${c.trail_arm_price:.2f} · TP ${c.take_profit_price:.2f} · {c.time_stop_minutes}m",
        exit_price_label=exit_price_label,
        live_pnl=live_pnl,
        live_pnl_pct=live_pnl_pct,
        legs=legs,
        context_tags=[
            f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
            f"Flip {tr.gamma_flip_level:.1f}",
            f"VIX {tr.vix:.1f}",
            f"GEX {_fmt_gex(tr.net_gex)}",
        ],
    )


def normalize_post_moc_alert(tr: PostMocTriggeredAlert) -> ConsolidatedAlertItem:
    sig = tr.signal
    is_call = (sig.right or "P").upper() == "C"
    direction: ConsolidatedDirection = "BEARISH" if is_call else "BULLISH"
    robinhood_name = "Bear Call Credit Spread" if is_call else "Bull Put Credit Spread"
    wing = int(sig.wing_width)
    structure_label = f"{wing}-Wide Post-MOC {'Bear Call' if is_call else 'Bull Put'} Credit Spread"
    settled = sig.settled_limit_pnl is not None
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    status_detail = (
        f"Cash Settled @ {sig.settled_spot:.2f}"
        if settled and sig.settled_spot is not None
        else "Hold 9m to 15:00 CST Cash Settle"
    )
    legs: list[ConsolidatedOrderLeg] = []
    if sig.short_strike is not None and sig.long_strike is not None:
        ot = "CALL" if is_call else "PUT"
        legs = [
            ConsolidatedOrderLeg(
                action="SELL",
                option_type=ot,
                strike=float(sig.short_strike),
                role="Short credit leg (MOC follow)",
            ),
            ConsolidatedOrderLeg(
                action="BUY",
                option_type=ot,
                strike=float(sig.long_strike),
                role=f"Protective {wing}-wide wing",
            ),
        ]
    max_risk = float(sig.max_risk_contract or 0.0)
    net_cr = float(sig.net_credit_contract or 0.0)
    cr_lim = float(sig.credit_limit or 0.0)
    cr_nat = float(sig.credit_natural or 0.0)
    shock = float(sig.moc_shock_pts or 0.0)
    sk_s = _fk(sig.short_strike) if sig.short_strike is not None else "--"
    lk_s = _fk(sig.long_strike) if sig.long_strike is not None else "--"
    rt = sig.right or ("C" if is_call else "P")
    spot_val = float(sig.spot_1451 or 0.0)
    tags = [
        f"{tr.ticker.upper()} {spot_val:.2f}",
        f"MOC {shock:+.2f} pts",
    ]
    if sig.spot_1449 is not None:
        tags.append(f"14:49 {sig.spot_1449:.2f}")
    if sig.breakeven is not None:
        tags.append(f"BE {sig.breakeven:.1f}")
    if sig.catastrophe_sl_debit is not None:
        tags.append(f"3.0× SL ${sig.catastrophe_sl_debit:.2f}")
    if sig.conservative_otm is not None:
        otm = sig.conservative_otm
        tags.append(
            f"Alt +5pt OTM (90% WR): {_fk(otm.short_strike)}/{_fk(otm.long_strike)}{rt} @ ${otm.credit_limit:.2f}"
        )

    exit_rule_parts: list[str] = []
    if sig.breakeven is not None:
        exit_rule_parts.append(f"BE {sig.breakeven:.1f}")
    if sig.catastrophe_sl_debit is not None:
        exit_rule_parts.append(f"3.0× SL ${sig.catastrophe_sl_debit:.2f}")
    exit_rule_parts.append("Hold 9m to 15:00 CST")

    return ConsolidatedAlertItem(
        uid=f"post_moc:{tr.session_date}",
        strategy_id="POST_MOC",
        strategy_label="Post-MOC 14:51",
        strategy_href="/predicted-close",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction=direction,
        structure_label=structure_label,
        status=status,
        status_detail=status_detail,
        spot_at_trigger=spot_val,
        headline=f"POST-MOC {'BEAR CALL' if is_call else 'BULL PUT'} {sk_s}/{lk_s}{rt} ({wing}w · {shock:+.1f} pts)",
        order_ticket_text=sig.order_ticket_text or sig.headline,
        order_side="CREDIT",
        robinhood_strategy_name=robinhood_name,
        entry_price_label=f"${cr_lim:.2f} Limit Credit (Nat ${cr_nat:.2f})",
        max_risk_label=f"${max_risk:,.0f} / ct (Max +${net_cr:,.0f})",
        exit_rule_label=" · ".join(exit_rule_parts),
        exit_price_label=f"Settle {sig.settled_spot:.2f}" if sig.settled_spot is not None else None,
        live_pnl=sig.settled_limit_pnl,
        live_pnl_pct=(
            round((sig.settled_limit_pnl / max_risk) * 100.0, 1)
            if (sig.settled_limit_pnl is not None and max_risk > 0)
            else None
        ),
        legs=legs,
        context_tags=tags,
    )


def normalize_crowded_flow_alert(tr: CrowdedFlowTriggeredAlert) -> ConsolidatedAlertItem:
    c = tr.primary
    is_call = c.right == "C"
    direction: ConsolidatedDirection = "BEARISH" if is_call else "BULLISH"
    robinhood_name = "Bear Call Credit Spread" if is_call else "Bull Put Credit Spread"
    wing = int(c.wing_width)
    otm_d = int(c.otm_distance_pts)
    settled = tr.settled_limit_pnl is not None
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    status_detail = (
        f"Cash Settled @ {tr.settled_spot:.2f}"
        if settled and tr.settled_spot is not None
        else "Hold to 15:00 CST Cash Settle"
    )
    ot = "CALL" if is_call else "PUT"
    legs = [
        ConsolidatedOrderLeg(
            action="SELL",
            option_type=ot,
            strike=float(c.short_strike),
            role=f"Short {otm_d}pt OTM credit leg (fade sweeps)",
        ),
        ConsolidatedOrderLeg(
            action="BUY",
            option_type=ot,
            strike=float(c.long_strike),
            role=f"Protective {wing}-wide wing",
        ),
    ]
    tags = [
        f"{tr.ticker.upper()} {tr.spot_at_trigger:.2f}",
        f"15m OFI {tr.aggr_ofi_15m:+,.0f}",
        f"λ {tr.kyles_lambda:.2f}",
        f"BE {c.breakeven:.1f}",
    ]
    if tr.conservative_alt is not None:
        alt = tr.conservative_alt
        tags.append(
            f"Alt 20pt OTM (96% WR): {_fk(alt.short_strike)}/{_fk(alt.long_strike)}{alt.right} @ ${alt.credit_limit:.2f}"
        )

    return ConsolidatedAlertItem(
        uid=f"crowded_flow:{tr.session_date}",
        strategy_id="CROWDED_FLOW",
        strategy_label="Crowded-Flow Fade (Paper/Incubation)",
        strategy_href="/crowded-flow",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction=direction,
        structure_label=f"{wing}-Wide Crowded-Flow {'Bear Call' if is_call else 'Bull Put'} ({otm_d}pt OTM)",
        status=status,
        status_detail=status_detail,
        spot_at_trigger=tr.spot_at_trigger,
        headline=f"FADE {'CALL' if is_call else 'PUT'} CHASERS · {_fk(c.short_strike)}/{_fk(c.long_strike)}{c.right} ({otm_d}pt OTM)",
        order_ticket_text=c.order_ticket_text,
        order_side="CREDIT",
        robinhood_strategy_name=robinhood_name,
        entry_price_label=f"${c.credit_limit:.2f} Limit Credit (Nat ${c.credit_natural:.2f})",
        max_risk_label=f"${c.max_risk_contract:,.0f} / ct (Max +${c.net_credit_contract:,.0f})",
        exit_rule_label=f"BE {c.breakeven:.1f} · Hold to 15:00 CST Cash Settle",
        exit_price_label=f"Settle {tr.settled_spot:.2f}" if tr.settled_spot is not None else None,
        live_pnl=tr.settled_limit_pnl,
        live_pnl_pct=(
            round((tr.settled_limit_pnl / c.max_risk_contract) * 100.0, 1)
            if (tr.settled_limit_pnl is not None and c.max_risk_contract > 0)
            else None
        ),
        legs=legs,
        context_tags=tags,
    )


def normalize_last5m_alert(tr: Last5mTriggeredAlert) -> ConsolidatedAlertItem:
    sig = tr.signal
    is_bull = sig.direction == "BULL_PUT_SPREAD"
    direction: ConsolidatedDirection = "BULLISH" if is_bull else "BEARISH"
    robinhood_name = "Bull Put Credit Spread" if is_bull else "Bear Call Credit Spread"
    wing = int(sig.wing_width or 10)
    cush = int(sig.otm_cushion_pts or 0)
    cush_lbl = f"+{cush}pt OTM" if cush > 0 else "OTM0"
    settled = sig.settled_limit_pnl is not None
    status: ConsolidatedAlertStatus = "SETTLED" if settled else "ACTIVE"
    status_detail = (
        f"Cash Settled @ {sig.settled_spot:.2f}"
        if settled and sig.settled_spot is not None
        else "Hold 4m to 15:00 CST Cash Settle"
    )
    ot = "PUT" if is_bull else "CALL"
    legs: list[ConsolidatedOrderLeg] = []
    if sig.short_strike is not None and sig.long_strike is not None:
        legs = [
            ConsolidatedOrderLeg(
                action="SELL",
                option_type=ot,
                strike=float(sig.short_strike),
                role=f"Short {cush_lbl} credit leg (follows 14:55 d-Quote)",
            ),
            ConsolidatedOrderLeg(
                action="BUY",
                option_type=ot,
                strike=float(sig.long_strike),
                role=f"Protective {wing}-wide wing",
            ),
        ]
    tags: list[str] = []
    if sig.spot_1456 is not None:
        tags.append(f"{tr.ticker.upper()} {sig.spot_1456:.2f}")
    if sig.bar55_pts is not None:
        tags.append(f"14:55 d-Quote {sig.bar55_pts:+.2f}p")
    if sig.dquote_type:
        tags.append(sig.dquote_type)
    if sig.breakeven is not None:
        tags.append(f"BE {sig.breakeven:.1f}")
    if sig.alt_otm0_spread is not None:
        alt = sig.alt_otm0_spread
        tags.append(
            f"Alt OTM0: {_fk(alt.short_strike)}/{_fk(alt.long_strike)}{alt.right} @ ${alt.credit_limit:.2f}"
        )

    cr_lim = sig.credit_limit or 0.0
    cr_nat = sig.credit_natural or 0.0
    max_risk = sig.max_risk_contract or 0.0
    net_cr = sig.net_credit_contract or 0.0
    return ConsolidatedAlertItem(
        uid=f"last5m:{tr.session_date}",
        strategy_id="LAST_5_MINS",
        strategy_label="Last 5 Mins (d-Quote)",
        strategy_href="/last-5-mins",
        session_date=tr.session_date,
        triggered_at=tr.triggered_at,
        triggered_time_cst=_format_cst_time(tr.triggered_at, tr.triggered_time_cst),
        ticker=tr.ticker.upper(),
        direction=direction,
        structure_label=f"{wing}-Wide d-Quote Follow {'Bull Put' if is_bull else 'Bear Call'} ({cush_lbl})",
        status=status,
        status_detail=status_detail,
        spot_at_trigger=sig.spot_1456 or 0.0,
        headline=sig.headline,
        order_ticket_text=sig.order_ticket_text or sig.headline,
        order_side="CREDIT",
        robinhood_strategy_name=robinhood_name,
        entry_price_label=f"${cr_lim:.2f} Limit Credit (Nat ${cr_nat:.2f})",
        max_risk_label=f"${max_risk:,.0f} / ct (Max +${net_cr:,.0f})",
        exit_rule_label=(
            f"3.0× Catastrophe SL @ ${sig.catastrophe_sl_debit:.2f} · Hold 4m to 15:00 CST"
            if sig.catastrophe_sl_debit is not None
            else "Hold 4m to 15:00 CST Cash Settle"
        ),
        exit_price_label=f"Settle {sig.settled_spot:.2f}" if sig.settled_spot is not None else None,
        live_pnl=sig.settled_limit_pnl,
        live_pnl_pct=(
            round((sig.settled_limit_pnl / max_risk) * 100.0, 1)
            if (sig.settled_limit_pnl is not None and max_risk > 0)
            else None
        ),
        legs=legs,
        context_tags=tags,
    )


def normalize_long_strangle_alert(tr: LongStrangleTriggeredAlert, ticker: str = "SPX") -> ConsolidatedAlertItem:
    sig = tr.signal
    is_closed = sig.status in ("TP_HIT", "BE_LOCK", "CASH_SETTLED")
    status: ConsolidatedAlertStatus = "SETTLED" if sig.status == "CASH_SETTLED" else ("CLOSED" if is_closed else "ACTIVE")
    if sig.status == "TP_HIT":
        status_detail = f"TP +200% HIT ({sig.exit_time_cst or ''})".strip()
    elif sig.status == "BE_LOCK":
        status_detail = f"BE Lock +10% HIT ({sig.exit_time_cst or ''})".strip()
    elif sig.status == "CASH_SETTLED":
        status_detail = f"Cash Settled @ {sig.settle_spot:.2f}" if sig.settle_spot is not None else "Cash Settled"
    elif sig.be_armed and sig.be_floor_pts is not None:
        status_detail = f"OPEN · BE ARMED (Floor ${sig.be_floor_pts:.2f})"
    else:
        status_detail = f"OPEN · {sig.tranche_label}"

    legs = [
        ConsolidatedOrderLeg(
            action="BUY",
            option_type="CALL",
            strike=sig.call_strike,
            role=f"Long 25Δ Call (Ask ${sig.call_ask:.2f})",
        ),
        ConsolidatedOrderLeg(
            action="BUY",
            option_type="PUT",
            strike=sig.put_strike,
            role=f"Long -25Δ Put (Ask ${sig.put_ask:.2f})",
        ),
    ]
    tags = [
        sig.tranche_label,
        "Quarter-End" if sig.is_quarter_end else "Non-QE Month-End",
        f"25Δ ({sig.call_delta:+.2f} / {sig.put_delta:+.2f})",
        sig.xsp_reference,
    ]
    if sig.tp_target_pts is not None:
        tags.append(f"TP Limit Sell @ ${sig.tp_target_pts:.2f}")

    pnl_val = sig.settled_pnl_nat if sig.settled_pnl_nat is not None else sig.live_pnl_nat
    return ConsolidatedAlertItem(
        uid=f"long_strangle:{tr.date}:{sig.tranche.lower()}",
        strategy_id="LONG_STRANGLE_ME",
        strategy_label="Long Strangles (Month-End)",
        strategy_href="/long-strangles",
        session_date=tr.date,
        triggered_at=tr.fired_at_iso,
        triggered_time_cst=_format_cst_time(tr.fired_at_iso, tr.fired_at_cst),
        ticker=ticker.strip().upper(),
        direction="NEUTRAL",
        structure_label=f"25Δ Long Strangle ({sig.tranche_label})",
        status=status,
        status_detail=status_detail,
        spot_at_trigger=sig.spot_at_entry,
        headline=f"Buy {_fk(sig.put_strike)}P / Buy {_fk(sig.call_strike)}C",
        order_ticket_text=sig.order_ticket,
        order_side="DEBIT",
        robinhood_strategy_name="Long Strangle",
        entry_price_label=f"${sig.debit_natural:.2f} Ask Debit (Mid ${sig.debit_mid:.2f})",
        max_risk_label=f"${sig.debit_natural_contract:,.0f} / ct (Defined Debit)",
        exit_rule_label=sig.exit_rule_label,
        exit_price_label=(
            f"${sig.current_value_nat:.2f} ({sig.exit_reason})"
            if is_closed and sig.current_value_nat is not None
            else None
        ),
        live_pnl=pnl_val,
        live_pnl_pct=sig.live_roi_nat_pct,
        legs=legs,
        context_tags=tags,
    )


# ---------------------------------------------------------------------------
# SQLite Restart Rehydration Fallback (for the 7 scheduled desks)
# ---------------------------------------------------------------------------


def normalize_db_alert_fallback(
    ev: AlertEvent,
    *,
    gamma_flip_exit_event: Optional[AlertEvent] = None,
) -> Optional[ConsolidatedAlertItem]:
    """Reconstruct a ConsolidatedAlertItem from a persisted SQLite AlertEvent after backend restart."""
    details = ev.details or {}
    tag = str(details.get("source_tag") or "").upper()
    s_date = str(details.get("session_date") or "").strip()
    if not s_date or tag not in ("LAST_30_MINS", "MIDDAY_BUTTERFLY", "WALL_BREAK", "GAMMA_FLIP", "POST_MOC", "CROWDED_FLOW", "LAST_5_MINS", "VERTICAL_DESK"):
        return None
    # Skip exit-only AlertEvents (they annotate the corresponding entry alert instead)
    if ev.event_type in ("EXIT_TAKE_PROFIT", "EXIT_STOP_LOSS", "EXIT_TIME_STOP"):
        return None

    ticker = (ev.ticker or "SPX").upper()
    triggered_cst = str(details.get("triggered_cst") or details.get("time_cst") or "")
    spot = float(details.get("spot_price") or details.get("spot") or 0.0)

    if tag == "VERTICAL_DESK":
        tranche = str(details.get("tranche") or "V1_0930_CALL_DEBIT")
        family = str(details.get("family") or "CALL_DEBIT")
        opt_type = "CALL" if str(details.get("option_type") or "CALL").upper() == "CALL" else "PUT"
        order_side = "CREDIT" if str(details.get("order_side") or "DEBIT").upper() == "CREDIT" else "DEBIT"
        kl = float(details.get("long_strike") or 0.0)
        ks = float(details.get("short_strike") or 0.0)
        max_r = float(details.get("max_risk_nat_usd") or 0.0)
        v_legs = (
            [
                ConsolidatedOrderLeg(action="SELL", option_type=opt_type, strike=ks, role=f"Short {opt_type.title()}"),
                ConsolidatedOrderLeg(action="BUY", option_type=opt_type, strike=kl, role="Long Protective Wing"),
            ]
            if order_side == "CREDIT"
            else [
                ConsolidatedOrderLeg(action="BUY", option_type=opt_type, strike=kl, role=f"Long {opt_type.title()}"),
                ConsolidatedOrderLeg(action="SELL", option_type=opt_type, strike=ks, role="Short Cap Wing"),
            ]
        )
        return ConsolidatedAlertItem(
            uid=f"vertical_desk:{s_date}:{tranche}",
            strategy_id="VERTICAL_DESK",
            strategy_label="Vertical Spread Desk",
            strategy_href="/vertical-desk",
            session_date=s_date,
            triggered_at=ev.timestamp,
            triggered_time_cst=_format_cst_time(ev.timestamp, triggered_cst),
            ticker=ticker,
            direction="BULLISH" if family in ("CALL_DEBIT", "PUT_CREDIT") else "BEARISH",
            structure_label=tranche,
            status="ACTIVE",
            status_detail="Restored from SQLite · Cash settle 15:00 CST",
            spot_at_trigger=spot,
            headline=ev.title,
            order_ticket_text=ev.message,
            order_side=order_side,
            robinhood_strategy_name=f"0DTE {family.replace('_', ' ').title()} Spread",
            entry_price_label=ev.message.split("@")[-1].strip() if "@" in ev.message else "See ticket",
            max_risk_label=f"${max_r:,.0f} / ct" if max_r > 0 else "Max Risk ≤ $1,000",
            exit_rule_label="TP +100% / SL -50% or 15:00 CST" if tranche == "V1_0930_CALL_DEBIT" else "Hold to 15:00 CST Cash Settle",
            legs=v_legs,
            context_tags=[t for t in [f"{ticker} {spot:.2f}" if spot else ""] if t],
            webhook_dispatched=bool(ev.webhook_sent),
        )

    if tag == "MIDDAY_BUTTERFLY":
        spec = str(details.get("primary_20w") or ev.title)
        legs: list[ConsolidatedOrderLeg] = []
        m = _FLY_RE.search(spec)
        if m:
            lp, ctr, lc = float(m.group(1)), float(m.group(2)), float(m.group(3))
            legs = [
                ConsolidatedOrderLeg(action="BUY", option_type="PUT", strike=lp, role="Lower protective put wing"),
                ConsolidatedOrderLeg(action="SELL", option_type="PUT", strike=ctr, role="ATM short put body"),
                ConsolidatedOrderLeg(action="SELL", option_type="CALL", strike=ctr, role="ATM short call body"),
                ConsolidatedOrderLeg(action="BUY", option_type="CALL", strike=lc, role="Upper protective call wing"),
            ]
        return ConsolidatedAlertItem(
            uid=f"midday_butterfly:{s_date}",
            strategy_id="MIDDAY_BUTTERFLY",
            strategy_label="Midday Butterfly",
            strategy_href="/midday-butterfly",
            session_date=s_date,
            triggered_at=ev.timestamp,
            triggered_time_cst=_format_cst_time(ev.timestamp, triggered_cst),
            ticker=ticker,
            direction="NEUTRAL",
            structure_label="20-Wide ATM Iron Butterfly",
            status="ACTIVE",
            status_detail="Restored from SQLite · Hold to 15:00 CST",
            spot_at_trigger=spot,
            headline=ev.title,
            order_ticket_text=ev.message,
            order_side="CREDIT",
            robinhood_strategy_name="Short Iron Butterfly",
            entry_price_label=str(details.get("credit_20w") or "Limit Credit"),
            max_risk_label=str(details.get("max_risk_20w") or "--"),
            exit_rule_label=str(details.get("exit_rule") or "Hold to 15:00 CST Cash Settle"),
            legs=legs,
            context_tags=[t for t in [f"{ticker} {spot:.2f}" if spot else "", f"GEX {details.get('net_gex')}" if details.get("net_gex") else ""] if t],
        )

    if tag == "LAST_30_MINS":
        spec = str(details.get("primary_10w") or ev.title)
        legs = []
        m = _VERT_RE.search(spec)
        is_call = "CALL" in ev.title.upper() or (m is not None and m.group(3).upper() == "C")
        if m:
            sk, lk = float(m.group(1)), float(m.group(2))
            ot = "CALL" if m.group(3).upper() == "C" else "PUT"
            legs = [
                ConsolidatedOrderLeg(action="SELL", option_type=ot, strike=sk, role="Short credit leg"),
                ConsolidatedOrderLeg(action="BUY", option_type=ot, strike=lk, role="Protective wing"),
            ]
        return ConsolidatedAlertItem(
            uid=f"last_30_mins:{s_date}",
            strategy_id="LAST_30_MINS",
            strategy_label="Last 30 Mins",
            strategy_href="/last-30-mins",
            session_date=s_date,
            triggered_at=ev.timestamp,
            triggered_time_cst=_format_cst_time(ev.timestamp, triggered_cst),
            ticker=ticker,
            direction="BEARISH" if is_call else "BULLISH",
            structure_label=f"10-Wide {'Bear Call' if is_call else 'Bull Put'} Credit Spread",
            status="ACTIVE",
            status_detail="Restored from SQLite · Hold to 15:00 CST",
            spot_at_trigger=spot,
            headline=ev.title,
            order_ticket_text=ev.message,
            order_side="CREDIT",
            robinhood_strategy_name="Bear Call Credit Spread" if is_call else "Bull Put Credit Spread",
            entry_price_label=str(details.get("credit_10w") or "Limit Credit"),
            max_risk_label=str(details.get("max_risk_10w") or "--"),
            exit_rule_label="Hold to 15:00 CST Cash Settle",
            legs=legs,
            context_tags=[t for t in [f"{ticker} {spot:.2f}" if spot else "", f"GEX {details.get('net_gex')}" if details.get("net_gex") else ""] if t],
        )

    if tag == "WALL_BREAK":
        spec = str(details.get("primary_15w") or details.get("primary_ticket") or ev.title)
        legs = []
        m = _VERT_RE.search(spec)
        is_call = "CALL" in str(details.get("direction") or ev.title).upper()
        if m:
            lk, sk = float(m.group(1)), float(m.group(2))
            ot = "CALL" if m.group(3).upper() == "C" else "PUT"
            legs = [
                ConsolidatedOrderLeg(action="BUY", option_type=ot, strike=lk, role="Long directional leg"),
                ConsolidatedOrderLeg(action="SELL", option_type=ot, strike=sk, role="Short cap wing"),
            ]
        wb_max_risk = details.get("max_risk") if details.get("max_risk") is not None else details.get("max_risk_contract")
        return ConsolidatedAlertItem(
            uid=f"wall_break:{s_date}",
            strategy_id="WALL_BREAK",
            strategy_label="Wall-Break",
            strategy_href="/wall-break",
            session_date=s_date,
            triggered_at=ev.timestamp,
            triggered_time_cst=_format_cst_time(ev.timestamp, triggered_cst),
            ticker=ticker,
            direction="BULLISH" if is_call else "BEARISH",
            structure_label=f"15-Wide {'Bull Call' if is_call else 'Bear Put'} Debit Vertical",
            status="ACTIVE",
            status_detail="Restored from SQLite · Hold to 15:00 CST",
            spot_at_trigger=spot,
            headline=ev.title,
            order_ticket_text=str(details.get("primary_15w") or details.get("primary_ticket") or ev.message),
            order_side="DEBIT",
            robinhood_strategy_name="Bull Call Debit Spread" if is_call else "Bear Put Debit Spread",
            entry_price_label=f"${float(details['debit_limit']):.2f} Limit Debit" if "debit_limit" in details else "Limit Debit",
            max_risk_label=f"${float(wb_max_risk):,.0f} / ct" if wb_max_risk is not None else "--",
            exit_rule_label="Hold to 15:00 CST Cash Settle",
            legs=legs,
            context_tags=[t for t in [f"{ticker} {spot:.2f}" if spot else ""] if t],
        )

    if tag == "POST_MOC":
        spec = str(details.get("primary_10w") or ev.title)
        legs = []
        m = _VERT_RE.search(spec)
        is_call = "CALL" in str(details.get("direction") or ev.title).upper() or (
            m is not None and m.group(3).upper() == "C"
        )
        if m:
            sk, lk = float(m.group(1)), float(m.group(2))
            ot = "CALL" if m.group(3).upper() == "C" else "PUT"
            legs = [
                ConsolidatedOrderLeg(action="SELL", option_type=ot, strike=sk, role="Short credit leg (MOC follow)"),
                ConsolidatedOrderLeg(action="BUY", option_type=ot, strike=lk, role="Protective 10-wide wing"),
            ]
        shock_raw = details.get("moc_shock_pts")
        shock_tag = f"MOC {float(shock_raw):+.2f} pts" if shock_raw is not None else ""
        sl_raw = str(details.get("catastrophe_sl") or "").strip()
        otm_raw = str(details.get("conservative_otm_10w") or "").strip()
        return ConsolidatedAlertItem(
            uid=f"post_moc:{s_date}",
            strategy_id="POST_MOC",
            strategy_label="Post-MOC 14:51",
            strategy_href="/predicted-close",
            session_date=s_date,
            triggered_at=ev.timestamp,
            triggered_time_cst=_format_cst_time(ev.timestamp, triggered_cst),
            ticker=ticker,
            direction="BEARISH" if is_call else "BULLISH",
            structure_label=f"10-Wide Post-MOC {'Bear Call' if is_call else 'Bull Put'} Credit Spread",
            status="ACTIVE",
            status_detail="Restored from SQLite · Hold to 15:00 CST",
            spot_at_trigger=spot,
            headline=ev.title,
            order_ticket_text=ev.message,
            order_side="CREDIT",
            robinhood_strategy_name="Bear Call Credit Spread" if is_call else "Bull Put Credit Spread",
            entry_price_label=str(details.get("credit_10w") or "Limit Credit"),
            max_risk_label=str(details.get("max_risk_10w") or "--"),
            exit_rule_label=str(details.get("exit_rule") or "Hold 9m to 15:00 CST Cash Settle"),
            legs=legs,
            context_tags=[
                t
                for t in [
                    f"{ticker} {spot:.2f}" if spot else "",
                    shock_tag,
                    f"SL {sl_raw}" if sl_raw and sl_raw != "--" else "",
                    f"Alt +5pt OTM: {otm_raw}" if otm_raw else "",
                ]
                if t
            ],
        )

    if tag == "CROWDED_FLOW":
        spec = str(details.get("primary_10w") or ev.title)
        legs = []
        m = _VERT_RE.search(spec)
        is_call = "CALL" in str(details.get("direction") or ev.title).upper() or (
            m is not None and m.group(3).upper() == "C"
        )
        if m:
            sk, lk = float(m.group(1)), float(m.group(2))
            ot = "CALL" if m.group(3).upper() == "C" else "PUT"
            legs = [
                ConsolidatedOrderLeg(action="SELL", option_type=ot, strike=sk, role="Short 15pt OTM credit leg (fade sweeps)"),
                ConsolidatedOrderLeg(action="BUY", option_type=ot, strike=lk, role="Protective 10-wide wing"),
            ]
        ofi_raw = details.get("aggr_ofi_15m")
        ofi_tag = f"15m OFI {float(ofi_raw):+,.0f}" if ofi_raw is not None else ""
        alt_raw = str(details.get("conservative_20pt_10w") or "").strip()
        return ConsolidatedAlertItem(
            uid=f"crowded_flow:{s_date}",
            strategy_id="CROWDED_FLOW",
            strategy_label="Crowded-Flow Fade",
            strategy_href="/crowded-flow",
            session_date=s_date,
            triggered_at=ev.timestamp,
            triggered_time_cst=_format_cst_time(ev.timestamp, triggered_cst),
            ticker=ticker,
            direction="BEARISH" if is_call else "BULLISH",
            structure_label=f"10-Wide Crowded-Flow {'Bear Call' if is_call else 'Bull Put'} (15pt OTM)",
            status="ACTIVE",
            status_detail="Restored from SQLite · Hold to 15:00 CST",
            spot_at_trigger=spot,
            headline=ev.title,
            order_ticket_text=ev.message,
            order_side="CREDIT",
            robinhood_strategy_name="Bear Call Credit Spread" if is_call else "Bull Put Credit Spread",
            entry_price_label=str(details.get("credit_10w") or "Limit Credit"),
            max_risk_label=str(details.get("max_risk_10w") or "--"),
            exit_rule_label=str(details.get("exit_rule") or "Hold to 15:00 CST Cash Settle"),
            legs=legs,
            context_tags=[
                t
                for t in [
                    f"{ticker} {spot:.2f}" if spot else "",
                    ofi_tag,
                    f"Alt 20pt OTM: {alt_raw}" if alt_raw else "",
                ]
                if t
            ],
        )

    if tag == "LAST_5_MINS":
        spec = str(details.get("primary_10w") or ev.title)
        legs = []
        m = _VERT_RE.search(spec)
        is_bull = "BULL_PUT" in str(details.get("direction") or ev.title).upper() or (
            m is not None and m.group(3).upper() == "P"
        )
        if m:
            sk, lk = float(m.group(1)), float(m.group(2))
            ot = "PUT" if m.group(3).upper() == "P" else "CALL"
            legs = [
                ConsolidatedOrderLeg(action="SELL", option_type=ot, strike=sk, role="Short +5pt OTM credit leg (follows 14:55 d-Quote)"),
                ConsolidatedOrderLeg(action="BUY", option_type=ot, strike=lk, role="Protective 10-wide wing"),
            ]
        bar55_raw = details.get("bar55_pts")
        bar55_tag = f"14:55 d-Quote {float(bar55_raw):+.2f}p" if bar55_raw is not None else ""
        dq_tag = str(details.get("dquote_type") or "").strip()
        alt_raw = str(details.get("alt_otm0_10w") or "").strip()
        return ConsolidatedAlertItem(
            uid=f"last5m:{s_date}",
            strategy_id="LAST_5_MINS",
            strategy_label="Last 5 Mins (d-Quote)",
            strategy_href="/last-5-mins",
            session_date=s_date,
            triggered_at=ev.timestamp,
            triggered_time_cst=_format_cst_time(ev.timestamp, triggered_cst),
            ticker=ticker,
            direction="BULLISH" if is_bull else "BEARISH",
            structure_label=f"10-Wide d-Quote Follow {'Bull Put' if is_bull else 'Bear Call'} (+5pt OTM)",
            status="ACTIVE",
            status_detail="Restored from SQLite · Hold 4m to 15:00 CST",
            spot_at_trigger=spot,
            headline=ev.title,
            order_ticket_text=ev.message,
            order_side="CREDIT",
            robinhood_strategy_name="Bull Put Credit Spread" if is_bull else "Bear Call Credit Spread",
            entry_price_label=str(details.get("credit_10w") or "Limit Credit"),
            max_risk_label=str(details.get("max_risk_10w") or "--"),
            exit_rule_label=str(details.get("exit_rule") or "Hold 4m to 15:00 CST Cash Settle"),
            legs=legs,
            context_tags=[
                t
                for t in [
                    f"{ticker} {spot:.2f}" if spot else "",
                    bar55_tag,
                    dq_tag,
                    f"Alt OTM0: {alt_raw}" if alt_raw else "",
                ]
                if t
            ],
        )

    # GAMMA_FLIP
    spec = str(details.get("primary_ticket") or ev.title)
    legs = []
    m = _SINGLE_RE.search(spec)
    is_call = "CALL" in str(details.get("direction") or ev.title).upper()
    if m:
        legs = [
            ConsolidatedOrderLeg(
                action="BUY",
                option_type="CALL" if m.group(2).upper() == "C" else "PUT",
                strike=float(m.group(1)),
                role="Single-leg Core Scalp option",
            )
        ]
    gf_status: ConsolidatedAlertStatus = "OPEN"
    gf_status_detail = "Restored from SQLite · Active Scalp"
    gf_pnl: Optional[float] = None
    gf_roi: Optional[float] = None
    gf_exit_label: Optional[str] = None
    if gamma_flip_exit_event is not None:
        ex_det = gamma_flip_exit_event.details or {}
        gf_status = "CLOSED"
        gf_status_detail = _fmt_exit_reason(str(ex_det.get("exit_reason") or ""))
        if "exit_natural_pnl" in ex_det:
            gf_pnl = float(ex_det["exit_natural_pnl"])
        if "exit_roi_pct" in ex_det:
            gf_roi = float(ex_det["exit_roi_pct"])
        if "exit_bid" in ex_det:
            gf_exit_label = f"${float(ex_det['exit_bid']):.2f}"
    return ConsolidatedAlertItem(
        uid=f"gamma_flip:{s_date}",
        strategy_id="GAMMA_FLIP",
        strategy_label="Gamma-Flip Cross",
        strategy_href="/gamma-flip",
        session_date=s_date,
        triggered_at=ev.timestamp,
        triggered_time_cst=_format_cst_time(ev.timestamp, triggered_cst),
        ticker=ticker,
        direction="BULLISH" if is_call else "BEARISH",
        structure_label=f"45Δ Core Scalp {'Call' if is_call else 'Put'}",
        status=gf_status,
        status_detail=gf_status_detail,
        spot_at_trigger=spot,
        headline=ev.title,
        order_ticket_text=str(details.get("primary_ticket") or ev.message),
        order_side="DEBIT",
        robinhood_strategy_name="Long Call" if is_call else "Long Put",
        entry_price_label=f"${float(details['entry_ask']):.2f} Ask" if "entry_ask" in details else "Ask Debit",
        max_risk_label=(
            f"SL ~${float(details['stop_loss_risk']):,.0f}"
            if details.get("stop_loss_risk") is not None
            else (
                f"SL ~${float(details['stop_loss_risk_contract']):,.0f}"
                if details.get("stop_loss_risk_contract") is not None
                else "--"
            )
        ),
        exit_rule_label="SL -35% · Trail +40% · TP +150% · 45m",
        exit_price_label=gf_exit_label,
        live_pnl=gf_pnl,
        live_pnl_pct=gf_roi,
        legs=legs,
        context_tags=[t for t in [f"{ticker} {spot:.2f}" if spot else ""] if t],
    )


# ---------------------------------------------------------------------------
# Readiness Strip Builders — 6 Desks in Intraday Schedule Order
# ---------------------------------------------------------------------------


def _map_readiness(readiness: str) -> ConsolidatedDeskState:
    if readiness == "ACTIONABLE":
        return "ACTIONABLE"
    if readiness == "ARMED":
        return "PRE_ARMED"
    if readiness == "WAITING":
        return "WAIT"
    if readiness == "STAND_DOWN":
        return "STAND_DOWN"
    if readiness == "CLOSED":
        return "CLOSED"
    return "OFFLINE"


def build_consolidated_live_alerts(
    *,
    session_date: str,
    now_utc: datetime,
    ticker_filter: str = "ALL",
    spot: float = 0.0,
    net_gex: float = 0.0,
    vix: float = 0.0,
    vix1d: float = 0.0,
    is_live_feed: bool = False,
    live_session_status: Optional[LiveSessionStatus] = None,
    live_alert_rows: list[LiveAlertRecord] = (),  # type: ignore[assignment]
    last30m_live: Optional[Last30mLiveResponse] = None,
    last30m_fired: Optional[Last30mTriggeredAlert] = None,
    butterfly_live: Optional[MiddayButterflyLiveResponse] = None,
    butterfly_fired: Optional[MiddayButterflyTriggeredAlert] = None,
    diagonal_live: Optional[MiddayDiagonalLiveResponse] = None,
    diagonal_fired: Optional[MiddayDiagonalTriggeredAlert] = None,
    bwb_live: Optional[BwbLiveResponse] = None,
    bwb_fired: list[BwbTriggeredAlert] = (),  # type: ignore[assignment]
    wall_break_live: Optional[WallBreakLiveResponse] = None,
    wall_break_fired: Optional[WallBreakTriggeredAlert] = None,
    gamma_flip_live: Optional[GammaFlipLiveResponse] = None,
    gamma_flip_fired: Optional[GammaFlipTriggeredAlert] = None,
    post_moc_live: Optional[PostMocSignal] = None,
    post_moc_fired: Optional[PostMocTriggeredAlert] = None,
    post_moc_kill_switch: Optional[Last10mKillSwitchState] = None,
    crowded_flow_live: Optional[CrowdedFlowLiveResponse] = None,
    crowded_flow_fired: Optional[CrowdedFlowTriggeredAlert] = None,
    last5m_live: Optional[Last5mLiveResponse] = None,
    last5m_fired: Optional[Last5mTriggeredAlert] = None,
    long_strangle_live: Optional[LongStrangleLiveResponse] = None,
    long_strangle_fired: list[LongStrangleTriggeredAlert] = (),  # type: ignore[assignment]
    non_me_strangle_live: Optional[NonMeStrangleLiveResponse] = None,
    non_me_strangle_fired: list[NonMeStrangleTriggeredAlert] = (),  # type: ignore[assignment]
    call_condor_live: Optional[CallCondorLiveResponse] = None,
    call_condor_fired: list[CallCondorTriggeredAlert] = (),  # type: ignore[assignment]
    calendar_desk_live: Optional[CalendarDeskLiveResponse] = None,
    calendar_desk_fired: list[CalendarDeskTriggeredAlert] = (),  # type: ignore[assignment]
    vertical_desk_live: Optional[VerticalDeskLiveResponse] = None,
    vertical_desk_fired: list[VerticalDeskTriggeredAlert] = (),  # type: ignore[assignment]
    opening_dip_fade_live: Optional[OpeningDipFadeLiveResponse] = None,
    opening_dip_fade_fired: Optional[OpeningDipFadeTriggeredAlert] = None,
    mid_morning_gex_live: Optional[MidMorningGexLiveResponse] = None,
    mid_morning_gex_fired: list[MidMorningTriggeredAlert] = (),  # type: ignore[assignment]
    convex_call_1dte_live: Optional[ConvexCallLiveResponse] = None,
    convex_call_1dte_fired: list[ConvexCallTriggeredAlert] = (),  # type: ignore[assignment]
    gap_up_trap_live: Optional[GapUpTrapLiveResponse] = None,
    gap_up_trap_fired: Optional[GapUpTrapTriggeredAlert] = None,
    overnight_fear_dip_live: Optional[OvernightFearDipLiveResponse] = None,
    overnight_fear_dip_fired: Optional[OvernightFearDipTriggeredAlert] = None,
    opening_bell_scalp_live: Optional[OpeningBellScalpLiveResponse] = None,
    opening_bell_scalp_ticket: Optional[OpeningBellScalpActiveTicket] = None,
    vwap_theta_live: Optional[VwapThetaLiveResponse] = None,
    vwap_theta_tickets: list[VwapThetaTriggeredTicket] = (),  # type: ignore[assignment]
    long_otm_live: Optional[LongOtmLiveResponse] = None,
    long_otm_ticket: Optional[LongOtmTriggeredTicket] = None,
    ic_kill_switch: Optional[IronCondorKillSwitchState] = None,
    recent_db_alerts: list[AlertEvent] = (),  # type: ignore[assignment]
) -> ConsolidatedLiveAlertsResponse:
    tf = (ticker_filter or "ALL").strip().upper()
    if tf not in ("ALL", "SPX", "SPY"):
        tf = "ALL"

    items_by_uid: dict[str, ConsolidatedAlertItem] = {}

    # 1. Live Alerts (/live-alerts) — SQLite live_alerts table for today
    for row in live_alert_rows:
        if row.trade_date != session_date:
            continue
        item = normalize_live_alert_record(row)
        items_by_uid[item.uid] = item

    # 2. In-memory fired rich alerts from the 5 specialized desks
    if last30m_fired is not None and last30m_fired.session_date == session_date:
        item = normalize_last30m_alert(last30m_fired)
        items_by_uid[item.uid] = item
    if butterfly_fired is not None and butterfly_fired.session_date == session_date:
        item = normalize_midday_butterfly_alert(butterfly_fired)
        items_by_uid[item.uid] = item
    if diagonal_fired is not None and diagonal_fired.session_date == session_date:
        item = normalize_midday_diagonal_alert(diagonal_fired)
        items_by_uid[item.uid] = item
    for nms_tr in non_me_strangle_fired or ():
        if nms_tr.session_date == session_date:
            item = normalize_non_me_strangle_alert(nms_tr)
            items_by_uid[item.uid] = item
    for cc_tr in call_condor_fired or ():
        if cc_tr.session_date == session_date:
            item = normalize_call_condor_alert(cc_tr)
            items_by_uid[item.uid] = item
    for cal_tr in calendar_desk_fired or ():
        if cal_tr.session_date == session_date:
            item = normalize_calendar_desk_alert(cal_tr)
            items_by_uid[item.uid] = item
    for vert_tr in vertical_desk_fired or ():
        if vert_tr.session_date == session_date:
            item = normalize_vertical_desk_alert(vert_tr)
            items_by_uid[item.uid] = item
    if opening_dip_fade_fired is not None and opening_dip_fade_fired.session_date == session_date:
        item = normalize_opening_dip_fade_alert(opening_dip_fade_fired)
        items_by_uid[item.uid] = item
    for mm_tr in mid_morning_gex_fired or ():
        if mm_tr.session_date == session_date:
            item = normalize_mid_morning_gex_alert(mm_tr)
            items_by_uid[item.uid] = item
    for cc1_tr in convex_call_1dte_fired or ():
        if cc1_tr.session_date == session_date:
            item = normalize_convex_call_1dte_alert(cc1_tr)
            items_by_uid[item.uid] = item
    if gap_up_trap_fired is not None and gap_up_trap_fired.session_date == session_date:
        item = normalize_gap_up_trap_alert(gap_up_trap_fired)
        items_by_uid[item.uid] = item
    if overnight_fear_dip_fired is not None and overnight_fear_dip_fired.session_date == session_date:
        item = normalize_overnight_fear_dip_alert(overnight_fear_dip_fired)
        items_by_uid[item.uid] = item
    if opening_bell_scalp_ticket is not None and opening_bell_scalp_ticket.session_date == session_date:
        item = normalize_opening_bell_scalp_alert(opening_bell_scalp_ticket)
        items_by_uid[item.uid] = item
    for vt_tr in vwap_theta_tickets or ():
        if vt_tr.session_date == session_date:
            item = normalize_vwap_theta_alert(vt_tr)
            items_by_uid[item.uid] = item
    if long_otm_ticket is not None and long_otm_ticket.session_date == session_date:
        item = normalize_long_otm_alert(long_otm_ticket)
        items_by_uid[item.uid] = item
    for bwb_tr in bwb_fired or []:
        if bwb_tr.session_date == session_date:
            item = normalize_bwb_alert(bwb_tr)
            items_by_uid[item.uid] = item
    if wall_break_fired is not None and wall_break_fired.session_date == session_date:
        item = normalize_wall_break_alert(wall_break_fired)
        items_by_uid[item.uid] = item
    if gamma_flip_fired is not None and gamma_flip_fired.session_date == session_date:
        item = normalize_gamma_flip_alert(gamma_flip_fired)
        items_by_uid[item.uid] = item
    if post_moc_fired is not None and post_moc_fired.session_date == session_date:
        item = normalize_post_moc_alert(post_moc_fired)
        items_by_uid[item.uid] = item
    if crowded_flow_fired is not None and crowded_flow_fired.session_date == session_date:
        item = normalize_crowded_flow_alert(crowded_flow_fired)
        items_by_uid[item.uid] = item
    if last5m_fired is not None and last5m_fired.session_date == session_date:
        item = normalize_last5m_alert(last5m_fired)
        items_by_uid[item.uid] = item
    for ls_tr in long_strangle_fired or []:
        if ls_tr.date == session_date:
            item = normalize_long_strangle_alert(ls_tr)
            items_by_uid[item.uid] = item

    # 3. SQLite restart fallback for any of the 4 desks fired earlier today before a backend restart
    gf_exit_ev: Optional[AlertEvent] = None
    for ev in recent_db_alerts:
        det = ev.details or {}
        if (
            str(det.get("source_tag") or "").upper() == "GAMMA_FLIP"
            and str(det.get("session_date") or "").strip() == session_date
            and ev.event_type in ("EXIT_TAKE_PROFIT", "EXIT_STOP_LOSS", "EXIT_TIME_STOP")
        ):
            gf_exit_ev = ev
            break

    for ev in recent_db_alerts:
        det = ev.details or {}
        if str(det.get("session_date") or "").strip() != session_date:
            continue
        fb = normalize_db_alert_fallback(ev, gamma_flip_exit_event=gf_exit_ev)
        if fb is not None and fb.uid not in items_by_uid:
            items_by_uid[fb.uid] = fb

    # Apply ticker filter
    all_alerts = list(items_by_uid.values())
    if tf != "ALL":
        all_alerts = [a for a in all_alerts if a.ticker == tf]

    # Sort newest-first by triggered_at timestamp
    all_alerts.sort(key=lambda a: (_parse_iso_epoch(a.triggered_at), a.uid), reverse=True)

    # Per-strategy counts (using all today's filtered alerts)
    counts_by_strat: dict[str, int] = {
        "LIVE_ALERTS": 0,
        "IRON_CONDOR": 0,
        "GAMMA_FLIP": 0,
        "MIDDAY_BUTTERFLY": 0,
        "MIDDAY_DIAGONAL": 0,
        "BWB_DESK": 0,
        "WALL_BREAK": 0,
        "LAST_30_MINS": 0,
        "POST_MOC": 0,
        "CROWDED_FLOW": 0,
        "LAST_5_MINS": 0,
        "LONG_STRANGLE_ME": 0,
        "NON_ME_STRANGLE": 0,
        "CALL_CONDOR_PIN": 0,
        "CALENDAR_DESK": 0,
        "VERTICAL_DESK": 0,
        "OPENING_DIP_FADE": 0,
        "MID_MORNING_GEX": 0,
        "CONVEX_CALL_1DTE": 0,
        "GAP_UP_TRAP": 0,
        "OVERNIGHT_FEAR_DIP": 0,
        "OPENING_BELL_SCALP": 0,
        "VWAP_THETA": 0,
    }
    active_by_strat: dict[str, int] = {k: 0 for k in counts_by_strat}
    for a in all_alerts:
        counts_by_strat[a.strategy_id] = counts_by_strat.get(a.strategy_id, 0) + 1
        if a.status in ("OPEN", "ACTIVE"):
            active_by_strat[a.strategy_id] = active_by_strat.get(a.strategy_id, 0) + 1

    # Build the 6-Desk Readiness Strip in chronological intraday order
    desks: list[ConsolidatedDeskStatus] = []

    # Desk 1: Long OTM (Standalone 09:00–11:00 CST Level-Conquest Desk)
    la_fired = counts_by_strat["LIVE_ALERTS"]
    la_active = active_by_strat["LIVE_ALERTS"]
    if la_active > 0:
        la_state: ConsolidatedDeskState = "FIRED"
        la_text = f"OPEN ({la_active})"
        la_detail = f"{la_active} open · {la_fired} total today"
    elif la_fired > 0:
        la_state = "FIRED"
        la_text = f"FIRED ({la_fired})"
        la_detail = f"{la_fired} completed alert(s) today"
    elif long_otm_live is not None:
        if long_otm_live.state == "ARMED":
            la_state, la_text = "ACTIONABLE", "ARMED"
        elif long_otm_live.state == "SCANNING":
            la_state, la_text = "WAIT", "SCANNING"
        elif long_otm_live.state in ("CLOSED", "SKIPPED"):
            la_state, la_text = "CLOSED", long_otm_live.state
        else:
            la_state, la_text = "WAIT", "WAITING 09:00"
        la_detail = long_otm_live.state_label
    elif live_session_status is not None and live_session_status.active:
        la_state = "WAIT" if live_session_status.feed_active else "OFFLINE"
        la_text = "SCANNING" if live_session_status.feed_active else "FEED PAUSED"
        la_detail = "Pack L-Balanced (09:00–11:00 CST)"
    else:
        la_state = "CLOSED"
        la_text = "SESSION CLOSED"
        la_detail = "Regular hours 08:30–15:00 CST"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="LIVE_ALERTS",
            label="Long OTM",
            window_label="09:00–11:00 CST",
            href="/long-otm",
            status=la_state,
            status_text=la_text,
            detail=la_detail,
            fired_count=la_fired,
            active_count=la_active,
        )
    )

    # Desk 2: Iron Condor (09:45 & 12:45 CST 2-Tranche Cash-Settled · $10k+ Capital)
    ic_fired = counts_by_strat["IRON_CONDOR"]
    ic_active = active_by_strat["IRON_CONDOR"]
    ic_ks_tripped = ic_kill_switch is not None and ic_kill_switch.status == "STAND_DOWN"
    if ic_active > 0:
        ic_state: ConsolidatedDeskState = "FIRED"
        ic_text = f"OPEN ({ic_active})"
        ic_detail = f"{ic_active} open · {ic_fired} total today ($10k+ Capital)"
    elif ic_fired > 0:
        ic_state = "FIRED"
        ic_text = f"FIRED ({ic_fired})"
        ic_detail = f"{ic_fired} settled Iron Condor(s) today ($10k+ Capital)"
    elif ic_ks_tripped:
        ic_state = "STAND_DOWN"
        ic_text = "KILL SWITCH"
        ic_detail = (
            f"$10k+ Capital · {ic_kill_switch.tripped_reason}"
            if ic_kill_switch and ic_kill_switch.tripped_reason
            else "$10k+ Capital · Edge-Decay Kill Switch STAND_DOWN"
        )
    elif live_session_status is not None and live_session_status.active:
        ic_state = "WAIT" if live_session_status.feed_active else "OFFLINE"
        ic_text = "SCANNING" if live_session_status.feed_active else "FEED PAUSED"
        ic_detail = "$10k+ Capital · 2-Tranche 10w IC · 09:45 & 12:45 CST"
    else:
        ic_state = "CLOSED"
        ic_text = "SESSION CLOSED"
        ic_detail = "$10k+ Capital · 2-Tranche windows 09:45 & 12:45 CST"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="IRON_CONDOR",
            label="Iron Condor",
            window_label="09:45 & 12:45 CST ($10k+ Cap)",
            href="/iron-condor",
            status=ic_state,
            status_text=ic_text,
            detail=ic_detail,
            fired_count=ic_fired,
            active_count=ic_active,
        )
    )

    # Desk 2: Gamma-Flip Cross
    gf_fired_cnt = counts_by_strat["GAMMA_FLIP"]
    gf_active_cnt = active_by_strat["GAMMA_FLIP"]
    gf_win = (
        f"{gamma_flip_live.window_start_cst}–{gamma_flip_live.window_end_cst} CST"
        if gamma_flip_live is not None
        else "08:55–11:00 CST"
    )
    if gf_fired_cnt > 0:
        gf_state: ConsolidatedDeskState = "FIRED"
        gf_text = "OPEN SCALP" if gf_active_cnt > 0 else "CLOSED"
        gf_detail = (
            f"Active Core Scalp · {gamma_flip_fired.minutes_remaining}m left"
            if (gamma_flip_fired is not None and gamma_flip_fired.status == "OPEN")
            else "1x/day Core Scalp completed"
        )
    elif gamma_flip_live is not None:
        gf_ks = gamma_flip_live.kill_switch
        if gf_ks is not None and gf_ks.status == "STAND_DOWN":
            gf_state = "STAND_DOWN"
            gf_text = "KILL SWITCH"
            gf_detail = f"Rolling 10t Kill Switch halted ({gf_ks.tripped_reason or 'edge-decay breach'})"
        elif gamma_flip_live.pre_armed:
            gf_state = "PRE_ARMED"
            gf_text = f"PRE-ARMED ({gamma_flip_live.dist_to_gflip_pts:.1f} pts)"
            gf_detail = f"Approaching Flip {gamma_flip_live.gamma_flip:.0f} ({gamma_flip_live.pre_armed_direction or 'WATCH'})"
        else:
            gf_state = _map_readiness(gamma_flip_live.readiness)
            gf_text = gamma_flip_live.readiness.replace("_", " ")
            gf_detail = (
                f"T-{gamma_flip_live.minutes_to_window}m to window"
                if (gamma_flip_live.minutes_to_window is not None and gamma_flip_live.minutes_to_window > 0)
                else f"Flip {gamma_flip_live.gamma_flip:.0f} · VIX {gamma_flip_live.vix:.1f}"
            )
    else:
        gf_state = "OFFLINE"
        gf_text = "OFFLINE"
        gf_detail = "Awaiting SPX snapshot"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="GAMMA_FLIP",
            label="Gamma-Flip Cross",
            window_label=gf_win,
            href="/gamma-flip",
            status=gf_state,
            status_text=gf_text,
            detail=gf_detail,
            fired_count=gf_fired_cnt,
            active_count=gf_active_cnt,
        )
    )

    # Desk 3: Midday Butterfly
    mb_fired_cnt = counts_by_strat["MIDDAY_BUTTERFLY"]
    mb_active_cnt = active_by_strat["MIDDAY_BUTTERFLY"]
    if mb_fired_cnt > 0:
        mb_state: ConsolidatedDeskState = "FIRED"
        mb_text = "FIRED" if mb_active_cnt > 0 else "SETTLED"
        mb_detail = (
            f"ATM {_fk(butterfly_fired.primary_20w.center_strike)} (20w) · {butterfly_fired.triggered_time_cst}"
            if butterfly_fired is not None
            else "1x/day Iron Butterfly fired"
        )
    elif butterfly_live is not None:
        mb_ks = butterfly_live.kill_switch
        if mb_ks is not None and mb_ks.status == "STAND_DOWN":
            mb_state = "STAND_DOWN"
            mb_text = "KILL SWITCH"
            mb_detail = f"Rolling 10t Kill Switch halted ({mb_ks.tripped_reason or 'edge-decay breach'})"
        else:
            mb_state = _map_readiness(butterfly_live.readiness)
            if butterfly_live.minutes_to_entry is not None and butterfly_live.minutes_to_entry > 0:
                mb_text = f"T-{butterfly_live.minutes_to_entry}m"
            else:
                mb_text = butterfly_live.readiness.replace("_", " ")
            mb_detail = f"GEX {_fmt_gex(butterfly_live.net_gex)} · VIX1D {butterfly_live.vix1d:.1f}/{butterfly_live.vix:.1f}"
    else:
        mb_state = "OFFLINE"
        mb_text = "OFFLINE"
        mb_detail = "Awaiting SPX snapshot"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="MIDDAY_BUTTERFLY",
            label="Midday Butterfly",
            window_label="12:00–12:15 CST",
            href="/midday-butterfly",
            status=mb_state,
            status_text=mb_text,
            detail=mb_detail,
            fired_count=mb_fired_cnt,
            active_count=mb_active_cnt,
        )
    )

    # Desk 3b: Midday Diagonal (0DTE/1DTE SF-2b & PT-1b)
    md_fired_cnt = counts_by_strat["MIDDAY_DIAGONAL"]
    md_active_cnt = active_by_strat["MIDDAY_DIAGONAL"]
    if md_fired_cnt > 0:
        md_state: ConsolidatedDeskState = "FIRED"
        md_text = "FIRED" if md_active_cnt > 0 else "CLOSED"
        md_detail = (
            f"{diagonal_fired.candidate.regime_label} · {diagonal_fired.triggered_time_cst}"
            if diagonal_fired is not None
            else "1x/day Midday Diagonal fired"
        )
    elif diagonal_live is not None:
        md_state = _map_readiness(diagonal_live.readiness)
        if diagonal_live.minutes_to_entry is not None and diagonal_live.minutes_to_entry > 0:
            md_text = f"T-{diagonal_live.minutes_to_entry}m"
        else:
            md_text = diagonal_live.readiness.replace("_", " ")
        md_detail = f"SF-2b Only (PT-1b Shadow · $10k+) · GEX {_fmt_gex(diagonal_live.net_gex)} · VIX {diagonal_live.vix:.1f} · ΔVIX {diagonal_live.dvix_am:+.1f}"
    else:
        md_state = "OFFLINE"
        md_text = "OFFLINE"
        md_detail = "SF-2b Only (PT-1b Shadow · $10k+) · Awaiting 0DTE+1DTE snapshot"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="MIDDAY_DIAGONAL",
            label="Midday Diagonal",
            window_label="12:00–12:15 CST (SF-2b · $10k+)",
            href="/midday-diagonal",
            status=md_state,
            status_text=md_text,
            detail=md_detail,
            fired_count=md_fired_cnt,
            active_count=md_active_cnt,
        )
    )

    # Desk 3c: Broken-Wing Butterfly (BWB) Desk B-OPT-HOLD
    bwb_fired_cnt = counts_by_strat["BWB_DESK"]
    bwb_active_cnt = active_by_strat["BWB_DESK"]
    if bwb_fired_cnt > 0:
        bwb_state: ConsolidatedDeskState = "FIRED"
        bwb_text = f"{bwb_fired_cnt} FIRED" if bwb_active_cnt > 0 else "SETTLED"
        bwb_detail = f"{bwb_fired_cnt} BWB tranche(s) active · Hold to 15:00 CST"
    elif bwb_live is not None:
        bwb_state = _map_readiness(bwb_live.overall_readiness)
        bwb_text = bwb_live.overall_readiness.replace("_", " ")
        bwb_detail = (
            f"B3 13:00 Live (B1/B2 Shadow) · Smile {bwb_live.smile_bfly:+.1f}v · RV {bwb_live.rv_intra:.0f}%"
        )
    else:
        bwb_state = "OFFLINE"
        bwb_text = "OFFLINE"
        bwb_detail = "Awaiting SPX 0DTE chain"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="BWB_DESK",
            label="Broken-Wing Fly (BWB)",
            window_label="13:00 CST (B3 Only · B1/B2 Shadow)",
            href="/bwb",
            status=bwb_state,
            status_text=bwb_text,
            detail=bwb_detail,
            fired_count=bwb_fired_cnt,
            active_count=bwb_active_cnt,
        )
    )

    # Desk 4: Wall-Break
    wb_fired_cnt = counts_by_strat["WALL_BREAK"]
    wb_active_cnt = active_by_strat["WALL_BREAK"]
    if wb_fired_cnt > 0:
        wb_state: ConsolidatedDeskState = "FIRED"
        wb_text = "FIRED" if wb_active_cnt > 0 else "SETTLED"
        wb_detail = (
            f"{wall_break_fired.direction.replace('_', ' ')} · {wall_break_fired.triggered_time_cst}"
            if wall_break_fired is not None
            else "1x/day Wall-Break fired"
        )
    elif wall_break_live is not None:
        wb_ks = wall_break_live.kill_switch
        if wb_ks is not None and wb_ks.status == "STAND_DOWN":
            wb_state = "STAND_DOWN"
            wb_text = "KILL SWITCH"
            wb_detail = f"Rolling 10t Kill Switch halted ({wb_ks.tripped_reason or 'edge-decay breach'})"
        else:
            wb_state = _map_readiness(wall_break_live.readiness)
            if wall_break_live.minutes_to_window is not None and wall_break_live.minutes_to_window > 0:
                wb_text = f"T-{wall_break_live.minutes_to_window}m"
            else:
                wb_text = wall_break_live.readiness.replace("_", " ")
            wb_detail = f"GEX {_fmt_gex(wall_break_live.net_gex)} · CW {wall_break_live.call_wall:.0f} / PW {wall_break_live.put_wall:.0f}"
    else:
        wb_state = "OFFLINE"
        wb_text = "OFFLINE"
        wb_detail = "Awaiting SPX snapshot"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="WALL_BREAK",
            label="Wall-Break",
            window_label="12:30–14:30 CST",
            href="/wall-break",
            status=wb_state,
            status_text=wb_text,
            detail=wb_detail,
            fired_count=wb_fired_cnt,
            active_count=wb_active_cnt,
        )
    )

    # Desk 5: Last 30 Mins
    l30_fired_cnt = counts_by_strat["LAST_30_MINS"]
    l30_active_cnt = active_by_strat["LAST_30_MINS"]
    if l30_fired_cnt > 0:
        l30_state: ConsolidatedDeskState = "FIRED"
        l30_text = "FIRED" if l30_active_cnt > 0 else "SETTLED"
        l30_detail = (
            f"{last30m_fired.strategy.replace('_', ' ')} · {last30m_fired.triggered_time_cst}"
            if last30m_fired is not None
            else "1x/day Strategy H fired"
        )
    elif last30m_live is not None:
        l30_ks = last30m_live.kill_switch
        if l30_ks is not None and l30_ks.status == "STAND_DOWN":
            l30_state = "STAND_DOWN"
            l30_text = "KILL SWITCH"
            l30_detail = l30_ks.tripped_reason or "Edge-Decay Kill Switch STAND_DOWN"
        else:
            l30_state = _map_readiness(last30m_live.readiness)
            if last30m_live.minutes_to_entry is not None and last30m_live.minutes_to_entry > 0:
                l30_text = f"T-{last30m_live.minutes_to_entry}m"
            else:
                l30_text = last30m_live.readiness.replace("_", " ")
            l30_detail = f"GEX {_fmt_gex(last30m_live.net_gex)} · Wall {'INTACT' if last30m_live.active_wall_intact else 'BREACHED'}"
    else:
        l30_state = "OFFLINE"
        l30_text = "OFFLINE"
        l30_detail = "Awaiting SPX snapshot"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="LAST_30_MINS",
            label="Last 30 Mins",
            window_label="14:30–14:32 CST",
            href="/last-30-mins",
            status=l30_state,
            status_text=l30_text,
            detail=l30_detail,
            fired_count=l30_fired_cnt,
            active_count=l30_active_cnt,
        )
    )

    # Desk 6: Post-MOC 14:51 Imbalance Follow
    pm_fired_cnt = counts_by_strat["POST_MOC"]
    pm_active_cnt = active_by_strat["POST_MOC"]
    if pm_fired_cnt > 0:
        pm_state: ConsolidatedDeskState = "FIRED"
        pm_text = "FIRED" if pm_active_cnt > 0 else "SETTLED"
        if post_moc_fired is not None and post_moc_fired.signal.moc_shock_pts is not None:
            dir_s = "BULL PUT" if post_moc_fired.signal.direction == "BULL_PUT_SPREAD" else "BEAR CALL"
            pm_detail = f"{dir_s} · MOC {post_moc_fired.signal.moc_shock_pts:+.1f} pts · {post_moc_fired.triggered_time_cst}"
        else:
            pm_detail = "1x/day 14:51 Post-MOC fired"
    elif post_moc_kill_switch is not None and post_moc_kill_switch.status == "STAND_DOWN":
        pm_state = "STAND_DOWN"
        pm_text = "KILL SWITCH"
        pm_detail = (
            f"Bear Call Only · {post_moc_kill_switch.tripped_reason}"
            if post_moc_kill_switch.tripped_reason
            else "Bear Call Only · Edge-Decay Kill Switch STAND_DOWN"
        )
    elif post_moc_live is not None:
        st_pm = post_moc_live.status
        if st_pm == "SIGNAL_FIRED" and post_moc_live.direction == "BULL_PUT_SPREAD":
            pm_state = "STAND_DOWN"
            pm_text = "BULL PUT SHADOW"
            pm_detail = "Bull Put demoted to Paper/Shadow Only · Bear Call Only Live"
        elif st_pm == "SIGNAL_FIRED":
            pm_state = "ACTIONABLE"
            pm_text = "ACTIONABLE"
            pm_detail = post_moc_live.headline
        elif st_pm == "WATCHING_SHOCK":
            pm_state = "PRE_ARMED"
            pm_text = (
                f"{post_moc_live.moc_shock_pts:+.1f} pts"
                if post_moc_live.moc_shock_pts is not None
                else "WATCHING"
            )
            pm_detail = "14:50 NYSE MOC drop live · fires ≥ ±3.5 pts"
        elif st_pm == "WAITING_1449":
            pm_state = "WAIT"
            m_t = re.search(r"(T-\d+m)", post_moc_live.headline)
            pm_text = m_t.group(1) if m_t else "WAIT 14:49"
            pm_detail = "Locks 14:49 baseline · fires 14:51 ≥ ±3.5 pts"
        elif st_pm == "NO_SHOCK":
            hl_low = post_moc_live.headline.lower()
            is_closed_win = "window closed" in hl_low
            is_guard_stand_down = "stand down" in hl_low
            pm_state = "CLOSED" if is_closed_win else "STAND_DOWN"
            pm_text = "CLOSED" if is_closed_win else ("STAND DOWN" if is_guard_stand_down else "NO SHOCK")
            pm_detail = (
                post_moc_live.headline
                if is_guard_stand_down
                else (
                    f"MOC {post_moc_live.moc_shock_pts:+.2f} pts < ±{post_moc_live.shock_threshold_pts:.1f} pts"
                    if post_moc_live.moc_shock_pts is not None
                    else "No ≥ ±3.5 pt MOC shock today"
                )
            )
        elif st_pm == "SETTLED":
            pm_state = "FIRED"
            pm_text = "SETTLED"
            pm_detail = post_moc_live.headline
        else:
            pm_state = "OFFLINE"
            pm_text = "NO DATA"
            pm_detail = post_moc_live.detail or "Awaiting 14:49 baseline"
    else:
        pm_state = "OFFLINE"
        pm_text = "OFFLINE"
        pm_detail = "Awaiting SPX snapshot"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="POST_MOC",
            label="Post-MOC 14:51",
            window_label="14:51–14:53 CST (Bear Call Only)",
            href="/predicted-close",
            status=pm_state,
            status_text=pm_text,
            detail=pm_detail,
            fired_count=pm_fired_cnt,
            active_count=pm_active_cnt,
        )
    )

    # Desk 7: Crowded-Flow Fade (11:30–14:15 CST)
    cf_fired_cnt = counts_by_strat["CROWDED_FLOW"]
    cf_active_cnt = active_by_strat["CROWDED_FLOW"]
    if cf_fired_cnt > 0:
        cf_state: ConsolidatedDeskState = "FIRED"
        cf_text = "FIRED" if cf_active_cnt > 0 else "SETTLED"
        if crowded_flow_fired is not None:
            dir_s = "BEAR CALL" if crowded_flow_fired.direction == "BEAR_CALL_SPREAD" else "BULL PUT"
            cf_detail = f"{dir_s} · OFI {crowded_flow_fired.aggr_ofi_15m:+,.0f} · {crowded_flow_fired.triggered_time_cst}"
        else:
            cf_detail = "1x/day Crowded-Flow Fade fired"
    elif crowded_flow_live is not None:
        if crowded_flow_live.readiness == "READY_BEFORE_WINDOW":
            if (crowded_flow_live.minutes_to_window or 0) > 0:
                cf_state = "WAIT"
                cf_text = f"T-{crowded_flow_live.minutes_to_window}m"
            else:
                cf_state = "PRE_ARMED"
                cf_text = f"OFI {crowded_flow_live.aggr_ofi_15m:+,.0f}"
        elif crowded_flow_live.readiness == "POST_WINDOW":
            cf_state = "CLOSED"
            cf_text = "CLOSED"
        else:
            cf_state = _map_readiness(crowded_flow_live.readiness)
            cf_text = crowded_flow_live.readiness.replace("_", " ")
        cf_detail = f"Paper/Incubation (46t · Needs 150+) · 15m OFI {crowded_flow_live.aggr_ofi_15m:+,.0f} · λ {crowded_flow_live.kyles_lambda:.1f}"
    else:
        cf_state = "OFFLINE"
        cf_text = "OFFLINE"
        cf_detail = "Paper/Incubation (46t · Needs 150+) · Awaiting SPX snapshot"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="CROWDED_FLOW",
            label="Crowded-Flow (Paper/Incubation)",
            window_label="11:30–14:15 CST (Incubation)",
            href="/crowded-flow",
            status=cf_state,
            status_text=cf_text,
            detail=cf_detail,
            fired_count=cf_fired_cnt,
            active_count=cf_active_cnt,
        )
    )

    # Desk 8: Last 5 Mins d-Quote Follow (14:56–14:58 CST)
    l5_fired_cnt = counts_by_strat["LAST_5_MINS"]
    l5_active_cnt = active_by_strat["LAST_5_MINS"]
    if l5_fired_cnt > 0:
        l5_state: ConsolidatedDeskState = "FIRED"
        l5_text = "FIRED" if l5_active_cnt > 0 else "SETTLED"
        if last5m_fired is not None:
            sig5 = last5m_fired.signal
            dir_s = "BULL PUT" if sig5.direction == "BULL_PUT_SPREAD" else "BEAR CALL"
            b55_s = f"{sig5.bar55_pts:+.1f}p" if sig5.bar55_pts is not None else ""
            l5_detail = f"{dir_s} · 14:55 {b55_s} ({sig5.dquote_type or 'd-Quote'}) · {last5m_fired.triggered_time_cst}"
        else:
            l5_detail = "1x/day 14:56 d-Quote Follow fired"
    elif last5m_live is not None:
        l5_ks = last5m_live.kill_switch
        if l5_ks is not None and l5_ks.status == "STAND_DOWN":
            l5_state = "STAND_DOWN"
            l5_text = "KILL SWITCH"
            l5_detail = l5_ks.tripped_reason or "Edge-Decay Kill Switch STAND_DOWN"
        elif last5m_live.readiness == "READY_BEFORE_WINDOW":
            if (last5m_live.minutes_to_trigger or 0) > 1:
                l5_state = "WAIT"
                l5_text = f"T-{last5m_live.minutes_to_trigger}m"
            else:
                l5_state = "PRE_ARMED"
                l5_text = (
                    f"{last5m_live.bar55_pts:+.1f}p"
                    if last5m_live.bar55_pts is not None
                    else "14:55 LIVE"
                )
            l5_detail = last5m_live.headline
        elif last5m_live.readiness == "POST_WINDOW":
            l5_state = "CLOSED"
            l5_text = "CLOSED"
            l5_detail = last5m_live.headline
        else:
            l5_state = _map_readiness(last5m_live.readiness)
            l5_text = last5m_live.readiness.replace("_", " ")
            l5_detail = last5m_live.headline
    else:
        l5_state = "OFFLINE"
        l5_text = "OFFLINE"
        l5_detail = "Awaiting SPX snapshot"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="LAST_5_MINS",
            label="Last 5 Mins",
            window_label="14:56–14:58 CST",
            href="/last-5-mins",
            status=l5_state,
            status_text=l5_text,
            detail=l5_detail,
            fired_count=l5_fired_cnt,
            active_count=l5_active_cnt,
        )
    )

    # Desk 10: Long Strangles (Month-End) (10:30 & 14:45 CST)
    ls_fired_cnt = counts_by_strat["LONG_STRANGLE_ME"]
    ls_active_cnt = active_by_strat["LONG_STRANGLE_ME"]
    if ls_fired_cnt > 0:
        ls_state: ConsolidatedDeskState = "FIRED"
        ls_text = f"ACTIVE ({ls_active_cnt})" if ls_active_cnt > 0 else f"SETTLED ({ls_fired_cnt})"
        ls_detail = f"{ls_fired_cnt} Month-End Long Strangle tranche(s) fired"
    elif long_strangle_live is not None:
        if long_strangle_live.state == "STAND_DOWN":
            ls_state = "STAND_DOWN"
            ls_text = f"NEXT {long_strangle_live.next_month_end_date[5:]}"
        elif long_strangle_live.state == "READY_BEFORE_WINDOW":
            ls_state = "PRE_ARMED"
            ls_text = "MONTH-END"
        elif long_strangle_live.state == "ACTIONABLE":
            ls_state = "ACTIONABLE"
            ls_text = "ACTIONABLE"
        elif long_strangle_live.state == "POST_WINDOW":
            ls_state = "CLOSED"
            ls_text = "CLOSED"
        else:
            ls_state = "WAIT"
            ls_text = "WAIT"
        ls_detail = long_strangle_live.state_reason
    else:
        ls_state = "OFFLINE"
        ls_text = "OFFLINE"
        ls_detail = "Awaiting SPX snapshot"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="LONG_STRANGLE_ME",
            label="Long Strangles (ME)",
            window_label="10:30 & 14:45 CST",
            href="/long-strangles",
            status=ls_state,
            status_text=ls_text,
            detail=ls_detail,
            fired_count=ls_fired_cnt,
            active_count=ls_active_cnt,
        )
    )

    # Desk 13: Long Strangles (Non-ME Sniper) (09:00 & 14:30 CST)
    nms_fired_cnt = counts_by_strat["NON_ME_STRANGLE"]
    nms_active_cnt = active_by_strat["NON_ME_STRANGLE"]
    if nms_fired_cnt > 0:
        nms_state: ConsolidatedDeskState = "FIRED"
        nms_text = f"{nms_fired_cnt} FIRED" if nms_active_cnt > 0 else "SETTLED"
        nms_detail = f"{nms_fired_cnt} Non-ME Sniper tranche(s) fired today"
    elif non_me_strangle_live is not None:
        nms_ks = non_me_strangle_live.kill_switch
        if nms_ks is not None and nms_ks.overall_status == "STAND_DOWN":
            nms_state = "STAND_DOWN"
            nms_text = "KILL SWITCH"
            nms_detail = "Rolling 10t Kill Switch: E1 & E2 halted (re-arm on desk)"
        else:
            nms_state = _map_readiness(non_me_strangle_live.overall_readiness)
            nms_text = non_me_strangle_live.overall_readiness.replace("_", " ")
            ks_tag = " · KS 1/2 HALTED" if (nms_ks is not None and nms_ks.overall_status == "PARTIAL_STAND_DOWN") else ""
            nms_detail = f"HV {non_me_strangle_live.hv5_hv20_ratio:.2f}x · PW {_fk(non_me_strangle_live.put_wall)} · Term {non_me_strangle_live.term_slope:+.1f}v{ks_tag}"
    else:
        nms_state = "OFFLINE"
        nms_text = "OFFLINE"
        nms_detail = "Awaiting SPX 0DTE/1DTE chain"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="NON_ME_STRANGLE",
            label="Long Strangles (Non-ME)",
            window_label="09:00 & 14:30 CST",
            href="/non-me-strangles",
            status=nms_state,
            status_text=nms_text,
            detail=nms_detail,
            fired_count=nms_fired_cnt,
            active_count=nms_active_cnt,
        )
    )

    # Desk 14: Call Condor Pin Desk (C1 14:30 CST Live · C2/C3 Paper/Shadow Only)
    cc_fired_cnt = counts_by_strat["CALL_CONDOR_PIN"]
    cc_active_cnt = active_by_strat["CALL_CONDOR_PIN"]
    if cc_fired_cnt > 0:
        cc_state: ConsolidatedDeskState = "FIRED"
        cc_text = f"{cc_fired_cnt} FIRED" if cc_active_cnt > 0 else "SETTLED"
        cc_detail = f"{cc_fired_cnt} Call Condor Pin (C1) tranche active · Hold to 15:00 CST"
    elif call_condor_live is not None:
        cc_state = _map_readiness(call_condor_live.overall_readiness)
        cc_text = call_condor_live.overall_readiness.replace("_", " ")
        cc_detail = f"C1 14:30 Live (C2/C3 Shadow) · Term {call_condor_live.term_slope:+.1f}v · Pre30 {call_condor_live.pre30m_range_pts:.1f}p"
    else:
        cc_state = "OFFLINE"
        cc_text = "OFFLINE"
        cc_detail = "Awaiting SPX 0DTE/1DTE chain"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="CALL_CONDOR_PIN",
            label="Call Condor Pin",
            window_label="14:30 CST (C1 Only · C2/C3 Shadow)",
            href="/call-condor",
            status=cc_state,
            status_text=cc_text,
            detail=cc_detail,
            fired_count=cc_fired_cnt,
            active_count=cc_active_cnt,
        )
    )

    # Desk 15: Horizontal Calendar Desk M-FULL (09:00 / 11:00 / 13:00 CST)
    cal_fired_cnt = counts_by_strat["CALENDAR_DESK"]
    cal_active_cnt = active_by_strat["CALENDAR_DESK"]
    if cal_fired_cnt > 0:
        cal_state: ConsolidatedDeskState = "FIRED"
        cal_text = f"{cal_fired_cnt} FIRED" if cal_active_cnt > 0 else "SETTLED"
        cal_detail = f"{cal_fired_cnt} Calendar tranche(s) active · Flatten by 14:50 CST"
    elif calendar_desk_live is not None:
        cal_state = _map_readiness(calendar_desk_live.overall_readiness)
        cal_text = calendar_desk_live.overall_readiness.replace("_", " ")
        cal_detail = f"RV {calendar_desk_live.rv_intra:.1f}% · PutSlp {calendar_desk_live.put_skew_slope:+.1f}v · Skew {calendar_desk_live.skew_25d:+.1f}v"
    else:
        cal_state = "OFFLINE"
        cal_text = "OFFLINE"
        cal_detail = "Awaiting SPX 0DTE/1DTE chain"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="CALENDAR_DESK",
            label="Horizontal Calendar",
            window_label="09:00 / 11:00 / 13:00 CST",
            href="/calendar-desk",
            status=cal_state,
            status_text=cal_text,
            detail=cal_detail,
            fired_count=cal_fired_cnt,
            active_count=cal_active_cnt,
        )
    )

    # Desk 16: Vertical Spread Desk — Clean All-4 (09:30 / 12:00 / 13:30 CST)
    vert_fired_cnt = counts_by_strat["VERTICAL_DESK"]
    vert_active_cnt = active_by_strat["VERTICAL_DESK"]
    if vert_fired_cnt > 0:
        vert_state: ConsolidatedDeskState = "FIRED"
        vert_text = f"{vert_fired_cnt} FIRED" if vert_active_cnt > 0 else "SETTLED"
        vert_detail = f"{vert_fired_cnt} Vertical tranche(s) active · Cash settle 15:00 CST"
    elif vertical_desk_live is not None:
        ks = vertical_desk_live.kill_switch
        if ks is not None and ks.desk_tripped:
            vert_state = "STAND_DOWN"
            vert_text = "KILL SWITCH"
            vert_detail = ks.desk_reason
        else:
            vert_state = _map_readiness(vertical_desk_live.overall_readiness)
            vert_text = vertical_desk_live.overall_readiness.replace("_", " ")
            ks_tag = " · KS TRIPPED" if (ks is not None and ks.any_tripped) else ""
            vert_detail = f"{vertical_desk_live.quad} · P/C OI {vertical_desk_live.pc_oi_ratio:.2f} · PutSlp {vertical_desk_live.put_skew_slope:+.1f}v{ks_tag}"
    else:
        vert_state = "OFFLINE"
        vert_text = "OFFLINE"
        vert_detail = "Awaiting SPX 0DTE chain"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="VERTICAL_DESK",
            label="Vertical Spread Desk",
            window_label="09:30 (Bull 200-DMA) / 13:30 CST",
            href="/vertical-desk",
            status=vert_state,
            status_text=vert_text,
            detail=vert_detail,
            fired_count=vert_fired_cnt,
            active_count=vert_active_cnt,
        )
    )

    # Desk 17: Opening GEX-Pin Dip Fade (08:34–08:45 CST)
    odf_fired_cnt = counts_by_strat["OPENING_DIP_FADE"]
    odf_active_cnt = active_by_strat["OPENING_DIP_FADE"]
    if odf_fired_cnt > 0:
        odf_state: ConsolidatedDeskState = "FIRED"
        odf_text = "FIRED" if odf_active_cnt > 0 else "SETTLED"
        odf_detail = "Bull Put Credit Spread active · Cash settle 15:00 CST"
    elif opening_dip_fade_live is not None:
        if opening_dip_fade_live.kill_switch.active:
            odf_state = "STAND_DOWN"
            odf_text = "KILL SWITCH"
            odf_detail = opening_dip_fade_live.kill_switch.reason or "Rolling 8-trade kill switch active"
        else:
            odf_state = _map_readiness(opening_dip_fade_live.state)
            odf_text = opening_dip_fade_live.state.replace("_", " ")
            odf_detail = f"Dip {opening_dip_fade_live.ret_open_pct:+.2f}% (thr {opening_dip_fade_live.dip_threshold_pct:+.2f}%) · GEX {_fmt_gex(opening_dip_fade_live.net_gex)}"
    else:
        odf_state = "OFFLINE"
        odf_text = "OFFLINE"
        odf_detail = "Awaiting SPX 0DTE opening chain"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="OPENING_DIP_FADE",
            label="Opening Dip Fade",
            window_label="08:34–08:45 CST",
            href="/opening-dip-fade",
            status=odf_state,
            status_text=odf_text,
            detail=odf_detail,
            fired_count=odf_fired_cnt,
            active_count=odf_active_cnt,
        )
    )

    # Desk 18: Mid-Morning GEX (M1 10:00 Pos-GEX Bear Call + M2 10:30 3d-VIX-Crush Bull Put)
    mm_fired_cnt = counts_by_strat["MID_MORNING_GEX"]
    mm_active_cnt = active_by_strat["MID_MORNING_GEX"]
    if mm_fired_cnt > 0:
        mm_state: ConsolidatedDeskState = "FIRED"
        mm_text = f"FIRED ({mm_fired_cnt})" if mm_active_cnt > 0 else f"SETTLED ({mm_fired_cnt})"
        mm_detail = "M1/M2 Credit Spread active · Cash settle 15:00 CST"
    elif mid_morning_gex_live is not None:
        if mid_morning_gex_live.kill_switch.all_tripped:
            mm_state = "STAND_DOWN"
            mm_text = "KILL SWITCH"
            mm_detail = "Both M1 & M2 rolling 8-trade kill switches tripped"
        else:
            mm_state = _map_readiness(mid_morning_gex_live.overall_state)
            mm_text = mid_morning_gex_live.overall_state.replace("_", " ")
            dv_str = f"{mid_morning_gex_live.dvix_3d:+.2f}" if mid_morning_gex_live.dvix_3d is not None else "n/a"
            mm_detail = (
                f"RetOpen {mid_morning_gex_live.ret_open_pct:+.2f}% · 3d VIX Δ {dv_str} · "
                f"GEX {_fmt_gex(mid_morning_gex_live.net_gex)}"
            )
    else:
        mm_state = "OFFLINE"
        mm_text = "OFFLINE"
        mm_detail = "Awaiting SPX 0DTE mid-morning chain"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="MID_MORNING_GEX",
            label="Mid-Morning GEX",
            window_label="10:00 & 10:30 CST",
            href="/mid-morning-gex",
            status=mm_state,
            status_text=mm_text,
            detail=mm_detail,
            fired_count=mm_fired_cnt,
            active_count=mm_active_cnt,
        )
    )

    # Desk 19: 1DTE Convex Call Desk (C2 10:30 3-Red-Days + C1 14:45 VIX1D>VIX)
    cc1_fired_cnt = counts_by_strat["CONVEX_CALL_1DTE"]
    cc1_active_cnt = active_by_strat["CONVEX_CALL_1DTE"]
    if cc1_fired_cnt > 0:
        cc1_state: ConsolidatedDeskState = "FIRED"
        cc1_text = f"FIRED ({cc1_fired_cnt})" if cc1_active_cnt > 0 else f"SETTLED ({cc1_fired_cnt})"
        cc1_detail = "1DTE Convex Call active ($25K+ SPX / $3K+ XSP Sleeve)"
    elif convex_call_1dte_live is not None:
        if convex_call_1dte_live.kill_switch.all_tripped:
            cc1_state = "STAND_DOWN"
            cc1_text = "KILL SWITCH"
            cc1_detail = "Both C1 & C2 rolling 10-trade kill switches tripped"
        else:
            cc1_state = _map_readiness(convex_call_1dte_live.overall_state)
            cc1_text = convex_call_1dte_live.overall_state.replace("_", " ")
            cc1_detail = (
                f"3-Red: {'YES' if convex_call_1dte_live.is_down_3d else 'NO'} · "
                f"VIX1D-VIX {convex_call_1dte_live.vix1d_minus_vix:+.2f} · $25K+ SPX / XSP"
            )
    else:
        cc1_state = "OFFLINE"
        cc1_text = "OFFLINE"
        cc1_detail = "Awaiting SPX 1DTE call chain"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="CONVEX_CALL_1DTE",
            label="1DTE Convex Calls",
            window_label="10:30 & 14:45 CST",
            href="/convex-call-1dte",
            status=cc1_state,
            status_text=cc1_text,
            detail=cc1_detail,
            fired_count=cc1_fired_cnt,
            active_count=cc1_active_cnt,
        )
    )

    # Desk 20: Gap-Up Trap (09:30 CST Overnight Gap-Up Bull-Trap Bear Call)
    gut_fired_cnt = counts_by_strat["GAP_UP_TRAP"]
    gut_active_cnt = active_by_strat["GAP_UP_TRAP"]
    if gut_fired_cnt > 0:
        gut_state: ConsolidatedDeskState = "FIRED"
        gut_text = f"FIRED ({gut_fired_cnt})" if gut_active_cnt > 0 else f"SETTLED ({gut_fired_cnt})"
        gut_detail = "09:30 Bear Call active · Cash settle 15:00 CST"
    elif gap_up_trap_live is not None:
        gut_state = _map_readiness(gap_up_trap_live.state)
        gut_text = gap_up_trap_live.state.replace("_", " ")
        gap_s = f"{gap_up_trap_live.gap_pct:+.2f}%" if gap_up_trap_live.gap_pct is not None else "n/a"
        gut_detail = f"Gap {gap_s} · CW {gap_up_trap_live.call_wall or 0:,.0f} · 10w Bear Call"
    else:
        gut_state = "OFFLINE"
        gut_text = "OFFLINE"
        gut_detail = "Awaiting SPX 0DTE morning chain"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="GAP_UP_TRAP",
            label="Gap-Up Trap",
            window_label="09:30 CST",
            href="/gap-up-trap",
            status=gut_state,
            status_text=gut_text,
            detail=gut_detail,
            fired_count=gut_fired_cnt,
            active_count=gut_active_cnt,
        )
    )

    # Desk 21: Overnight Fear-Dip 1DTE (14:50 CST >200-DMA Fear-Dip 1DTE Bull Put)
    ofd_fired_cnt = counts_by_strat["OVERNIGHT_FEAR_DIP"]
    ofd_active_cnt = active_by_strat["OVERNIGHT_FEAR_DIP"]
    if ofd_fired_cnt > 0:
        ofd_state: ConsolidatedDeskState = "FIRED"
        ofd_text = f"FIRED ({ofd_fired_cnt})" if ofd_active_cnt > 0 else f"SETTLED ({ofd_fired_cnt})"
        ofd_detail = "14:50 1DTE Bull Put active · Cash settle T+1 15:00 CST"
    elif overnight_fear_dip_live is not None:
        ofd_state = _map_readiness(overnight_fear_dip_live.state)
        ofd_text = overnight_fear_dip_live.state.replace("_", " ")
        ret_s = f"{overnight_fear_dip_live.day_ret_pct:+.2f}%" if overnight_fear_dip_live.day_ret_pct is not None else "n/a"
        ofd_detail = f"Ret {ret_s} · VIX {overnight_fear_dip_live.vix:.1f} · 1DTE 10w Bull Put"
    else:
        ofd_state = "OFFLINE"
        ofd_text = "OFFLINE"
        ofd_detail = "Awaiting SPX 1DTE closing chain"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="OVERNIGHT_FEAR_DIP",
            label="Overnight Fear-Dip 1DTE",
            window_label="14:50 CST",
            href="/overnight-fear-dip",
            status=ofd_state,
            status_text=ofd_text,
            detail=ofd_detail,
            fired_count=ofd_fired_cnt,
            active_count=ofd_active_cnt,
        )
    )

    # Desk 22: 08:30 Opening Scalp (08:32–08:59 CST PDH/PDL Asymmetric Ignition)
    obs_fired_cnt = counts_by_strat["OPENING_BELL_SCALP"]
    obs_active_cnt = active_by_strat["OPENING_BELL_SCALP"]
    if obs_fired_cnt > 0:
        obs_state: ConsolidatedDeskState = "FIRED"
        obs_text = f"OPEN ({obs_active_cnt})" if obs_active_cnt > 0 else f"CLOSED ({obs_fired_cnt})"
        obs_detail = "08:32–08:59 PDH/PDL Scalp triggered · Flat <= 08:59 CST"
    elif opening_bell_scalp_live is not None:
        obs_state = _map_readiness(opening_bell_scalp_live.state)
        obs_text = opening_bell_scalp_live.state.replace("_", " ")
        obs_detail = (
            f"VIX {opening_bell_scalp_live.vix:.1f} · KER {opening_bell_scalp_live.ker:.2f} · "
            f"{opening_bell_scalp_live.active_bracket} ({opening_bell_scalp_live.delta_tier}Δ)"
        )
    else:
        obs_state = "OFFLINE"
        obs_text = "OFFLINE"
        obs_detail = "Awaiting SPX 08:30 opening chain"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="OPENING_BELL_SCALP",
            label="08:30 Opening Scalp",
            window_label="08:32–08:50 CST",
            href="/opening-bell-scalp",
            status=obs_state,
            status_text=obs_text,
            detail=obs_detail,
            fired_count=obs_fired_cnt,
            active_count=obs_active_cnt,
        )
    )

    # Desk 23: VWAP Theta Desk (09:35 Post-IB VWAP + 13:00 Afternoon Bull Put)
    vt_fired_cnt = counts_by_strat["VWAP_THETA"]
    vt_active_cnt = active_by_strat["VWAP_THETA"]
    if vt_fired_cnt > 0:
        vt_state: ConsolidatedDeskState = "FIRED"
        vt_text = f"ACTIVE ({vt_active_cnt})" if vt_active_cnt > 0 else f"SETTLED ({vt_fired_cnt})"
        vt_detail = f"{vt_fired_cnt} tranche(s) fired · Hold to 15:00 CST Cash Settle"
    elif vwap_theta_live is not None:
        vt_state = _map_readiness(vwap_theta_live.state)
        vt_text = vwap_theta_live.state.replace("_", " ")
        vt_detail = (
            f"Spot {vwap_theta_live.spot:,.1f} vs VWAP {vwap_theta_live.vwap:,.1f} · "
            f"{vwap_theta_live.guardrail_mode} · {vwap_theta_live.delta_tier}Δ/{vwap_theta_live.width_pts}w"
        )
    else:
        vt_state = "OFFLINE"
        vt_text = "OFFLINE"
        vt_detail = "Awaiting SPX intraday VWAP & 0DTE chain"
    desks.append(
        ConsolidatedDeskStatus(
            strategy_id="VWAP_THETA",
            label="VWAP Theta Desk",
            window_label="09:35 & 13:00 CST",
            href="/vwap-theta",
            status=vt_state,
            status_text=vt_text,
            detail=vt_detail,
            fired_count=vt_fired_cnt,
            active_count=vt_active_cnt,
        )
    )

    # Order all 23 desks chronologically from 08:30 AM CST to 03:00 PM CST
    _desk_chrono_order = {
        "OPENING_BELL_SCALP": -2, # 08:32–08:50 CST (Flat <= 08:59 CST)
        "OPENING_DIP_FADE": -1, # 08:34–08:45 CST
        "GAMMA_FLIP": 0,        # 08:55–11:00 CST
        "LIVE_ALERTS": 1,       # 09:00–11:00 CST
        "NON_ME_STRANGLE": 2,   # 09:00 & 14:30 CST
        "BWB_DESK": 3,          # 09:00 / 12:00 / 13:00 CST
        "CALENDAR_DESK": 4,     # 09:00 / 11:00 / 13:00 CST
        "VERTICAL_DESK": 5,     # 09:30 / 12:00 / 13:30 CST
        "GAP_UP_TRAP": 5.5,     # 09:30 CST (Gap-Up Bull-Trap Bear Call)
        "VWAP_THETA": 5.7,      # 09:35 & 13:00 CST (Dual-Tranche VWAP Theta)
        "IRON_CONDOR": 6,       # 09:45 & 12:45 CST
        "MID_MORNING_GEX": 6.5, # 10:00 & 10:30 CST (Incubation)
        "CONVEX_CALL_1DTE": 6.8,# 10:30 & 14:45 CST ($25K+ SPX / XSP)
        "LONG_STRANGLE_ME": 7,  # 10:30 & 14:45 CST
        "CALL_CONDOR_PIN": 8,   # 11:00 / 13:00 / 14:30 CST
        "CROWDED_FLOW": 9,      # 11:30–14:15 CST
        "MIDDAY_BUTTERFLY": 10, # 12:00–12:15 CST
        "MIDDAY_DIAGONAL": 11,  # 12:00–12:15 CST
        "WALL_BREAK": 12,       # 12:30–14:30 CST
        "LAST_30_MINS": 13,     # 14:30–14:32 CST
        "OVERNIGHT_FEAR_DIP": 13.8, # 14:50 CST (Overnight 1DTE Bull Put)
        "POST_MOC": 14,         # 14:51–14:53 CST
        "LAST_5_MINS": 15,      # 14:56–14:58 CST
    }
    desks.sort(key=lambda d: _desk_chrono_order.get(d.strategy_id, 99))

    active_total = sum(1 for a in all_alerts if a.status in ("OPEN", "ACTIVE"))
    closed_total = len(all_alerts) - active_total
    realized_pnl = round(
        sum(float(a.live_pnl) for a in all_alerts if a.live_pnl is not None and a.status in ("CLOSED", "SETTLED")),
        2,
    )

    dt_cst = now_utc.astimezone(CENTRAL_TZ)
    return ConsolidatedLiveAlertsResponse(
        session_date=session_date,
        timestamp=now_utc.isoformat(),
        time_cst=dt_cst.strftime("%H:%M:%S CST"),
        ticker_filter=tf,
        spot=round(spot, 2),
        net_gex=round(net_gex, 2),
        vix=round(vix, 2),
        vix1d=round(vix1d, 2),
        is_live_feed=is_live_feed,
        desks=desks,
        alerts=all_alerts,
        summary=ConsolidatedLiveAlertsSummary(
            total_fired=len(all_alerts),
            active_count=active_total,
            closed_count=closed_total,
            realized_or_settled_pnl=realized_pnl,
            by_strategy=counts_by_strat,
        ),
    )
