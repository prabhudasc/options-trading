from __future__ import annotations

import json
import time
from datetime import date
from datetime import date as date_cls
from pathlib import Path

import polars as pl
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.simulation import ThetaDataHistoricalLoader

_LEGACY_C6_KWARGS = {
    "long_otm_require_level_conquest": False,
    "long_otm_default_regime_mode": "POS_GEX_ONLY",
    "long_otm_entry_start_et": "10:05",
    "long_otm_max_twap_em_ratio": 0.25,
    "long_otm_max_daily_trades": 6,
    "long_otm_stop_loss_multiplier": 0.70,
    "long_otm_panic_stop_loss_multiplier": 0.70,
    "long_otm_trailing_arm_multiplier": 1.45,
    "long_otm_trailing_floor_multiplier": 1.20,
    "long_otm_trailing_pullback_pct": 0.20,
    "long_otm_trailing_stage2_arm_multiplier": 0.0,
    "long_otm_time_stop_minutes": 30,
}


class _FakeThetaClient:
    """Deterministic Polars-only mock of ThetaData v3 historical methods for unit/integration tests."""

    def __init__(self, *, empty_data: bool = False) -> None:
        self._empty = empty_data

    def index_history_ohlc(self, symbol: str, start_date: date, end_date: date, interval: str = "1m", **kwargs) -> pl.DataFrame:
        if self._empty:
            return pl.DataFrame()
        d = start_date.isoformat()
        return pl.DataFrame(
            {
                "timestamp": [
                    f"{d}T09:40:00.000",  # Inside 09:30-10:00 AM ET lockout
                    f"{d}T10:05:00.000",  # Clear -> opens Bull Put Spread 5945/5940 @ $1.00 credit
                    f"{d}T10:20:00.000",  # Spread drops to $0.45 -> triggers 50% TP ($0.50)
                    f"{d}T10:35:00.000",  # Opens Bear Call Spread 6030/6035 @ $1.00 credit
                    f"{d}T10:50:00.000",  # Spread rises to $2.10 -> triggers 2x SL ($2.00)
                ],
                "open": [5984.0, 5985.0, 5988.0, 5986.0, 6008.0],
                "high": [5986.0, 5987.0, 5990.0, 5989.0, 6012.0],
                "low": [5983.0, 5984.0, 5986.0, 5985.0, 6004.0],
                "close": [5985.0, 5985.5, 5989.0, 5986.0, 6010.0],
            }
        )

    def stock_history_ohlc(self, symbol: str, date: date, interval: str = "1m", **kwargs) -> pl.DataFrame:
        return self.index_history_ohlc(symbol, date, date, interval=interval)

    def index_history_price(self, symbol: str, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        if self._empty:
            return pl.DataFrame()
        d = date.isoformat()
        vals = [14.20, 14.25, 14.10, 14.20, 14.30] if symbol == "VIX" else [12.80, 12.85, 12.70, 12.80, 12.90]
        return pl.DataFrame(
            {
                "timestamp": [
                    f"{d}T09:40:00.000",
                    f"{d}T10:05:00.000",
                    f"{d}T10:20:00.000",
                    f"{d}T10:35:00.000",
                    f"{d}T10:50:00.000",
                ],
                "price": vals,
            }
        )

    def option_history_greeks_all(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        if self._empty or expiration != date:
            # Return 0DTE chain only; 1DTE empty is valid fallback
            return pl.DataFrame()
        d = date.isoformat()
        timestamps = [
            f"{d}T09:40:00.000",
            f"{d}T10:05:00.000",
            f"{d}T10:20:00.000",
            f"{d}T10:35:00.000",
            f"{d}T10:50:00.000",
        ]
        rows: list[dict] = []
        for idx, ts in enumerate(timestamps):
            # Core strikes to establish Put Wall 5950, Call Wall 6025, ATM 5985 (EM ~ 20.0), Positive Net GEX
            # Bar 0 (09:40): lockout blocks spread
            # Bar 1 (10:05): 5945/5940 put spread credit = 1.95 - 0.95 = 1.00 (delta -0.12)
            # Bar 2 (10:20): 5945/5940 put spread mark = 0.85 - 0.40 = 0.45 <= TP 0.50!
            # Bar 3 (10:35): 6030/6035 call spread credit = 1.95 - 0.95 = 1.00 (delta 0.13); put delta out of band
            # Bar 4 (10:50): 6030/6035 call spread mark = 3.60 - 1.50 = 2.10 >= SL 2.00!
            put_5945_mid = [1.95, 1.95, 0.85, 0.70, 0.60][idx]
            put_5940_mid = [0.95, 0.95, 0.40, 0.35, 0.30][idx]
            put_5945_delta = [-0.12, -0.12, -0.06, -0.05, -0.04][idx]

            call_6030_mid = [0.80, 0.80, 0.90, 1.95, 3.60][idx]
            call_6035_mid = [0.40, 0.40, 0.45, 0.95, 1.50][idx]
            call_6030_delta = [0.06, 0.06, 0.07, 0.13, 0.25][idx]

            bar_contracts = [
                # Put Wall 5950
                (5950.0, "put", 2.40, 2.50, -0.18, 0.008, 0.14),
                (5950.0, "call", 36.0, 36.4, 0.82, 0.002, 0.14),
                # ATM 5985 (EM = 10.0 + 10.0 = 20.0 -> lower EM = 5965, upper EM = 6005)
                (5985.0, "call", 9.90, 10.10, 0.50, 0.012, 0.14),
                (5985.0, "put", 9.90, 10.10, -0.50, 0.004, 0.14),
                # Call Wall 6025
                (6025.0, "call", 2.40, 2.50, 0.18, 0.014, 0.14),
                (6025.0, "put", 40.0, 40.4, -0.82, 0.001, 0.14),
                # Bull Put Spread legs 5945 / 5940 (strictly below Put Wall 5950)
                (5945.0, "put", round(put_5945_mid - 0.04, 2), round(put_5945_mid + 0.04, 2), put_5945_delta, 0.004, 0.14),
                (5940.0, "put", round(put_5940_mid - 0.02, 2), round(put_5940_mid + 0.02, 2), -0.07, 0.003, 0.14),
                # Bear Call Spread legs 6030 / 6035 (strictly above Call Wall 6025)
                (6030.0, "call", round(call_6030_mid - 0.04, 2), round(call_6030_mid + 0.04, 2), call_6030_delta, 0.005, 0.14),
                (6035.0, "call", round(call_6035_mid - 0.02, 2), round(call_6035_mid + 0.02, 2), 0.07, 0.003, 0.14),
            ]
            for strike, right, bid, ask, delta, gamma, iv in bar_contracts:
                rows.append(
                    {
                        "timestamp": ts,
                        "strike": strike,
                        "right": right,
                        "bid": bid,
                        "ask": ask,
                        "delta": delta,
                        "gamma": gamma,
                        "implied_vol": iv,
                    }
                )
        return pl.DataFrame(rows)

    def option_history_open_interest(self, symbol: str, expiration: date, date: date = None, **kwargs) -> pl.DataFrame:
        if self._empty or expiration != date:
            return pl.DataFrame()
        return pl.DataFrame(
            {
                "strike": [5950.0, 5950.0, 5985.0, 5985.0, 6025.0, 6025.0, 5945.0, 5940.0, 6030.0, 6035.0],
                "right": ["put", "call", "call", "put", "call", "put", "put", "put", "call", "call"],
                "open_interest": [4500.0, 500.0, 4000.0, 1500.0, 6500.0, 400.0, 1000.0, 1000.0, 1000.0, 1000.0],
            }
        )


def test_simulation_requires_thetadata_api_key_strictly(tmp_path: Path) -> None:
    settings = Settings(
        thetadata_api_key="",
        mock_mode=True,
        database_path=str(tmp_path / "sim_no_key.db"),
        thetadata_cache_dir=str(tmp_path / "cache_no_key"),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        resp = client.post(
            "/api/simulation/start",
            json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "speed": "INSTANT"},
        )
        assert resp.status_code == 400
        assert "THETADATA_API_KEY" in resp.json()["detail"]


def test_simulation_rejects_weekend_and_empty_holiday_data(tmp_path: Path) -> None:
    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        database_path=str(tmp_path / "sim_err.db"),
        thetadata_cache_dir=str(tmp_path / "cache_err"),
    )
    empty_loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _FakeThetaClient(empty_data=True))
    app = create_app(settings, sim_loader=empty_loader)
    with TestClient(app) as client:
        # Saturday 2026-11-28
        r_wknd = client.post(
            "/api/simulation/start",
            json={"ticker": "SPX", "date": "2026-11-28", "interval": "1m", "speed": "INSTANT"},
        )
        assert r_wknd.status_code == 400
        assert "weekend" in r_wknd.json()["detail"].lower()

        # Weekday with empty ThetaData response (e.g. holiday)
        r_hol = client.post(
            "/api/simulation/start",
            json={"ticker": "SPX", "date": "2026-11-26", "interval": "1m", "speed": "INSTANT"},
        )
        assert r_hol.status_code == 400
        assert "No ThetaData historical" in r_hol.json()["detail"]


def test_simulation_full_replay_isolated_sqlite_and_muted_webhooks(tmp_path: Path) -> None:
    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        mock_tick_interval_seconds=30.0,
        tickers="",  # Disable live ticker generation so we can strictly assert zero writes to live tables
        database_path=str(tmp_path / "sim_full.db"),
        thetadata_cache_dir=str(tmp_path / "cache_full"),
        discord_webhook_url="",
        telegram_bot_token="",
        telegram_chat_id="",
    )
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _FakeThetaClient(empty_data=False))
    app = create_app(settings, sim_loader=loader)

    with TestClient(app) as client:
        start_resp = client.post(
            "/api/simulation/start",
            json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "speed": "INSTANT"},
        )
        assert start_resp.status_code == 200
        run = start_resp.json()
        run_id = run["id"]
        assert run["total_bars"] == 5

        # Wait briefly for INSTANT run to complete
        detail = None
        for _ in range(30):
            d_resp = client.get(f"/api/simulation/runs/{run_id}")
            assert d_resp.status_code == 200
            detail = d_resp.json()
            if detail["summary"]["status"] == "COMPLETED":
                break
            time.sleep(0.05)

        assert detail is not None
        summary = detail["summary"]
        assert summary["status"] == "COMPLETED"
        assert summary["completed_bars"] == 5
        assert summary["tp_hits"] == 1
        assert summary["sl_hits"] == 1

        event_types = [a["event_type"] for a in detail["alerts"]]
        assert "NEW_TICKET" in event_types
        assert "EXIT_TAKE_PROFIT" in event_types
        assert "EXIT_STOP_LOSS" in event_types
        # Webhooks strictly muted for every simulation alert
        assert all(a["webhook_sent"] is False for a in detail["alerts"])

        # Live tables must remain completely isolated (0 rows)
        assert client.get("/api/positions").json() == []
        assert client.get("/api/alerts").json() == []

        # Verify persisted run list
        runs_resp = client.get("/api/simulation/runs")
        assert runs_resp.status_code == 200
        assert any(r["id"] == run_id for r in runs_resp.json())

        # Verify WebSocket hydrates latest completed frame cleanly
        with client.websocket_connect(f"/ws/simulation/{run_id}") as ws:
            frame = ws.receive_json()
            assert frame["run_id"] == run_id
            assert frame["status"] == "COMPLETED"
            assert frame["bar_index"] == 5
            assert frame["market_state"]["ticker"] == "SPX"


