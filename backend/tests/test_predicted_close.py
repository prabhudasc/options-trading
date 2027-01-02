from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import EngineRuntime, create_app
from app.models import GexMetrics, GexProfilePoint, RawMarketSnapshot
from app.predicted_close import (
    build_post_moc_signal,
    build_predicted_close_history,
    compute_gex_predicted_close,
    evaluate_post_moc_live_status,
    evaluate_predicted_close_day,
    format_post_moc_alert_event,
    is_month_end_trading_day,
    settle_post_moc_signal,
)

CST = ZoneInfo("America/Chicago")


def _synthetic_chain(spot: float, exp: str = "2026-12-08", pos_magnet_strike: float = 7255.0) -> pl.DataFrame:
    rows = []
    for k in range(int(spot) - 30, int(spot) + 35, 5):
        kf = float(k)
        c_oi = 25000 if abs(kf - pos_magnet_strike) < 1 else 2000
        p_oi = 2000 if abs(kf - pos_magnet_strike) < 1 else 4000
        rows.append(
            {
                "strike": kf,
                "right": "C",
                "expiration": exp,
                "bid": 5.0,
                "ask": 5.2,
                "mid": 5.1,
                "delta": 0.45,
                "gamma": 0.02,
                "open_interest": c_oi,
            }
        )
        rows.append(
            {
                "strike": kf,
                "right": "P",
                "expiration": exp,
                "bid": 5.0,
                "ask": 5.2,
                "mid": 5.1,
                "delta": -0.45,
                "gamma": 0.02,
                "open_interest": p_oi,
            }
        )
    return pl.DataFrame(rows)


def test_gex_gravity_pulls_toward_positive_magnet_and_repels_negative_spike() -> None:
    # 1. Positive GEX magnet above spot -> pulls UP toward 7270
    g_pos = GexMetrics(
        net_gex=5.0e9,
        call_wall=7270.0,
        put_wall=7240.0,
        gamma_flip=7245.0,
        expected_move=12.0,
        profile=[
            GexProfilePoint(strike=7250.0, net_gex=100e6),
            GexProfilePoint(strike=7260.0, net_gex=150e6),
            GexProfilePoint(strike=7270.0, net_gex=900e6),
        ],
    )
    est_up = compute_gex_predicted_close(spot=7260.0, gex=g_pos, minutes_to_close=15)
    assert est_up["predicted_close"] > 7260.0
    assert est_up["primary_magnet_strike"] == 7270.0
    assert est_up["confidence"] == "HIGH"

    # 2. 2026-12-08 repeller setup: spot 7261 on -$2.55B repeller at 7260, below Gamma Flip 7264.1 -> pushes toward 7255
    g_repel = GexMetrics(
        net_gex=-1.5e9,
        call_wall=7255.0,
        put_wall=7260.0,
        gamma_flip=7264.1,
        expected_move=8.0,
        profile=[
            GexProfilePoint(strike=7250.0, net_gex=530e6),
            GexProfilePoint(strike=7255.0, net_gex=612e6),
            GexProfilePoint(strike=7260.0, net_gex=-2548e6),
            GexProfilePoint(strike=7265.0, net_gex=400e6),
        ],
    )
    est_dn = compute_gex_predicted_close(spot=7261.0, gex=g_repel, minutes_to_close=15)
    assert est_dn["predicted_close"] < 7261.0
    assert est_dn["repeller_strike"] == 7260.0

    # 3. At 0 minutes to close -> converges strictly to spot
    est_zero = compute_gex_predicted_close(spot=7255.25, gex=g_pos, minutes_to_close=0)
    assert est_zero["predicted_close"] == 7255.25


