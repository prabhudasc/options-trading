from __future__ import annotations

import asyncio
import math
from datetime import date, datetime, timezone
from pathlib import Path

import polars as pl
import pytest
from fastapi.testclient import TestClient

from app.bs_math import (
    bs_gamma_from_iv,
    bs_price_delta_gamma,
    bs_theta_per_min,
    bs_vega,
    time_to_expiry_years,
)
from app.config import Settings
from app.consolidated_alerts import build_consolidated_live_alerts, normalize_long_otm_alert
from app.db import Database
from app.execution.order_worker import AlpacaExecutionEngine
from app.execution.risk_gate import evaluate_pre_trade_risk
from app.main import create_app
from app.market_calendar import get_macro_blackout_reason, is_ppi_date
from app.models import (
    AlpacaAccountSnapshot,
    ExecutionConfig,
    ExecutionIntentRecord,
    ExecutionLegSpec,
    ExecutionStructureRecord,
    LongOtmTriggeredTicket,
)
from app.quant_engine import load_intraday_gex_history


def test_api_auth_csrf_and_ws_ticket_middleware(tmp_path: Path) -> None:
    settings = Settings(
        mock_mode=True,
        api_auth_key="super-secret-audit-key",
        database_path=str(tmp_path / "auth.db"),
        thetadata_cache_dir=str(tmp_path / "cache"),
        live_ticks_dir=str(tmp_path / "ticks"),
        skip_startup_ks_seed=True,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        # 1. /api/health remains accessible without auth
        r_health = client.get("/api/health")
        assert r_health.status_code == 200

        # 2. Other /api/* routes reject missing or wrong Bearer token
        assert client.get("/api/positions").status_code == 401
        assert (
            client.get("/api/positions", headers={"Authorization": "Bearer wrong"}).status_code
            == 401
        )
        assert (
            client.get(
                "/api/positions",
                headers={"Authorization": "Bearer super-secret-audit-key"},
            ).status_code
            == 200
        )

        # 3. Cross-origin CSRF on mutating route is blocked even with valid Bearer
        r_csrf = client.post(
            "/api/auth/ws-ticket",
            headers={
                "Authorization": "Bearer super-secret-audit-key",
                "Origin": "https://evil.example.com",
            },
        )
        assert r_csrf.status_code == 403

        # 4. Single-use WS ticket minting + rejection of unauthenticated/reused WS
        r_ticket = client.post(
            "/api/auth/ws-ticket",
            headers={
                "Authorization": "Bearer super-secret-audit-key",
                "Origin": "http://localhost:3000",
            },
        )
        assert r_ticket.status_code == 200
        ticket = r_ticket.json()["ticket"]
        assert ticket

        # Missing ticket rejected (close code 4401)
        with pytest.raises(Exception):
            with client.websocket_connect("/ws/market-state?ticker=SPX"):
                pass

        # Valid ticket accepted
        with client.websocket_connect(f"/ws/market-state?ticker=SPX&ticket={ticket}"):
            pass

        # Replaying single-use ticket rejected
        with pytest.raises(Exception):
            with client.websocket_connect(f"/ws/market-state?ticker=SPX&ticket={ticket}"):
                pass


def test_require_api_auth_fails_closed_on_startup(tmp_path: Path) -> None:
    settings = Settings(
        mock_mode=True,
        require_api_auth=True,
        api_auth_key="",
        database_path=str(tmp_path / "failclosed.db"),
        thetadata_cache_dir=str(tmp_path / "cache"),
        live_ticks_dir=str(tmp_path / "ticks"),
        skip_startup_ks_seed=True,
    )
    app = create_app(settings)
    with pytest.raises(RuntimeError, match="REQUIRE_API_AUTH=true"):
        with TestClient(app):
            pass


def test_risk_gate_zero_max_deployed_cap_blocks_trade() -> None:
    cfg = ExecutionConfig(
        account_lane="5K",
        mode="LIVE",
        max_concurrent_positions=5,
        max_daily_loss_usd=5000.0,
        max_risk_per_trade_usd=2000.0,
    )
    intent = ExecutionIntentRecord(
        intent_id="5K:2026-06-10:VERTICAL_DESK:V2:OPEN",
        account_lane="5K",
        session_date="2026-06-10",
        created_at="2026-06-10T15:00:00Z",
        source_tag="VERTICAL_DESK",
        tranche_key="V2",
        action="OPEN",
        mode="LIVE",
        instrument="SPXW",
        order_class="simple",
        order_side="DEBIT",
        qty=1,
        legs=[
            ExecutionLegSpec(
                occ_symbol="SPXW260610C06000000",
                root_symbol="SPXW",
                expiration="2026-06-10",
                strike=6000.0,
                right="C",
                side="buy",
                position_intent="buy_to_open",
                ratio_qty=1,
                role="Long C",
                bid=1.0,
                ask=1.2,
                mid=1.1,
            )
        ],
        net_mid=1.1,
        net_natural=1.2,
        initial_limit_price=1.1,
        max_risk_usd=120.0,
        spread_width_pts=0.0,
    )
    acct = AlpacaAccountSnapshot(
        env="LIVE",
        connected=True,
        equity=10000.0,
        buying_power=10000.0,
        options_buying_power=10000.0,
        cash=10000.0,
    )
    res = evaluate_pre_trade_risk(
        intent=intent,
        cfg=cfg,
        desk_enabled=True,
        existing_open_intent_ids=set(),
        open_structures=[],
        today_total_pnl_usd=0.0,
        daily_halt_tripped=False,
        account=acct,
        max_deployed_cap_usd=0.0,
        current_deployed_risk_usd=0.0,
    )
    assert res.passed is False
    assert "DEPLOYED" in res.code.upper() or "deployed" in res.detail.lower()


@pytest.mark.asyncio
async def test_flatten_all_preserves_open_structures_on_broker_failure(tmp_path: Path) -> None:
    db = Database(tmp_path / "exec_flat.db")
    await db.init()

    class _FailingBroker:
        def is_configured(self, env: str) -> bool:
            return env == "LIVE"

        async def cancel_all_orders(self, _env: str) -> None:
            raise RuntimeError("Alpaca 503 unavailable")

        async def close_all_positions(self, _env: str, cancel_orders: bool = True) -> None:
            raise RuntimeError("Alpaca 503 unavailable")

    try:
        settings = Settings(mock_mode=False, database_path=str(tmp_path / "exec_flat.db"))
        eng = AlpacaExecutionEngine(
            settings,
            db,
            account_lane="5K",
            get_latest_snapshot=lambda _t: None,
            alpaca_client=_FailingBroker(),  # type: ignore[arg-type]
        )
        eng._config = eng._config.model_copy(update={"mode": "LIVE"})
        st = ExecutionStructureRecord(
            structure_id="5K:2026-06-10:LIVE:VERTICAL_DESK:V2",
            account_lane="5K",
            session_date="2026-06-10",
            env="LIVE",
            source_tag="VERTICAL_DESK",
            tranche_key="V2",
            instrument="SPXW",
            order_class="simple",
            order_side="DEBIT",
            qty=1,
            legs=[],
            entry_order_id="ord-1",
            entry_price=2.0,
            current_mark=2.0,
            max_risk_usd=200.0,
            status="OPEN",
            opened_at="2026-06-10T15:00:00Z",
        )
        eng._open_structures[st.structure_id] = st
        await db.upsert_execution_structure(st)

        res = await eng.flatten_all()
        assert res.ok is False
        # Must NOT wipe live open structure when broker flatten failed
        assert st.structure_id in eng._open_structures
        assert eng._config.mode == "OFF"
    finally:
        await db.close()


def test_bs_math_nan_guards_and_half_day_close() -> None:
    assert bs_price_delta_gamma(float("nan"), 6000.0, 0.01, 0.2, "C") == (0.01, 0.0, 0.0)
    assert bs_gamma_from_iv(6000.0, 6000.0, 0.01, float("inf")) == 0.0
    assert bs_theta_per_min(6000.0, 6000.0, float("nan"), 0.2, "C") == 0.0
    assert bs_vega(6000.0, 6000.0, 0.01, float("nan")) == 0.0

    # Black Friday 2026-11-27 closes at 13:00 ET (18:00 UTC); 11:00 ET (16:00 UTC) -> 2h remaining
    ep_11et_bf = int(datetime(2026, 11, 27, 16, 0, 0, tzinfo=timezone.utc).timestamp())
    t_bf = time_to_expiry_years(ep_11et_bf, date(2026, 11, 27))
    assert math.isclose(t_bf, (2 * 3600) / (365.0 * 86400.0), rel_tol=1e-4)

    # Normal day 2026-11-25 closes at 16:00 ET (21:00 UTC); 11:00 ET (16:00 UTC) -> 5h remaining
    ep_11et_norm = int(datetime(2026, 11, 25, 16, 0, 0, tzinfo=timezone.utc).timestamp())
    t_norm = time_to_expiry_years(ep_11et_norm, date(2026, 11, 25))
    assert math.isclose(t_norm, (5 * 3600) / (365.0 * 86400.0), rel_tol=1e-4)


def test_ppi_blackout_and_consolidated_long_otm_normalization() -> None:
    assert is_ppi_date("2027-01-14") is True
    reason = get_macro_blackout_reason("2027-01-14", et_mins=9 * 60)
    assert reason is not None and "PPI" in reason

    lo = LongOtmTriggeredTicket(
        session_date="2026-06-10",
        triggered_at="2026-06-10T15:00:00Z",
        triggered_time_cst="10:00:00 CST",
        instrument="SPX",
        guardrail_mode="PACK_L_BALANCED",
        direction="LONG_CALL",
        right="C",
        setup_type="WALL_BREAK",
        setup_label="Pack L · Wall-Break",
        expiration="2026-06-10",
        spx_strike=6000.0,
        xsp_strike=600.0,
        delta=0.28,
        spx_entry_ask=5.0,
        spx_entry_mid=4.95,
        xsp_entry_ask=0.50,
        outlay_usd=500.0,
        stop_loss_px=2.60,
        trail_stage1_px=6.50,
        trail_stage2_px=8.75,
        active_stop_px=2.60,
        spot_at_trigger=5990.0,
        vix_at_trigger=16.0,
        vix1d_at_trigger=13.0,
        conviction_score=88,
        order_ticket_text="LONG CALL 6000C @ $5.00",
        xsp_order_ticket_text="LONG CALL XSP 600C @ $0.50",
        settled=True,
        exit_bid_spx=7.15,
        exit_time_cst="10:40:00 CST",
        exit_reason="TRAILING_STOP",
        spx_nat_pnl=215.5,
    )
    norm = normalize_long_otm_alert(lo)
    assert norm.live_pnl == 215.5
    assert norm.status == "CLOSED"
    assert len(norm.context_tags) >= 3


def test_load_intraday_gex_history_handles_polars_df_without_type_error(tmp_path: Path) -> None:
    day_dir = tmp_path / "SPX_2026-06-10_1m"
    day_dir.mkdir(parents=True)
    ep = int(datetime(2026, 6, 10, 15, 0, 0, tzinfo=timezone.utc).timestamp())
    pl.DataFrame(
        {"bar_epoch": [ep], "open": [6000.0], "high": [6005.0], "low": [5995.0], "close": [6002.0], "vix": [15.0], "vix1d": [13.0]}
    ).write_parquet(day_dir / "bars.parquet")
    pl.DataFrame(
        {
            "bar_epoch": [ep, ep],
            "expiration": ["2026-06-10", "2026-06-10"],
            "strike": [6000.0, 6000.0],
            "right": ["C", "P"],
            "bid": [5.0, 5.0],
            "ask": [5.2, 5.2],
            "mid": [5.1, 5.1],
            "delta": [0.5, -0.5],
            "gamma": [0.02, 0.02],
            "iv": [0.15, 0.15],
            "open_interest": [1000.0, 800.0],
        }
    ).write_parquet(day_dir / "chains.parquet")

    resp = load_intraday_gex_history(
        ticker="SPX",
        date_str="2026-06-10",
        live_ticks_dir=tmp_path / "ticks",
        cache_dir=tmp_path,
    )
    assert resp.date == "2026-06-10"
    assert len(resp.points) == 1


def test_phase0_risk_gate_hardening() -> None:
    cfg = ExecutionConfig(
        account_lane="5K",
        mode="LIVE",
        max_concurrent_positions=5,
        max_daily_loss_usd=5000.0,
        max_risk_per_trade_usd=2000.0,
        max_spread_pct_of_mid=35.0,
        max_quote_age_seconds=15.0,
        max_leg_quote_age_seconds=60.0,
    )
    base_legs = [
        ExecutionLegSpec(
            occ_symbol="SPXW260610P06000000", root_symbol="SPXW", expiration="2026-06-10",
            strike=6000.0, right="P", side="sell", position_intent="sell_to_open", ratio_qty=1,
            bid=2.05, ask=2.15, mid=2.10,
        ),
        ExecutionLegSpec(
            occ_symbol="SPXW260610P05990000", root_symbol="SPXW", expiration="2026-06-10",
            strike=5990.0, right="P", side="buy", position_intent="buy_to_open", ratio_qty=1,
            bid=1.05, ask=1.15, mid=1.10,
        ),
    ]
    base_intent = ExecutionIntentRecord(
        intent_id="5K:2026-06-10:VERTICAL_DESK:V4:OPEN",
        account_lane="5K", session_date="2026-06-10", created_at="2026-06-10T18:30:00Z",
        source_tag="VERTICAL_DESK", tranche_key="V4", action="OPEN", mode="LIVE",
        instrument="SPXW", order_class="mleg", order_side="CREDIT", qty=1,
        legs=base_legs, net_mid=1.0, net_natural=0.80, initial_limit_price=1.0,
        max_risk_usd=900.0, spread_width_pts=10.0, quote_age_seconds=2.0,
        max_leg_quote_age_seconds=10.0, headline="V4",
    )
    ok_acct = AlpacaAccountSnapshot(
        env="LIVE", configured=True, connected=True, status="ACTIVE",
        options_approved_level=3, options_buying_power=10000.0, equity=10000.0,
    )

    # 1. Zero options_approved_level MUST fail closed (no > 0 bypass!)
    v_lvl0 = evaluate_pre_trade_risk(
        base_intent, cfg, desk_enabled=True, existing_open_intent_ids=set(),
        open_structures=[], today_total_pnl_usd=0.0, daily_halt_tripped=False,
        account=ok_acct.model_copy(update={"options_approved_level": 0}),
    )
    assert v_lvl0.passed is False and v_lvl0.code == "BLOCKED_OPTIONS_LEVEL"

    # 2. Zero net_mid rejected
    v_zero = evaluate_pre_trade_risk(
        base_intent.model_copy(update={"net_mid": 0.0, "initial_limit_price": 0.0}),
        cfg, desk_enabled=True, existing_open_intent_ids=set(),
        open_structures=[], today_total_pnl_usd=0.0, daily_halt_tripped=False, account=ok_acct,
    )
    assert v_zero.passed is False and v_zero.code == "BLOCKED_INVALID_NET_PRICE"

    # 3. Negative natural credit (wide legs where sell bid <= buy ask) rejected even if net_natural was clamped to $0.05
    wide_legs = [
        base_legs[0].model_copy(update={"bid": 1.0, "ask": 3.0, "mid": 2.0}),
        base_legs[1].model_copy(update={"bid": 0.5, "ask": 2.5, "mid": 1.5}),
    ]
    v_neg = evaluate_pre_trade_risk(
        base_intent.model_copy(update={"legs": wide_legs, "net_mid": 0.50, "net_natural": 0.05, "initial_limit_price": 0.50}),
        cfg, desk_enabled=True, existing_open_intent_ids=set(),
        open_structures=[], today_total_pnl_usd=0.0, daily_halt_tripped=False, account=ok_acct,
    )
    assert v_neg.passed is False and v_neg.code == "BLOCKED_NEGATIVE_NATURAL_CREDIT"

    # 4. Two-tier freshness: chain <= 15s ok, but individual leg > 60s blocked!
    v_leg_stale = evaluate_pre_trade_risk(
        base_intent.model_copy(update={"quote_age_seconds": 3.0, "max_leg_quote_age_seconds": 65.0}),
        cfg, desk_enabled=True, existing_open_intent_ids=set(),
        open_structures=[], today_total_pnl_usd=0.0, daily_halt_tripped=False, account=ok_acct,
        enforce_quote_freshness=True,
    )
    assert v_leg_stale.passed is False and v_leg_stale.code == "BLOCKED_STALE_LEG_QUOTE"

    # 5. Optional 0DTE entry cutoff gate (uses today's CST session date)
    from zoneinfo import ZoneInfo

    today_cst = datetime.now(timezone.utc).astimezone(ZoneInfo("America/Chicago")).date().isoformat()
    today_legs = [lg.model_copy(update={"expiration": today_cst}) for lg in base_legs]
    v_cut = evaluate_pre_trade_risk(
        base_intent.model_copy(update={"session_date": today_cst, "legs": today_legs}),
        cfg.model_copy(update={"zero_dte_entry_cutoff_cst": "00:00"}),
        desk_enabled=True, existing_open_intent_ids=set(),
        open_structures=[], today_total_pnl_usd=0.0, daily_halt_tripped=False, account=ok_acct,
    )
    assert v_cut.passed is False and v_cut.code == "BLOCKED_0DTE_CUTOFF"


def test_phase0_cors_on_401_ws_origin_and_non_loopback_live_auth(tmp_path: Path) -> None:
    # 1. CORSMiddleware wraps auth middleware so 401 responses still carry Access-Control-Allow-Origin
    settings = Settings(
        mock_mode=True,
        api_auth_key="secret-cors-check",
        cors_origins="http://localhost:3000",
        database_path=str(tmp_path / "cors401.db"),
        thetadata_cache_dir=str(tmp_path / "cache"),
        live_ticks_dir=str(tmp_path / "ticks"),
        skip_startup_ks_seed=True,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        r401 = client.get("/api/positions", headers={"Origin": "http://localhost:3000"})
        assert r401.status_code == 401
        assert r401.headers.get("access-control-allow-origin") == "http://localhost:3000"

    # 2. WebSocket rejects untrusted Origin even when api_auth_key is empty (CSWSH defense)
    settings_no_auth = Settings(
        mock_mode=True,
        api_auth_key="",
        require_api_auth=False,
        cors_origins="http://localhost:3000",
        database_path=str(tmp_path / "wsorigin.db"),
        thetadata_cache_dir=str(tmp_path / "cache2"),
        live_ticks_dir=str(tmp_path / "ticks2"),
        skip_startup_ks_seed=True,
    )
    app2 = create_app(settings_no_auth)
    with TestClient(app2) as client2:
        with pytest.raises(Exception):
            with client2.websocket_connect(
                "/ws/market-state?ticker=SPX",
                headers={"Origin": "https://evil.example.com"},
            ):
                pass
        with client2.websocket_connect(
            "/ws/market-state?ticker=SPX",
            headers={"Origin": "http://localhost:3000"},
        ):
            pass

    # 3. Non-loopback live mode without API_AUTH_KEY fails closed on startup
    settings_live_open = Settings(
        mock_mode=False,
        api_host="0.0.0.0",
        api_auth_key="",
        require_api_auth=False,
        database_path=str(tmp_path / "live_open.db"),
        skip_startup_ks_seed=True,
    )
    app3 = create_app(settings_live_open)
    with pytest.raises(RuntimeError, match="non-loopback live mode"):
        with TestClient(app3):
            pass
