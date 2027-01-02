from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import polars as pl
import pytest

from alpaca.trading.enums import OrderClass, PositionIntent
from alpaca.trading.requests import LimitOrderRequest, OptionLegRequest

from app.config import Settings
from app.db import Database
from app.execution.alpaca_client import (
    AlpacaApiError,
    AlpacaEnv,
    build_alpaca_order_payload,
    build_alpaca_order_request,
    format_occ_symbol,
    parse_occ_symbol,
    reduce_leg_ratios,
    round_cboe_tick,
    snap_xsp_strikes,
)
from app.execution.intent_builder import build_entry_intent
from app.execution.order_worker import AlpacaExecutionEngine
from app.execution.risk_gate import evaluate_pre_trade_risk
from app.models import (
    AlertEvent,
    AlpacaAccountSnapshot,
    ExecutionConfig,
    ExecutionConfigUpdate,
    ExecutionLegSpec,
    RawMarketSnapshot,
)


def _sample_spx_snapshot(session_date: str = "2026-12-30", spot: float = 7330.0) -> RawMarketSnapshot:
    strikes = [7300.0, 7310.0, 7320.0, 7325.0, 7330.0, 7335.0, 7340.0, 7350.0]
    rows: list[dict[str, Any]] = []
    for k in strikes:
        c_intr = max(0.0, spot - k)
        p_intr = max(0.0, k - spot)
        c_mid = round(c_intr + max(0.60, 8.0 - abs(spot - k) * 0.22), 2)
        p_mid = round(p_intr + max(0.60, 8.0 - abs(spot - k) * 0.22), 2)
        rows.append(
            {
                "expiration": session_date,
                "strike": k,
                "right": "C",
                "bid": round(max(0.20, c_mid - 0.15), 2),
                "ask": round(c_mid + 0.15, 2),
                "mid": c_mid,
                "delta": 0.30,
                "gamma": 0.02,
                "iv": 0.16,
                "open_interest": 1500.0,
            }
        )
        rows.append(
            {
                "expiration": session_date,
                "strike": k,
                "right": "P",
                "bid": round(max(0.20, p_mid - 0.15), 2),
                "ask": round(p_mid + 0.15, 2),
                "mid": p_mid,
                "delta": -0.30,
                "gamma": 0.02,
                "iv": 0.16,
                "open_interest": 1500.0,
            }
        )
    return RawMarketSnapshot(
        timestamp=datetime.now(timezone.utc),
        ticker="SPX",
        spot=spot,
        vix=16.2,
        vix1d=13.4,
        chain=pl.DataFrame(rows),
        source="THETADATA",
    )


def _sample_xsp_snapshot(session_date: str = "2026-12-30", spot: float = 733.0) -> RawMarketSnapshot:
    strikes = [float(k) for k in range(729, 737)]
    rows: list[dict[str, Any]] = []
    for k in strikes:
        c_mid = round(max(0.08, max(0.0, spot - k) + 0.80 - abs(spot - k) * 0.18), 2)
        p_mid = round(max(0.08, max(0.0, k - spot) + 0.80 - abs(spot - k) * 0.18), 2)
        rows.append(
            {
                "expiration": session_date,
                "strike": k,
                "right": "C",
                "bid": round(max(0.05, c_mid - 0.02), 2),
                "ask": round(c_mid + 0.02, 2),
                "mid": c_mid,
                "delta": 0.30,
                "gamma": 0.02,
                "iv": 0.16,
                "open_interest": 900.0,
            }
        )
        rows.append(
            {
                "expiration": session_date,
                "strike": k,
                "right": "P",
                "bid": round(max(0.05, p_mid - 0.02), 2),
                "ask": round(p_mid + 0.02, 2),
                "mid": p_mid,
                "delta": -0.30,
                "gamma": 0.02,
                "iv": 0.16,
                "open_interest": 900.0,
            }
        )
    return RawMarketSnapshot(
        timestamp=datetime.now(timezone.utc),
        ticker="XSP",
        spot=spot,
        vix=16.2,
        vix1d=13.4,
        chain=pl.DataFrame(rows),
        source="THETADATA",
    )


def test_occ_symbol_cboe_ticks_xsp_snap_and_mleg_payload():
    occ_spx = format_occ_symbol("SPXW", "2026-12-30", "C", 7330.0)
    assert occ_spx == "SPXW261230C07330000"
    assert parse_occ_symbol(occ_spx) == ("SPXW", "2026-12-30", "C", 7330.0)

    occ_xsp = format_occ_symbol("XSP", "2026-12-30", "P", 733.0)
    assert occ_xsp == "XSP261230P00733000"

    # Cboe ticks: SPXW mleg = $0.05 everywhere; SPXW simple >= $3.00 = $0.10; XSP < $3.00 = $0.01
    assert round_cboe_tick(4.23, "SPXW", is_mleg=True) == 4.25
    assert round_cboe_tick(4.23, "SPXW", is_mleg=False) == 4.20
    assert round_cboe_tick(1.37, "XSP", is_mleg=False) == 1.37
    assert round_cboe_tick(3.37, "XSP", is_mleg=False) == 3.35

    # XSP strike snap preserves 1-wide vertical from 10-wide SPX (7325/7335) and 2-wide fly from 20-wide SPX
    listed_xsp = [730.0, 731.0, 732.0, 733.0, 734.0, 735.0, 736.0]
    v_map = snap_xsp_strikes([7325.0, 7335.0], listed_xsp)
    assert abs(v_map[7335.0] - v_map[7325.0] - 1.0) < 1e-6

    f_map = snap_xsp_strikes([7310.0, 7330.0, 7350.0], listed_xsp)
    assert f_map == {7310.0: 731.0, 7330.0: 733.0, 7350.0: 735.0}

    # GCD reduction & signed mleg limit_price (-credit / +debit)
    g, red = reduce_leg_ratios([2, 4, 2])
    assert g == 2 and red == [1, 2, 1]

    legs = [
        ExecutionLegSpec(
            occ_symbol="SPXW261230P07310000",
            root_symbol="SPXW",
            expiration="2026-12-30",
            strike=7310.0,
            right="P",
            side="buy",
            position_intent="buy_to_open",
            ratio_qty=2,
        ),
        ExecutionLegSpec(
            occ_symbol="SPXW261230P07330000",
            root_symbol="SPXW",
            expiration="2026-12-30",
            strike=7330.0,
            right="P",
            side="sell",
            position_intent="sell_to_open",
            ratio_qty=4,
        ),
        ExecutionLegSpec(
            occ_symbol="SPXW261230P07350000",
            root_symbol="SPXW",
            expiration="2026-12-30",
            strike=7350.0,
            right="P",
            side="buy",
            position_intent="buy_to_open",
            ratio_qty=2,
        ),
    ]
    debit_payload = build_alpaca_order_payload(
        client_order_id="zdte_test_fly",
        order_class="mleg",
        order_side="DEBIT",
        qty=1,
        limit_price=2.45,
        legs=legs,
    )
    assert debit_payload["order_class"] == "mleg"
    assert debit_payload["qty"] == "2"
    assert [l["ratio_qty"] for l in debit_payload["legs"]] == ["1", "2", "1"]
    assert debit_payload["limit_price"] == "2.45"

    credit_payload = build_alpaca_order_payload(
        client_order_id="zdte_test_cred",
        order_class="mleg",
        order_side="CREDIT",
        qty=1,
        limit_price=9.80,
        legs=legs[:2],
    )
    assert credit_payload["limit_price"] == "-9.80"

    # Verify official alpaca-py typed LimitOrderRequest + OptionLegRequest instances
    sdk_req = build_alpaca_order_request(
        client_order_id="zdte_sdk_cred",
        order_class="mleg",
        order_side="CREDIT",
        qty=1,
        limit_price=9.80,
        legs=legs[:2],
    )
    assert isinstance(sdk_req, LimitOrderRequest)
    assert sdk_req.order_class == OrderClass.MLEG
    assert sdk_req.symbol is None
    assert sdk_req.limit_price == -9.80
    assert sdk_req.legs is not None and len(sdk_req.legs) == 2
    assert isinstance(sdk_req.legs[0], OptionLegRequest)
    assert sdk_req.legs[0].position_intent == PositionIntent.BUY_TO_OPEN