def test_evaluate_predicted_close_pre_window_and_parquet_settled(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    ticks_dir = tmp_path / "ticks"
    d_str = "2026-12-04"
    day_dir = cache_dir / f"SPX_{d_str}_1m"
    day_dir.mkdir(parents=True)

    # Build synthetic 14:40..14:59 CST bars + chains for 2026-12-04
    base_dt = datetime(2026, 12, 4, 14, 40, 0, tzinfo=CST).astimezone(timezone.utc)
    base_ep = int(base_dt.timestamp())
    bar_rows = []
    chain_frames = []
    for i in range(20):
        ep = base_ep + i * 60
        px = 7260.0 - 0.25 * i  # drifts from 7260 -> 7255.25
        bar_rows.append(
            {
                "bar_epoch": ep,
                "open": px,
                "high": px + 0.5,
                "low": px - 0.5,
                "close": px,
                "vix": 18.0,
                "vix1d": 14.0,
            }
        )
        chain_frames.append(_synthetic_chain(px, exp=d_str, pos_magnet_strike=7255.0).with_columns(pl.lit(ep).alias("bar_epoch")))

    pl.DataFrame(bar_rows).write_parquet(day_dir / "bars.parquet")
    pl.concat(chain_frames).write_parquet(day_dir / "chains.parquet")

    # 1. Historical settled day returns 15 rows (14:45..14:59 CST) with exact diff_pct math
    res = evaluate_predicted_close_day(
        ticker="SPX",
        date_str=d_str,
        live_ticks_dir=ticks_dir,
        cache_dir=cache_dir,
        now_utc=datetime(2026, 12, 8, 16, 0, 0, tzinfo=CST).astimezone(timezone.utc),
    )
    assert res.phase == "SETTLED"
    assert res.source == "THETADATA_CACHE"
    assert len(res.rows) == 15
    assert res.rows[0].time_cst == "14:45 CST"
    assert res.rows[-1].time_cst == "14:59 CST"
    assert res.summary.actual_close == 7255.25
    expected_pct = round(((7255.25 - res.rows[0].predicted_close) / res.rows[0].predicted_close) * 100.0, 4)
    assert res.rows[0].diff_pct == expected_pct

    # 2. PRE_WINDOW today (14:15 CST) shows countdown T-30m + live preview
    now_pre = datetime(2026, 12, 8, 14, 15, 0, tzinfo=CST).astimezone(timezone.utc)
    snap = RawMarketSnapshot(
        ticker="SPX",
        timestamp=now_pre,
        spot=7260.0,
        vix=19.0,
        vix1d=15.0,
        chain=_synthetic_chain(7260.0, exp="2026-12-08", pos_magnet_strike=7255.0),
    )
    pre_res = evaluate_predicted_close_day(
        ticker="SPX",
        date_str="2026-12-08",
        latest_snapshot=snap,
        live_ticks_dir=ticks_dir,
        cache_dir=cache_dir,
        now_utc=now_pre,
    )
    assert pre_res.phase == "PRE_WINDOW"
    assert pre_res.minutes_to_window == 30
    assert pre_res.preview is not None
    assert pre_res.rows == []

    # 3. Multi-day history scorecard computes summary & caches cleanly on disk
    hist = build_predicted_close_history(
        ticker="SPX",
        range_key="1M",
        cache_dir=cache_dir,
        live_ticks_dir=ticks_dir,
    )
    assert hist.summary.total_days == 1
    assert hist.rows[0].date == d_str
    assert (cache_dir / ".predicted_close_index_v1" / "_history_SPX_v1.pkl").exists()


def test_predicted_close_rest_endpoints(tmp_path: Path) -> None:
    settings = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "test_pc.db"),
        thetadata_cache_dir=str(tmp_path / "cache"),
        live_ticks_dir=str(tmp_path / "ticks"),
    )
    with TestClient(create_app(settings)) as client:
        r_day = client.get("/api/predicted-close?ticker=SPX")
        assert r_day.status_code == 200
        body = r_day.json()
        assert body["ticker"] == "SPX"
        assert "phase" in body
        assert "rows" in body

        r_hist = client.get("/api/predicted-close/history?ticker=SPX&range=1M")
        assert r_hist.status_code == 200
        hbody = r_hist.json()
        assert hbody["range_key"] == "1M"
        assert "summary" in hbody


