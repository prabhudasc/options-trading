from pathlib import Path

from app.alerts import (
    FIVE_K_GMAIL_SOURCE_TAGS,
    LIVE_GMAIL_SOURCE_TAGS,
    THREE_K_GMAIL_SOURCE_TAGS,
)
from app.config import Settings
from app.consolidated_alerts import normalize_long_otm_alert
from app.long_otm import (
    LongOtmConfigManager,
    LongOtmKillSwitchManager,
    _classify_setup,
    load_saved_long_otm_config,
    run_long_otm_backtest,
)
from app.models import (
    LongOtmConfigUpdate,
    LongOtmDeskBacktestRequest,
    LongOtmTriggeredTicket,
)


def test_long_otm_routing_and_live_alerts_split():
    assert "LONG_OTM" in LIVE_GMAIL_SOURCE_TAGS
    assert "LONG_OTM" not in THREE_K_GMAIL_SOURCE_TAGS
    assert "LONG_OTM" not in FIVE_K_GMAIL_SOURCE_TAGS
    # LiveAlertEngine default must be locked to IRON_CONDOR so Long OTM never double-fires
    assert Settings().live_alert_strategy_mode == "IRON_CONDOR"


def test_long_otm_config_and_kill_switch_persistence(tmp_path: Path):
    cfg_path = tmp_path / "long_otm_config.json"
    mgr = LongOtmConfigManager(cfg_path)
    default_cfg = mgr.get_config()
    assert default_cfg.instrument == "SPX"
    assert default_cfg.guardrail_mode == "PACK_L_BALANCED"

    updated = mgr.update_config(LongOtmConfigUpdate(instrument="XSP", guardrail_mode="STRICT_SNIPER", enable_puts=False))
    assert updated.instrument == "XSP"
    assert updated.guardrail_mode == "STRICT_SNIPER"
    assert updated.enable_puts is False
    reloaded = load_saved_long_otm_config(tmp_path)
    assert reloaded.instrument == "XSP"
    assert reloaded.guardrail_mode == "STRICT_SNIPER"

    ks = LongOtmKillSwitchManager(tmp_path / "long_otm_ks.json")
    for i in range(10):
        st = ks.record_trade(f"2026-07-{i + 1:02d}:LONG_OTM", -250.0)
    assert st.active is True
    assert ks.reset().active is False


def test_long_otm_setup_classification_and_consolidated_normalization():
    assert _classify_setup(["Pack L · Wall-Break", "KER15 0.44"])[0] == "WALL_BREAK"
    assert _classify_setup(["Pack L · PDH"])[0] == "PDH_PDL"
    assert _classify_setup(["Pack L · Coiled-ORB30"])[0] == "ORB30"

    tk = LongOtmTriggeredTicket(
        session_date="2026-07-15",
        direction="LONG_CALL",
        right="C",
        setup_type="WALL_BREAK",
        setup_label="Wall-Break",
        triggered_at="2026-07-15T14:20:00Z",
        triggered_time_cst="09:20:00 CST",
        spot_at_trigger=6010.0,
        vix_at_trigger=17.0,
        vix1d_at_trigger=13.5,
        spx_strike=6030.0,
        xsp_strike=603.0,
        delta=0.30,
        spx_entry_ask=6.20,
        spx_entry_mid=6.10,
        xsp_entry_ask=0.63,
        stop_loss_px=3.17,
        trail_stage1_px=7.93,
        trail_stage2_px=10.68,
        order_ticket_text="BUY 1 SPX 6030C @ $6.20 Ask",
        xsp_order_ticket_text="BUY 1 XSP 603C @ $0.63 Ask",
    )
    item = normalize_long_otm_alert(tk)
    assert item.strategy_id == "LIVE_ALERTS"
    assert item.strategy_label == "Long OTM"
    assert item.strategy_href == "/long-otm"
    assert item.direction == "BULLISH"