@pytest.mark.asyncio
async def test_shadow_butterfly_entry_strike_collision_and_cash_settlement(tmp_path: Path):
    from zoneinfo import ZoneInfo

    today_iso = datetime.now(ZoneInfo("America/Chicago")).strftime("%Y-%m-%d")
    db = Database(tmp_path / "exec_shadow.db")
    await db.init()
    try:
        spx_snap = _sample_spx_snapshot(today_iso, 7330.0)
        xsp_snap = _sample_xsp_snapshot(today_iso, 733.0)
        engine = AlpacaExecutionEngine(
            settings=Settings(),
            db=db,
            get_latest_snapshot=lambda sym: spx_snap if sym == "SPX" else None,
            fetch_xsp_snapshot=lambda: _async_return(xsp_snap),
            alpaca_client=_FakeAlpacaClient(),  # type: ignore[arg-type]
        )
        await engine.start()
        await engine.update_config(
            ExecutionConfigUpdate(
                mode="SHADOW",
                max_risk_per_trade_usd=1500.0,
                max_daily_loss_usd=1200.0,
            )
        )

        # 1. Fire Midday Butterfly (4-leg Short Iron Butterfly: +7310P / -7330P / -7330C / +7350C)
        fly_ev = AlertEvent(
            timestamp=f"{today_iso}T18:00:05Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="IRON_BUTTERFLY",
            title="Midday Butterfly: Buy 7310P / Sell 7330P+C / Buy 7350C",
            message="Short Iron Butterfly @ $11.20 Credit",
            details={
                "source_tag": "MIDDAY_BUTTERFLY",
                "session_date": today_iso,
                "primary_20w": "Buy 7310P / Sell 7330P+C / Buy 7350C",
            },
        )
        intent1 = await engine.on_alert_event(fly_ev)
        assert intent1 is not None and intent1.verdict == "PASSED"
        st = await engine.get_status()
        assert len(st.open_structures) == 1
        assert len(st.open_structures[0].legs) == 4

        # 2. Fire Vertical Desk touching 7310P on the OPPOSITE side (SELL 7310P / BUY 7300P) -> must block!
        colliding_vert = AlertEvent(
            timestamp=f"{today_iso}T19:30:05Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="BULL_PUT_SPREAD",
            title="V4 Bull Put 7310/7300P",
            message="Sell 7310P / Buy 7300P",
            details={
                "source_tag": "VERTICAL_DESK",
                "session_date": today_iso,
                "tranche": "V4_1330_PUT_CREDIT",
                "option_type": "PUT",
                "order_side": "CREDIT",
                "short_strike": 7310.0,
                "long_strike": 7300.0,
            },
        )
        intent2 = await engine.on_alert_event(colliding_vert)
        assert intent2 is not None
        assert intent2.verdict == "BLOCKED_STRIKE_COLLISION"

        # 3. Switch WALL_BREAK to XSP (1/10th) and fire non-overlapping 7335/7350C debit spread
        from app.models import ExecutionDeskRule

        await engine.update_config(
            ExecutionConfigUpdate(
                desk_overrides={
                    "WALL_BREAK": ExecutionDeskRule(
                        source_tag="WALL_BREAK",
                        label="Wall-Break",
                        enabled=True,
                        qty=2,
                        instrument_override="XSP",
                    )
                }
            )
        )
        wb_ev = AlertEvent(
            timestamp=f"{today_iso}T19:45:00Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="BULL_CALL_DEBIT",
            title="Wall-Break Bull Call 7335/7350C",
            message="Buy 7335/7350C",
            details={
                "source_tag": "WALL_BREAK",
                "session_date": today_iso,
                "primary_ticket": "Buy 7335/7350C",
                "direction": "CALL",
            },
        )
        intent3 = await engine.on_alert_event(wb_ev)
        assert intent3 is not None and intent3.verdict == "PASSED"
        assert intent3.instrument == "XSP"
        assert intent3.qty == 2
        assert all(lg.root_symbol == "XSP" for lg in intent3.legs)

        # 4. Cash-settle both open structures at 15:00 CST pin spot = 7330.0
        settled = await engine.finalize_cash_settlement_for_date(today_iso, 7330.0)
        assert settled == 2
        st_after = await engine.get_status()
        assert len(st_after.open_structures) == 0
        assert st_after.today_realized_pnl_usd != 0.0

        await engine.stop()
    finally:
        await db.close()


class _FakeAlpacaClient:
    """In-memory fake Alpaca Trading v2 client for testing Smart Mid-Walk, Approvals, Stops & Flatten."""

    def __init__(self, *, reject_replace_422: bool = False) -> None:
        self.submitted: list[dict[str, Any]] = []
        self.submitted_sdk_requests: list[LimitOrderRequest] = []
        self.replaced: list[tuple[str, str]] = []
        self.cancelled: list[str] = []
        self.flattened = False
        self.reject_replace_422 = reject_replace_422
        self._orders: dict[str, dict[str, Any]] = {}

    def is_configured(self, env: AlpacaEnv) -> bool:
        return env == "PAPER"

    def ws_connected(self, env: AlpacaEnv) -> bool:
        return env == "PAPER"

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def list_open_orders(self, env: AlpacaEnv) -> list[dict[str, Any]]:
        return [o for o in self._orders.values() if o["status"] == "NEW"]

    async def list_positions(self, env: AlpacaEnv) -> list[dict[str, Any]]:
        return []

    async def get_account_snapshot(
        self,
        env: AlpacaEnv,
        *,
        known_open_occ_symbols: Optional[set[str]] = None,
    ) -> AlpacaAccountSnapshot:
        return AlpacaAccountSnapshot(
            env=env,
            configured=True,
            connected=True,
            account_number="PA123456",
            status="ACTIVE",
            equity=5200.0,
            cash=5200.0,
            buying_power=5200.0,
            options_buying_power=5200.0,
            options_approved_level=3,
            ws_connected=True,
        )

    async def get_listed_contracts_map(
        self,
        env: Optional[AlpacaEnv],
        root_symbol: str,
        expiration_iso: str,
    ) -> dict[tuple[str, float], str]:
        return {}

    async def submit_order(
        self,
        env: AlpacaEnv,
        order_or_payload: LimitOrderRequest | dict[str, Any],
    ) -> dict[str, Any]:
        assert isinstance(order_or_payload, LimitOrderRequest), "Expected typed alpaca-py LimitOrderRequest"
        self.submitted_sdk_requests.append(order_or_payload)
        aid = f"alp_{len(self.submitted) + 1}"
        cid = str(order_or_payload.client_order_id or "")
        lim_str = f"{float(order_or_payload.limit_price):.2f}"
        payload_view = {"client_order_id": cid, "limit_price": lim_str}
        self.submitted.append(payload_view)
        # If this is a 422 fallback resubmit (#2), fill immediately on resubmit
        is_resub_fill = self.reject_replace_422 and len(self.submitted) >= 2
        rec = {
            "id": aid,
            "client_order_id": cid,
            "status": "FILLED" if is_resub_fill else "NEW",
            "limit_price": lim_str,
            "filled_qty": "1" if is_resub_fill else "0",
            "filled_avg_price": str(abs(float(lim_str))) if is_resub_fill else None,
        }
        self._orders[aid] = rec
        return dict(rec)

    async def replace_order_limit(
        self,
        env: AlpacaEnv,
        alpaca_order_id: str,
        *,
        new_signed_limit_price: str,
        qty: Optional[int] = None,
        client_order_id: Optional[str] = None,
    ) -> dict[str, Any]:
        if self.reject_replace_422:
            raise AlpacaApiError(422, "MLEG order cannot be replaced in current state")
        self.replaced.append((alpaca_order_id, new_signed_limit_price))
        # Simulate fill on first walk step!
        rec = self._orders[alpaca_order_id]
        rec["status"] = "FILLED"
        rec["limit_price"] = new_signed_limit_price
        rec["filled_qty"] = "1"
        rec["filled_avg_price"] = str(abs(float(new_signed_limit_price)))
        return dict(rec)

    async def get_order(self, env: AlpacaEnv, alpaca_order_id: str) -> dict[str, Any]:
        return dict(self._orders[alpaca_order_id])

    async def cancel_order(self, env: AlpacaEnv, alpaca_order_id: str) -> None:
        self.cancelled.append(alpaca_order_id)
        if alpaca_order_id in self._orders:
            self._orders[alpaca_order_id]["status"] = "CANCELED"

    async def cancel_all_orders(self, env: AlpacaEnv) -> list[dict[str, Any]]:
        return [{"id": k} for k in self._orders]

    async def close_all_positions(self, env: AlpacaEnv, *, cancel_orders: bool = True) -> list[dict[str, Any]]:
        self.flattened = True
        return [{"symbol": "SPXW261230C07330000"}]