def test_post_moc_signal_bull_put_bear_call_no_shock_and_settlement() -> None:
    z_chain = {
        "P": {
            7260.0: (2.30, 2.50, 2.40, -0.42),
            7255.0: (1.15, 1.30, 1.225, -0.24),
            7250.0: (0.40, 0.50, 0.45, -0.10),
            7245.0: (0.15, 0.25, 0.20, -0.05),
        },
        "C": {
            7255.0: (2.20, 2.40, 2.30, 0.41),
            7260.0: (1.10, 1.25, 1.175, 0.23),
            7265.0: (0.35, 0.45, 0.40, 0.09),
            7270.0: (0.12, 0.22, 0.17, 0.04),
        },
    }

    # 1. Buy Wave (+4.60 pts >= +3.5 pts) -> Bull Put Spread SELL 7260P / BUY 7250P + Conservative +5pt OTM 7255/7245P
    bull = build_post_moc_signal(
        session_date="2026-12-08",
        ticker="SPX",
        spot_1449=7257.0,
        spot_1451=7261.6,
        z_chain_1451=z_chain,
        expiration="2026-12-08",
        vix=18.0,
        vix1d=15.0,
    )
    assert bull.status == "SIGNAL_FIRED"
    assert bull.direction == "BULL_PUT_SPREAD"
    assert bull.right == "P"
    assert bull.short_strike == 7260.0
    assert bull.long_strike == 7250.0
    assert bull.credit_limit is not None and bull.credit_limit > 1.5
    assert bull.credit_natural is not None and bull.credit_natural == 1.8
    assert bull.catastrophe_sl_debit == round(bull.credit_limit * 3.0, 2)
    assert bull.conservative_otm is not None
    assert bull.conservative_otm.short_strike == 7255.0
    assert bull.conservative_otm.long_strike == 7245.0

    # Settle winning above 7260 -> BOTH primary and conservative OTM win
    settled_win = settle_post_moc_signal(bull, 7264.0)
    assert settled_win.status == "SETTLED"
    assert settled_win.is_win is True
    assert settled_win.settled_limit_pnl == round(bull.credit_limit * 100.0 - 2.60, 2)
    assert settled_win.conservative_otm is not None
    assert settled_win.conservative_otm.is_win is True

    # Settle at 7256 -> Primary ATM loses (-4pt payout), Conservative +5pt OTM (7255P) STILL WINS!
    settled_cushion_save = settle_post_moc_signal(bull, 7256.0)
    assert settled_cushion_save.is_win is False
    assert settled_cushion_save.conservative_otm is not None
    assert settled_cushion_save.conservative_otm.is_win is True

    # 2. Sell Wave (-4.20 pts <= -3.5 pts) -> Bear Call Spread SELL 7255C / BUY 7265C + Conservative OTM 7260/7270C
    bear = build_post_moc_signal(
        session_date="2026-12-08",
        ticker="SPX",
        spot_1449=7258.0,
        spot_1451=7253.8,
        z_chain_1451=z_chain,
        expiration="2026-12-08",
        vix=18.0,
        vix1d=15.0,
    )
    assert bear.status == "SIGNAL_FIRED"
    assert bear.direction == "BEAR_CALL_SPREAD"
    assert bear.right == "C"
    assert bear.short_strike == 7255.0
    assert bear.long_strike == 7265.0
    assert bear.conservative_otm is not None
    assert bear.conservative_otm.short_strike == 7260.0
    assert bear.conservative_otm.long_strike == 7270.0

    ev = format_post_moc_alert_event(bear, ticker="SPX", timestamp_iso="2026-12-08T20:51:05+00:00")
    assert ev.event_type == "NEW_TICKET"
    assert ev.details["source_tag"] == "POST_MOC"
    assert ev.details["primary_10w"] == "7255/7265C (10-Wide)"
    assert "7260/7270C" in ev.details["conservative_otm_10w"]
    assert "3.0×" in ev.details["catastrophe_sl"]
    assert "CONSERVATIVE (+5pt OTM" in ev.message

    # 3. Sub-threshold move (+2.0 pts < 3.5 pts) -> NO_SHOCK
    quiet = build_post_moc_signal(
        session_date="2026-12-08",
        ticker="SPX",
        spot_1449=7258.0,
        spot_1451=7260.0,
        z_chain_1451=z_chain,
        expiration="2026-12-08",
    )
    assert quiet.status == "NO_SHOCK"
    assert quiet.short_strike is None

    # 4. Option A Guard: Month-End last trading day -> STAND DOWN (even with +5.0 pt shock & Contango)
    assert is_month_end_trading_day("2026-12-31") is True
    assert is_month_end_trading_day("2026-10-30") is True   # Oct 31, 2026 is Saturday
    assert is_month_end_trading_day("2026-12-08") is False
    me_blocked = build_post_moc_signal(
        session_date="2026-12-31",
        ticker="SPX",
        spot_1449=7256.0,
        spot_1451=7261.0,
        z_chain_1451=z_chain,
        expiration="2026-12-31",
        vix=17.5,
        vix1d=14.0,
    )
    assert me_blocked.status == "NO_SHOCK"
    assert "Month-End" in me_blocked.headline

    # 5. Option A Guard: VIX Backwardation (VIX1D >= VIX) -> STAND DOWN
    back_blocked = build_post_moc_signal(
        session_date="2026-12-08",
        ticker="SPX",
        spot_1449=7256.0,
        spot_1451=7261.0,
        z_chain_1451=z_chain,
        expiration="2026-12-08",
        vix=18.0,
        vix1d=19.2,
    )
    assert back_blocked.status == "NO_SHOCK"
    assert "Backwardation" in back_blocked.headline

    # 6. Option A+ Pass: Non-Month-End + Contango + Counter-Day Surprise (day down -> bull shock) + 14:50 bar >= 1.5p -> SIGNAL_FIRED
    contango_ok = build_post_moc_signal(
        session_date="2026-12-08",
        ticker="SPX",
        spot_1449=7256.0,
        spot_1451=7261.0,
        z_chain_1451=z_chain,
        expiration="2026-12-08",
        vix=18.0,
        vix1d=15.2,
        day_open=7275.0,   # SPX down -19 pts on day -> +5 pt bull shock is Counter-Day Surprise!
        spot_1450=7257.0,  # 14:50 bar contributed +4.0 pts >= 1.5 pts!
    )
    assert contango_ok.status == "SIGNAL_FIRED"

    # 6b. Option A+ Guard: Same-Day Trend Shock (SPX already UP +20 pts -> bull shock) -> STAND DOWN
    same_day_blocked = build_post_moc_signal(
        session_date="2026-12-08",
        ticker="SPX",
        spot_1449=7256.0,
        spot_1451=7261.0,
        z_chain_1451=z_chain,
        expiration="2026-12-08",
        vix=18.0,
        vix1d=15.2,
        day_open=7236.0,   # SPX already up +20 pts on day -> same-direction shock blocked!
        spot_1450=7257.0,
    )
    assert same_day_blocked.status == "NO_SHOCK"
    assert "Same-Day Trend" in same_day_blocked.headline

    # 6c. Option A+ Guard: Weak 14:50 MOC Bar (< 1.5 pts, like 2026-12-03 pre-14:50 drift) -> STAND DOWN
    weak_bar50_blocked = build_post_moc_signal(
        session_date="2026-12-08",
        ticker="SPX",
        spot_1449=7256.0,
        spot_1451=7261.0,
        z_chain_1451=z_chain,
        expiration="2026-12-08",
        vix=18.0,
        vix1d=15.2,
        day_open=7275.0,
        spot_1450=7260.2,  # Only +0.8 pt on 14:50 bar (< 1.5 pt gate)
    )
    assert weak_bar50_blocked.status == "NO_SHOCK"
    assert "Weak 14:50 MOC Bar" in weak_bar50_blocked.headline

    # 7. Live status immediately surfaces Month-End and Backwardation stand-downs before 14:51 CST
    snap_me = RawMarketSnapshot(
        ticker="SPX",
        timestamp=datetime(2026, 12, 31, 18, 0, 0, tzinfo=timezone.utc),  # 12:00 CST on Dec 31
        spot=7260.0,
        vix=16.0,
        vix1d=13.0,
        chain=pl.DataFrame(),
        source="THETADATA",
    )
    live_me = evaluate_post_moc_live_status(ticker="SPX", latest_snapshot=snap_me)
    assert live_me.status == "NO_SHOCK"
    assert "Month-End" in live_me.headline

    snap_bw = RawMarketSnapshot(
        ticker="SPX",
        timestamp=datetime(2026, 12, 8, 18, 0, 0, tzinfo=timezone.utc),  # 12:00 CST on Dec 8
        spot=7260.0,
        vix=18.0,
        vix1d=20.5,
        chain=pl.DataFrame(),
        source="THETADATA",
    )
    live_bw = evaluate_post_moc_live_status(ticker="SPX", latest_snapshot=snap_bw)
    assert live_bw.status == "NO_SHOCK"
    assert "Backwardation" in live_bw.headline


