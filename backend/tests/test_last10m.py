from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
from fastapi.testclient import TestClient

from app.config import Settings
from app.last10m import evaluate_last10m_live, run_last10m_backtest, simulate_last10m_day
from app.main import create_app
from app.models import Last10mBacktestRequest, Last10mSimRequest, RawMarketSnapshot

CENTRAL_TZ = ZoneInfo("America/Chicago")


def _build_chain(spot: float, exp: str, bar_epoch: int | None = None) -> pl.DataFrame:
    rows = []
    base = int(round(spot / 5.0) * 5)
    for off in range(-25, 30, 5):
        k = float(base + off)
        dist_p = max(0.0, spot - k)
        dist_c = max(0.0, k - spot)
        p_mid = round(max(0.10, 2.60 - dist_p * 0.14), 2)
        c_mid = round(max(0.10, 2.60 - dist_c * 0.14), 2)
        for right, mid in [("P", p_mid), ("C", c_mid)]:
            rec: dict[str, object] = {
                "expiration": exp,
                "strike": k,
                "right": right,
                "bid": round(max(0.05, mid - 0.05), 2),
                "ask": round(mid + 0.05, 2),
                "mid": mid,
                "delta": -0.35 if right == "P" else 0.35,
                "gamma": 0.02,
                "open_interest": 3000,
            }
            if bar_epoch is not None:
                rec["bar_epoch"] = bar_epoch
            rows.append(rec)
    return pl.DataFrame(rows)


def _seed_synthetic_day(
    cache_dir: Path,
    date_str: str = "2026-12-08",
    vix: float = 17.5,
    vix1d: float = 14.0,
    day_open: float = 7275.0,
    dquote_reversal_at_55: bool = False,
    weak_bar50: bool = False,
) -> None:
    day_dir = cache_dir / f"SPX_{date_str}_1m"
    day_dir.mkdir(parents=True, exist_ok=True)
    y, mo, da = map(int, date_str.split("-"))
    bar_rows = []
    chain_frames = []
    # Seed 08:30 CST opening bar so day_open is authentic
    ep_open = int(datetime(y, mo, da, 8, 30, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc).timestamp())
    bar_rows.append({"bar_epoch": ep_open, "open": day_open, "high": day_open, "low": day_open, "close": day_open, "vix": vix, "vix1d": vix1d})
    for m in range(14 * 60 + 40, 15 * 60):
        hh, mm = divmod(m, 60)
        ep = int(datetime(y, mo, da, hh, mm, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc).timestamp())
        if m < 14 * 60 + 49:
            op, cl = 7255.0, 7255.0
        elif m == 14 * 60 + 49:
            op, cl = (7255.0, 7259.8) if weak_bar50 else (7255.0, 7255.5)
        elif m == 14 * 60 + 50:
            op, cl = (7259.8, 7260.5) if weak_bar50 else (7255.5, 7260.5)  # +0.7p weak vs +5.0p true 14:50 bar
        elif dquote_reversal_at_55 and m >= 14 * 60 + 55:
            op, cl = 7261.0, 7254.0  # 14:55 d-Quote reversal straight through 7260 short put!
        else:
            op, cl = 7260.5, 7263.0  # winning at 14:54 and settles above 7260 short put
        bar_rows.append({"bar_epoch": ep, "open": op, "high": max(op, cl), "low": min(op, cl), "close": cl, "vix": vix, "vix1d": vix1d})
        chain_frames.append(_build_chain(cl, date_str, bar_epoch=ep))
    pl.DataFrame(bar_rows).write_parquet(day_dir / "bars.parquet")
    pl.concat(chain_frames).write_parquet(day_dir / "chains.parquet")


def test_last10m_live_mirrors_post_moc_option_a_gates() -> None:
    snap_utc = datetime(2026, 12, 8, 14, 51, 5, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=snap_utc,
        spot=7260.5,
        vix=17.5,
        vix1d=14.2,
        chain=_build_chain(7260.5, "2026-12-08"),
        source="THETADATA",
    )
    res = evaluate_last10m_live(
        ticker="SPX",
        latest_snapshot=snap,
        spot_1449=7255.0,
        spot_1450=7256.0,
        day_open=7275.0,
        webhooks_configured=True,
        now_utc=snap_utc,
    )
    assert res.readiness == "ACTIONABLE"
    assert res.signal.status == "SIGNAL_FIRED"
    assert res.signal.direction == "BULL_PUT_SPREAD"
    assert res.is_contango is True
    assert res.is_month_end is False
    assert len(res.gates) == 6