async def _async_return(val: Any) -> Any:
    return val


@pytest.mark.asyncio
async def test_paper_approval_reprice_smart_walk_stop_exit_and_flatten(tmp_path: Path):
    import asyncio

    db = Database(tmp_path / "exec_paper.db")
    await db.init()
    try:
        spx_snap = _sample_spx_snapshot("2026-12-30", 7330.0)
        fake_alpaca = _FakeAlpacaClient()
        pushes: list[tuple[str, str]] = []

        async def _capture_push(title: str, body: str, data: dict[str, Any]) -> None:
            pushes.append((title, body))

        engine = AlpacaExecutionEngine(
            settings=Settings(),
            db=db,
            get_latest_snapshot=lambda sym: spx_snap if sym == "SPX" else None,
            push_notify=_capture_push,
            alpaca_client=fake_alpaca,  # type: ignore[arg-type]
        )
        await engine.start()
        await engine.update_config(
            ExecutionConfigUpdate(
                mode="PAPER",
                require_approval=True,
                walk_step_seconds=1.0,
                walk_ttl_seconds=4.0,
                enabled_desks=["VWAP_THETA"],
            )
        )

        # 1. Fire VWAP Theta Bull Put Credit Spread -> queues in PENDING_APPROVAL
        vt_entry = AlertEvent(
            timestamp="2026-12-30T15:35:05Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="BULL_PUT_SPREAD",
            title="VWAP Theta (09:35): Sell SPX 7320P / Buy 7310P (10w) @ $1.85 COB",
            message="Sell 1 SPX 7320P / Buy 1 7310P",
            details={
                "source_tag": "VWAP_THETA",
                "session_date": "2026-12-30",
                "tranche": "T1_0935",
                "side": "BULL_PUT",
                "short_strike": 7320.0,
                "long_strike": 7310.0,
            },
        )
        pend = await engine.on_alert_event(vt_entry)
        assert pend is not None and pend.verdict == "PENDING_APPROVAL"
        assert len(fake_alpaca.submitted) == 0

        # 2. Approve 1-click ticket -> re-prices live, submits negative credit mleg, walks 1 tick & fills!
        approved = await engine.approve_intent(pend.intent_id)
        assert approved.verdict == "APPROVED"
        assert len(fake_alpaca.submitted) == 1
        assert float(fake_alpaca.submitted[0]["limit_price"]) < 0.0  # CREDIT mleg is negative!

        # Wait ~2.3s for walk step #1 to call replace_order_limit & detect FILLED
        await asyncio.sleep(2.3)
        assert len(fake_alpaca.replaced) >= 1
        st = await engine.get_status()
        assert len(st.open_structures) == 1

        # 3. Fire EXIT_STOP_LOSS (Thesis-Death Stop) -> bypasses approval & submits urgent DEBIT close!
        vt_stop = AlertEvent(
            timestamp="2026-12-30T16:10:00Z",
            ticker="SPX",
            event_type="EXIT_STOP_LOSS",
            strategy="BULL_PUT_SPREAD",
            title="VWAP Theta STOP (THESIS-DEATH): Close Bull Put 7320/7310P",
            message="Buy-to-Close 7320P / Sell-to-Close 7310P",
            details={
                "source_tag": "VWAP_THETA",
                "session_date": "2026-12-30",
                "tranche": "T1_0935",
                "exit_reason": "Neg-GEX Thesis-Death Stop",
            },
        )
        close_it = await engine.on_alert_event(vt_stop)
        assert close_it is not None and close_it.action == "CLOSE"
        assert close_it.urgent_marketable is True
        assert len(fake_alpaca.submitted) == 2
        assert float(fake_alpaca.submitted[1]["limit_price"]) > 0.0  # Closing a CREDIT spread pays positive DEBIT!

        # 4. Emergency Flatten All -> disarms mode to OFF and calls close_all_positions
        flat = await engine.flatten_all()
        assert flat.mode_after == "OFF"
        assert fake_alpaca.flattened is True
        assert any("APPROVAL NEEDED" in t for t, _ in pushes)
        assert any("ORDER SUBMITTED (PAPER)" in t for t, _ in pushes)
        assert any("ORDER FILLED (PAPER)" in t for t, _ in pushes)

        # Verify Gmail receipt message builder formats [ALPACA PAPER] subjects & HTML cleanly
        from app.alerts import AlertDispatcher

        disp = AlertDispatcher(
            Settings(gmail_smtp_user="desk@example.com", gmail_app_password="abcd efgh ijkl mnop"),
            db,
        )
        mail_msg = disp._build_execution_gmail_message(
            "ORDER SUBMITTED (PAPER) • MIDDAY_BUTTERFLY",
            "OPEN 1x SPXW (CREDIT) accepted @ $11.20 Limit",
            {"env": "PAPER", "event": "ORDER_SUBMITTED", "alpaca_order_id": "alp_1"},
        )
        assert "[ALPACA PAPER]" in str(mail_msg["Subject"])

        await engine.stop()
    finally:
        await db.close()


def test_closing_order_never_blocked_by_daily_loss_breaker():
    assert ExecutionConfig().max_risk_per_trade_usd == 1600.0
    spx_snap = _sample_spx_snapshot("2026-12-30", 7330.0)
    cfg = ExecutionConfig(mode="SHADOW", max_daily_loss_usd=500.0)
    ev = AlertEvent(
        timestamp="2026-12-30T15:10:00Z",
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="LONG_CALL",
        title="Long OTM: LONG CALL SPX 7340C @ $2.80 Ask",
        message="BUY 1 SPX 7340C",
        details={
            "source_tag": "LONG_OTM",
            "session_date": "2026-12-30",
            "setup_type": "WALL_BREAK",
            "direction": "LONG_CALL",
            "strike": 7340.0,
        },
    )
    open_intent = build_entry_intent(
        ev,
        cfg,
        instrument="SPXW",
        qty=1,
        spx_snapshot=spx_snap,
        xsp_snapshot=None,
        listed_contracts={},
        require_approval=False,
    )
    assert open_intent is not None

    # Entry is blocked when daily loss is -$650 (worse than -$500 stop)
    v_open = evaluate_pre_trade_risk(
        open_intent,
        cfg,
        desk_enabled=True,
        existing_open_intent_ids=set(),
        open_structures=[],
        today_total_pnl_usd=-650.0,
        daily_halt_tripped=True,
    )
    assert not v_open.passed and v_open.code == "BLOCKED_DAILY_LOSS_BREAKER"

    # Close intent MUST still pass even when daily halt is tripped!
    close_intent = open_intent.model_copy(update={"action": "CLOSE"})
    v_close = evaluate_pre_trade_risk(
        close_intent,
        cfg,
        desk_enabled=False,
        existing_open_intent_ids=set(),
        open_structures=[],
        today_total_pnl_usd=-650.0,
        daily_halt_tripped=True,
    )
    assert v_close.passed


def test_execution_fastapi_endpoints(tmp_path: Path):
    from fastapi.testclient import TestClient
    from app.main import create_app

    app = create_app(
        Settings(
            database_path=str(tmp_path / "test_exec_api.db"),
            mock_mode=True,
            skip_startup_ks_seed=True,
            api_auth_key="",
            require_api_auth=False,
            gmail_smtp_user="",
            gmail_app_password="",
            alpaca_paper_api_key="",
            alpaca_paper_secret_key="",
            alpaca_5k_paper_api_key="",
            alpaca_5k_paper_secret_key="",
            alpaca_3k_paper_api_key="",
            alpaca_3k_paper_secret_key="",
            alpaca_live_api_key="",
            alpaca_live_secret_key="",
            alpaca_5k_live_api_key="",
            alpaca_5k_live_secret_key="",
            alpaca_3k_live_api_key="",
            alpaca_3k_live_secret_key="",
        )
    )
    with TestClient(app) as client:
        st_res = client.get("/api/execution/status")
        assert st_res.status_code == 200, st_res.text
        body = st_res.json()
        assert body["config"]["mode"] in ("OFF", "SHADOW", "PAPER", "LIVE")
        assert len(body["available_desks"]) >= 10

        cfg_res = client.put(
            "/api/execution/config",
            json={"mode": "SHADOW", "preset": "THREE_K_CHALLENGE", "default_instrument": "XSP"},
        )
        assert cfg_res.status_code == 200, cfg_res.text
        assert cfg_res.json()["mode"] == "SHADOW"
        assert cfg_res.json()["default_instrument"] == "XSP"
        assert "GAMMA_FLIP" in cfg_res.json()["enabled_desks"]

        flat_res = client.post("/api/execution/flatten-all")
        assert flat_res.status_code == 200, flat_res.text
        assert flat_res.json()["mode_after"] == "OFF"


