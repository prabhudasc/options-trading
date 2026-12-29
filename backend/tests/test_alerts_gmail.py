from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.alerts import LIVE_GMAIL_SOURCE_TAGS, AlertDispatcher
from app.config import Settings
from app.db import Database
from app.main import create_app
from app.models import AlertEvent

CENTRAL_TZ = ZoneInfo("America/Chicago")


async def test_gmail_smtp_dispatch_and_scope_filtering(tmp_path: Path) -> None:
    settings = Settings(
        mock_mode=False,
        database_path=str(tmp_path / "gmail_test.db"),
        gmail_smtp_user="trader@gmail.com",
        gmail_app_password="abcd efgh ijkl mnop",
        gmail_alert_to="trader@gmail.com, backup@gmail.com",
        gmail_alert_scope="ALL",
    )
    db = Database(settings.resolved_database_path)
    await db.init()
    # Monday 2026-12-07 14:30:15 CST (inside live RTH session)
    live_now = datetime(2026, 12, 7, 14, 30, 15, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    dispatcher = AlertDispatcher(settings, db, now_fn=lambda: live_now)
    assert dispatcher.webhooks_configured is True

    mock_smtp = MagicMock()
    mock_smtp_cm = MagicMock()
    mock_smtp_cm.__enter__.return_value = mock_smtp

    ev_last30m = AlertEvent(
        timestamp="2026-12-07T20:30:15Z",
        ticker="SPX",
        event_type="NEW_TICKET",
        strategy="BEAR_CALL_SPREAD",
        title="LAST 30 MINS (14:30 CST) • BEAR CALL SPREAD 6020/6030C",
        message="10-Wide Primary: SELL 6020C / BUY 6030C @ $1.66 Limit",
        details={"source_tag": "LAST_30_MINS", "primary_10w": "6020/6030C", "alt_5w": "6020/6025C"},
    )
    ev_exit = AlertEvent(
        timestamp="2026-12-07T16:10:00Z",
        ticker="SPX",
        event_type="EXIT_TAKE_PROFIT",
        strategy="LONG_CALL",
        title="TP Hit",
        message="Closed Long Call at profit target",
        details={"source_tag": "LIVE_ALERTS"},
    )

    try:
        with patch("app.alerts.smtplib.SMTP_SSL", return_value=mock_smtp_cm) as smtp_cls:
            sent = await dispatcher._send_all(ev_last30m)
            assert sent is True
            smtp_cls.assert_called_once()
            # Spaces stripped cleanly from Google App Password
            mock_smtp.login.assert_called_once_with("trader@gmail.com", "abcdefghijklmnop")
            mock_smtp.send_message.assert_called_once()
            sent_msg = mock_smtp.send_message.call_args[0][0]
            assert sent_msg["Subject"] == "[3K #4 LAST-30M] [SPX] LAST 30 MINS (14:30 CST) • BEAR CALL SPREAD 6020/6030C"
            assert "trader@gmail.com" in sent_msg["To"]
            assert "backup@gmail.com" in sent_msg["To"]

        # Scope checks
        assert dispatcher._should_send_gmail(ev_exit) is True

        settings_l30 = settings.model_copy(update={"gmail_alert_scope": "LAST_30_MINS"})
        disp_l30 = AlertDispatcher(settings_l30, db, now_fn=lambda: live_now)
        assert disp_l30._should_send_gmail(ev_last30m) is True
        assert disp_l30._should_send_gmail(ev_exit) is False

        settings_entries = settings.model_copy(update={"gmail_alert_scope": "ENTRIES_ONLY"})
        disp_entries = AlertDispatcher(settings_entries, db, now_fn=lambda: live_now)
        assert disp_entries._should_send_gmail(ev_last30m) is True
        assert disp_entries._should_send_gmail(ev_exit) is False
    finally:
        await db.close()


async def test_gmail_hard_blocks_mock_simulated_historical_after_hours_and_legacy_tickets(tmp_path: Path) -> None:
    db = Database(tmp_path / "gmail_guards.db")
    await db.init()
    live_now = datetime(2026, 12, 7, 12, 0, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)  # Monday 12:00 CST
    live_ts = live_now.strftime("%Y-%m-%dT%H:%M:%SZ")

    live_settings = Settings(
        mock_mode=False,
        database_path=str(tmp_path / "gmail_guards.db"),
        gmail_smtp_user="trader@gmail.com",
        gmail_app_password="abcd efgh ijkl mnop",
        gmail_alert_scope="ENTRIES_ONLY",
    )
    disp_live = AlertDispatcher(live_settings, db, now_fn=lambda: live_now)

    try:
        # 1. All 7 official live desks PASS during live Mon–Fri RTH on today's trading day
        for tag in sorted(LIVE_GMAIL_SOURCE_TAGS):
            ev = AlertEvent(
                timestamp=live_ts,
                ticker="SPX",
                event_type="NEW_TICKET",
                strategy="BEAR_CALL_SPREAD",
                title=f"LIVE {tag}",
                message="Live desk alert",
                details={"source_tag": tag, "session_date": "2026-12-07"},
            )
            assert disp_live._should_send_gmail(ev) is True, f"Expected live desk {tag} to pass Gmail guard"

        # Desk 1 (LiveAlertEngine) also passes via live_alert_id without source_tag
        ev_live_engine = AlertEvent(
            timestamp=live_ts,
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="IRON_CONDOR",
            title="Live IC",
            message="Live IC",
            details={"live_alert_id": 42},
        )
        assert disp_live._should_send_gmail(ev_live_engine) is True

        # 2. MOCK_MODE=true ALWAYS blocks Gmail even for an official desk event
        mock_settings = live_settings.model_copy(update={"mock_mode": True})
        disp_mock = AlertDispatcher(mock_settings, db, now_fn=lambda: live_now)
        assert disp_mock._should_send_gmail(ev_live_engine) is False

        # 3. Simulated / Historical / Backtest / Replay / Cache metadata ALWAYS blocked
        for bad_details in [
            {"source_tag": "CROWDED_FLOW", "is_simulated": True},
            {"source_tag": "CROWDED_FLOW", "is_historical": True},
            {"source_tag": "SIM_LAST_30_MINS"},
            {"source_tag": "LAST_30_MINS", "mode": "SIMULATED"},
            {"source_tag": "MIDDAY_BUTTERFLY", "source": "THETADATA_CACHE"},
            {"source_tag": "POST_MOC", "origin": "HISTORICAL_BACKTEST"},
        ]:
            ev_bad = AlertEvent(
                timestamp=live_ts,
                ticker="SPX",
                event_type="NEW_TICKET",
                strategy="BEAR_CALL_SPREAD",
                title="Sim/Hist",
                message="Should never email",
                details=bad_details,
            )
            assert disp_live._should_send_gmail(ev_bad) is False

        # 4. Legacy Live Terminal paper ticket (no source_tag, no live_alert_id) -> BLOCKED
        ev_legacy = AlertEvent(
            timestamp=live_ts,
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="IRON_CONDOR",
            title="Legacy Live Terminal Paper Ticket",
            message="Paper ticket",
            details={"spot": 7400.0},
        )
        assert disp_live._should_send_gmail(ev_legacy) is False

        # 5. Historical date (not today's CST trading day) -> BLOCKED
        ev_old_date = AlertEvent(
            timestamp="2026-12-04T18:00:00Z",
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="BEAR_CALL_SPREAD",
            title="Old Replay",
            message="Historical",
            details={"source_tag": "CROWDED_FLOW", "session_date": "2026-12-04"},
        )
        assert disp_live._should_send_gmail(ev_old_date) is False

        # 6. Weekend (Saturday), Pre-market (08:15 CST), and After-hours (15:20 CST) -> BLOCKED
        for off_dt in [
            datetime(2026, 12, 5, 12, 0, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc),  # Saturday
            datetime(2026, 12, 7, 8, 15, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc),  # Pre-market
            datetime(2026, 12, 7, 15, 20, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc),  # After-hours
        ]:
            disp_off = AlertDispatcher(live_settings, db, now_fn=lambda d=off_dt: d)
            ev_off = AlertEvent(
                timestamp=off_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                ticker="SPX",
                event_type="NEW_TICKET",
                strategy="BEAR_CALL_SPREAD",
                title="Off-Hours",
                message="Should not email",
                details={"source_tag": "CROWDED_FLOW"},
            )
            assert disp_off._should_send_gmail(ev_off) is False
    finally:
        await db.close()


def test_gmail_config_secret_redaction_and_test_email_endpoint(tmp_path: Path) -> None:
    # 1. Unconfigured returns 400 on /api/alerts/test-email
    settings_off = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "gmail_off.db"),
        thetadata_cache_dir=str(tmp_path / "empty_cache"),
        gmail_smtp_user="",
        gmail_app_password="",
        gmail_alert_to="",
    )
    with TestClient(create_app(settings_off)) as client:
        cfg = client.get("/api/config").json()
        assert cfg["gmail_configured"] is False
        assert "gmail_app_password" not in cfg
        r_fail = client.post("/api/alerts/test-email")
        assert r_fail.status_code == 400

    # 2. Configured returns 200 on /api/alerts/test-email and never leaks password
    settings_on = Settings(
        mock_mode=True,
        database_path=str(tmp_path / "gmail_on.db"),
        thetadata_cache_dir=str(tmp_path / "empty_cache"),
        gmail_smtp_user="trader@gmail.com",
        gmail_app_password="secret app pass",
        gmail_alert_scope="ALL",
    )
    mock_smtp_cm = MagicMock()
    mock_smtp_cm.__enter__.return_value = MagicMock()
    with patch("app.alerts.smtplib.SMTP_SSL", return_value=mock_smtp_cm):
        with TestClient(create_app(settings_on)) as client:
            cfg = client.get("/api/config").json()
            assert cfg["gmail_configured"] is True
            assert cfg["gmail_alert_scope"] == "ALL"
            assert "gmail_app_password" not in cfg
            r_ok = client.post("/api/alerts/test-email")
            assert r_ok.status_code == 200
            assert r_ok.json()["ok"] is True


