from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
from fastapi.testclient import TestClient

from app.config import Settings
from app.iron_condor import list_iron_condor_dates, run_iron_condor_backtest
from app.main import create_app
from app.models import IronCondorBacktestRequest
from app.strategy import (
    compute_ic_min_short_dist_pct,
    compute_kaufman_efficiency_ratio,
    is_month_end_trading_date,
    is_nfp_friday_date,
    is_thursday_date,
)

CENTRAL_TZ = ZoneInfo("America/Chicago")


def _write_synthetic_ic_day(
    cache_dir: Path,
    d_str: str,
    *,
    spot: float = 7000.0,
    settle_spot: float = 7000.0,
    midday_touch_spot: float | None = None,
    afternoon_spot: float | None = None,
    vix_open: float = 16.0,
    vix_afternoon: float = 16.0,
    straight_trend: bool = False,
    tight_wing: bool = False,
) -> None:
    day_dir = cache_dir / f"SPX_{d_str}_1m"
    day_dir.mkdir(parents=True, exist_ok=True)
    y, m, d = (int(x) for x in d_str.split("-"))

    # Pre-09:45 bars to control Kaufman Efficiency Ratio cleanly
    pre_spots = [spot - 30, spot - 20, spot - 10, spot] if straight_trend else [spot, spot + 6, spot - 6, spot]
    aft_px = afternoon_spot if afternoon_spot is not None else spot
    times = [
        (8, 30, pre_spots[0], vix_open),
        (8, 55, pre_spots[1], vix_open),
        (9, 20, pre_spots[2], vix_open),
        (9, 45, pre_spots[3], vix_open),
        (10, 30, midday_touch_spot if midday_touch_spot is not None else spot, vix_open),
        (12, 45, aft_px, vix_afternoon),
        (13, 30, aft_px, vix_afternoon),
        (15, 0, settle_spot, vix_afternoon),
    ]
    bar_rows = []
    chain_rows = []
    # 0.71% OTM normally (50 pts / 7000); 0.21% OTM when tight_wing=True (15 pts / 7000)
    dist = 15.0 if tight_wing else 50.0

    for hh, mm, px, vix_val in times:
        ep = int(datetime(y, m, d, hh, mm, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc).timestamp())
        bar_rows.append(
            {
                "bar_epoch": ep,
                "open": px,
                "high": px + 1.0,
                "low": px - 1.0,
                "close": px,
                "vix": vix_val,
                "vix1d": 13.5,
            }
        )
        # Anchor quotes around spot for morning/10:30, and around aft_px at 12:45+ so afternoon legs exist
        ref_center = aft_px if hh >= 12 else spot
        ps_k = ref_center - dist
        pl_k = ps_k - 10.0
        cs_k = ref_center + dist
        cl_k = cs_k + 10.0
        # If call is touched at 10:30, price call spread around $4.20 to buy back
        c_touched = hh == 10 and mm == 30 and midday_touch_spot is not None and midday_touch_spot >= cs_k
        quotes = [
            (pl_k, "P", 0.30, 0.40, 0.35, -0.08, 0.002, 500.0),
            (ps_k, "P", 1.10, 1.25, 1.18, -0.13, 0.004, 800.0),
            (cs_k, "C", 5.00 if c_touched else 1.15, 5.20 if c_touched else 1.30, 5.10 if c_touched else 1.22, 0.13, 0.004, 900.0),
            (cl_k, "C", 0.85 if c_touched else 0.35, 0.95 if c_touched else 0.45, 0.90 if c_touched else 0.40, 0.08, 0.002, 600.0),
        ]
        for k, r, b, a, mid, delta, gamma, oi in quotes:
            chain_rows.append(
                {
                    "bar_epoch": ep,
                    "expiration": d_str,
                    "strike": k,
                    "right": r,
                    "bid": b,
                    "ask": a,
                    "mid": mid,
                    "delta": delta,
                    "gamma": gamma,
                    "iv": 0.16,
                    "open_interest": oi,
                }
            )

    pl.DataFrame(bar_rows).write_parquet(day_dir / "bars.parquet")
    pl.DataFrame(chain_rows).write_parquet(day_dir / "chains.parquet")


def test_g3_pure_helpers() -> None:
    assert is_thursday_date("2026-10-01") is True
    assert is_thursday_date("2026-10-02") is False
    assert is_month_end_trading_date("2026-09-30") is True
    assert is_month_end_trading_date("2026-07-31") is True
    assert is_month_end_trading_date("2026-10-05") is False
    assert is_nfp_friday_date("2026-06-05") is True
    assert is_nfp_friday_date("2026-06-12") is False
    assert is_nfp_friday_date("2026-10-02") is True
    assert is_nfp_friday_date("2026-10-05") is False
    assert compute_kaufman_efficiency_ratio([100.0, 110.0, 120.0, 130.0]) == 1.0
    assert compute_kaufman_efficiency_ratio([100.0, 110.0, 100.0, 110.0, 100.0]) == 0.0
    assert compute_ic_min_short_dist_pct(7000.0, 6950.0, 7050.0) > 0.70
    assert compute_ic_min_short_dist_pct(7000.0, 6985.0, 7015.0) < 0.25