@pytest.mark.asyncio
async def test_mleg_422_replace_cancel_and_resubmit_fallback(tmp_path: Path):
    import asyncio

    db = Database(tmp_path / "exec_422.db")
    await db.init()
    try:
        spx_snap = _sample_spx_snapshot("2026-12-30", 7330.0)
        fake_alpaca = _FakeAlpacaClient(reject_replace_422=True)
        engine = AlpacaExecutionEngine(
            settings=Settings(),
            db=db,
            get_latest_snapshot=lambda sym: spx_snap if sym == "SPX" else None,
            alpaca_client=fake_alpaca,  # type: ignore[arg-type]
        )
        await engine.start()
        await engine.update_config(
            ExecutionConfigUpdate(
                mode="PAPER",
                require_approval=False,
                walk_step_seconds=1.0,
                walk_ttl_seconds=4.0,
                enabled_desks=["VWAP_THETA"],
            )
        )
        vt_entry = AlertEvent(
            timestamp="2026-12-30T15:35:05Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="BULL_PUT_SPREAD",
            title="VWAP Theta (09:35): Sell SPX 7320P / Buy 7310P",
            message="Sell 7320P / Buy 7310P",
            details={
                "source_tag": "VWAP_THETA",
                "session_date": "2026-12-30",
                "tranche": "T1_0935",
                "side": "BULL_PUT",
                "short_strike": 7320.0,
                "long_strike": 7310.0,
            },
        )
        await engine.on_alert_event(vt_entry)
        assert len(fake_alpaca.submitted_sdk_requests) == 1

        # Wait ~2.3s for walk step #1 -> replace 422 -> cancel_order("alp_1") -> submit_order("alp_2") @ walked tick -> FILLED
        await asyncio.sleep(2.3)
        assert "alp_1" in fake_alpaca.cancelled
        assert len(fake_alpaca.submitted_sdk_requests) == 2
        # Walked credit limit price is 1 tick closer to natural (less negative magnitude)
        px0 = abs(float(fake_alpaca.submitted_sdk_requests[0].limit_price or 0.0))
        px1 = abs(float(fake_alpaca.submitted_sdk_requests[1].limit_price or 0.0))
        assert px1 < px0
        st = await engine.get_status()
        assert len(st.open_structures) == 1
        await engine.stop()
    finally:
        await db.close()


class _RaceFillAlpacaClient(_FakeAlpacaClient):
    """Simulates TradingStream WebSocket FILL arriving *before* REST submit_order returns ACCEPTED."""

    def __init__(self, *, fill_on_entry: bool = True, never_fill_close: bool = False) -> None:
        super().__init__()
        self.engine_ref: Optional[AlpacaExecutionEngine] = None
        self.fill_on_entry = fill_on_entry
        self.never_fill_close = never_fill_close

    async def submit_order(
        self,
        env: AlpacaEnv,
        order_or_payload: LimitOrderRequest | dict[str, Any],
    ) -> dict[str, Any]:
        assert isinstance(order_or_payload, LimitOrderRequest)
        self.submitted_sdk_requests.append(order_or_payload)
        aid = f"alp_{len(self.submitted) + 1}"
        cid = str(order_or_payload.client_order_id or "")
        lim_str = f"{float(order_or_payload.limit_price):.2f}"
        self.submitted.append({"client_order_id": cid, "limit_price": lim_str})
        is_resting_tp = "_tp" in cid.lower()
        is_open = "_o" in cid.lower()

        if is_open and self.fill_on_entry and self.engine_ref is not None:
            fill_rec = {
                "id": aid,
                "client_order_id": cid,
                "status": "FILLED",
                "limit_price": lim_str,
                "filled_qty": "1",
                "filled_avg_price": str(abs(float(lim_str))),
            }
            self._orders[aid] = dict(fill_rec)
            # Fire WebSocket fill BEFORE submit_order returns stale "ACCEPTED"!
            await self.engine_ref.handle_alpaca_trade_update(env, {"event": "fill", "order": dict(fill_rec)})
            return {
                "id": aid,
                "client_order_id": cid,
                "status": "ACCEPTED",
                "limit_price": lim_str,
                "filled_qty": "0",
                "filled_avg_price": None,
            }

        rec = {
            "id": aid,
            "client_order_id": cid,
            "status": "NEW" if (is_resting_tp or self.never_fill_close) else "NEW",
            "limit_price": lim_str,
            "filled_qty": "0",
            "filled_avg_price": None,
        }
        self._orders[aid] = dict(rec)
        return dict(rec)

    async def replace_order_limit(
        self,
        env: AlpacaEnv,
        alpaca_order_id: str,
        *,
        new_signed_limit_price: str,
        qty: Optional[int] = None,
        client_order_id: Optional[str] = None,
    ) -> dict[str, Any]:
        if self.never_fill_close:
            rec = self._orders[alpaca_order_id]
            rec["limit_price"] = new_signed_limit_price
            self.replaced.append((alpaca_order_id, new_signed_limit_price))
            return dict(rec)
        return await super().replace_order_limit(
            env,
            alpaca_order_id,
            new_signed_limit_price=new_signed_limit_price,
            qty=qty,
            client_order_id=client_order_id,
        )