async def test_three_k_challenge_gmail_scope_filtering_and_subject_prefixes(tmp_path: Path) -> None:
    settings = Settings(
        mock_mode=False,
        database_path=str(tmp_path / "gmail_3k.db"),
        gmail_smtp_user="trader@gmail.com",
        gmail_app_password="abcd efgh ijkl mnop",
        gmail_alert_scope="THREE_K_CHALLENGE",
    )
    db = Database(settings.resolved_database_path)
    await db.init()
    live_now = datetime(2026, 12, 7, 13, 30, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    live_ts = live_now.strftime("%Y-%m-%dT%H:%M:%SZ")
    disp = AlertDispatcher(settings, db, now_fn=lambda: live_now)

    try:
        # Rank #1-#5 entries & exits MUST PASS + carry Rank subject prefixes
        allowed_cases = [
            ("VERTICAL_DESK", "NEW_TICKET", {"source_tag": "VERTICAL_DESK"}, "[3K #1 VERTICAL]"),
            ("VERTICAL_DESK", "EXIT_TAKE_PROFIT", {"source_tag": "VERTICAL_DESK"}, "[3K #1 VERTICAL]"),
            ("MIDDAY_BUTTERFLY", "NEW_TICKET", {"source_tag": "MIDDAY_BUTTERFLY"}, "[3K #2 FLY]"),
            ("WALL_BREAK", "NEW_TICKET", {"source_tag": "WALL_BREAK"}, "[3K #3 WALL-BREAK]"),
            ("LAST_30_MINS", "NEW_TICKET", {"source_tag": "LAST_30_MINS"}, "[3K #4 LAST-30M]"),
            ("GAMMA_FLIP", "NEW_TICKET", {"source_tag": "GAMMA_FLIP"}, "[3K #5 GAMMA-FLIP]"),
            ("GAMMA_FLIP", "EXIT_STOP_LOSS", {"source_tag": "GAMMA_FLIP"}, "[3K #5 GAMMA-FLIP]"),
        ]
        for tag, ev_type, details, expected_prefix in allowed_cases:
            ev = AlertEvent(
                timestamp=live_ts,
                ticker="SPX",
                event_type=ev_type,
                strategy="BEAR_CALL_SPREAD",
                title=f"Test {tag}",
                message="Live 3K desk alert",
                details=details,
            )
            assert disp._should_send_gmail(ev) is True, f"Expected {tag} ({ev_type}) to pass THREE_K_CHALLENGE"
            msg = disp._build_gmail_message(ev)
            assert msg["Subject"].startswith(expected_prefix), f"Unexpected subject: {msg['Subject']}"

        # Month-End Strangle: BONUS_1445 MUST PASS as 3K #6, while PRIMARY_1030 MUST BE BLOCKED on 3K (passes 5K)
        ev_me_primary = AlertEvent(
            timestamp=live_ts,
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="LONG_STRANGLE",
            title="LONG STRANGLE (MONTH-END · PRIMARY_1030)",
            message="Month-End 10:30 Primary is 5K only",
            details={"source_tag": "LONG_STRANGLE_ME", "tranche": "PRIMARY_1030"},
        )
        assert disp._is_three_k_challenge_event(ev_me_primary) is False
        assert disp._is_five_k_challenge_event(ev_me_primary) is True
        assert disp._should_send_gmail(ev_me_primary) is False

        ev_me_bonus = AlertEvent(
            timestamp=live_ts,
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="LONG_STRANGLE",
            title="LONG STRANGLE (MONTH-END · BONUS_1445)",
            message="Month-End 14:45 Bonus is 3K #6 and 5K #2",
            details={"source_tag": "LONG_STRANGLE_ME", "tranche": "BONUS_1445"},
        )
        assert disp._is_three_k_challenge_event(ev_me_bonus) is True
        assert disp._is_five_k_challenge_event(ev_me_bonus) is True
        assert disp._should_send_gmail(ev_me_bonus) is True
        assert disp._build_gmail_message(ev_me_bonus)["Subject"].startswith("[3K #6 ME-14:45]")

        # Mid-Morning GEX is 5K #6 (passes 5K, blocked on 3K)
        ev_mmg = AlertEvent(
            timestamp=live_ts,
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="BULL_PUT_SPREAD",
            title="M2 · 10:30 Bull Put",
            message="Mid-Morning GEX is 5K #6",
            details={"source_tag": "MID_MORNING_GEX", "tranche": "M2_1030_BPS"},
        )
        assert disp._is_three_k_challenge_event(ev_mmg) is False
        assert disp._is_five_k_challenge_event(ev_mmg) is True
        assert disp._should_send_gmail(ev_mmg) is False

        # Vertical Desk V1 (09:30 Bull Call Debit) MUST BE BLOCKED in both 3K and 5K Challenge modes
        ev_v1 = AlertEvent(
            timestamp=live_ts,
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="BULL_CALL_DEBIT",
            title="V1 · 09:30 Bull Call Debit · Buy 7490C / Sell 7500C",
            message="Vertical Desk V1 switched off for 3K and 5K Challenge",
            details={"source_tag": "VERTICAL_DESK", "tranche": "V1_0930_CALL_DEBIT"},
        )
        assert disp._is_three_k_challenge_event(ev_v1) is False
        assert disp._is_five_k_challenge_event(ev_v1) is False
        assert disp._should_send_gmail(ev_v1) is False

        # Vertical Desk V3 & V4 MUST STILL PASS in both 3K and 5K Challenge modes
        for tr_ok in ("V3_1330_PUT_DEBIT", "V4_1330_PUT_CREDIT"):
            ev_v_ok = AlertEvent(
                timestamp=live_ts,
                ticker="SPX",
                event_type="NEW_TICKET",
                strategy="BULL_PUT_SPREAD",
                title=f"Vertical {tr_ok}",
                message="Vertical Desk V3/V4 active for 3K & 5K",
                details={"source_tag": "VERTICAL_DESK", "tranche": tr_ok},
            )
            assert disp._is_three_k_challenge_event(ev_v_ok) is True
            assert disp._is_five_k_challenge_event(ev_v_ok) is True
            assert disp._should_send_gmail(ev_v_ok) is True

        # All other non-3K desks MUST BE BLOCKED in THREE_K_CHALLENGE mode
        for other_tag in [
            "LIVE_ALERTS",
            "IRON_CONDOR",
            "LONG_STRANGLE_ME",
            "POST_MOC",
            "LAST_5_MINS",
            "CROWDED_FLOW",
            "MIDDAY_DIAGONAL",
            "BWB_DESK",
            "NON_ME_STRANGLE",
            "CALL_CONDOR_PIN",
            "CALENDAR_DESK",
        ]:
            ev_other = AlertEvent(
                timestamp=live_ts,
                ticker="SPX",
                event_type="NEW_TICKET",
                strategy="BEAR_CALL_SPREAD",
                title=f"Other {other_tag}",
                message="Should be muted in 3K mode",
                details={"source_tag": other_tag},
            )
            assert disp._should_send_gmail(ev_other) is False, f"Expected {other_tag} to be blocked in 3K mode"

        # Switching to OFF blocks everything, even Rank #1
        await disp.set_gmail_alert_scope("OFF")
        ev_v1 = AlertEvent(
            timestamp=live_ts,
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="BEAR_PUT_DEBIT",
            title="V3 Put Debit",
            message="Test",
            details={"source_tag": "VERTICAL_DESK"},
        )
        assert disp._should_send_gmail(ev_v1) is False

        # Switching to ALL restores non-3K desks and persists across dispatcher restarts
        await disp.set_gmail_alert_scope("ALL")
        ev_l30 = AlertEvent(
            timestamp=live_ts,
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="BEAR_CALL_SPREAD",
            title="Last 30m",
            message="Test",
            details={"source_tag": "LAST_30_MINS"},
        )
        assert disp._should_send_gmail(ev_l30) is True

        disp_restarted = AlertDispatcher(settings, db, now_fn=lambda: live_now)
        await disp_restarted.start()
        try:
            assert disp_restarted.gmail_alert_scope == "ALL"
        finally:
            await disp_restarted.stop()
    finally:
        await db.close()


def test_email_config_api_persists_scope(tmp_path: Path) -> None:
    db_file = str(tmp_path / "email_cfg_api.db")
    settings = Settings(
        mock_mode=True,
        database_path=db_file,
        thetadata_cache_dir=str(tmp_path / "empty_cache"),
        gmail_smtp_user="trader@gmail.com",
        gmail_app_password="secret app pass",
        gmail_alert_scope="THREE_K_CHALLENGE",
    )
    # Default is THREE_K_CHALLENGE
    with TestClient(create_app(settings)) as client:
        r0 = client.get("/api/alerts/email-config")
        assert r0.status_code == 200
        assert r0.json()["gmail_alert_scope"] == "THREE_K_CHALLENGE"

        r1 = client.put("/api/alerts/email-config", json={"gmail_alert_scope": "OFF"})
        assert r1.status_code == 200
        assert r1.json()["gmail_alert_scope"] == "OFF"

        r_bad = client.put("/api/alerts/email-config", json={"gmail_alert_scope": "BOGUS"})
        assert r_bad.status_code == 400

    # Persisted across restart
    with TestClient(create_app(settings)) as client2:
        r2 = client2.get("/api/alerts/email-config")
        assert r2.status_code == 200
        assert r2.json()["gmail_alert_scope"] == "OFF"


async def test_five_k_challenge_gmail_scope_and_shared_3k_5k_dedupe(tmp_path: Path) -> None:
    settings = Settings(
        mock_mode=False,
        database_path=str(tmp_path / "gmail_5k.db"),
        gmail_smtp_user="trader@gmail.com",
        gmail_app_password="abcd efgh ijkl mnop",
        gmail_alert_scope="THREE_K_CHALLENGE",
    )
    db = Database(settings.resolved_database_path)
    await db.init()
    live_now = datetime(2026, 12, 7, 13, 30, 0, tzinfo=CENTRAL_TZ).astimezone(timezone.utc)
    live_ts = live_now.strftime("%Y-%m-%dT%H:%M:%SZ")
    disp = AlertDispatcher(settings, db, now_fn=lambda: live_now)

    try:
        # Opt-in default: five_k_alerts_mail is False
        assert disp.five_k_alerts_mail is False

        # 1. 5K ONLY (3K=OFF, 5K=ON, Cons=OFF) -> FIVE_K_CHALLENGE
        scope = await disp.set_email_toggles(False, False, True)
        assert scope == "FIVE_K_CHALLENGE"
        assert disp.three_k_alerts_mail is False
        assert disp.five_k_alerts_mail is True
        assert disp.consolidated_alerts_mail is False

        five_k_cases = [
            ("MIDDAY_BUTTERFLY", {"source_tag": "MIDDAY_BUTTERFLY"}, "[5K #1 FLY]"),
            ("LONG_STRANGLE_ME", {"source_tag": "LONG_STRANGLE_ME", "tranche": "PRIMARY_1030"}, "[5K #2 ME-STRANGLE]"),
            ("LONG_STRANGLE_ME", {"source_tag": "LONG_STRANGLE_ME", "tranche": "BONUS_1445"}, "[5K #2 ME-STRANGLE]"),
            ("VERTICAL_DESK", {"source_tag": "VERTICAL_DESK"}, "[5K #3 VERTICAL]"),
            ("WALL_BREAK", {"source_tag": "WALL_BREAK"}, "[5K #4 WALL-BREAK]"),
            ("LAST_30_MINS", {"source_tag": "LAST_30_MINS"}, "[5K #5 LAST-30M]"),
        ]
        for tag, details, expected_prefix in five_k_cases:
            ev = AlertEvent(
                timestamp=live_ts,
                ticker="SPX",
                event_type="NEW_TICKET",
                strategy="BEAR_CALL_SPREAD",
                title=f"5K {tag}",
                message="Live 5K alert",
                details=details,
            )
            assert disp._should_send_gmail(ev) is True, f"Expected {tag} to pass FIVE_K_CHALLENGE"
            msg = disp._build_gmail_message(ev)
            assert msg["Subject"].startswith(expected_prefix), f"Unexpected subject: {msg['Subject']}"

        # Gamma-Flip & other non-5K desks MUST BE BLOCKED in FIVE_K_CHALLENGE mode
        for blocked_tag in ("GAMMA_FLIP", "IRON_CONDOR", "OPENING_DIP_FADE", "POST_MOC"):
            ev_blk = AlertEvent(
                timestamp=live_ts,
                ticker="SPX",
                event_type="NEW_TICKET",
                strategy="LONG_CALL",
                title=f"Blocked {blocked_tag}",
                message="Should be blocked",
                details={"source_tag": blocked_tag},
            )
            assert disp._should_send_gmail(ev_blk) is False

        # 2. Both 3K=ON and 5K=ON (Cons=OFF) -> union of 6 desks with combined [3K/5K ...] subjects & 1 deduped email
        await disp.set_email_toggles(True, False, True)
        assert disp.three_k_alerts_mail is True
        assert disp.five_k_alerts_mail is True

        shared_cases = [
            ("MIDDAY_BUTTERFLY", "[3K/5K #1 FLY]"),
            ("VERTICAL_DESK", "[3K/5K #3 VERTICAL]"),
            ("WALL_BREAK", "[3K/5K #4 WALL-BREAK]"),
            ("LAST_30_MINS", "[3K/5K #5 LAST-30M]"),
            ("GAMMA_FLIP", "[3K #5 GAMMA-FLIP]"),
            ("LONG_STRANGLE_ME", "[5K #2 ME-STRANGLE]"),
        ]
        for tag, expected_prefix in shared_cases:
            ev = AlertEvent(
                timestamp=live_ts,
                ticker="SPX",
                event_type="NEW_TICKET",
                strategy="BEAR_CALL_SPREAD",
                title=f"Shared {tag}",
                message="Deduped alert",
                details={"source_tag": tag},
            )
            assert disp._should_send_gmail(ev) is True
            msg = disp._build_gmail_message(ev)
            assert msg["Subject"].startswith(expected_prefix), f"Unexpected subject for {tag}: {msg['Subject']}"

        # Verify strictly 1 SMTP send_message call when both 3K and 5K are ON
        mock_smtp = MagicMock()
        mock_smtp_cm = MagicMock()
        mock_smtp_cm.__enter__.return_value = mock_smtp
        ev_shared_fly = AlertEvent(
            timestamp=live_ts,
            ticker="SPX",
            event_type="NEW_TICKET",
            strategy="IRON_BUTTERFLY",
            title="Midday Fly",
            message="Shared",
            details={"source_tag": "MIDDAY_BUTTERFLY"},
        )
        with patch("app.alerts.smtplib.SMTP_SSL", return_value=mock_smtp_cm):
            sent = await disp._send_all(ev_shared_fly)
            assert sent is True
            mock_smtp.send_message.assert_called_once()

        # 3. Persistence across restart
        disp_restarted = AlertDispatcher(settings, db, now_fn=lambda: live_now)
        await disp_restarted.start()
        try:
            assert disp_restarted.three_k_alerts_mail is True
            assert disp_restarted.five_k_alerts_mail is True
        finally:
            await disp_restarted.stop()
    finally:
        await db.close()


def test_kill_switches_include_rank_5k_and_email_config_api(tmp_path: Path) -> None:
    db_file = str(tmp_path / "five_k_api.db")
    settings = Settings(
        mock_mode=True,
        database_path=db_file,
        thetadata_cache_dir=str(tmp_path / "empty_cache"),
        gmail_smtp_user="trader@gmail.com",
        gmail_app_password="secret app pass",
        gmail_alert_scope="THREE_K_CHALLENGE",
    )
    with TestClient(create_app(settings)) as client:
        ks = client.get("/api/system/kill-switches")
        assert ks.status_code == 200
        by_id = {row["desk_id"]: row for row in ks.json()["items"]}
        assert by_id["MIDDAY_BUTTERFLY"]["rank_5k"] == 1
        assert by_id["LONG_STRANGLE_ME"]["rank_5k"] == 2
        assert by_id["VERTICAL_DESK"]["rank_5k"] == 3
        assert by_id["WALL_BREAK"]["rank_5k"] == 4
        assert by_id["LAST_30_MINS"]["rank_5k"] == 5
        assert by_id["GAMMA_FLIP"]["rank_5k"] is None

        cfg0 = client.get("/api/alerts/email-config").json()
        assert cfg0["five_k_alerts_mail"] is False

        r1 = client.put(
            "/api/alerts/email-config",
            json={"three_k_alerts_mail": False, "five_k_alerts_mail": True, "consolidated_alerts_mail": False},
        )
        assert r1.status_code == 200
        assert r1.json()["gmail_alert_scope"] == "FIVE_K_CHALLENGE"
        assert r1.json()["five_k_alerts_mail"] is True
        assert r1.json()["three_k_alerts_mail"] is False