class _TierRestrictedThetaClient(_FakeThetaClient):
    """Simulates Standard / Value / Quote-only ThetaData plans raising PERMISSION_DENIED on higher tiers."""

    def __init__(self, allowed_tier: str) -> None:
        super().__init__(empty_data=False)
        self._allowed_tier = allowed_tier

    def option_history_greeks_all(self, *args, **kwargs) -> pl.DataFrame:
        raise RuntimeError("StatusCode.PERMISSION_DENIED: 3rd order Greeks require Pro tier")

    def option_history_greeks_first_order(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        if self._allowed_tier == "quote_only":
            raise RuntimeError("StatusCode.PERMISSION_DENIED: Greeks require Standard/Value tier")
        full = super().option_history_greeks_all(symbol, expiration, interval=interval, date=date)
        return full.drop("gamma") if not full.is_empty() else full

    def option_history_greeks_second_order(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        if self._allowed_tier in ("value", "quote_only"):
            raise RuntimeError("StatusCode.PERMISSION_DENIED: 2nd order Greeks require Standard tier")
        full = super().option_history_greeks_all(symbol, expiration, interval=interval, date=date)
        return full.select(["timestamp", "strike", "right", "gamma"]) if not full.is_empty() else full

    def option_history_quote(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        full = super().option_history_greeks_all(symbol, expiration, interval=interval, date=date)
        return full.select(["timestamp", "strike", "right", "bid", "ask"]) if not full.is_empty() else full


def test_simulation_auto_fallback_across_standard_value_and_quote_tiers(tmp_path: Path) -> None:
    for tier, expected_loader_tier in (
        ("standard", "first_and_second"),
        ("value", "first_plus_bs"),
        ("quote_only", "quote_plus_bs"),
    ):
        settings = Settings(
            thetadata_api_key="test-key",
            mock_mode=True,
            tickers="",
            database_path=str(tmp_path / f"sim_{tier}.db"),
            thetadata_cache_dir=str(tmp_path / f"cache_{tier}"),
        )
        loader = ThetaDataHistoricalLoader(
            settings,
            client_factory=lambda t=tier: _TierRestrictedThetaClient(t),
        )
        app = create_app(settings, sim_loader=loader)
        with TestClient(app) as client:
            resp = client.post(
                "/api/simulation/start",
                json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "speed": "INSTANT"},
            )
            assert resp.status_code == 200, f"Failed for tier={tier}: {resp.text}"
            assert loader._greeks_tier == expected_loader_tier
            run_id = resp.json()["id"]

            detail = None
            for _ in range(30):
                detail = client.get(f"/api/simulation/runs/{run_id}").json()
                if detail["summary"]["status"] == "COMPLETED":
                    break
                time.sleep(0.05)
            assert detail is not None
            assert detail["summary"]["status"] == "COMPLETED"
            assert detail["summary"]["completed_bars"] == 5
            assert detail["latest_state"]["gex"]["call_wall"] > 0.0


class _NanVix1dThetaClient(_FakeThetaClient):
    """Simulates ThetaData returning NaN in VIX1D and occasional NaN in option gamma."""

    def index_history_price(self, symbol: str, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        if symbol == "VIX1D":
            d = date.isoformat()
            return pl.DataFrame(
                {
                    "timestamp": [f"{d}T09:40:00.000", f"{d}T10:05:00.000"],
                    "price": [float("nan"), float("nan")],
                }
            )
        return super().index_history_price(symbol, interval=interval, date=date, **kwargs)

    def index_history_ohlc(self, symbol: str, start_date: date, end_date: date, interval: str = "1m", **kwargs) -> pl.DataFrame:
        if symbol == "VIX1D":
            return pl.DataFrame()
        return super().index_history_ohlc(symbol, start_date, end_date, interval=interval, **kwargs)


def test_simulation_sanitizes_nan_vix1d_without_emitting_json_null(tmp_path: Path) -> None:
    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        tickers="",
        database_path=str(tmp_path / "sim_nan.db"),
        thetadata_cache_dir=str(tmp_path / "cache_nan"),
    )
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _NanVix1dThetaClient())
    app = create_app(settings, sim_loader=loader)
    with TestClient(app) as client:
        resp = client.post(
            "/api/simulation/start",
            json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "speed": "INSTANT"},
        )
        assert resp.status_code == 200
        run_id = resp.json()["id"]

        detail = None
        for _ in range(30):
            detail = client.get(f"/api/simulation/runs/{run_id}").json()
            if detail["summary"]["status"] == "COMPLETED":
                break
            time.sleep(0.05)

        assert detail is not None
        latest = detail["latest_state"]
        assert isinstance(latest["vix"], (int, float)) and latest["vix"] > 0
        assert isinstance(latest["vix1d"], (int, float)) and latest["vix1d"] == latest["vix"]
        # Conservative fallback when VIX1D is unavailable: VIX1D == VIX -> TREND_VOLATILE
        assert latest["regime"] == "TREND_VOLATILE"