@pytest.mark.asyncio
async def test_fast_ws_fill_race_resting_tp_be_armed_ignore_and_be_lock_cancel(tmp_path: Path):
    """Proves Bug #1 (WSS vs REST race never duplicates structures), Bug #2 (BE_ARMED ignored),
    and Gap #6a (Resting +200% TP placed automatically on PRIMARY_1030 and cancelled before BE_LOCK close).
    """
    import asyncio

    db = Database(tmp_path / "exec_race_tp.db")
    await db.init()
    try:
        spx_snap = _sample_spx_snapshot("2026-11-30", 7330.0)
        race_client = _RaceFillAlpacaClient(fill_on_entry=True)
        engine = AlpacaExecutionEngine(
            settings=Settings(mock_mode=True),
            db=db,
            account_lane="5K",
            get_latest_snapshot=lambda sym: spx_snap if sym == "SPX" else None,
            alpaca_client=race_client,  # type: ignore[arg-type]
        )
        race_client.engine_ref = engine
        await engine.start()
        await engine.update_config(
            ExecutionConfigUpdate(
                mode="PAPER",
                require_approval=False,
                resting_tp_enabled=True,
                walk_step_seconds=1.0,
                walk_ttl_seconds=4.0,
            )
        )

        # 1. Fire LONG_STRANGLE_ME PRIMARY_1030 -> WSS fill beats REST ACCEPTED return!
        ls_open = AlertEvent(
            timestamp="2026-11-30T16:30:05Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="LONG_STRANGLE",
            title="LONG STRANGLE (MONTH-END · PRIMARY 10:30) • BUY 7350C + 7310P",
            message="BUY 1 SPX 7350C + BUY 1 SPX 7310P",
            details={
                "source_tag": "LONG_STRANGLE_ME",
                "session_date": "2026-11-30",
                "tranche": "PRIMARY_1030",
                "call_strike": 7350.0,
                "put_strike": 7310.0,
            },
        )
        await engine.on_alert_event(ls_open)
        st = await engine.get_status()
        # Strictly 1 structure (never 2!) with exact PRIMARY_1030 tranche_key and resting +200% TP linked!
        assert len(st.open_structures) == 1
        open_st = st.open_structures[0]
        assert open_st.tranche_key == "PRIMARY_1030"
        assert open_st.resting_tp_order_id is not None
        assert open_st.resting_tp_alpaca_id == "alp_2"
        assert open_st.resting_tp_price is not None
        assert abs(open_st.resting_tp_price - round_cboe_tick(open_st.entry_price * 3.0, "SPXW", is_mleg=True)) < 0.06

        # 2. Fire advisory BE_ARMED (+75% MFE) -> MUST be ignored so position stays OPEN!
        be_armed = AlertEvent(
            timestamp="2026-11-30T17:45:00Z",
            ticker="SPX",
            event_type="EXIT_TAKE_PROFIT",
            strategy="LONG_STRANGLE",
            title="LONG STRANGLE (PRIMARY 10:30) • BE RATCHET ARMED (+75% MFE)",
            message="Keep resting +200% TP and set +10% floor",
            details={
                "source_tag": "LONG_STRANGLE_ME",
                "alert_kind": "BE_ARMED",
                "session_date": "2026-11-30",
                "tranche": "PRIMARY_1030",
                "status": "OPEN",
            },
        )
        ignored = await engine.on_alert_event(be_armed)
        assert ignored is None
        st_still_open = await engine.get_status()
        assert len(st_still_open.open_structures) == 1

        # 3. Fire BE_LOCK (+10% floor hit) -> MUST cancel resting TP ("alp_2") BEFORE submitting urgent close ("alp_3")!
        be_lock = AlertEvent(
            timestamp="2026-11-30T18:10:00Z",
            ticker="SPX",
            event_type="EXIT_TAKE_PROFIT",
            strategy="LONG_STRANGLE",
            title="LONG STRANGLE (PRIMARY 10:30) • BE LOCK EXIT (+10% Floor Hit)",
            message="Close both legs",
            details={
                "source_tag": "LONG_STRANGLE_ME",
                "alert_kind": "BE_LOCK",
                "session_date": "2026-11-30",
                "tranche": "PRIMARY_1030",
                "status": "BE_LOCK",
            },
        )
        close_res = await engine.on_alert_event(be_lock)
        assert close_res is not None and close_res.action == "CLOSE"
        assert "alp_2" in race_client.cancelled
        await asyncio.sleep(1.5)
        st_closed = await engine.get_status()
        assert len(st_closed.open_structures) == 0
        await engine.stop()
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_dual_lane_manager_tranche_parity_and_60pct_deployed_cap(tmp_path: Path):
    """Proves simultaneous 5K + 3K parallel routing, V1 / 3K-10:30 exclusions, and 60% Challenge Ledger cap."""
    from app.execution.order_worker import AlpacaMultiAccountManager

    db = Database(tmp_path / "exec_dual_lanes.db")
    await db.init()
    try:
        spx_snap = _sample_spx_snapshot("2026-11-30", 7330.0)
        mgr = AlpacaMultiAccountManager(
            settings=Settings(mock_mode=True),
            db=db,
            get_latest_snapshot=lambda sym: spx_snap if sym == "SPX" else None,
            alpaca_clients={
                "5K": _FakeAlpacaClient(),  # type: ignore[dict-item]
                "3K": _FakeAlpacaClient(),  # type: ignore[dict-item]
            },
        )
        await mgr.start()
        await mgr.update_config(ExecutionConfigUpdate(mode="SHADOW"), "5K")
        await mgr.update_config(ExecutionConfigUpdate(mode="SHADOW"), "3K")

        # 1. VERTICAL_DESK V1 (09:30 Call Debit) -> excluded from BOTH 5K and 3K Challenge presets!
        v1_ev = AlertEvent(
            timestamp="2026-11-30T15:30:05Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="BULL_CALL_DEBIT",
            title="VERTICAL DESK · V1 · 09:30 Bull Call Debit (Buy 7330C / Sell 7340C)",
            message="Buy 7330C / Sell 7340C",
            details={
                "source_tag": "VERTICAL_DESK",
                "session_date": "2026-11-30",
                "tranche": "V1_0930_CALL_DEBIT",
                "option_type": "CALL",
                "order_side": "DEBIT",
                "long_strike": 7330.0,
                "short_strike": 7340.0,
            },
        )
        r_v1 = await mgr.on_alert_event(v1_ev)
        assert r_v1["5K"] is None and r_v1["3K"] is None

        # 2. LONG_STRANGLE_ME PRIMARY_1030 -> executes on 5K, excluded on 3K!
        ls_1030 = AlertEvent(
            timestamp="2026-11-30T16:30:05Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="LONG_STRANGLE",
            title="LONG STRANGLE (MONTH-END · PRIMARY 10:30) • BUY 7350C + 7310P",
            message="BUY 7350C + 7310P",
            details={
                "source_tag": "LONG_STRANGLE_ME",
                "session_date": "2026-11-30",
                "tranche": "PRIMARY_1030",
                "call_strike": 7350.0,
                "put_strike": 7310.0,
            },
        )
        r_ls = await mgr.on_alert_event(ls_1030)
        assert r_ls["5K"] is not None and r_ls["5K"].verdict == "PASSED"
        assert r_ls["3K"] is None

        # 3. MIDDAY_BUTTERFLY -> executes on BOTH 5K and 3K simultaneously!
        fly_ev = AlertEvent(
            timestamp="2026-11-30T18:00:05Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="IRON_BUTTERFLY",
            title="Midday Butterfly: Buy 7310P / Sell 7330P+C / Buy 7350C",
            message="Short Iron Butterfly",
            details={
                "source_tag": "MIDDAY_BUTTERFLY",
                "session_date": "2026-11-30",
                "primary_20w": "Buy 7310P / Sell 7330P+C / Buy 7350C",
            },
        )
        r_fly = await mgr.on_alert_event(fly_ev)
        assert r_fly["5K"] is not None and r_fly["3K"] is not None
        # Note: on 5K, 7350C + 7310P are BOTH LONG in ls_1030 and BOTH LONG wings in fly_ev (same side = no opposite collision!),
        # so both pass unless deployed cap ($3,000 on 5K, $1,800 on 3K) is exceeded.
        multi_st = await mgr.get_multi_status()
        assert multi_st.lanes["3K"].max_deployed_cap_usd == 1800.0
        assert multi_st.lanes["5K"].max_deployed_cap_usd == 3000.0
        assert len(multi_st.lanes["3K"].open_structures) == 1

        # 4. Attempt a 2nd ~$1,150 trade on 3K (< $1,550 per-trade cap, but butterfly + new > $1,800 60% deployed cap) -> BLOCKED_MAX_DEPLOYED_CAPITAL!
        v4_ev = AlertEvent(
            timestamp="2026-11-30T19:30:05Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="BULL_PUT_SPREAD",
            title="VERTICAL DESK · V4 Put Credit (Sell 7325P / Buy 7310P)",
            message="Sell 7325P / Buy 7310P",
            details={
                "source_tag": "VERTICAL_DESK",
                "session_date": "2026-11-30",
                "tranche": "V4_1330_PUT_CREDIT",
                "option_type": "PUT",
                "order_side": "CREDIT",
                "short_strike": 7325.0,
                "long_strike": 7310.0,
            },
        )
        r_v4 = await mgr.on_alert_event(v4_ev)
        assert r_v4["3K"] is not None
        assert r_v4["3K"].verdict == "BLOCKED_MAX_DEPLOYED_CAPITAL"

        await mgr.stop()
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_stale_opra_gate_3_round_exit_retry_and_midnight_breaker_reset(tmp_path: Path):
    """Proves 15s OPRA quote staleness block, 3-round urgent exit retry escalation, and midnight circuit-breaker reset."""
    import asyncio
    from dataclasses import replace

    db = Database(tmp_path / "exec_resilience.db")
    await db.init()
    try:
        # 1. Stale OPRA snapshot (> 15s old when mock_mode=False) blocks entry with BLOCKED_STALE_OPRA_QUOTES
        stale_snap = replace(
            _sample_spx_snapshot("2026-12-30", 7330.0),
            timestamp=datetime(2026, 12, 30, 18, 0, 0, tzinfo=timezone.utc),
        )
        no_fill_close_client = _RaceFillAlpacaClient(fill_on_entry=True, never_fill_close=True)
        pushes: list[tuple[str, str]] = []

        async def _cap_push(t: str, b: str, d: dict[str, Any]) -> None:
            pushes.append((t, b))

        live_engine = AlpacaExecutionEngine(
            settings=Settings(mock_mode=False),
            db=db,
            account_lane="5K",
            get_latest_snapshot=lambda sym: stale_snap if sym == "SPX" else None,
            push_notify=_cap_push,
            alpaca_client=no_fill_close_client,  # type: ignore[arg-type]
        )
        no_fill_close_client.engine_ref = live_engine
        await live_engine.start()
        await live_engine.update_config(
            ExecutionConfigUpdate(
                mode="PAPER",
                enabled_desks=["VWAP_THETA"],
                walk_step_seconds=1.0,
                walk_ttl_seconds=4.0,
                urgent_exit_max_retries=1,
            )
        )

        vt_entry = AlertEvent(
            timestamp="2026-12-30T15:35:05Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="BULL_PUT_SPREAD",
            title="VWAP Theta: Sell 7320P / Buy 7310P",
            message="Sell 7320P / Buy 7310P",
            details={
                "source_tag": "VWAP_THETA",
                "session_date": "2026-12-30",
                "tranche": "T1_0935",
                "side": "BULL_PUT",
                "short_strike": 7320.0,
                "long_strike": 7310.0,
            },
        )
        stale_res = await live_engine.on_alert_event(vt_entry)
        assert stale_res is not None and stale_res.verdict == "BLOCKED_STALE_OPRA_QUOTES"

        # 2. Refresh snapshot to right now -> entry passes & fills; then fire urgent STOP_LOSS that never fills -> escalates to Retry Round 1 (`r1c`)!
        fresh_snap = replace(stale_snap, timestamp=datetime.now(timezone.utc))
        live_engine._get_latest_snapshot = lambda sym: fresh_snap if sym == "SPX" else None  # type: ignore[method-assign]
        vt_entry2 = vt_entry.model_copy(
            update={"details": {**vt_entry.details, "tranche": "T2_1300"}}
        )
        open_res = await live_engine.on_alert_event(vt_entry2)
        assert open_res is not None and open_res.verdict == "PASSED"

        vt_stop = AlertEvent(
            timestamp="2026-12-30T16:10:00Z",
            ticker="SPX",
            event_type="EXIT_STOP_LOSS",
            strategy="BULL_PUT_SPREAD",
            title="VWAP Theta STOP",
            message="Close 7320/7310P",
            details={
                "source_tag": "VWAP_THETA",
                "session_date": "2026-12-30",
                "tranche": "T2_1300",
                "exit_reason": "Thesis-Death Stop",
            },
        )
        await live_engine.on_alert_event(vt_stop)
        # Wait ~4.8s for Round 0 (4s TTL) -> escalates to Retry Round 1 (`_r1c`)!
        await asyncio.sleep(4.8)
        cids = [x["client_order_id"] for x in no_fill_close_client.submitted]
        assert any("_r1c" in cid for cid in cids), f"Expected escalated retry order in {cids}"

        # 3. Simulate yesterday's circuit breaker tripped -> verify get_status() auto-clears it on date rollover!
        live_engine._daily_halt_tripped = True
        live_engine._daily_halt_date = "2020-01-01"
        live_engine._daily_halt_reason = "Old day halt"
        st_today = await live_engine.get_status()
        assert st_today.daily_halt_tripped is False
        assert st_today.daily_halt_reason is None

        await live_engine.stop()
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_phase0_cross_tranche_exit_isolation(tmp_path: Path):
    """V1 exit must never close V4; PRIMARY_1030 exit must never close BONUS_1445; unknown explicit tranche must not close another."""
    from app.execution.order_worker import AlpacaMultiAccountManager

    db = Database(tmp_path / "exec_tranche_iso.db")
    await db.init()
    try:
        spx_snap = _sample_spx_snapshot("2026-11-30", 7330.0)
        mgr = AlpacaMultiAccountManager(
            settings=Settings(mock_mode=True),
            db=db,
            get_latest_snapshot=lambda sym: spx_snap if sym == "SPX" else None,
            alpaca_clients={
                "5K": _FakeAlpacaClient(),  # type: ignore[dict-item]
                "3K": _FakeAlpacaClient(),  # type: ignore[dict-item]
            },
        )
        await mgr.start()
        await mgr.update_config(ExecutionConfigUpdate(mode="SHADOW"), "5K")
        await mgr.update_config(ExecutionConfigUpdate(mode="SHADOW"), "3K")

        # Open V4 on 5K
        v4_open = AlertEvent(
            timestamp="2026-11-30T19:30:05Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="BULL_PUT_SPREAD",
            title="VERTICAL DESK · V4 Put Credit (Sell 7320P / Buy 7310P)",
            message="Sell 7320P / Buy 7310P",
            details={
                "source_tag": "VERTICAL_DESK",
                "session_date": "2026-11-30",
                "tranche": "V4_1330_PUT_CREDIT",
                "option_type": "PUT",
                "order_side": "CREDIT",
                "short_strike": 7320.0,
                "long_strike": 7310.0,
            },
        )
        await mgr.on_alert_event(v4_open)
        assert len((await mgr.get_status("5K")).open_structures) == 1

        # Open BONUS_1445 on 3K
        bonus_open = AlertEvent(
            timestamp="2026-11-30T20:45:05Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="LONG_STRANGLE",
            title="LONG STRANGLE (MONTH-END · BONUS 14:45) • BUY 7350C + 7310P",
            message="BUY 7350C + 7310P",
            details={
                "source_tag": "LONG_STRANGLE_ME",
                "session_date": "2026-11-30",
                "tranche": "BONUS_1445",
                "call_strike": 7350.0,
                "put_strike": 7310.0,
            },
        )
        await mgr.on_alert_event(bonus_open)
        assert len([s for s in (await mgr.get_status("3K")).open_structures if s.source_tag == "LONG_STRANGLE_ME"]) == 1

        # 1. Excluded V1 exit -> MUST NOT close V4!
        v1_exit = AlertEvent(
            timestamp="2026-11-30T19:45:00Z",
            ticker="SPX",
            event_type="EXIT_STOP_LOSS",
            strategy="BULL_CALL_DEBIT",
            title="VERTICAL DESK · V1 STOP",
            message="Close V1",
            details={
                "source_tag": "VERTICAL_DESK",
                "session_date": "2026-11-30",
                "tranche": "V1_0930_CALL_DEBIT",
            },
        )
        res_v1 = await mgr.on_alert_event(v1_exit)
        assert res_v1["5K"] is None
        assert len([s for s in (await mgr.get_status("5K")).open_structures if s.source_tag == "VERTICAL_DESK"]) == 1

        # 2. Non-open V3 explicit exit -> MUST NOT close V4!
        v3_exit = v1_exit.model_copy(
            update={"details": {**v1_exit.details, "tranche": "V3_1330_CALL_CREDIT"}}
        )
        res_v3 = await mgr.on_alert_event(v3_exit)
        assert res_v3["5K"] is None
        assert len([s for s in (await mgr.get_status("5K")).open_structures if s.source_tag == "VERTICAL_DESK"]) == 1

        # 3. Excluded PRIMARY_1030 exit -> MUST NOT close 3K's BONUS_1445!
        prim_exit = AlertEvent(
            timestamp="2026-11-30T20:50:00Z",
            ticker="SPX",
            event_type="EXIT_STOP_LOSS",
            strategy="LONG_STRANGLE",
            title="LONG STRANGLE (PRIMARY 10:30) • STOP",
            message="Close PRIMARY_1030",
            details={
                "source_tag": "LONG_STRANGLE_ME",
                "session_date": "2026-11-30",
                "tranche": "PRIMARY_1030",
            },
        )
        res_p = await mgr.on_alert_event(prim_exit)
        assert res_p["3K"] is None
        assert len([s for s in (await mgr.get_status("3K")).open_structures if s.source_tag == "LONG_STRANGLE_ME"]) == 1

        await mgr.stop()
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_phase0_smart_walk_fire_sale_collar_unconfirmed_cancel_halt_and_422_failclosed(tmp_path: Path):
    """Proves 50% fire-sale collar in walk loop, lane halt on unconfirmed TTL cancel, and fail-closed 422 poll."""
    import asyncio
    from dataclasses import replace

    class _StuckCancelAlpaca(_RaceFillAlpacaClient):
        def __init__(self) -> None:
            super().__init__(fill_on_entry=True, never_fill_close=True)
            self.fail_get_order_on_422 = False

        async def cancel_order(self, env: AlpacaEnv, alpaca_order_id: str) -> None:
            self.cancelled.append(alpaca_order_id)
            # Simulate broker leaving order in PENDING_CANCEL (never confirmed CANCELED)
            if alpaca_order_id in self._orders:
                self._orders[alpaca_order_id]["status"] = "PENDING_CANCEL"

        async def get_order(self, env: AlpacaEnv, alpaca_order_id: str) -> dict[str, Any]:
            if self.fail_get_order_on_422:
                raise AlpacaApiError(504, "Simulated timeout")
            return await super().get_order(env, alpaca_order_id)

    db = Database(tmp_path / "exec_collar_halt.db")
    await db.init()
    try:
        base_snap = _sample_spx_snapshot("2026-12-30", 7330.0)
        # Build a broken snapshot where sell leg (7350C) has $0.00 bid while ask is $4.00
        glitched_rows = []
        for r in base_snap.chain.to_dicts():
            row = dict(r)
            if row["strike"] == 7350.0 and row["right"] == "C":
                row["bid"] = 0.0
                row["ask"] = 4.0
                row["mid"] = 2.0
            glitched_rows.append(row)
        glitched_snap = replace(base_snap, chain=pl.DataFrame(glitched_rows))

        cur_snap = {"snap": base_snap}
        stuck_client = _StuckCancelAlpaca()
        pushes: list[tuple[str, dict[str, Any]]] = []

        async def _cap(title: str, body: str, data: dict[str, Any]) -> None:
            pushes.append((title, data))

        engine = AlpacaExecutionEngine(
            settings=Settings(mock_mode=True),
            db=db,
            account_lane="5K",
            get_latest_snapshot=lambda sym: cur_snap["snap"] if sym == "SPX" else None,
            push_notify=_cap,
            alpaca_client=stuck_client,  # type: ignore[arg-type]
        )
        stuck_client.engine_ref = engine
        await engine.start()
        await engine.update_config(
            ExecutionConfigUpdate(
                mode="PAPER",
                require_approval=False,
                resting_tp_enabled=False,
                walk_step_seconds=1.0,
                walk_ttl_seconds=4.0,
                urgent_exit_max_retries=2,
            )
        )

        # Open LONG_STRANGLE_ME (DEBIT -> closing it is a CREDIT order subject to fire-sale collar!)
        ls_open = AlertEvent(
            timestamp="2026-12-30T16:30:05Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="LONG_STRANGLE",
            title="LONG STRANGLE • BUY 7350C + 7310P",
            message="BUY 7350C + 7310P",
            details={
                "source_tag": "LONG_STRANGLE_ME",
                "session_date": "2026-12-30",
                "tranche": "PRIMARY_1030",
                "call_strike": 7350.0,
                "put_strike": 7310.0,
            },
        )
        await engine.on_alert_event(ls_open)
        st = (await engine.get_status()).open_structures[0]
        entry_px = st.entry_price
        # Switch snapshot to glitched zero-bid right before urgent close
        cur_snap["snap"] = glitched_snap

        await engine.close_structure(st.structure_id, reason="STOP_TEST", urgent_marketable=True)
        # Wait past TTL (4s) + 8*0.5s cancel confirmation polling (3.5s) -> ~8.2s
        await asyncio.sleep(8.2)

        # 1. Fire-sale collar: every submitted/replaced CREDIT close limit must stay >= 50% of ref_mark
        for _, lim_str in stuck_client.replaced:
            assert abs(float(lim_str)) >= round(0.50 * entry_px * 0.5, 2)
        # 2. Unconfirmed cancel tripped lane halt & refused to dispatch retry round `_r1c`!
        assert engine._daily_halt_tripped is True
        assert any(d.get("event") == "CRITICAL_CANCEL_UNCONFIRMED" for _, d in pushes)
        cids = [x["client_order_id"] for x in stuck_client.submitted]
        assert not any("_r1c" in c for c in cids), f"Must not double-submit retry on unconfirmed cancel: {cids}"

        # 3. Verify 422 fallback does NOT assume canceled when get_order throws
        stuck_client.fail_get_order_on_422 = True
        sub_before = len(stuck_client.submitted)
        od_sample = next(iter(engine._active_orders.values()))
        res_cid = await engine._cancel_and_resubmit_walk_step(
            env="PAPER",
            cur_cid=od_sample.client_order_id,
            od=od_sample,
            intent=None,
            next_rounded=1.50,
            live_nat=1.50,
            step_idx=2,
        )
        assert res_cid == od_sample.client_order_id
        assert len(stuck_client.submitted) == sub_before
        await engine.stop()
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_phase0_reconcile_grace_closing_skip_and_legged_out_halt(tmp_path: Path):
    """Proves 45s grace window, CLOSING skip, and partial-leg drift lane halt."""
    from datetime import timedelta
    from app.models import ExecutionStructureRecord

    db = Database(tmp_path / "exec_reconcile.db")
    await db.init()
    try:
        fake = _FakeAlpacaClient()
        pushes: list[dict[str, Any]] = []

        async def _cap(t: str, b: str, d: dict[str, Any]) -> None:
            pushes.append(d)

        eng = AlpacaExecutionEngine(
            settings=Settings(mock_mode=False),
            db=db,
            account_lane="5K",
            get_latest_snapshot=lambda _: None,
            push_notify=_cap,
            alpaca_client=fake,  # type: ignore[arg-type]
        )
        await eng.start()
        await eng.update_config(ExecutionConfigUpdate(mode="PAPER"))

        now_utc = datetime.now(timezone.utc)
        leg1 = ExecutionLegSpec(
            occ_symbol="SPXW261230P07320000", root_symbol="SPXW", expiration="2026-12-30",
            strike=7320.0, right="P", side="sell", position_intent="sell_to_open", ratio_qty=1,
        )
        leg2 = ExecutionLegSpec(
            occ_symbol="SPXW261230P07310000", root_symbol="SPXW", expiration="2026-12-30",
            strike=7310.0, right="P", side="buy", position_intent="buy_to_open", ratio_qty=1,
        )

        # 1. Opened 5s ago with no broker positions yet -> 45s grace window preserves it
        st_recent = ExecutionStructureRecord(
            structure_id="5K:2026-12-30:PAPER:VWAP_THETA:T1",
            account_lane="5K", session_date="2026-12-30", env="PAPER",
            source_tag="VWAP_THETA", tranche_key="T1", instrument="SPXW",
            order_class="mleg", order_side="CREDIT", qty=1, legs=[leg1, leg2],
            entry_order_id="cid1", entry_price=2.0, current_mark=2.0, max_risk_usd=800.0,
            status="OPEN", opened_at=(now_utc - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        # 2. CLOSING structure older than 45s -> skipped during reconcile
        st_closing = st_recent.model_copy(
            update={
                "structure_id": "5K:2026-12-30:PAPER:VWAP_THETA:T2",
                "tranche_key": "T2",
                "status": "CLOSING",
                "opened_at": (now_utc - timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        )
        eng._open_structures[st_recent.structure_id] = st_recent
        eng._open_structures[st_closing.structure_id] = st_closing
        fake._positions = []
        rec0 = await eng.reconcile_intraday_broker_positions()
        assert rec0 == 0
        assert st_recent.structure_id in eng._open_structures
        assert st_closing.structure_id in eng._open_structures

        # 3. Legged-out partial drift (only 1 of 2 legs on broker after 120s) -> trips lane halt!
        st_legged = st_recent.model_copy(
            update={
                "structure_id": "5K:2026-12-30:PAPER:VWAP_THETA:T3",
                "tranche_key": "T3",
                "opened_at": (now_utc - timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        )
        eng._open_structures = {st_legged.structure_id: st_legged}
        fake._positions = [{"symbol": "SPXW261230P07320000", "qty": "-1"}]

        async def _list_pos(_env: AlpacaEnv) -> list[dict[str, Any]]:
            return list(fake._positions)

        fake.list_positions = _list_pos  # type: ignore[method-assign]
        rec1 = await eng.reconcile_intraday_broker_positions()
        assert rec1 == 0
        assert eng._daily_halt_tripped is True
        assert any(d.get("event") == "CRITICAL_PARTIAL_LEG_DRIFT" for d in pushes)
        await eng.stop()
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_phase0_partial_close_realized_pnl_and_failsafe_active_vs_hold(tmp_path: Path):
    """Proves partial-close realized P&L accumulation and execution failsafe firing on active desks only."""
    from datetime import timedelta
    from dataclasses import replace
    from app.models import ExecutionOrderRecord, ExecutionStructureRecord

    db = Database(tmp_path / "exec_partial_failsafe.db")
    await db.init()
    try:
        today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        spx_snap = _sample_spx_snapshot(today_iso, 7330.0)
        cur_snap = {"snap": spx_snap}
        eng = AlpacaExecutionEngine(
            settings=Settings(mock_mode=True),
            db=db,
            account_lane="5K",
            get_latest_snapshot=lambda sym: cur_snap["snap"] if sym == "SPX" else None,
            alpaca_client=_FakeAlpacaClient(),  # type: ignore[arg-type]
        )
        await eng.start()
        await eng.update_config(
            ExecutionConfigUpdate(
                mode="SHADOW",
                enabled_desks=["GAMMA_FLIP", "MIDDAY_BUTTERFLY"],
                max_risk_per_trade_usd=2500.0,
            )
        )

        # 1. Partial-close P&L accumulation on qty=2 DEBIT structure
        st2 = ExecutionStructureRecord(
            structure_id=f"5K:{today_iso}:SHADOW:GAMMA_FLIP:PRIMARY",
            account_lane="5K", session_date=today_iso, env="SHADOW",
            source_tag="GAMMA_FLIP", tranche_key="PRIMARY", instrument="SPXW",
            order_class="simple", order_side="DEBIT", qty=2,
            legs=[ExecutionLegSpec(
                occ_symbol=format_occ_symbol("SPXW", today_iso, "C", 7330.0),
                root_symbol="SPXW", expiration=today_iso, strike=7330.0,
                right="C", side="buy", position_intent="buy_to_open", ratio_qty=1,
            )],
            entry_order_id="ord_open_2", entry_price=5.0, current_mark=6.0,
            max_risk_usd=1000.0, status="OPEN", opened_at="2026-12-30T15:00:00Z",
        )
        eng._open_structures[st2.structure_id] = st2
        await db.upsert_execution_structure(st2)

        part_close_ord = ExecutionOrderRecord(
            client_order_id="ord_close_p1", account_lane="5K", session_date=today_iso,
            tranche_key="PRIMARY", order_role="EXIT", intent_id="i1", structure_id=st2.structure_id,
            env="SHADOW", source_tag="GAMMA_FLIP", action="CLOSE", instrument="SPXW",
            order_class="simple", order_side="CREDIT", qty=2, filled_qty=1,
            filled_avg_price=7.0, legs=st2.legs, initial_mid=7.0, natural_price=7.0,
            current_limit_price=7.0, status="CANCELED", created_at="2026-12-30T15:10:00Z",
            updated_at="2026-12-30T15:10:00Z",
        )
        await eng._on_order_filled(part_close_ord)
        assert eng._open_structures[st2.structure_id].qty == 1
        assert eng._open_structures[st2.structure_id].realized_pnl_usd == 200.0
        cum_pnl, _, _, _, _ = await eng._compute_challenge_ledger_metrics()
        assert cum_pnl == 200.0

        final_close_ord = part_close_ord.model_copy(
            update={"client_order_id": "ord_close_p2", "qty": 1, "filled_qty": 1, "filled_avg_price": 6.5, "status": "FILLED"}
        )
        await eng._on_order_filled(final_close_ord)
        assert st2.structure_id not in eng._open_structures
        cum_pnl2, _, _, _, _ = await eng._compute_challenge_ledger_metrics()
        assert cum_pnl2 == 350.0  # +$200 partial + +$150 final!

        # 2. Execution failsafe: attached to GAMMA_FLIP (active desk), NOT MIDDAY_BUTTERFLY (hold-to-expiry)
        fly_ev = AlertEvent(
            timestamp=f"{today_iso}T18:00:05Z", ticker="SPX", event_type="NEW_TICKET",
            strategy="IRON_BUTTERFLY", title="Midday Butterfly: Buy 7310P / Sell 7330P+C / Buy 7350C",
            message="Short Iron Butterfly",
            details={"source_tag": "MIDDAY_BUTTERFLY", "session_date": today_iso, "primary_20w": "Buy 7310P / Sell 7330P+C / Buy 7350C"},
        )
        await eng.on_alert_event(fly_ev)
        gf_ev = AlertEvent(
            timestamp=f"{today_iso}T16:00:05Z", ticker="SPX", event_type="NEW_TICKET",
            strategy="LONG_CALL", title="GAMMA FLIP: Buy 7340C",
            message="Buy 7340C",
            details={
                "source_tag": "GAMMA_FLIP", "session_date": today_iso, "tranche": "GF1",
                "right": "C", "strike": 7340.0, "stop_loss_price": 3.0,
            },
        )
        await eng.on_alert_event(gf_ev)
        by_tag = {s.source_tag: s for s in eng._open_structures.values()}
        assert by_tag["MIDDAY_BUTTERFLY"].failsafe_stop_price is None
        assert by_tag["MIDDAY_BUTTERFLY"].failsafe_deadline_utc is None
        assert by_tag["GAMMA_FLIP"].failsafe_stop_price == 3.0
        assert by_tag["GAMMA_FLIP"].failsafe_deadline_utc is not None

        # Drop 7340C mark below $3.00 -> failsafe closes GAMMA_FLIP, leaves MIDDAY_BUTTERFLY open!
        low_rows = []
        for r in spx_snap.chain.to_dicts():
            row = dict(r)
            if row["strike"] == 7340.0 and row["right"] == "C":
                row["bid"] = 2.40
                row["ask"] = 2.60
                row["mid"] = 2.50
            low_rows.append(row)
        cur_snap["snap"] = replace(spx_snap, chain=pl.DataFrame(low_rows))
        fired = await eng._evaluate_execution_failsafes(datetime.now(timezone.utc) - timedelta(hours=1))
        assert fired == 1
        rem_tags = [s.source_tag for s in eng._open_structures.values()]
        assert "GAMMA_FLIP" not in rem_tags
        assert "MIDDAY_BUTTERFLY" in rem_tags

        await eng.stop()
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_phase0_overnight_1dte_expiration_xsp_2pt_snap_and_env_key_guards(tmp_path: Path):
    """Proves 1DTE expiration retention on OVERNIGHT_FEAR_DIP, distinct XSP 2-pt strike snapping, and PAPER/LIVE & dual-lane key guards."""
    from app.execution.alpaca_client import AlpacaTradingClient
    from app.execution.order_worker import AlpacaMultiAccountManager

    # 1. OVERNIGHT_FEAR_DIP Branch #7 vertical retains T+1 expiration
    spx_snap = _sample_spx_snapshot("2026-12-31", 7330.0)
    ev_1dte = AlertEvent(
        timestamp="2026-12-30T20:50:00Z",
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="BULL_PUT_SPREAD",
        title="Overnight Fear Dip: Sell 7320/7310P (1DTE)",
        message="Sell 7320/7310P",
        details={
            "source_tag": "OVERNIGHT_FEAR_DIP",
            "session_date": "2026-12-30",
            "expiration": "2026-12-31",
            "order_side": "CREDIT",
        },
    )
    intent = build_entry_intent(
        ev_1dte,
        ExecutionConfig(account_lane="5K", mode="PAPER"),
        instrument="SPXW",
        qty=1,
        spx_snapshot=spx_snap,
        xsp_snapshot=None,
        listed_contracts={},
        require_approval=False,
    )
    assert intent is not None and len(intent.legs) == 2
    assert all(lg.expiration == "2026-12-31" for lg in intent.legs)
    assert all("261231" in lg.occ_symbol for lg in intent.legs)

    # 2. XSP 2-pt OTM spacing never collapses both legs onto the same strike
    mapped = snap_xsp_strikes([7002.0, 7012.0], [700.0, 702.0, 704.0])
    assert mapped[7002.0] == 700.0
    assert mapped[7012.0] == 702.0
    assert mapped[7002.0] != mapped[7012.0]

    # 3. PAPER vs LIVE URL & key-prefix mismatch rejection
    with pytest.raises(AlpacaApiError, match="paper endpoint"):
        AlpacaTradingClient._validate_env_credentials("PAPER", "https://api.alpaca.markets", "PKTEST123")
    with pytest.raises(AlpacaApiError, match="AK"):
        AlpacaTradingClient._validate_env_credentials("PAPER", "https://paper-api.alpaca.markets", "AKLIVE123")
    with pytest.raises(AlpacaApiError, match="LIVE"):
        AlpacaTradingClient._validate_env_credentials("LIVE", "https://paper-api.alpaca.markets", "AKLIVE123")
    with pytest.raises(AlpacaApiError, match="PK"):
        AlpacaTradingClient._validate_env_credentials("LIVE", "https://api.alpaca.markets", "PKPAPER123")

    # 4. Dual-lane 5K/3K duplicate key rejection on start()
    db = Database(tmp_path / "exec_dup_key.db")
    await db.init()
    try:
        dup_settings = Settings(
            mock_mode=False,
            alpaca_5k_paper_api_key="PK_SAME_KEY",
            alpaca_5k_paper_secret_key="SEC_5K",
            alpaca_3k_paper_api_key="PK_SAME_KEY",
            alpaca_3k_paper_secret_key="SEC_3K",
        )
        mgr = AlpacaMultiAccountManager(
            settings=dup_settings,
            db=db,
            get_latest_snapshot=lambda _: None,
            alpaca_clients={"5K": _FakeAlpacaClient(), "3K": _FakeAlpacaClient()},  # type: ignore[dict-item]
        )
        with pytest.raises(ValueError, match="share the same API key"):
            await mgr.start()
    finally:
        await db.close()