def test_last10m_simulate_backtest_and_rest_endpoints(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    _seed_synthetic_day(cache_dir, "2026-12-08", vix=17.5, vix1d=14.0, day_open=7275.0)  # Option A+ clean WIN
    _seed_synthetic_day(cache_dir, "2026-12-03", vix=17.5, vix1d=14.0, day_open=7275.0, dquote_reversal_at_55=True)  # 14:55 d-Quote rev
    _seed_synthetic_day(cache_dir, "2026-12-02", vix=17.5, vix1d=14.0, day_open=7230.0)  # Same-Day Trend -> blocked by Option A+
    _seed_synthetic_day(cache_dir, "2026-12-04", vix=17.5, vix1d=14.0, day_open=7275.0, weak_bar50=True)  # Weak 14:50 bar -> blocked
    _seed_synthetic_day(cache_dir, "2026-12-31", vix=17.5, vix1d=14.0, day_open=7275.0)  # Month-End -> blocked
    _seed_synthetic_day(cache_dir, "2026-12-09", vix=18.0, vix1d=19.5, day_open=7275.0)  # Backwardation -> blocked

    sim = simulate_last10m_day(
        Last10mSimRequest(date="2026-12-08"),
        cache_dir=cache_dir,
        live_ticks_dir=tmp_path / "ticks",
    )
    assert sim.triggered is True
    assert sim.direction == "BULL_PUT_SPREAD"
    assert sim.final_limit_pnl is not None and sim.final_limit_pnl > 0

    # Option A+ backtest: ONLY 2026-12-08 & 2026-12-03 pass (all 4 Option A+ guards enforced)
    bt_opt_a = run_last10m_backtest(Last10mBacktestRequest(), cache_dir=cache_dir)
    assert bt_opt_a.summary.total_trades == 2
    by_d = {t.date: t for t in bt_opt_a.trades}
    assert by_d["2026-12-08"].dquote_reversal is False
    assert by_d["2026-12-08"].dquote_reversal_time_cst is None
    assert by_d["2026-12-03"].dquote_reversal is True
    assert by_d["2026-12-03"].dquote_reversal_time_cst == "14:55 CST"

    # Research Mode (disable all 4 Option A+ guards): all 6 days fire
    bt_all = run_last10m_backtest(
        Last10mBacktestRequest(skip_month_end=False, require_contango=False, require_counter_day_trend=False, min_moc_bar_pts=0.0),
        cache_dir=cache_dir,
    )
    assert bt_all.summary.total_trades == 6

    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "l10.db"),
        thetadata_cache_dir=str(cache_dir),
        live_ticks_dir=str(tmp_path / "ticks"),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        r_live = client.get("/api/last10m/live?ticker=SPX")
        assert r_live.status_code == 200
        assert r_live.json()["ticker"] == "SPX"

        r_dates = client.get("/api/last10m/simulate/dates?ticker=SPX")
        assert r_dates.status_code == 200
        assert "2026-12-08" in r_dates.json()["available_dates"]

        r_sim = client.post("/api/last10m/simulate", json={"date": "2026-12-08"})
        assert r_sim.status_code == 200
        assert r_sim.json()["triggered"] is True

        r_bt = client.post("/api/last10m/backtest", json={})
        assert r_bt.status_code == 200
        assert r_bt.json()["summary"]["total_trades"] == 2


def test_last10m_simulate_fetch_if_missing_on_play(tmp_path: Path, monkeypatch) -> None:
    from app.simulation import SimulationDataError, SimulationManager

    cache_dir = tmp_path / "cache"
    _seed_synthetic_day(cache_dir, "2026-12-08", vix=17.5, vix1d=14.0, day_open=7275.0)

    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "l10_fetch.db"),
        thetadata_cache_dir=str(cache_dir),
        live_ticks_dir=str(tmp_path / "ticks"),
    )
    app = create_app(settings)

    calls: list[tuple[str, str, str]] = []

    async def fake_ensure_day_cached(
        self: SimulationManager,
        ticker: str,
        date_str: str,
        interval: str = "1m",
    ):
        calls.append((ticker, date_str, interval))
        if date_str == "2026-12-12":
            raise SimulationDataError("2026-12-12 is a weekend — choose a trading weekday.", status_code=400)
        _seed_synthetic_day(cache_dir, date_str, vix=17.5, vix1d=14.0, day_open=7275.0)
        return None

    monkeypatch.setattr(SimulationManager, "ensure_day_cached", fake_ensure_day_cached)

    with TestClient(app) as client:
        # 1) Default fetch_if_missing=False returns 404 without calling ThetaData
        r_miss = client.post("/api/last10m/simulate", json={"date": "2026-12-11"})
        assert r_miss.status_code == 404
        assert calls == []

        # 2) fetch_if_missing=True triggers ensure_day_cached, persists Parquet, and returns 200 replay
        r_fetch = client.post(
            "/api/last10m/simulate",
            json={"date": "2026-12-11", "fetch_if_missing": True},
        )
        assert r_fetch.status_code == 200
        body = r_fetch.json()
        assert body["date"] == "2026-12-11"
        assert body["triggered"] is True
        assert "2026-12-11" in body["available_dates"]
        assert calls == [("SPX", "2026-12-11", "1m")]

        # 3) Subsequent request uses local cache directly without calling ensure_day_cached again
        r_cached = client.post(
            "/api/last10m/simulate",
            json={"date": "2026-12-11", "fetch_if_missing": True},
        )
        assert r_cached.status_code == 200
        assert calls == [("SPX", "2026-12-11", "1m")]

        # 4) SimulationDataError (e.g. weekend / upstream error) propagates clean HTTP status & detail
        r_err = client.post(
            "/api/last10m/simulate",
            json={"date": "2026-12-12", "fetch_if_missing": True},
        )
        assert r_err.status_code == 400
        assert "weekend" in r_err.json()["detail"].lower()