class _FakeLongOtmThetaClient(_FakeThetaClient):
    """Simulates a full TREND_VOLATILE session with warmup, 1 uncapped LONG_CALL runner (TRAILING_STOP), and 1 LONG_PUT (-30% SL)."""

    @staticmethod
    def _timeline_specs() -> list[tuple[str, float, float]]:
        # 31 bars:
        # 09:42..09:59 (18 bars): flat warmup around 5985.0 (high 5987, low 5983 -> ATR14 ~ 4.0)
        # 10:00..10:05 (3 bars): gradual lift -> triggers high-conviction LONG_CALL at 10:05 (close=5992.0, mom=+7.0 ~ +1.7 ATR)
        # 10:20: 6005 C spikes to 10.00 (+100%, uncapped -> arms +45% trailing stop, trail floor = 8.00)
        # 10:23: 6005 C pulls back to 7.90 (<= 8.00 trail) -> EXIT_TRAILING_STOP (+$2.90, +58.0%)
        # 10:26..10:35 (6 bars): transition downward below EMA9/21/50 & TWAP -> triggers LONG_PUT at 10:35 (close=5978.0, mom=-8.0 ~ -1.8 ATR)
        # 10:42: 5970 P drops to 3.20 <= 3.50 (-30% SL) -> EXIT_STOP_LOSS
        return [
            ("09:42", 5985.0, 5985.0),
            ("09:43", 5985.0, 5985.0),
            ("09:44", 5985.0, 5985.0),
            ("09:45", 5985.0, 5985.0),
            ("09:46", 5985.0, 5985.0),
            ("09:47", 5985.0, 5985.0),
            ("09:48", 5985.0, 5985.0),
            ("09:49", 5985.0, 5985.0),
            ("09:50", 5985.0, 5985.0),
            ("09:51", 5985.0, 5985.0),
            ("09:52", 5985.0, 5985.0),
            ("09:53", 5985.0, 5985.0),
            ("09:54", 5985.0, 5985.0),
            ("09:55", 5985.0, 5985.0),
            ("09:56", 5985.0, 5985.0),
            ("09:57", 5985.0, 5985.0),
            ("09:58", 5985.0, 5985.0),
            ("09:59", 5985.0, 5985.0),
            ("10:00", 5985.5, 5986.2),
            ("10:02", 5986.5, 5988.0),
            ("10:05", 5988.0, 5992.0),  # Spot 5992 > EMA9 > EMA21 > TWAP, mom=+7.0 (~1.7 ATR) -> LONG_CALL 6005 C @ 5.00
            ("10:20", 5993.0, 5997.0),  # 6005 C hits 10.00 (+100%, uncapped -> arms trail @ 8.00)
            ("10:23", 5992.0, 5991.0),  # 6005 C pulls back to 7.90 (<= 8.00) -> TRAILING_STOP
            ("10:26", 5990.0, 5986.0),  # 5 bars prior to 10:35 -> mom = 5978 - 5986 = -8.0 (~-1.8 ATR)
            ("10:27", 5987.0, 5986.0),  # Crosses below EMA9
            ("10:29", 5986.5, 5985.5),  # Stabilizes near EMA21
            ("10:31", 5986.0, 5984.5),  # Crosses below EMA21 & TWAP
            ("10:33", 5984.0, 5982.0),  # Steady downtrend
            ("10:35", 5981.0, 5978.0),  # Spot 5978 < EMA9 < EMA21 < TWAP, mom=-8 (-1.8 ATR) -> LONG_PUT 5970 P @ 5.00
            ("10:42", 5979.0, 5983.0),  # 5970 P drops to 3.20 <= SL 3.50 (-30%) -> STOP_LOSS
            ("10:50", 5984.0, 5984.5),  # Flat/cooldown quiet
        ]

    def index_history_ohlc(self, symbol: str, start_date: date, end_date: date, interval: str = "1m", **kwargs) -> pl.DataFrame:
        d = start_date.isoformat()
        specs = self._timeline_specs()
        timestamps = [f"{d}T{t}:00.000" for t, _, _ in specs]
        opens = [o for _, o, _ in specs]
        closes = [c for _, _, c in specs]
        highs = [max(o, c) + 2.0 for _, o, c in specs]
        lows = [min(o, c) - 2.0 for _, o, c in specs]
        return pl.DataFrame(
            {
                "timestamp": timestamps,
                "open": opens,
                "high": highs,
                "low": lows,
                "close": closes,
            }
        )

    def index_history_price(self, symbol: str, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        d = date.isoformat()
        specs = self._timeline_specs()
        n = len(specs)
        # Net GEX < 0 + calm contango -> TREND_VOLATILE regime without Panic Vol widening
        vals = [20.0] * n if symbol == "VIX" else [17.2] * n
        return pl.DataFrame(
            {
                "timestamp": [f"{d}T{t}:00.000" for t, _, _ in specs],
                "price": vals,
            }
        )

    def option_history_greeks_all(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        if expiration != date:
            return pl.DataFrame()
        d = date.isoformat()
        specs = self._timeline_specs()
        chain_times = sorted({t for t, _, _ in specs} | {"10:06", "10:21", "10:24", "10:36", "10:43", "10:51"})
        rows: list[dict] = []
        for t_str in chain_times:
            ts = f"{d}T{t_str}:00.000"
            # Chains align at bar CLOSE (T+1m): 10:05 -> 10:06, 10:20 -> 10:21 (peak 10.00), 10:23 -> 10:24 (trail 7.90)
            if t_str == "10:06":
                c_6005_mid, c_6005_delta = 5.00, 0.28
            elif t_str == "10:21":
                c_6005_mid, c_6005_delta = 10.00, 0.48
            elif t_str == "10:24":
                c_6005_mid, c_6005_delta = 7.90, 0.40
            else:
                # Warmup / post-exit: outside entry delta band (0.25-0.35) or after exit
                c_6005_mid, c_6005_delta = 4.20, 0.19

            # 10:35 bar -> 10:36 chain, 10:42 bar -> 10:43 chain
            if t_str == "10:36":
                p_5970_mid, p_5970_delta = 5.00, -0.28
            elif t_str == "10:43":
                p_5970_mid, p_5970_delta = 3.20, -0.16
            else:
                p_5970_mid, p_5970_delta = 3.80, -0.18

            # Strikes establishing Put Wall 5940, Call Wall 6035, Gamma Flip 5985, Net GEX < 0
            contracts = [
                (5940.0, "put", 1.50, 1.60, -0.12, 0.008, 0.16),
                (5980.0, "put", 8.0, 8.2, -0.45, 0.010, 0.16),
                (5990.0, "call", 8.0, 8.2, 0.45, 0.010, 0.16),
                (6035.0, "call", 1.50, 1.60, 0.12, 0.008, 0.16),
                (6005.0, "call", round(c_6005_mid - 0.05, 2), round(c_6005_mid + 0.05, 2), c_6005_delta, 0.006, 0.17),
                (5970.0, "put", round(p_5970_mid - 0.05, 2), round(p_5970_mid + 0.05, 2), p_5970_delta, 0.006, 0.17),
            ]
            for strike, right, bid, ask, delta, gamma, iv in contracts:
                rows.append(
                    {
                        "timestamp": ts,
                        "strike": strike,
                        "right": right,
                        "bid": bid,
                        "ask": ask,
                        "delta": delta,
                        "gamma": gamma,
                        "implied_vol": iv,
                    }
                )
        return pl.DataFrame(rows)

    def option_history_open_interest(self, symbol: str, expiration: date, date: date = None, **kwargs) -> pl.DataFrame:
        if expiration != date:
            return pl.DataFrame()
        return pl.DataFrame(
            {
                "strike": [5940.0, 5980.0, 5990.0, 6035.0, 6005.0, 5970.0],
                "right": ["put", "put", "call", "call", "call", "put"],
                "open_interest": [8500.0, 8200.0, 2800.0, 2500.0, 1000.0, 1000.0],
            }
        )


def test_long_otm_backtest_endpoint_returns_only_long_calls_and_puts(tmp_path: Path) -> None:
    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        tickers="",
        database_path=str(tmp_path / "sim_backtest.db"),
        thetadata_cache_dir=str(tmp_path / "cache_backtest"),
        **_LEGACY_C6_KWARGS,
    )
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _FakeLongOtmThetaClient())
    app = create_app(settings, sim_loader=loader)
    with TestClient(app) as client:
        resp = client.post(
            "/api/backtest/long-otm",
            json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "regime_mode": "TREND_VOLATILE_ONLY"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ticker"] == "SPX"
        assert data["total_bars"] == 31
        assert data["summary"]["total_trades"] == 2
        assert data["summary"]["tp_hits"] == 0
        assert data["summary"]["trailing_stops"] == 1
        assert data["summary"]["sl_hits"] == 1
        assert data["summary"]["win_rate_pct"] == 50.0
        assert data["summary"]["net_pnl"] == 1.10  # +2.90 (uncapped runner trail) - 1.80 (-30% SL)
        assert data["summary"]["net_pnl_contract"] == 110.0
        # Est. Net (Limit-Mid entry, Bid exit - $2.60/ct fees): (+282.40) + (-187.60) = +94.80
        assert data["summary"]["estimated_net_pnl_contract"] == 94.80

        trades = data["trades"]
        assert len(trades) == 2
        assert trades[0]["strategy"] == "LONG_CALL"
        assert trades[0]["ticker_price_at_alert"] == 5992.0
        assert trades[0]["entry_price"] == 5.00
        assert trades[0]["exit_price"] == 7.90
        assert trades[0]["profit_loss"] == 2.90
        assert trades[0]["profit_loss_pct"] == 58.0
        assert trades[0]["exit_reason"] == "TRAILING_STOP"
        assert trades[0]["entry_time_et"] == "09:06 CST"
        assert trades[0]["exit_time_et"] == "09:24 CST"
        assert trades[0]["estimated_net_pnl_contract"] == 282.40
        assert trades[0]["max_risk_contract"] == 500.0
        assert trades[0]["conviction_score"] >= 70
        assert len(trades[0]["signal_reasons"]) >= 1
        assert trades[0]["regime"] == "TREND_VOLATILE"
        assert trades[0]["sub_regime"] == "NEG_GEX + CALM_CONTANGO"

        assert trades[1]["strategy"] == "LONG_PUT"
        assert trades[1]["ticker_price_at_alert"] == 5978.0
        assert trades[1]["entry_price"] == 5.00
        assert trades[1]["exit_price"] == 3.20
        assert trades[1]["profit_loss"] == -1.80
        assert trades[1]["exit_reason"] == "STOP_LOSS"
        assert trades[1]["estimated_net_pnl_contract"] == -187.60
        assert trades[1]["max_risk_contract"] == 500.0
        assert trades[1]["conviction_score"] >= 70

        # Verify chart candles, indicators, session levels, and trade epoch/spot coordinates
        assert len(data["candles"]) == 31
        assert len(data["indicators"]) == 31
        assert data["session_levels"] is not None
        assert data["session_levels"]["call_wall"] > data["session_levels"]["put_wall"]
        for t in trades:
            assert t["entry_epoch"] > 0
            assert t["exit_epoch"] >= t["entry_epoch"]
            assert t["exit_spot"] > 0.0

        # POS_GEX_ONLY (default) strictly blocks negative-GEX sessions -> 0 trades
        resp_pos = client.post(
            "/api/backtest/long-otm",
            json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m"},
        )
        assert resp_pos.status_code == 200, resp_pos.text
        assert resp_pos.json()["regime_mode"] == "POS_GEX_ONLY"
        assert resp_pos.json()["summary"]["total_trades"] == 0

        # Confirm zero writes to live SQLite tables
        assert client.get("/api/positions").json() == []
        assert client.get("/api/alerts").json() == []


def test_thetadata_local_parquet_cache_reused_across_loader_instances(tmp_path: Path) -> None:
    cache_dir = tmp_path / "shared_parquet_cache"
    call_counter = {"count": 0}

    def _counting_factory():
        call_counter["count"] += 1
        return _FakeLongOtmThetaClient()

    # 1. First run (cold cache) via /api/backtest/long-otm fetches from ThetaData and writes Parquet
    settings1 = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        tickers="",
        database_path=str(tmp_path / "run1.db"),
        thetadata_cache_dir=str(cache_dir),
        **_LEGACY_C6_KWARGS,
    )
    loader1 = ThetaDataHistoricalLoader(settings1, client_factory=_counting_factory)
    app1 = create_app(settings1, sim_loader=loader1)
    with TestClient(app1) as client1:
        r1 = client1.post(
            "/api/backtest/long-otm",
            json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "regime_mode": "TREND_VOLATILE_ONLY"},
        )
        assert r1.status_code == 200
        assert call_counter["count"] == 1

    entry_dir = cache_dir / "SPX_2026-11-25_1m"
    assert (entry_dir / "bars.parquet").exists()
    assert (entry_dir / "chains.parquet").exists()

    # 2. Second fresh loader instance (simulating app restart, even without API key)
    #    must read directly from Parquet disk cache and NEVER invoke ThetaData client
    def _forbid_thetadata_call():
        raise AssertionError("ThetaData should not be called when local Parquet cache exists")

    settings2 = Settings(
        thetadata_api_key="",
        mock_mode=True,
        tickers="",
        database_path=str(tmp_path / "run2.db"),
        thetadata_cache_dir=str(cache_dir),
        **_LEGACY_C6_KWARGS,
    )
    loader2 = ThetaDataHistoricalLoader(settings2, client_factory=_forbid_thetadata_call)
    app2 = create_app(settings2, sim_loader=loader2)
    with TestClient(app2) as client2:
        # Both /api/backtest/long-otm and /api/simulation/start reuse the disk cache
        r_bt = client2.post(
            "/api/backtest/long-otm",
            json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "regime_mode": "TREND_VOLATILE_ONLY"},
        )
        assert r_bt.status_code == 200
        assert r_bt.json()["summary"]["total_trades"] == 2

        r_sim = client2.post(
            "/api/simulation/start",
            json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "speed": "INSTANT"},
        )
        assert r_sim.status_code == 200
        assert r_sim.json()["total_bars"] == 31
        assert call_counter["count"] == 1


class _ThanksgivingHolidayNoDataClient(_FakeLongOtmThetaClient):
    """Simulates Thanksgiving 2026-11-26 raising 'No data found' while 2026-11-25 and 2026-11-27 succeed."""

    def option_history_greeks_all(
        self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs
    ) -> pl.DataFrame:
        raise RuntimeError("StatusCode.PERMISSION_DENIED: 3rd order Greeks require Pro tier")

    def option_history_greeks_second_order(
        self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs
    ) -> pl.DataFrame:
        raise RuntimeError("StatusCode.PERMISSION_DENIED: 2nd order Greeks require Standard tier")

    def option_history_greeks_first_order(
        self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs
    ) -> pl.DataFrame:
        if expiration == date_cls(2026, 11, 26):
            raise RuntimeError(
                "No data found for: option_history_greeks_first_order("
                "SPX,2026-11-26,1m,2026-11-25,*,both,09:30:00,16:00:00,None,sofr,None,latest,30,None,None,None)"
            )
        if expiration in (date, date_cls(2026, 11, 27)):
            full = _FakeLongOtmThetaClient.option_history_greeks_all(
                self, symbol, date, interval=interval, date=date
            )
            return full.drop("gamma") if not full.is_empty() else full
        return pl.DataFrame()

    def option_history_open_interest(
        self, symbol: str, expiration: date, date: date = None, **kwargs
    ) -> pl.DataFrame:
        if expiration == date_cls(2026, 11, 26):
            raise RuntimeError("No data found for: option_history_open_interest(SPX,2026-11-26)")
        if expiration in (date, date_cls(2026, 11, 27)):
            return super().option_history_open_interest(symbol, date, date=date, **kwargs)
        return pl.DataFrame()


