from __future__ import annotations

import ast
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _make_test_settings(tmp_path: Path) -> Settings:
    return Settings(
        mock_mode=True,
        mock_tick_interval_seconds=0.3,
        database_path=str(tmp_path / "test_zero_dte.db"),
        discord_webhook_url="",
        telegram_bot_token="",
        telegram_chat_id="",
    )


def test_no_pandas_imported_anywhere_in_backend() -> None:
    backend_root = Path(__file__).resolve().parent.parent
    for py_file in list((backend_root / "app").rglob("*.py")) + list((backend_root / "tests").rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("pandas"), f"Forbidden pandas import in {py_file}"
            elif isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("pandas"), f"Forbidden pandas import in {py_file}"


def test_mock_mode_ws_contract_and_rest_endpoints(tmp_path: Path) -> None:
    app = create_app(_make_test_settings(tmp_path))
    with TestClient(app) as client:
        # Health check
        health = client.get("/api/health")
        assert health.status_code == 200
        hdata = health.json()
        assert hdata["status"] == "ok"
        assert hdata["mock_mode"] is True

        # Non-secret config endpoint check
        cfg_resp = client.get("/api/config")
        assert cfg_resp.status_code == 200
        cfg_data = cfg_resp.json()
        assert cfg_data["spx_spread_width"] == 5.0
        assert cfg_data["spy_spread_width"] == 1.0
        assert cfg_data["max_spread_liquidity_ratio"] == 0.15
        assert cfg_data["long_otm_default_regime_mode"] == "POS_GEX_ONLY"
        assert cfg_data["long_otm_take_profit_multiplier"] == 0.0
        assert cfg_data["long_otm_stop_loss_multiplier"] == 0.70
        assert cfg_data["long_otm_trailing_arm_multiplier"] == 1.45
        assert cfg_data["long_otm_trailing_floor_multiplier"] == 1.20
        assert cfg_data["long_otm_max_twap_em_ratio"] == 0.25
        assert cfg_data["long_otm_max_mom_atr"] == 2.2
        assert cfg_data["long_otm_entry_cutoff_et"] == "12:00"
        for forbidden in ("thetadata_api_key", "discord_webhook_url", "telegram_bot_token", "telegram_chat_id"):
            assert forbidden not in cfg_data

        # WebSocket /ws/market-state exact JSON contract check
        with client.websocket_connect("/ws/market-state?ticker=SPX") as ws:
            msg = ws.receive_json()

        required_top_keys = {
            "timestamp",
            "ticker",
            "spot",
            "vix",
            "vix1d",
            "regime",
            "gex",
            "active_ticket",
            "circuit_breaker",
        }
        assert set(msg.keys()) == required_top_keys
        assert msg["ticker"] == "SPX"
        assert msg["regime"] in ("MEAN_REVERSION", "TREND_VOLATILE")

        required_gex_keys = {
            "net_gex",
            "call_wall",
            "put_wall",
            "gamma_flip",
            "expected_move",
            "profile",
        }
        assert set(msg["gex"].keys()) == required_gex_keys
        assert isinstance(msg["gex"]["profile"], list) and len(msg["gex"]["profile"]) > 0
        assert set(msg["gex"]["profile"][0].keys()) == {"strike", "net_gex"}
        assert set(msg["circuit_breaker"].keys()) == {"active", "reason"}

        # Candles 1m and 5m endpoints
        c1 = client.get("/api/candles/SPX?interval=1m")
        c5 = client.get("/api/candles/SPX?interval=5m")
        assert c1.status_code == 200 and len(c1.json()) > 20
        assert c5.status_code == 200 and len(c5.json()) > 5
        assert set(c1.json()[0].keys()) == {"time", "open", "high", "low", "close"}

        # Switch to TREND_VOLATILE scenario -> circuit breaker must block credit spreads (only LONG_CALL/LONG_PUT or None allowed)
        resp = client.post("/api/mock/scenario", json={"scenario": "TREND_VOLATILE"})
        assert resp.status_code == 200
        with client.websocket_connect("/ws/market-state?ticker=SPX") as ws:
            # Consume up to 5 frames until the TREND_VOLATILE tick propagates
            got_blocked = False
            for _ in range(5):
                frame = ws.receive_json()
                if frame["regime"] == "TREND_VOLATILE":
                    assert frame["circuit_breaker"]["active"] is True
                    assert frame["active_ticket"] is None or frame["active_ticket"]["strategy"] in (
                        "LONG_CALL",
                        "LONG_PUT",
                    )
                    got_blocked = True
                    break
            assert got_blocked is True