def test_iron_condor_g3_guards_and_spot_touch_exit(tmp_path: Path) -> None:
    # 2026-10-01 = Thursday (blocked by G3)
    # 2026-09-30 = Month-End Wed (blocked by G3)
    # 2026-10-05 = Clean Mon (passes G3)
    # 2026-10-06 = Straight-line trend Tue (EffR=1.0 -> blocked Morning G3)
    # 2026-10-07 = Tight wing Wed (0.21% OTM -> blocked Morning G3)
    _write_synthetic_ic_day(tmp_path, "2026-09-30", spot=7000.0, settle_spot=7000.0)
    _write_synthetic_ic_day(tmp_path, "2026-10-01", spot=7000.0, settle_spot=7000.0)
    _write_synthetic_ic_day(tmp_path, "2026-10-05", spot=7000.0, settle_spot=7070.0, midday_touch_spot=7055.0)
    _write_synthetic_ic_day(tmp_path, "2026-10-06", spot=7000.0, settle_spot=7000.0, straight_trend=True)
    _write_synthetic_ic_day(tmp_path, "2026-10-07", spot=7000.0, settle_spot=7000.0, tight_wing=True)

    assert len(list_iron_condor_dates(tmp_path, "SPX")) == 5

    # Default G3 preset on Morning tranche: ONLY 2026-10-05 passes all 4 G3 guards!
    res_g3 = run_iron_condor_backtest(
        tmp_path,
        IronCondorBacktestRequest(ticker="SPX", tranche_mode="MORNING", wing_width=10.0),
    )
    assert [t.date for t in res_g3.trades] == ["2026-10-05"]
    assert res_g3.skip_thursday is True
    assert res_g3.skip_month_end is True
    assert res_g3.max_morning_eff_ratio == 0.28
    assert res_g3.min_short_dist_pct == 0.40

    # Unfiltered baseline allows all 5 days
    res_base = run_iron_condor_backtest(
        tmp_path,
        IronCondorBacktestRequest(
            ticker="SPX",
            tranche_mode="MORNING",
            wing_width=10.0,
            skip_thursday=False,
            skip_month_end=False,
            skip_nfp_morning=False,
            max_morning_eff_ratio=0.0,
            min_short_dist_pct=0.0,
            afternoon_skip_morning_breach=False,
            afternoon_max_vix_chg=0.0,
        ),
    )
    assert res_base.summary.total_trades == 5

    # Spot-Touch Tested-Side exit cuts the 2026-10-05 call breach early at 10:30 CST instead of full $10 wing loss!
    res_touch = run_iron_condor_backtest(
        tmp_path,
        IronCondorBacktestRequest(
            ticker="SPX",
            tranche_mode="MORNING",
            wing_width=10.0,
            exit_mode="SPOT_TOUCH_TESTED",
        ),
    )
    assert len(res_touch.trades) == 1
    assert res_touch.trades[0].exit_reason == "TOUCH_CALL_EXIT"
    assert res_touch.trades[0].limit_pnl > res_g3.trades[0].limit_pnl


def test_iron_condor_g3_plus_three_new_guards(tmp_path: Path) -> None:
    # 2026-06-05 = 1st Friday (NFP): Morning blocked by Skip NFP; Afternoon calm -> allowed
    _write_synthetic_ic_day(tmp_path, "2026-06-05", spot=7000.0, settle_spot=7000.0)
    # 2026-06-08 = Mon: Spot crashes below 09:45 ref 6950P by 12:45 (6940) -> Afternoon blocked by Morning-Range Breach
    _write_synthetic_ic_day(tmp_path, "2026-06-08", spot=7000.0, afternoon_spot=6940.0, settle_spot=6940.0)
    # 2026-06-09 = Tue: VIX surges +1.50 (16.0 -> 17.5) by 12:45 -> Afternoon blocked by VIX Surge guard
    _write_synthetic_ic_day(tmp_path, "2026-06-09", spot=7000.0, vix_open=16.0, vix_afternoon=17.5, settle_spot=7000.0)
    # 2026-06-10 = Wed: Clean day -> BOTH Morning and Afternoon pass
    _write_synthetic_ic_day(tmp_path, "2026-06-10", spot=7000.0, settle_spot=7000.0)

    res = run_iron_condor_backtest(
        tmp_path,
        IronCondorBacktestRequest(ticker="SPX", tranche_mode="BOTH", wing_width=10.0),
    )
    fired = {(t.date, t.tranche) for t in res.trades}
    assert ("2026-06-05", "MORNING") not in fired
    assert ("2026-06-05", "AFTERNOON") in fired
    assert ("2026-06-08", "MORNING") in fired
    assert ("2026-06-08", "AFTERNOON") not in fired
    assert ("2026-06-09", "MORNING") in fired
    assert ("2026-06-09", "AFTERNOON") not in fired
    assert ("2026-06-10", "MORNING") in fired
    assert ("2026-06-10", "AFTERNOON") in fired