def test_simulation_skips_holiday_1dte_expiration_with_no_data_found(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache_holiday"
    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        tickers="",
        database_path=str(tmp_path / "sim_holiday.db"),
        thetadata_cache_dir=str(cache_dir),
        **_LEGACY_C6_KWARGS,
    )
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _ThanksgivingHolidayNoDataClient())
    app = create_app(settings, sim_loader=loader)
    with TestClient(app) as client:
        resp = client.post(
            "/api/backtest/long-otm",
            json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "regime_mode": "TREND_VOLATILE_ONLY"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["summary"]["total_trades"] == 2
        assert loader._greeks_tier == "first_plus_bs"

    chains_df = pl.read_parquet(cache_dir / "SPX_2026-11-25_1m" / "chains.parquet")
    expirations = set(chains_df.get_column("expiration").unique().to_list())
    assert expirations == {"2026-11-25", "2026-11-27"}


class _ExpirationListHolidayClient(_FakeLongOtmThetaClient):
    """Provides option_list_expirations skipping Thanksgiving 2026-11-26."""

    def option_list_expirations(self, symbol: str) -> pl.DataFrame:
        return pl.DataFrame({"expiration": ["2026-11-24", "2026-11-25", "2026-11-27", "2026-11-30"]})

    def option_history_greeks_all(
        self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs
    ) -> pl.DataFrame:
        if expiration == date_cls(2026, 11, 26):
            raise AssertionError("Holiday expiration 2026-11-26 must not be queried")
        if expiration in (date, date_cls(2026, 11, 27)):
            return super().option_history_greeks_all(symbol, date, interval=interval, date=date, **kwargs)
        return pl.DataFrame()

    def option_history_open_interest(
        self, symbol: str, expiration: date, date: date = None, **kwargs
    ) -> pl.DataFrame:
        if expiration in (date, date_cls(2026, 11, 27)):
            return super().option_history_open_interest(symbol, date, date=date, **kwargs)
        return pl.DataFrame()


def test_simulation_uses_option_list_expirations_to_skip_holidays(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache_exp_list"
    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        tickers="",
        database_path=str(tmp_path / "sim_exp_list.db"),
        thetadata_cache_dir=str(cache_dir),
        **_LEGACY_C6_KWARGS,
    )
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _ExpirationListHolidayClient())
    app = create_app(settings, sim_loader=loader)
    with TestClient(app) as client:
        resp = client.post(
            "/api/backtest/long-otm",
            json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "regime_mode": "TREND_VOLATILE_ONLY"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["summary"]["total_trades"] == 2

    chains_df = pl.read_parquet(cache_dir / "SPX_2026-11-25_1m" / "chains.parquet")
    expirations = set(chains_df.get_column("expiration").unique().to_list())
    assert expirations == {"2026-11-25", "2026-11-27"}


class _DisciplineCheckThetaClient(_FakeThetaClient):
    """Tests single-position enforcement (no strike ladders), 15m post-SL cooldown, and 12:00 ET (11:00 CST) cutoff."""

    @staticmethod
    def _specs() -> list[tuple[str, float, float]]:
        # 20 bars warmup -> 10:05 open LONG_CALL 6005 C -> 10:06 would open 6010 C (must block single-pos)
        # -> 10:10 stops out (-30% SL) -> 10:18 signal inside 15m cooldown (blocked!)
        # -> 12:05 after 12:00 ET (11:00 CST) cutoff (blocked!)
        return [
            ("09:42", 5985.0, 5985.0),
            ("09:43", 5985.0, 5985.0),
            ("09:44", 5985.0, 5985.0),
            ("09:45", 5985.0, 5985.0),
            ("09:46", 5985.0, 5985.0),
            ("09:47", 5985.0, 5985.0),
            ("09:48", 5985.0, 5985.0),
            ("09:49", 5985.0, 5985.0),
            ("09:50", 5985.0, 5985.0),
            ("09:51", 5985.0, 5985.0),
            ("09:52", 5985.0, 5985.0),
            ("09:53", 5985.0, 5985.0),
            ("09:54", 5985.0, 5985.0),
            ("09:55", 5985.0, 5985.0),
            ("09:56", 5985.0, 5985.0),
            ("09:57", 5985.0, 5985.0),
            ("09:58", 5985.0, 5985.0),
            ("09:59", 5985.0, 5985.0),
            ("10:00", 5985.5, 5986.5),
            ("10:02", 5986.5, 5988.0),
            ("10:05", 5988.0, 5992.0),  # Opens 6005 C @ 5.00
            ("10:06", 5992.0, 5993.5),  # 6010 C is eligible, but 6005 C is STILL OPEN -> must block!
            ("10:10", 5990.0, 5988.0),  # 6005 C hits SL @ 3.10 -> triggers 15m cooldown (until 10:25)
            ("10:18", 5989.0, 5994.0),  # Strong bullish move inside cooldown -> must block!
            ("12:05", 5990.0, 5995.0),  # Strong bullish move after 12:00 ET (11:00 CST) cutoff -> must block!
        ]

    def index_history_ohlc(self, symbol: str, start_date: date, end_date: date, interval: str = "1m", **kwargs) -> pl.DataFrame:
        d = start_date.isoformat()
        specs = self._specs()
        return pl.DataFrame(
            {
                "timestamp": [f"{d}T{t}:00.000" for t, _, _ in specs],
                "open": [o for _, o, _ in specs],
                "high": [max(o, c) + 2.0 for _, o, c in specs],
                "low": [min(o, c) - 2.0 for _, o, c in specs],
                "close": [c for _, _, c in specs],
            }
        )

    def index_history_price(self, symbol: str, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        d = date.isoformat()
        specs = self._specs()
        vals = [20.0] * len(specs) if symbol == "VIX" else [17.5] * len(specs)
        return pl.DataFrame(
            {"timestamp": [f"{d}T{t}:00.000" for t, _, _ in specs], "price": vals}
        )

    def option_history_greeks_all(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        if expiration != date:
            return pl.DataFrame()
        d = date.isoformat()
        specs = self._specs()
        chain_times = sorted({t for t, _, _ in specs} | {"10:06", "10:07", "10:11", "10:19", "12:06"})
        rows: list[dict] = []
        for t_str in chain_times:
            ts = f"{d}T{t_str}:00.000"
            c_6005_mid = 3.10 if t_str == "10:11" else (5.00 if t_str == "10:06" else 4.80)
            c_6005_delta = 0.28 if t_str == "10:06" else (0.16 if t_str == "10:11" else 0.19)
            c_6010_mid = 5.00 if t_str in ("10:07", "10:19", "12:06") else 3.50
            c_6010_delta = 0.28 if t_str in ("10:07", "10:19", "12:06") else 0.18
            contracts = [
                (5940.0, "put", 1.50, 1.60, -0.12, 0.008, 0.16),
                (5980.0, "put", 8.0, 8.2, -0.45, 0.010, 0.16),
                (5990.0, "call", 8.0, 8.2, 0.45, 0.010, 0.16),
                (6035.0, "call", 1.50, 1.60, 0.12, 0.008, 0.16),
                (6005.0, "call", round(c_6005_mid - 0.05, 2), round(c_6005_mid + 0.05, 2), c_6005_delta, 0.006, 0.17),
                (6010.0, "call", round(c_6010_mid - 0.05, 2), round(c_6010_mid + 0.05, 2), c_6010_delta, 0.006, 0.17),
            ]
            for strike, right, bid, ask, delta, gamma, iv in contracts:
                rows.append(
                    {
                        "timestamp": ts,
                        "strike": strike,
                        "right": right,
                        "bid": bid,
                        "ask": ask,
                        "delta": delta,
                        "gamma": gamma,
                        "implied_vol": iv,
                    }
                )
        return pl.DataFrame(rows)

    def option_history_open_interest(self, symbol: str, expiration: date, date: date = None, **kwargs) -> pl.DataFrame:
        if expiration != date:
            return pl.DataFrame()
        return pl.DataFrame(
            {
                "strike": [5940.0, 5980.0, 5990.0, 6035.0, 6005.0, 6010.0],
                "right": ["put", "put", "call", "call", "call", "call"],
                "open_interest": [3500.0, 3200.0, 2800.0, 2500.0, 1000.0, 1000.0],
            }
        )


def test_long_otm_backtest_enforces_single_position_cooldown_and_cutoff(tmp_path: Path) -> None:
    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        tickers="",
        database_path=str(tmp_path / "sim_disc.db"),
        thetadata_cache_dir=str(tmp_path / "cache_disc"),
        **_LEGACY_C6_KWARGS,
    )
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _DisciplineCheckThetaClient())
    app = create_app(settings, sim_loader=loader)
    with TestClient(app) as client:
        resp = client.post(
            "/api/backtest/long-otm",
            json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "regime_mode": "TREND_VOLATILE_ONLY"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        # Only the 10:05 6005 C -> 10:10 SL trade fires; 10:06 strike ladder, 10:18 cooldown, and 15:20 cutoff all blocked
        assert data["summary"]["total_trades"] == 1
        assert data["trades"][0]["contract"] == "SPX 6005 C"
        assert data["trades"][0]["exit_reason"] == "STOP_LOSS"


class _PanicAndTwoLossThetaClient(_FakeThetaClient):
    """Simulates a VIX1D >= 30 panic session hitting 2 consecutive SLs, halting a 3rd entry."""

    @staticmethod
    def _specs() -> list[tuple[str, float, float]]:
        return [
            ("09:42", 5985.0, 5985.0),
            ("09:43", 5985.0, 5985.0),
            ("09:44", 5985.0, 5985.0),
            ("09:45", 5985.0, 5985.0),
            ("09:46", 5985.0, 5985.0),
            ("09:47", 5985.0, 5985.0),
            ("09:48", 5985.0, 5985.0),
            ("09:49", 5985.0, 5985.0),
            ("09:50", 5985.0, 5985.0),
            ("09:51", 5985.0, 5985.0),
            ("09:52", 5985.0, 5985.0),
            ("09:53", 5985.0, 5985.0),
            ("09:54", 5985.0, 5985.0),
            ("09:55", 5985.0, 5985.0),
            ("09:56", 5985.0, 5985.0),
            ("09:57", 5985.0, 5985.0),
            ("09:58", 5985.0, 5985.0),
            ("09:59", 5985.0, 5985.0),
            ("10:00", 5985.5, 5986.5),
            ("10:02", 5986.5, 5988.0),
            ("10:06", 5988.0, 5992.0),  # 1st entry @ 10.00 -> SL at -45% (2.60)
            ("10:10", 5990.0, 5988.0),  # 6005 C drops to 5.40 <= 5.50 (0.55 * 10) -> SL #1
            ("10:15", 5988.0, 5989.0),
            ("10:20", 5989.0, 5990.0),
            ("10:24", 5990.0, 5991.5),
            ("10:27", 5991.0, 5993.5),
            ("10:30", 5993.0, 5997.0),  # 2nd entry (after 15m cooldown) @ 10.00 -> SL #2
            ("10:34", 5994.0, 5992.0),  # 6010 C drops to 5.30 <= 5.50 -> SL #2 (2 consecutive losses!)
            ("10:40", 5992.0, 5993.0),
            ("10:45", 5993.0, 5994.0),
            ("10:50", 5994.0, 5995.0),
            ("10:53", 5995.0, 5996.5),
            ("10:55", 5996.0, 5999.0),  # 3rd signal (after cooldown) -> MUST BE HALTED by 2-loss kill-switch
        ]

    def index_history_ohlc(self, symbol: str, start_date: date, end_date: date, interval: str = "1m", **kwargs) -> pl.DataFrame:
        d = start_date.isoformat()
        specs = self._specs()
        return pl.DataFrame(
            {
                "timestamp": [f"{d}T{t}:00.000" for t, _, _ in specs],
                "open": [o for _, o, _ in specs],
                "high": [max(o, c) + 2.0 for _, o, c in specs],
                "low": [min(o, c) - 2.0 for _, o, c in specs],
                "close": [c for _, _, c in specs],
            }
        )

    def index_history_price(self, symbol: str, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        d = date.isoformat()
        specs = self._specs()
        price_times = sorted({t for t, _, _ in specs} | {"10:07", "10:11", "10:31", "10:35", "10:56"})
        # VIX1D >= 30 triggers Adaptive Panic Mode; slight easing at bar close confirms vix1d_change < 0
        vals = (
            [34.0] * len(price_times)
            if symbol == "VIX"
            else [31.5 if t in ("10:07", "10:31", "10:56") else 32.0 for t in price_times]
        )
        return pl.DataFrame(
            {"timestamp": [f"{d}T{t}:00.000" for t in price_times], "price": vals}
        )

    def option_history_greeks_all(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        if expiration != date:
            return pl.DataFrame()
        d = date.isoformat()
        specs = self._specs()
        chain_times = sorted({t for t, _, _ in specs} | {"10:07", "10:11", "10:31", "10:35", "10:56"})
        rows: list[dict] = []
        for t_str in chain_times:
            ts = f"{d}T{t_str}:00.000"
            c_6005_mid = 2.70 if t_str == "10:11" else (5.00 if t_str == "10:07" else 4.20)
            c_6005_delta = 0.29 if t_str == "10:07" else 0.16
            c_6010_mid = 2.65 if t_str == "10:35" else (5.00 if t_str in ("10:31", "10:56") else 4.20)
            c_6010_delta = 0.29 if t_str in ("10:31", "10:56") else 0.16
            put_25_iv = 0.16 if t_str in ("10:07", "10:31", "10:56") else 0.22
            contracts = [
                (5940.0, "put", 1.50, 1.60, -0.12, 0.008, 0.17),
                (5965.0, "put", 2.20, 2.30, -0.28, 0.006, put_25_iv),
                (5980.0, "put", 8.0, 8.2, -0.45, 0.010, 0.17),
                (5990.0, "call", 8.0, 8.2, 0.45, 0.010, 0.17),
                (6035.0, "call", 1.50, 1.60, 0.12, 0.008, 0.17),
                (6005.0, "call", round(c_6005_mid - 0.05, 2), round(c_6005_mid + 0.05, 2), c_6005_delta, 0.006, 0.17),
                (6010.0, "call", round(c_6010_mid - 0.05, 2), round(c_6010_mid + 0.05, 2), c_6010_delta, 0.006, 0.17),
            ]
            for strike, right, bid, ask, delta, gamma, iv in contracts:
                rows.append(
                    {
                        "timestamp": ts,
                        "strike": strike,
                        "right": right,
                        "bid": bid,
                        "ask": ask,
                        "delta": delta,
                        "gamma": gamma,
                        "implied_vol": iv,
                    }
                )
        return pl.DataFrame(rows)

    def option_history_open_interest(self, symbol: str, expiration: date, date: date = None, **kwargs) -> pl.DataFrame:
        if expiration != date:
            return pl.DataFrame()
        return pl.DataFrame(
            {
                "strike": [5940.0, 5965.0, 5980.0, 5990.0, 6035.0, 6005.0, 6010.0],
                "right": ["put", "put", "put", "call", "call", "call", "call"],
                "open_interest": [8500.0, 100.0, 8200.0, 2800.0, 2500.0, 1000.0, 1000.0],
            }
        )


def test_long_otm_backtest_adaptive_panic_and_two_loss_halt(tmp_path: Path) -> None:
    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        tickers="",
        database_path=str(tmp_path / "sim_panic.db"),
        thetadata_cache_dir=str(tmp_path / "cache_panic"),
        **_LEGACY_C6_KWARGS,
    )
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _PanicAndTwoLossThetaClient())
    app = create_app(settings, sim_loader=loader)
    with TestClient(app) as client:
        # 1. TREND_VOLATILE_ONLY permits Adaptive Panic Mode, widens SL to -45%, and halts after 2 consecutive SLs
        resp = client.post(
            "/api/backtest/long-otm",
            json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "regime_mode": "TREND_VOLATILE_ONLY"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["summary"]["total_trades"] == 2
        assert data["summary"]["sl_hits"] == 2
        assert data["trades"][0]["panic_mode"] is True
        assert data["trades"][0]["exit_price"] == 2.70  # -46% triggered -45% widened SL (2.75)

        # 2. POS_GEX_ONLY, SWEET_SPOT_ONLY & CALM_CONTANGO_ONLY all block Neg-GEX crisis VIX1D >= 30 sessions -> 0 trades
        for calm_mode in ("POS_GEX_ONLY", "SWEET_SPOT_ONLY", "CALM_CONTANGO_ONLY"):
            resp_calm = client.post(
                "/api/backtest/long-otm",
                json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "regime_mode": calm_mode},
            )
            assert resp_calm.status_code == 200, resp_calm.text
            assert resp_calm.json()["summary"]["total_trades"] == 0


class _PosGexCalmBreakoutThetaClient(_FakeLongOtmThetaClient):
    """Positive Net GEX + Calm Contango session (MEAN_REVERSION) with high-conviction OTM breakouts."""

    def option_history_open_interest(self, symbol: str, expiration: date, date: date = None, **kwargs) -> pl.DataFrame:
        if expiration != date:
            return pl.DataFrame()
        # Call OI strongly exceeds Put OI -> Positive Net GEX -> MEAN_REVERSION regime
        return pl.DataFrame(
            {
                "strike": [5940.0, 5980.0, 5990.0, 6035.0, 6005.0, 5970.0],
                "right": ["put", "put", "call", "call", "call", "put"],
                "open_interest": [1000.0, 1200.0, 6000.0, 9500.0, 2000.0, 800.0],
            }
        )


def test_calm_contango_only_allows_pos_gex_breakouts_unlike_trend_volatile(tmp_path: Path) -> None:
    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        tickers="",
        database_path=str(tmp_path / "sim_posgex_calm.db"),
        thetadata_cache_dir=str(tmp_path / "cache_posgex_calm"),
        **_LEGACY_C6_KWARGS,
    )
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _PosGexCalmBreakoutThetaClient())
    app = create_app(settings, sim_loader=loader)
    with TestClient(app) as client:
        # Default regime_mode (POS_GEX_ONLY) captures POS_GEX + CALM_CONTANGO breakouts
        resp_default = client.post(
            "/api/backtest/long-otm",
            json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m"},
        )
        assert resp_default.status_code == 200, resp_default.text
        data_default = resp_default.json()
        assert data_default["regime_mode"] == "POS_GEX_ONLY"
        assert data_default["summary"]["total_trades"] == 2
        assert data_default["trades"][0]["regime"] == "MEAN_REVERSION"
        assert data_default["trades"][0]["sub_regime"] == "POS_GEX + CALM_CONTANGO"

        # Explicit CALM_CONTANGO_ONLY also captures POS_GEX + CALM_CONTANGO breakouts
        resp_calm = client.post(
            "/api/backtest/long-otm",
            json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "regime_mode": "CALM_CONTANGO_ONLY"},
        )
        assert resp_calm.status_code == 200, resp_calm.text
        assert resp_calm.json()["summary"]["total_trades"] == 2

        # TREND_VOLATILE_ONLY and SWEET_SPOT_ONLY ignore POS_GEX + CALM_CONTANGO -> 0 trades
        for restricted in ("TREND_VOLATILE_ONLY", "SWEET_SPOT_ONLY"):
            resp_res = client.post(
                "/api/backtest/long-otm",
                json={"ticker": "SPX", "date": "2026-11-25", "interval": "1m", "regime_mode": restricted},
            )
            assert resp_res.status_code == 200, resp_res.text
            assert resp_res.json()["summary"]["total_trades"] == 0