def test_post_moc_auto_alert_fires_once_and_respects_1454_cutoff(tmp_path: Path) -> None:
    import asyncio

    def _chain_for_moc(exp: str = "2026-12-08") -> pl.DataFrame:
        return pl.DataFrame(
            [
                {"strike": 7260.0, "right": "P", "expiration": exp, "bid": 2.30, "ask": 2.50, "mid": 2.40, "delta": -0.42, "gamma": 0.02, "open_interest": 5000},
                {"strike": 7250.0, "right": "P", "expiration": exp, "bid": 0.40, "ask": 0.50, "mid": 0.45, "delta": -0.10, "gamma": 0.01, "open_interest": 4000},
                {"strike": 7265.0, "right": "C", "expiration": exp, "bid": 2.10, "ask": 2.30, "mid": 2.20, "delta": 0.40, "gamma": 0.02, "open_interest": 5000},
                {"strike": 7275.0, "right": "C", "expiration": exp, "bid": 0.35, "ask": 0.45, "mid": 0.40, "delta": 0.10, "gamma": 0.01, "open_interest": 4000},
            ]
        )

    async def _run() -> None:
        settings = Settings(
            mock_mode=True,
            database_path=str(tmp_path / "test_pm_auto.db"),
            thetadata_cache_dir=str(tmp_path / "cache"),
            live_ticks_dir=str(tmp_path / "ticks"),
        )
        rt = EngineRuntime(settings)
        await rt.db.init()
        await rt.alerts.start()
        try:
            # 1. Lock EXACT 14:49:00 CST baseline spot (7257.0) — subsequent 14:49:50 tick must NOT overwrite it
            t1449_open = datetime(2026, 12, 8, 14, 49, 2, tzinfo=CST).astimezone(timezone.utc)
            snap49_open = RawMarketSnapshot(
                ticker="SPX", timestamp=t1449_open, spot=7257.0, vix=19.0, vix1d=15.0,
                chain=_chain_for_moc(), source="THETADATA",
            )
            await rt._evaluate_post_moc_auto_alert(snap49_open, t1449_open, wall_now_utc=t1449_open)
            t1449_late = datetime(2026, 12, 8, 14, 49, 50, tzinfo=CST).astimezone(timezone.utc)
            snap49_late = RawMarketSnapshot(
                ticker="SPX", timestamp=t1449_late, spot=7260.0, vix=19.0, vix1d=15.0,
                chain=_chain_for_moc(), source="THETADATA",
            )
            await rt._evaluate_post_moc_auto_alert(snap49_late, t1449_late, wall_now_utc=t1449_late)
            assert rt._post_moc_1449_spot[("SPX", "2026-12-08")] == 7257.0
            assert "2026-12-08" not in rt._post_moc_fired_by_date

            # 2. Delayed-feed wall-clock guard blocks firing if wall clock is >= 14:54:00 CST
            t1451 = datetime(2026, 12, 8, 14, 51, 5, tzinfo=CST).astimezone(timezone.utc)
            t1454_wall = datetime(2026, 12, 8, 14, 54, 5, tzinfo=CST).astimezone(timezone.utc)
            snap51 = RawMarketSnapshot(
                ticker="SPX", timestamp=t1451, spot=7262.0, vix=19.0, vix1d=15.0,
                chain=_chain_for_moc(), source="THETADATA",
            )
            await rt._evaluate_post_moc_auto_alert(snap51, t1451, wall_now_utc=t1454_wall)
            assert "2026-12-08" not in rt._post_moc_fired_by_date

            # 3. Live on-time 14:51 CST snapshot fires 1x/day and persists AlertEvent with source_tag=POST_MOC
            await rt._evaluate_post_moc_auto_alert(snap51, t1451, wall_now_utc=t1451)
            assert "2026-12-08" in rt._post_moc_fired_by_date
            fired = rt._post_moc_fired_by_date["2026-12-08"]
            assert fired.signal.direction == "BULL_PUT_SPREAD"
            assert fired.signal.short_strike == 7260.0
            assert fired.signal.long_strike == 7250.0

            # 4. Second snapshot at 14:52 CST does NOT duplicate
            t1452 = datetime(2026, 12, 8, 14, 52, 5, tzinfo=CST).astimezone(timezone.utc)
            await rt._evaluate_post_moc_auto_alert(snap51, t1452, wall_now_utc=t1452)
            db_alerts = await rt.db.get_recent_alerts(limit=10)
            pm_alerts = [a for a in db_alerts if a.details.get("source_tag") == "POST_MOC"]
            assert len(pm_alerts) == 1
            assert pm_alerts[0].event_type == "NEW_TICKET"

            # 5. Snapshot at 15:00 CST settles the fired spread
            t1500 = datetime(2026, 12, 8, 15, 0, 5, tzinfo=CST).astimezone(timezone.utc)
            snap1500 = RawMarketSnapshot(
                ticker="SPX", timestamp=t1500, spot=7265.0, vix=19.0, vix1d=15.0,
                chain=_chain_for_moc(), source="THETADATA",
            )
            await rt._evaluate_post_moc_auto_alert(snap1500, t1500, wall_now_utc=t1500)
            assert rt._post_moc_fired_by_date["2026-12-08"].signal.status == "SETTLED"
            assert rt._post_moc_fired_by_date["2026-12-08"].signal.is_win is True
        finally:
            await rt.alerts.stop()
            await rt.db.close()

    asyncio.run(_run())