def test_long_otm_backtest_runs_on_cached_opra_index():
    cache_dir = Path("backend/data/thetadata_cache")
    if not (cache_dir / ".consolidated_long_otm_index_v2" / "_long_otm_SPX_v2.pkl").exists():
        return
    res_spx = run_long_otm_backtest(
        LongOtmDeskBacktestRequest(instrument="SPX", guardrail_mode="PACK_L_BALANCED"),
        cache_dir=cache_dir,
    )
    res_xsp = run_long_otm_backtest(
        LongOtmDeskBacktestRequest(instrument="XSP", guardrail_mode="PACK_L_BALANCED"),
        cache_dir=cache_dir,
    )
    assert res_spx.summary.total_trades > 0
    assert res_xsp.summary.total_trades == res_spx.summary.total_trades
    assert len(res_spx.summary.by_setup) == 3
    assert len(res_spx.summary.by_exit) > 0


def test_long_otm_live_tracker_evaluate_and_step(tmp_path: Path):
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    import polars as pl
    from app.long_otm import LongOtmLiveTracker
    from app.models import LongOtmConfig, RawMarketSnapshot

    tz = ZoneInfo("America/Chicago")
    tracker = LongOtmLiveTracker(Settings())
    ks = LongOtmKillSwitchManager(tmp_path / "lotm_live_ks.json")
    cfg = LongOtmConfig()
    exp = "2026-07-15"
    chain = pl.DataFrame(
        {
            "expiration": [exp] * 4,
            "strike": [6000.0, 6000.0, 6025.0, 5975.0],
            "right": ["C", "P", "C", "P"],
            "bid": [14.0, 14.0, 5.2, 5.0],
            "ask": [14.4, 14.4, 5.4, 5.2],
            "mid": [14.2, 14.2, 5.3, 5.1],
            "delta": [0.50, -0.50, 0.30, -0.30],
            "gamma": [0.02, 0.02, 0.015, 0.015],
            "open_interest": [1000.0] * 4,
            "iv": [0.16] * 4,
        }
    )
    dt1 = datetime(2026, 7, 15, 9, 15, 10, tzinfo=tz).astimezone(timezone.utc)
    snap1 = RawMarketSnapshot(ticker="SPX", timestamp=dt1, spot=6002.0, vix=17.0, vix1d=13.5, chain=chain, source="THETADATA")
    resp1, ev1, sk1 = tracker.evaluate_and_step(snap1, cfg, ks.get_status(), allow_auto_fire=False)
    assert resp1.spot == 6002.0
    assert resp1.contango_ok is True
    assert len(resp1.proximity_levels) == 6
    assert ev1 == [] and sk1 == []
    # Re-evaluating within the same minute must reuse cached snapshot without error
    resp2, _, _ = tracker.evaluate_and_step(snap1, cfg, ks.get_status(), allow_auto_fire=False)
    assert resp2.spot == 6002.0


def test_long_otm_api_backtest_route_and_model_separation(tmp_path: Path):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.models import LongOtmBacktestRequest as LegacyLongOtmBacktestRequest

    # Legacy /api/backtest/long-otm model must remain intact (not shadowed by Desk model)
    assert "date" in LegacyLongOtmBacktestRequest.model_fields
    assert "guardrail_mode" in LongOtmDeskBacktestRequest.model_fields

    app = create_app(
        Settings(
            database_path=str(tmp_path / "test_lotm_api.db"),
            mock_mode=True,
            skip_startup_ks_seed=True,
        )
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/long-otm/backtest",
            json={
                "instrument": "SPX",
                "guardrail_mode": "PACK_L_BALANCED",
                "setup_filter": "ALL",
                "side_filter": "ALL",
                "start_date": None,
                "end_date": None,
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["instrument"] == "SPX"
        assert "summary" in body
        assert "trades" in body

        dates_resp = client.get("/api/long-otm/simulate/dates")
        assert dates_resp.status_code == 200, dates_resp.text
        assert "available_dates" in dates_resp.json()