class _TslaEquityThetaClient(_FakeThetaClient):
    """Simulates single-stock weekly options for TSLA on Tuesday 2026-11-24 (Friday exp 2026-11-27)."""

    def stock_history_ohlc(self, symbol: str, date: date, interval: str = "1m", **kwargs) -> pl.DataFrame:
        assert symbol == "TSLA"
        d = date.isoformat()
        times = [f"09:{m:02d}" for m in range(40, 60)] + ["10:00", "10:02", "10:04", "10:06", "10:15"]
        closes = [340.0] * 20 + [340.5, 341.2, 342.0, 343.5, 346.0]
        opens = [340.0] * 20 + [340.0, 340.6, 341.3, 342.1, 343.8]
        return pl.DataFrame(
            {
                "timestamp": [f"{d}T{t}:00.000" for t in times],
                "open": opens,
                "high": [max(o, c) + 1.0 for o, c in zip(opens, closes)],
                "low": [min(o, c) - 1.0 for o, c in zip(opens, closes)],
                "close": closes,
            }
        )

    def index_history_price(self, symbol: str, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        d = date.isoformat()
        times = [f"09:{m:02d}" for m in range(40, 60)] + ["10:00", "10:02", "10:04", "10:06", "10:15"]
        vals = [20.0] * len(times) if symbol == "VIX" else [17.5] * len(times)
        return pl.DataFrame({"timestamp": [f"{d}T{t}:00.000" for t in times], "price": vals})

    def option_list_expirations(self, symbol: str) -> pl.DataFrame:
        assert symbol == "TSLA"
        return pl.DataFrame({"expiration": ["2026-11-27", "2026-12-04"]})

    def option_history_greeks_all(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        assert symbol == "TSLA"
        if expiration != date_cls(2026, 11, 27):
            return pl.DataFrame()
        d = date.isoformat()
        times = [f"09:{m:02d}" for m in range(40, 60)] + ["10:00", "10:02", "10:04", "10:06", "10:07", "10:15", "10:16"]
        rows: list[dict] = []
        for t in times:
            c_350_mid = 4.60 if t == "10:16" else (3.00 if t == "10:07" else 2.40)
            c_350_delta = 0.42 if t == "10:16" else (0.29 if t == "10:07" else 0.21)
            for strike, right, bid, ask, delta, gamma, iv in (
                (330.0, "put", 1.50, 1.58, -0.15, 0.02, 0.50),
                (340.0, "put", 4.90, 5.05, -0.45, 0.03, 0.48),
                (342.0, "call", 5.00, 5.15, 0.48, 0.03, 0.48),
                (350.0, "call", round(c_350_mid - 0.05, 2), round(c_350_mid + 0.05, 2), c_350_delta, 0.025, 0.49),
                (360.0, "call", 1.40, 1.48, 0.14, 0.015, 0.47),
            ):
                rows.append(
                    {
                        "timestamp": f"{d}T{t}:00.000",
                        "strike": strike,
                        "right": right,
                        "bid": bid,
                        "ask": ask,
                        "delta": delta,
                        "gamma": gamma,
                        "implied_vol": iv,
                    }
                )
        return pl.DataFrame(rows)

    def option_history_open_interest(self, symbol: str, expiration: date, date: date = None, **kwargs) -> pl.DataFrame:
        assert symbol == "TSLA"
        if expiration != date_cls(2026, 11, 27):
            return pl.DataFrame()
        return pl.DataFrame(
            {
                "strike": [330.0, 340.0, 342.0, 350.0, 360.0],
                "right": ["put", "put", "call", "call", "call"],
                "open_interest": [9000.0, 8500.0, 2000.0, 1500.0, 2000.0],
            }
        )


def test_long_otm_backtest_supports_equity_tickers_like_tsla(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache_tsla"
    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        tickers="",
        database_path=str(tmp_path / "sim_tsla.db"),
        thetadata_cache_dir=str(cache_dir),
    )
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _TslaEquityThetaClient())
    app = create_app(settings, sim_loader=loader)
    with TestClient(app) as client:
        resp = client.post(
            "/api/backtest/long-otm",
            json={"ticker": "TSLA", "date": "2026-11-24", "interval": "1m", "regime_mode": "TREND_VOLATILE_ONLY"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ticker"] == "TSLA"
        assert len(data["candles"]) == 25
        assert data["summary"]["total_trades"] >= 1
        assert data["trades"][0]["ticker"] == "TSLA"
        assert (cache_dir / "TSLA_2026-11-24_1m" / "bars.parquet").exists()

        bad = client.post(
            "/api/backtest/long-otm",
            json={"ticker": "$$$BAD", "date": "2026-11-24", "interval": "1m", "regime_mode": "TREND_VOLATILE_ONLY"},
        )
        assert bad.status_code == 400
        assert "Invalid ticker symbol" in bad.json()["detail"]


class _TslaPutCallParityClient(_TslaEquityThetaClient):
    """Simulates Options-only subscription: stock_history_ohlc & higher Greeks raise PERMISSION_DENIED."""

    def stock_history_ohlc(self, symbol: str, date: date, interval: str = "1m", **kwargs) -> pl.DataFrame:
        raise RuntimeError("StatusCode.PERMISSION_DENIED: Stocks subscription required")

    def option_history_greeks_all(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        raise RuntimeError("StatusCode.PERMISSION_DENIED: 3rd order Greeks require Pro tier")

    def option_history_greeks_second_order(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        raise RuntimeError("StatusCode.PERMISSION_DENIED: 2nd order Greeks require Standard tier")

    def option_history_greeks_first_order(
        self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs
    ) -> pl.DataFrame:
        if expiration != date_cls(2026, 11, 27):
            return pl.DataFrame()
        import math as _m
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo as _ZI

        et = _ZI("America/New_York")
        d = date.isoformat()
        times = [f"09:{m:02d}" for m in range(40, 60)] + ["10:00", "10:02", "10:04", "10:06", "10:07", "10:15", "10:16"]
        spots = [340.0 + (0.6 if i % 2 == 0 else -0.6) for i in range(20)] + [340.4, 340.9, 341.4, 342.1, 342.1, 345.5, 345.5]
        exp_close = _dt(2026, 11, 27, 16, 0, 0, tzinfo=et)

        rows: list[dict] = []
        for t, s in zip(times, spots):
            hh, mm = map(int, t.split(":"))
            bar_dt = _dt(2026, 11, 24, hh, mm, 0, tzinfo=et)
            t_yr = max(60.0, (exp_close - bar_dt).total_seconds()) / (365.0 * 86400.0)
            disc = _m.exp(-0.045 * t_yr)

            # Exact parity pairs at K=340 and K=345 + OTM 350 Call for trade trigger
            for k, p_base, delta_c in ((340.0, 4.50, 0.52), (345.0, 6.80, 0.44)):
                c_mid = round(p_base + max(0.20, s - k * disc), 2)
                p_mid = round(c_mid - (s - k * disc), 2)
                rows.append(
                    {
                        "timestamp": f"{d}T{t}:00.000",
                        "strike": k,
                        "right": "call",
                        "bid": round(c_mid - 0.05, 2),
                        "ask": round(c_mid + 0.05, 2),
                        "delta": delta_c,
                        "implied_vol": 0.48,
                    }
                )
                rows.append(
                    {
                        "timestamp": f"{d}T{t}:00.000",
                        "strike": k,
                        "right": "put",
                        "bid": round(p_mid - 0.05, 2),
                        "ask": round(p_mid + 0.05, 2),
                        "delta": round(delta_c - 1.0, 2),
                        "implied_vol": 0.48,
                    }
                )

            c_350_mid = 4.60 if t == "10:16" else (3.00 if t == "10:07" else 2.40)
            c_350_delta = 0.42 if t == "10:16" else (0.29 if t == "10:07" else 0.21)
            rows.append(
                {
                    "timestamp": f"{d}T{t}:00.000",
                    "strike": 350.0,
                    "right": "call",
                    "bid": round(c_350_mid - 0.05, 2),
                    "ask": round(c_350_mid + 0.05, 2),
                    "delta": c_350_delta,
                    "implied_vol": 0.49,
                }
            )
        return pl.DataFrame(rows)


def test_tsla_backtest_derives_price_via_put_call_parity_when_stock_ohlc_denied(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache_tsla_parity"
    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        tickers="",
        database_path=str(tmp_path / "sim_tsla_parity.db"),
        thetadata_cache_dir=str(cache_dir),
        **_LEGACY_C6_KWARGS,
    )
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _TslaPutCallParityClient())
    app = create_app(settings, sim_loader=loader)
    with TestClient(app) as client:
        resp = client.post(
            "/api/backtest/long-otm",
            json={"ticker": "TSLA", "date": "2026-11-24", "interval": "1m", "regime_mode": "TREND_VOLATILE_ONLY"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ticker"] == "TSLA"
        assert len(data["candles"]) == 26
        # Put-Call Parity reconstruction accurately recovers oscillating 340.6 -> 345.5 TSLA prices
        assert abs(data["candles"][0]["close"] - 340.6) < 0.15
        assert abs(data["candles"][-1]["close"] - 345.5) < 0.15
        assert data["summary"]["total_trades"] >= 1
        assert (cache_dir / "TSLA_2026-11-24_1m" / "bars.parquet").exists()
        assert (cache_dir / "TSLA_2026-11-24_1m" / "chains.parquet").exists()


class _RangeBacktestMultiDayClient(_FakeLongOtmThetaClient):
    """Multi-day client across 2026-11-25 (trading day), 2026-11-26 (Thanksgiving empty), 2026-11-27 (trading day)."""

    def index_history_ohlc(self, symbol: str, start_date: date, end_date: date, interval: str = "1m", **kwargs) -> pl.DataFrame:
        if start_date == date_cls(2026, 11, 26):
            return pl.DataFrame()
        return super().index_history_ohlc(symbol, start_date, end_date, interval=interval, **kwargs)

    def option_history_greeks_all(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        if date == date_cls(2026, 11, 26) or expiration == date_cls(2026, 11, 26):
            return pl.DataFrame()
        # Note: _FakeLongOtmThetaClient checks expiration != date; match expiration == date for 11-25 & 11-27
        return super().option_history_greeks_all(symbol, expiration, interval=interval, date=date, **kwargs)

    def option_history_open_interest(self, symbol: str, expiration: date, date: date = None, **kwargs) -> pl.DataFrame:
        if date == date_cls(2026, 11, 26) or expiration == date_cls(2026, 11, 26):
            return pl.DataFrame()
        return super().option_history_open_interest(symbol, expiration, date=date, **kwargs)


def test_long_otm_range_backtest_streams_days_skips_holidays_and_aggregates(tmp_path: Path) -> None:
    import json as _json

    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        tickers="",
        database_path=str(tmp_path / "sim_range.db"),
        thetadata_cache_dir=str(tmp_path / "cache_range"),
        **_LEGACY_C6_KWARGS,
    )
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _RangeBacktestMultiDayClient())
    app = create_app(settings, sim_loader=loader)
    with TestClient(app) as client:
        # 1. Range validation checks (start > end, and > 65 weekdays)
        bad_order = client.post(
            "/api/backtest/long-otm/range-stream",
            json={"ticker": "SPX", "start_date": "2026-11-27", "end_date": "2026-11-25"},
        )
        assert bad_order.status_code == 400
        assert "Start date" in bad_order.json()["detail"]

        too_wide = client.post(
            "/api/backtest/long-otm/range-stream",
            json={"ticker": "SPX", "start_date": "2026-07-01", "end_date": "2026-11-27"},
        )
        assert too_wide.status_code == 400
        assert "65" in too_wide.json()["detail"]

        # 2. Valid 3-weekday range spanning Thanksgiving (2026-11-25 .. 2026-11-27)
        resp = client.post(
            "/api/backtest/long-otm/range-stream",
            json={
                "ticker": "SPX",
                "start_date": "2026-11-25",
                "end_date": "2026-11-27",
                "interval": "1m",
                "regime_mode": "CALM_CONTANGO_ONLY",
            },
        )
        assert resp.status_code == 200, resp.text
        events = [_json.loads(line) for line in resp.text.strip().splitlines() if line.strip()]
        assert events[0]["type"] == "start"
        assert events[0]["total_days"] == 3
        assert events[0]["dates"] == ["2026-11-25", "2026-11-26", "2026-11-27"]

        day_events = [e for e in events if e["type"] == "day"]
        assert len(day_events) == 3
        assert day_events[0]["day"]["status"] == "ok"
        assert day_events[0]["day"]["total_trades"] == 2
        assert day_events[1]["day"]["date"] == "2026-11-26"
        assert day_events[1]["day"]["status"] == "skipped"
        assert day_events[2]["day"]["status"] == "ok"
        # 2026-11-27 is Black Friday (NYSE 13:00 ET half-day): 10:05 trade fires (+2.90),
        # while 10:35 trade is accurately filtered out by half-day accelerated 0DTE theta decay.
        assert day_events[2]["day"]["total_trades"] == 1
        assert day_events[2]["day"]["cumulative_pnl"] == 4.00
        assert day_events[0]["trades"][0]["trade_date"] == "2026-11-25"
        assert day_events[0]["trades"][0]["regime"] == "TREND_VOLATILE"
        assert day_events[0]["trades"][0]["sub_regime"] == "NEG_GEX + CALM_CONTANGO"

        complete_ev = events[-1]
        assert complete_ev["type"] == "complete"
        summary = complete_ev["summary"]
        assert summary["completed_days"] == 2
        assert summary["skipped_days"] == 1
        assert summary["error_days"] == 0
        assert summary["total_trades"] == 3
        assert summary["wins"] == 2
        assert summary["losses"] == 1
        assert summary["net_pnl"] == 4.00
        assert summary["net_pnl_contract"] == 400.0
        assert summary["estimated_net_pnl_contract"] == 377.20

        breakdown = complete_ev["regime_breakdown"]
        assert len(breakdown) == 1
        assert breakdown[0]["sub_regime"] == "NEG_GEX + CALM_CONTANGO"
        assert breakdown[0]["trades"] == 3
        assert breakdown[0]["net_pnl"] == 4.00


class _SpySubMinuteThetaClient(_FakeThetaClient):
    """Records intervals & strike_range passed to ThetaData endpoints for 5s vs 1m loader verification."""

    def __init__(self) -> None:
        super().__init__(empty_data=False)
        self.calls: list[tuple[str, str, int | None]] = []

    def index_history_ohlc(self, symbol: str, start_date: date, end_date: date, interval: str = "1m", **kwargs) -> pl.DataFrame:
        self.calls.append((f"index_history_ohlc:{symbol}", interval, None))
        if interval == "5s":
            d = start_date.isoformat()
            return pl.DataFrame(
                {
                    "timestamp": [f"{d}T10:05:00.000", f"{d}T10:05:05.000", f"{d}T10:05:10.000"],
                    "open": [5985.0, 5987.0, 5989.0],
                    "high": [5985.5, 5988.25, 5989.5],
                    "low": [5984.5, 5986.5, 5988.5],
                    "close": [5985.2, 5987.4, 5989.1],
                }
            )
        return super().index_history_ohlc(symbol, start_date, end_date, interval=interval, **kwargs)

    def option_history_quote(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        self.calls.append(("option_history_quote", interval, kwargs.get("strike")))
        d = date.isoformat()
        return pl.DataFrame(
            {
                "timestamp": [f"{d}T10:05:00.000", f"{d}T10:05:05.000"],
                "bid": [4.90, 5.70],
                "ask": [5.10, 5.90],
            }
        )

    def index_history_price(self, symbol: str, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        self.calls.append((f"index_history_price:{symbol}", interval, None))
        d = date.isoformat()
        if interval == "5s" and symbol == "SPX":
            return pl.DataFrame(
                {
                    "timestamp": [f"{d}T10:05:00.000", f"{d}T10:05:05.000", f"{d}T10:05:10.000"],
                    "price": [5985.0, 5987.0, 5989.0],
                }
            )
        if interval == "5s":
            val = 14.20 if symbol == "VIX" else 12.80
            return pl.DataFrame(
                {
                    "timestamp": [f"{d}T10:05:00.000", f"{d}T10:05:05.000", f"{d}T10:05:10.000"],
                    "price": [val, val + 0.02, val + 0.04],
                }
            )
        return super().index_history_price(symbol, interval=interval, date=date, **kwargs)

    def option_history_greeks_all(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        self.calls.append(("option_history_greeks_all", interval, kwargs.get("strike_range")))
        if expiration != date:
            return pl.DataFrame()
        d = date.isoformat()
        return pl.DataFrame(
            [
                {
                    "timestamp": f"{d}T10:05:00.000",
                    "strike": 6005.0,
                    "right": "call",
                    "bid": 4.9,
                    "ask": 5.1,
                    "delta": 0.30,
                    "gamma": 0.005,
                    "implied_vol": 0.14,
                }
            ]
        )


def test_loader_5s_point_in_time_alignment_and_strike_range(tmp_path: Path) -> None:
    import asyncio as _asyncio

    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        database_path=str(tmp_path / "sim_5s.db"),
        thetadata_cache_dir=str(tmp_path / "cache_5s"),
    )
    spy = _SpySubMinuteThetaClient()
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: spy)

    ds_5s = _asyncio.run(loader.load_day("SPX", "2026-11-25", "5s"))
    assert ds_5s.interval == "5s"
    assert len(ds_5s.bars) == 3
    assert [int(b.timestamp_utc.timestamp()) for b in ds_5s.bars] == [
        int(ds_5s.bars[0].timestamp_utc.timestamp()),
        int(ds_5s.bars[0].timestamp_utc.timestamp()) + 5,
        int(ds_5s.bars[0].timestamp_utc.timestamp()) + 10,
    ]
    # 5s uses index_history_ohlc(5s) preserving true high/low while keeping point-in-time spot = candle.open
    assert ds_5s.bars[1].spot == 5987.0
    assert ds_5s.bars[1].candle.open == 5987.0
    assert ds_5s.bars[1].candle.high == 5988.25
    assert ds_5s.bars[1].candle.low == 5986.5
    assert ("index_history_ohlc:SPX", "5s", None) in spy.calls
    assert ("index_history_price:VIX", "5s", None) in spy.calls
    assert ("index_history_price:VIX1D", "5s", None) in spy.calls
    assert ("option_history_greeks_all", "1m", 30) in spy.calls
    assert not any(c[0] == "option_history_greeks_all" and c[1] == "5s" for c in spy.calls)

    # Delta-Gamma Taylor repricing increases 6005 C mid cleanly across +$2 and +$4 intrabar moves
    mid_0 = float(ds_5s.bars[0].chain.filter(pl.col("strike") == 6005.0).select("mid").item())
    mid_1 = float(ds_5s.bars[1].chain.filter(pl.col("strike") == 6005.0).select("mid").item())
    mid_2 = float(ds_5s.bars[2].chain.filter(pl.col("strike") == 6005.0).select("mid").item())
    assert mid_0 == 5.0
    assert mid_1 == 5.61
    assert mid_2 == 6.24

    # Single-strike 5s contract quote loader fetches and caches cleanly
    quotes = _asyncio.run(loader.load_contract_quotes_5s("SPX", date(2026, 11, 25), "2026-11-25", 6005.0, "C"))
    assert len(quotes) == 2
    assert quotes[int(ds_5s.bars[1].timestamp_utc.timestamp())] == 5.80
    assert ("option_history_quote", "5s", "6005") in spy.calls

    spy.calls.clear()
    ds_1m = _asyncio.run(loader.load_day("SPX", "2026-11-25", "1m"))
    assert ds_1m.interval == "1m"
    assert ("index_history_ohlc:SPX", "1m", None) in spy.calls
    assert ("option_history_greeks_all", "1m", 30) in spy.calls


class _Hybrid5sBacktestClient(_FakeLongOtmThetaClient):
    """Fake client where 6005 C spikes to $8.00 (+60%, arming +45% trail) at 10:06:15 then pulls back to $6.20 (TRAILING_STOP) at 10:06:30."""

    def option_history_greeks_all(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        df = super().option_history_greeks_all(symbol, expiration, interval=interval, date=date, **kwargs)
        if df.is_empty():
            return df
        # Remove the 10:21 & 10:24 bar-close 1m trail spike so PURE_1M misses the intra-minute move completely
        d = date.isoformat()
        return df.with_columns(
            pl.when(
                pl.col("timestamp").is_in([f"{d}T10:21:00.000", f"{d}T10:24:00.000"])
                & (pl.col("strike") == 6005.0)
            )
            .then(4.15)
            .otherwise(pl.col("bid"))
            .alias("bid"),
            pl.when(
                pl.col("timestamp").is_in([f"{d}T10:21:00.000", f"{d}T10:24:00.000"])
                & (pl.col("strike") == 6005.0)
            )
            .then(4.25)
            .otherwise(pl.col("ask"))
            .alias("ask"),
        )

    def option_history_quote(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
        d = date.isoformat()
        if interval == "5s" and str(kwargs.get("strike")) == "6005" and str(kwargs.get("right")) == "call":
            return pl.DataFrame(
                {
                    "timestamp": [
                        f"{d}T10:06:05.000",
                        f"{d}T10:06:15.000",  # +60% intra-minute spike ($8.00 -> arms trail @ max(6.00, 6.40) = $6.40)
                        f"{d}T10:06:30.000",  # Pulls back to $6.20 <= $6.40 -> triggers TRAILING_STOP!
                        f"{d}T10:07:00.000",
                    ],
                    "bid": [5.10, 7.95, 6.15, 4.90],
                    "ask": [5.20, 8.05, 6.25, 5.00],
                }
            )
        return pl.DataFrame()


def test_long_otm_backtest_and_range_hybrid_5s_exit_mode(tmp_path: Path) -> None:
    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        tickers="",
        database_path=str(tmp_path / "sim_hybrid.db"),
        thetadata_cache_dir=str(tmp_path / "cache_hybrid"),
        **_LEGACY_C6_KWARGS,
    )
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _Hybrid5sBacktestClient())
    app = create_app(settings, sim_loader=loader)
    with TestClient(app) as client:
        # 1. PURE_1M misses the 10:06:15/10:06:30 intra-minute runner & trailing stop
        pure_res = client.post(
            "/api/backtest/long-otm",
            json={
                "ticker": "SPX",
                "date": "2026-11-25",
                "interval": "1m",
                "regime_mode": "TREND_VOLATILE_ONLY",
                "execution_mode": "PURE_1M",
            },
        )
        assert pure_res.status_code == 200, pure_res.text
        pure_data = pure_res.json()
        assert pure_data["execution_mode"] == "PURE_1M"
        assert pure_data["summary"]["trailing_stops"] == 0

        # 2. HYBRID catches the 10:06:15 spike & 10:06:30 real 5s TRAILING_STOP at $6.20 -> profit +$1.20 (+24%)
        hyb_res = client.post(
            "/api/backtest/long-otm",
            json={
                "ticker": "SPX",
                "date": "2026-11-25",
                "interval": "1m",
                "regime_mode": "TREND_VOLATILE_ONLY",
                "execution_mode": "HYBRID",
            },
        )
        assert hyb_res.status_code == 200, hyb_res.text
        hyb_data = hyb_res.json()
        assert hyb_data["execution_mode"] == "HYBRID"
        assert hyb_data["summary"]["trailing_stops"] == 1
        call_trade = next(t for t in hyb_data["trades"] if t["contract"] == "SPX 6005 C")
        assert call_trade["exit_reason"] == "TRAILING_STOP"
        assert call_trade["exit_price"] == 6.2
        assert call_trade["profit_loss"] == 1.2
        assert call_trade["estimated_net_pnl_contract"] == 112.4  # (6.15 - 5.00)*100 - 2.60

        # 3. Range stream forwards execution_mode="HYBRID" and emits the same TRAILING_STOP trade
        range_res = client.post(
            "/api/backtest/long-otm/range-stream",
            json={
                "ticker": "SPX",
                "start_date": "2026-11-25",
                "end_date": "2026-11-25",
                "interval": "1m",
                "regime_mode": "TREND_VOLATILE_ONLY",
                "execution_mode": "HYBRID",
            },
        )
        assert range_res.status_code == 200
        events = [json.loads(line) for line in range_res.text.splitlines() if line.strip()]
        assert events[0]["type"] == "start"
        assert events[0]["execution_mode"] == "HYBRID"
        day_ev = next(e for e in events if e["type"] == "day")
        assert day_ev["trades"][0]["exit_reason"] == "TRAILING_STOP"
        assert day_ev["trades"][0]["exit_price"] == 6.2


def test_thetadata_loader_1m_close_time_alignment_prevents_lookahead(tmp_path: Path) -> None:
    """Consecutive 1m OHLC bar [10:09..10:10) must pair with close-time chain/VIX at 10:10, never 10:09."""
    from datetime import datetime as _dt, timezone as _tz
    from zoneinfo import ZoneInfo as _ZI
    import asyncio as _asyncio

    class _LookaheadAuditClient(_FakeThetaClient):
        def index_history_ohlc(self, symbol: str, start_date: date, end_date: date, interval: str = "1m", **kwargs) -> pl.DataFrame:
            d = start_date.isoformat()
            return pl.DataFrame(
                {
                    "timestamp": [f"{d}T10:09:00.000", f"{d}T10:10:00.000"],
                    "open": [7406.85, 7408.63],
                    "high": [7408.55, 7413.92],
                    "low": [7405.67, 7408.46],
                    "close": [7408.55, 7413.89],
                }
            )

        def index_history_price(self, symbol: str, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
            d = date.isoformat()
            vals = [18.74, 18.76] if symbol == "VIX" else [10.40, 10.44]
            return pl.DataFrame({"timestamp": [f"{d}T10:09:00.000", f"{d}T10:10:00.000"], "price": vals})

        def option_history_greeks_all(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
            if expiration != date:
                return pl.DataFrame()
            d = date.isoformat()
            return pl.DataFrame(
                [
                    {"timestamp": f"{d}T10:09:00.000", "strike": 7420.0, "right": "call", "bid": 5.90, "ask": 6.00, "delta": 0.32, "gamma": 0.01, "implied_vol": 0.14},
                    {"timestamp": f"{d}T10:10:00.000", "strike": 7420.0, "right": "call", "bid": 6.80, "ask": 6.90, "delta": 0.35, "gamma": 0.01, "implied_vol": 0.14},
                ]
            )

        def option_history_open_interest(self, symbol: str, expiration: date, date: date = None, **kwargs) -> pl.DataFrame:
            return pl.DataFrame({"strike": [7420.0], "right": ["call"], "open_interest": [1000.0]}) if expiration == date else pl.DataFrame()

    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        database_path=str(tmp_path / "sim_align.db"),
        thetadata_cache_dir=str(tmp_path / "cache_align"),
    )
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _LookaheadAuditClient())
    ds = _asyncio.run(loader.load_day("SPX", "2026-12-02", "1m"))

    et = _ZI("America/New_York")
    open_1009_epoch = int(_dt(2026, 12, 2, 10, 9, 0, tzinfo=et).astimezone(_tz.utc).timestamp())
    close_1010_epoch = int(_dt(2026, 12, 2, 10, 10, 0, tzinfo=et).astimezone(_tz.utc).timestamp())

    # Trailing 10:10 OHLC bar is excluded because its 10:11 close snapshot does not exist yet
    assert len(ds.bars) == 1
    b0 = ds.bars[0]
    assert b0.candle.time == open_1009_epoch
    assert int(b0.timestamp_utc.timestamp()) == close_1010_epoch
    assert b0.spot == 7408.55
    assert b0.vix == 18.76
    assert b0.vix1d == 10.44
    call_mid = float(b0.chain.filter(pl.col("strike") == 7420.0).select("mid").item())
    assert call_mid == 6.85


def test_iron_condor_backtest_and_range_stream_cash_settlement(tmp_path: Path) -> None:
    """2-tranche 0DTE Iron Condor backtest & range stream fire Morning/Afternoon tranches, skip FOMC, and settle at 15:00 CST."""

    class _IronCondorThetaClient(_FakeThetaClient):
        # Consecutive pairs so 1m close-time alignment produces bars at 10:45 ET (09:45 CST),
        # 13:45 ET (12:45 CST), and 16:00 ET (15:00 CST).
        _TIMESTAMPS = ["10:44", "10:45", "13:44", "13:45", "15:59", "16:00"]

        def index_history_ohlc(self, symbol: str, start_date: date, end_date: date, interval: str = "1m", **kwargs) -> pl.DataFrame:
            d = start_date.isoformat()
            # Settle at 6905.0 (cleanly inside both tranches' short strikes -> full credit win)
            closes = [6900.0, 6900.0, 6902.0, 6902.0, 6905.0, 6905.0]
            return pl.DataFrame(
                {
                    "timestamp": [f"{d}T{t}:00.000" for t in self._TIMESTAMPS],
                    "open": closes,
                    "high": [c + 1.0 for c in closes],
                    "low": [c - 1.0 for c in closes],
                    "close": closes,
                }
            )

        def index_history_price(self, symbol: str, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
            d = date.isoformat()
            val = 18.0 if symbol == "VIX" else 14.0  # Calm contango (VIX1D < VIX & < 26)
            return pl.DataFrame(
                {
                    "timestamp": [f"{d}T{t}:00.000" for t in self._TIMESTAMPS],
                    "price": [val] * len(self._TIMESTAMPS),
                }
            )

        def option_history_greeks_all(self, symbol: str, expiration: date, interval: str = "1m", date: date = None, **kwargs) -> pl.DataFrame:
            if expiration != date:
                return pl.DataFrame()
            d = date.isoformat()
            rows: list[dict] = []
            for t in self._TIMESTAMPS:
                # Provide 10-wide wings matching Morning (0.10-0.15Δ) & Afternoon (0.12-0.18Δ)
                for strike, right, bid, ask, delta in (
                    (6850.0, "put", 0.75, 0.85, -0.07),
                    (6860.0, "put", 1.45, 1.55, -0.13),
                    (6940.0, "call", 1.30, 1.40, 0.13),
                    (6950.0, "call", 0.65, 0.75, 0.06),
                ):
                    rows.append(
                        {
                            "timestamp": f"{d}T{t}:00.000",
                            "strike": strike,
                            "right": right,
                            "bid": bid,
                            "ask": ask,
                            "delta": delta,
                            "gamma": 0.002,
                            "implied_vol": 0.16,
                        }
                    )
            return pl.DataFrame(rows)

        def option_history_open_interest(self, symbol: str, expiration: date, date: date = None, **kwargs) -> pl.DataFrame:
            if expiration != date:
                return pl.DataFrame()
            return pl.DataFrame(
                {
                    "strike": [6850.0, 6860.0, 6940.0, 6950.0],
                    "right": ["put", "put", "call", "call"],
                    "open_interest": [1500.0, 2000.0, 2000.0, 1500.0],
                }
            )

    settings = Settings(
        thetadata_api_key="test-key",
        mock_mode=True,
        database_path=str(tmp_path / "sim_ic.db"),
        thetadata_cache_dir=str(tmp_path / "cache_ic"),
    )
    loader = ThetaDataHistoricalLoader(settings, client_factory=lambda: _IronCondorThetaClient())
    app = create_app(settings, sim_loader=loader)

    with TestClient(app) as client:
        # 1. Normal non-FOMC session fires both Morning & Afternoon tranches -> full credit win at EXPIRATION
        res = client.post(
            "/api/backtest/long-otm",
            json={
                "ticker": "SPX",
                "date": "2026-02-10",
                "interval": "1m",
                "regime_mode": "CALM_CONTANGO_ONLY",
                "strategy_mode": "IRON_CONDOR",
            },
        )
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["strategy_mode"] == "IRON_CONDOR"
        assert data["summary"]["total_trades"] == 2
        assert data["summary"]["wins"] == 2
        assert data["summary"]["net_pnl"] == 2.70  # 1.35 * 2
        assert data["summary"]["net_pnl_contract"] == 270.0
        # Est net per tranche: limit credit 1.25 * 100 - 5.20 = 119.80 -> 2 tranches = 239.60
        assert data["summary"]["estimated_net_pnl_contract"] == 239.60
        for row in data["trades"]:
            assert row["strategy"] == "IRON_CONDOR"
            assert row["exit_reason"] == "EXPIRATION"
            assert row["exit_price"] == 0.0
            assert row["profit_loss"] == 1.35
            assert row["estimated_net_pnl_contract"] == 119.80

        # 2. FOMC decision day (2026-01-28) must skip completely (0 trades)
        fomc_res = client.post(
            "/api/backtest/long-otm",
            json={
                "ticker": "SPX",
                "date": "2026-01-28",
                "interval": "1m",
                "regime_mode": "CALM_CONTANGO_ONLY",
                "strategy_mode": "IRON_CONDOR",
            },
        )
        assert fomc_res.status_code == 200, fomc_res.text
        assert fomc_res.json()["summary"]["total_trades"] == 0

        # 3. Range stream emits strategy_mode="IRON_CONDOR" & aggregates estimated_net_pnl_contract
        range_res = client.post(
            "/api/backtest/long-otm/range-stream",
            json={
                "ticker": "SPX",
                "start_date": "2026-02-10",
                "end_date": "2026-02-10",
                "interval": "1m",
                "regime_mode": "CALM_CONTANGO_ONLY",
                "strategy_mode": "IRON_CONDOR",
            },
        )
        assert range_res.status_code == 200, range_res.text
        events = [json.loads(line) for line in range_res.text.splitlines() if line.strip()]
        assert events[0]["type"] == "start"
        assert events[0]["strategy_mode"] == "IRON_CONDOR"
        complete_ev = next(e for e in events if e["type"] == "complete")
        assert complete_ev["summary"]["total_trades"] == 2
        assert complete_ev["summary"]["net_pnl_contract"] == 270.0
        assert complete_ev["summary"]["estimated_net_pnl_contract"] == 239.60