def test_iron_condor_api_endpoints_and_readiness(tmp_path: Path) -> None:
    _write_synthetic_ic_day(tmp_path, "2026-10-05", spot=7000.0, settle_spot=7005.0)
    settings = Settings(
        mock_mode=True,
        thetadata_cache_dir=str(tmp_path),
        database_path=str(tmp_path / "test.db"),
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        r_dates = client.get("/api/iron-condor/dates?ticker=SPX")
        assert r_dates.status_code == 200
        assert r_dates.json()["available_dates"] == ["2026-10-05"]

        r_ready = client.get("/api/iron-condor/readiness?ticker=SPX")
        assert r_ready.status_code == 200
        rbody = r_ready.json()
        assert len(rbody["gates"]) == 8
        assert {g["key"] for g in rbody["gates"]} == {
            "fomc",
            "thursday",
            "month_end",
            "nfp_morning",
            "eff_ratio",
            "cushion",
            "afternoon_morning_range",
            "afternoon_vix_surge",
        }

        r_bt = client.post(
            "/api/iron-condor/backtest",
            json={"ticker": "SPX", "tranche_mode": "BOTH", "wing_width": 10.0},
        )
        assert r_bt.status_code == 200
        body = r_bt.json()
        assert body["summary"]["total_trades"] == 2
        assert body["summary"]["wins"] == 2
        assert body["skip_thursday"] is True
        assert body["skip_month_end"] is True
        assert body["skip_nfp_morning"] is True
        assert body["max_morning_eff_ratio"] == 0.28
        assert body["min_short_dist_pct"] == 0.40
        assert body["afternoon_skip_morning_breach"] is True
        assert body["afternoon_max_vix_chg"] == 1.0


def test_iron_condor_g3_real_5y_cache_parity() -> None:
    cache_dir = Settings().resolved_cache_dir
    if len(list_iron_condor_dates(cache_dir, "SPX")) < 1000:
        return
    # Verify Jun-Dec 2026 Morning losses drop to 1 (only -$43.20 scratch) under G3+ default preset
    res_jd_m = run_iron_condor_backtest(
        cache_dir,
        IronCondorBacktestRequest(
            ticker="SPX",
            start_date="2026-06-01",
            end_date="2026-12-08",
            tranche_mode="MORNING",
            wing_width=10.0,
        ),
    )
    assert res_jd_m.summary.losses == 1
    assert res_jd_m.summary.win_rate_pct >= 97.0

    # Verify Jun-Dec 2026 BOTH losses drop from 8 -> 4 (and severe >$500 losses drop 5 -> 1)
    res_jd_both = run_iron_condor_backtest(
        cache_dir,
        IronCondorBacktestRequest(
            ticker="SPX",
            start_date="2026-06-01",
            end_date="2026-12-08",
            tranche_mode="BOTH",
            wing_width=10.0,
        ),
    )
    assert res_jd_both.summary.losses == 4
    severe_losses = [t for t in res_jd_both.trades if t.limit_pnl <= -500.0]
    assert len(severe_losses) == 1

    # Verify full 5-year G3+ BOTH delivers 5/5 green years on BOTH Limit & Natural fills, PF >= 1.55
    res_5y = run_iron_condor_backtest(
        cache_dir,
        IronCondorBacktestRequest(
            ticker="SPX",
            tranche_mode="BOTH",
            wing_width=10.0,
        ),
    )
    assert res_5y.summary.green_years == 5
    assert res_5y.summary.total_years == 5
    assert all(y.natural_pnl > 0.0 for y in res_5y.yearly)
    assert res_5y.summary.profit_factor >= 1.55
    assert res_5y.summary.total_limit_pnl > 58_000.0
    assert res_5y.summary.total_natural_pnl > 48_000.0


def test_live_and_simulated_g3_plus_parity(tmp_path: Path) -> None:
    import asyncio
    from datetime import date as date_cls

    from app.db import Database
    from app.ingestion import CandleStore
    from app.live_alerts import LiveAlertEngine
    from app.models import CandleBar, RawMarketSnapshot
    from app.simulation import HistoricalBarSlice, HistoricalDayDataset, LiveAlertReplaySession
    from app.strategy import BlackoutConfigLoader

    def _ic_chain(exp_str: str, center: float) -> pl.DataFrame:
        ps, pl_k = center - 50.0, center - 60.0
        cs, cl_k = center + 50.0, center + 60.0
        return pl.DataFrame(
            {
                "expiration": [exp_str] * 4,
                "strike": [pl_k, ps, cs, cl_k],
                "right": ["P", "P", "C", "C"],
                "bid": [0.30, 1.15, 1.15, 0.30],
                "ask": [0.40, 1.25, 1.25, 0.40],
                "mid": [0.35, 1.20, 1.20, 0.35],
                "delta": [-0.08, -0.13, 0.13, 0.08],
                "gamma": [0.002, 0.004, 0.004, 0.002],
                "iv": [0.16, 0.16, 0.16, 0.16],
                "open_interest": [500.0, 900.0, 900.0, 500.0],
            }
        )

    async def _run_scenarios() -> None:
        scenarios = [
            # (date, aft_spot, vix_open, vix_aft, expect_morn, expect_aft)
            ("2026-06-05", 7000.0, 16.0, 16.2, False, True),   # 1st Fri NFP: Morning blocked, calm Afternoon allowed
            ("2026-06-08", 6940.0, 16.0, 16.2, True, False),   # Afternoon spot 6940 <= 6950P ref -> Afternoon blocked
            ("2026-06-09", 7000.0, 16.0, 17.5, True, False),   # Afternoon VIX +1.50 > +1.00 -> Afternoon blocked
            ("2026-06-10", 7000.0, 16.0, 16.4, True, True),    # Clean Wed -> BOTH allowed
        ]

        for idx, (d_str, aft_spot, vix_open, vix_aft, exp_m, exp_a) in enumerate(scenarios):
            y, m, d = (int(x) for x in d_str.split("-"))
            s_dir = tmp_path / f"sc_{idx}"
            s_dir.mkdir(parents=True, exist_ok=True)
            settings = Settings(
                mock_mode=True,
                database_path=str(s_dir / "test.db"),
                live_ticks_dir=str(s_dir / "ticks"),
                live_alert_strategy_mode="IRON_CONDOR",
                live_alert_execution_mode="LIVE_5S",
            )
            db = Database(settings.resolved_database_path)
            await db.init()
            blackouts = BlackoutConfigLoader(s_dir / "blackouts.json")
            engine = LiveAlertEngine(settings=settings, db=db, blackouts=blackouts, candle_store=CandleStore())

            bars_spec = [
                (8, 30, 7000.0, vix_open),
                (9, 10, 7005.0, vix_open),
                (9, 30, 6995.0, vix_open),
                (9, 45, 7000.0, vix_open),
                (12, 45, aft_spot, vix_aft),
                (14, 59, aft_spot, vix_aft),
            ]
            sim_bars: list[HistoricalBarSlice] = []
            for hh, mm, px, v_val in bars_spec:
                dt_utc = datetime(y, m, d, hh, mm, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
                ch = _ic_chain(d_str, px)
                await engine.process_snapshot(
                    RawMarketSnapshot(
                        timestamp=dt_utc,
                        ticker="SPX",
                        spot=px,
                        vix=v_val,
                        vix1d=13.5,
                        chain=ch,
                        source="THETADATA",
                    ),
                    blackout_windows=[],
                )
                sim_bars.append(
                    HistoricalBarSlice(
                        timestamp_utc=dt_utc,
                        spot=px,
                        vix=v_val,
                        vix1d=13.5,
                        candle=CandleBar(time=int(dt_utc.timestamp()), open=px, high=px + 1.0, low=px - 1.0, close=px),
                        chain=ch,
                    )
                )

            # Verify Live engine fired exact expected tranches
            assert (("SPX", d_str, "MORNING") in engine._ic_tranches_fired) is exp_m, f"Live MORNING mismatch on {d_str}"
            assert (("SPX", d_str, "AFTERNOON") in engine._ic_tranches_fired) is exp_a, f"Live AFTERNOON mismatch on {d_str}"

            # Verify Simulated replay engine fired exact same tranches (1:1 parity)
            ds = HistoricalDayDataset(
                ticker="SPX",
                sim_date=date_cls(y, m, d),
                interval="1m",
                bars=sim_bars,
            )
            sim = LiveAlertReplaySession(
                session_id=f"sim-{idx}",
                dataset=ds,
                settings=settings,
                blackouts=blackouts,
                strategy_mode="IRON_CONDOR",
            )
            for b_idx, b in enumerate(sim_bars):
                sim._step_bar(b, [], is_last_bar=(b_idx == len(sim_bars) - 1))
            assert ("MORNING" in sim._ic_tranches_fired) is exp_m, f"Sim MORNING mismatch on {d_str}"
            assert ("AFTERNOON" in sim._ic_tranches_fired) is exp_a, f"Sim AFTERNOON mismatch on {d_str}"

    asyncio.run(_run_scenarios())
