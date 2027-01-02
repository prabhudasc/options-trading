from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Literal, Optional

import aiosqlite

from app.models import (
    AlertEvent,
    BacktestExitReason,
    ExecutionIntentRecord,
    ExecutionOrderRecord,
    ExecutionStructureRecord,
    LiveAlertRecord,
    PositionStatus,
    RegimeType,
    SimInterval,
    SimRunRecord,
    SimStatus,
    TrackedPosition,
    TradeTicket,
)


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS trade_tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    ticker TEXT NOT NULL,
    strategy TEXT NOT NULL,
    expiration TEXT NOT NULL,
    short_strike REAL NOT NULL,
    long_strike REAL NOT NULL,
    short_delta REAL NOT NULL,
    credit REAL NOT NULL,
    max_risk REAL NOT NULL,
    take_profit REAL NOT NULL,
    stop_loss REAL NOT NULL,
    status TEXT NOT NULL,
    spot REAL NOT NULL,
    vix REAL NOT NULL,
    vix1d REAL NOT NULL,
    net_gex REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    strategy TEXT NOT NULL,
    expiration TEXT NOT NULL,
    short_strike REAL NOT NULL,
    long_strike REAL NOT NULL,
    short_delta REAL NOT NULL,
    entry_credit REAL NOT NULL,
    max_risk REAL NOT NULL,
    take_profit REAL NOT NULL,
    stop_loss REAL NOT NULL,
    current_mark REAL NOT NULL,
    unrealized_pnl REAL NOT NULL,
    pnl_pct_of_max REAL NOT NULL,
    status TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    closed_at TEXT
);

CREATE TABLE IF NOT EXISTS alert_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    ticker TEXT NOT NULL,
    event_type TEXT NOT NULL,
    strategy TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    details_json TEXT NOT NULL,
    webhook_sent INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_tickets_ts ON trade_tickets(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_positions_status ON positions(status, ticker);
CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alert_events(timestamp DESC);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mobile_push_tokens (
    token TEXT PRIMARY KEY,
    platform TEXT NOT NULL DEFAULT 'unknown',
    device_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS execution_intents (
    intent_id TEXT PRIMARY KEY,
    session_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    source_tag TEXT NOT NULL,
    tranche_key TEXT NOT NULL,
    action TEXT NOT NULL,
    mode TEXT NOT NULL,
    verdict TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_exec_intents_date ON execution_intents(session_date DESC, created_at DESC);

CREATE TABLE IF NOT EXISTS execution_orders (
    client_order_id TEXT PRIMARY KEY,
    alpaca_order_id TEXT,
    intent_id TEXT NOT NULL,
    structure_id TEXT,
    env TEXT NOT NULL,
    source_tag TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_exec_orders_updated ON execution_orders(updated_at DESC);

CREATE TABLE IF NOT EXISTS execution_structures (
    structure_id TEXT PRIMARY KEY,
    session_date TEXT NOT NULL,
    env TEXT NOT NULL,
    source_tag TEXT NOT NULL,
    tranche_key TEXT NOT NULL,
    status TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    closed_at TEXT,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_exec_structures_status ON execution_structures(status, session_date DESC);

CREATE TABLE IF NOT EXISTS sim_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    sim_date TEXT NOT NULL,
    interval TEXT NOT NULL,
    status TEXT NOT NULL,
    total_bars INTEGER NOT NULL DEFAULT 0,
    completed_bars INTEGER NOT NULL DEFAULT 0,
    total_alerts INTEGER NOT NULL DEFAULT 0,
    tp_hits INTEGER NOT NULL DEFAULT 0,
    sl_hits INTEGER NOT NULL DEFAULT 0,
    net_pnl REAL NOT NULL DEFAULT 0.0,
    error_message TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS sim_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    ticker TEXT NOT NULL,
    strategy TEXT NOT NULL,
    expiration TEXT NOT NULL,
    short_strike REAL NOT NULL,
    long_strike REAL NOT NULL,
    short_delta REAL NOT NULL,
    entry_credit REAL NOT NULL,
    max_risk REAL NOT NULL,
    take_profit REAL NOT NULL,
    stop_loss REAL NOT NULL,
    current_mark REAL NOT NULL,
    unrealized_pnl REAL NOT NULL,
    pnl_pct_of_max REAL NOT NULL,
    status TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    closed_at TEXT,
    FOREIGN KEY (run_id) REFERENCES sim_runs(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS sim_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    timestamp TEXT NOT NULL,
    ticker TEXT NOT NULL,
    event_type TEXT NOT NULL,
    strategy TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    details_json TEXT NOT NULL,
    webhook_sent INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (run_id) REFERENCES sim_runs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sim_runs_created ON sim_runs(id DESC);
CREATE INDEX IF NOT EXISTS idx_sim_positions_run ON sim_positions(run_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_sim_alerts_run ON sim_alerts(run_id, id DESC);

CREATE TABLE IF NOT EXISTS live_alert_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date TEXT NOT NULL,
    triggered_at TEXT NOT NULL,
    ticker TEXT NOT NULL,
    strategy TEXT NOT NULL,
    contract TEXT NOT NULL,
    expiration TEXT NOT NULL,
    strike REAL NOT NULL,
    delta REAL NOT NULL,
    macro_regime TEXT NOT NULL,
    sub_regime TEXT NOT NULL,
    ticker_price_at_alert REAL NOT NULL,
    entry_price REAL NOT NULL,
    take_profit REAL NOT NULL,
    stop_loss REAL NOT NULL,
    exit_price REAL,
    exit_spot REAL,
    profit_loss REAL,
    profit_loss_pct REAL,
    profit_loss_contract REAL,
    exit_reason TEXT,
    closed_at TEXT,
    conviction_score INTEGER,
    signal_reasons_json TEXT NOT NULL DEFAULT '[]',
    panic_mode INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'OPEN'
);

CREATE INDEX IF NOT EXISTS idx_live_alert_trades_date ON live_alert_trades(trade_date);
CREATE INDEX IF NOT EXISTS idx_live_alert_trades_status ON live_alert_trades(status);
CREATE INDEX IF NOT EXISTS idx_live_alert_trades_date_ticker ON live_alert_trades(trade_date, ticker);
"""


class Database:
    """Async SQLite repository backed by aiosqlite."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._conn: Optional[aiosqlite.Connection] = None
        self._lock = asyncio.Lock()

    async def init(self) -> None:
        await asyncio.to_thread(self._db_path.parent.mkdir, parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self._db_path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(SCHEMA_SQL)
        await self._ensure_execution_lane_columns()
        await self._conn.commit()

    async def _ensure_execution_lane_columns(self) -> None:
        """Idempotently add and backfill indexed `account_lane` columns on execution tables."""
        conn = self._require_conn()
        for tbl, idx_cols in (
            ("execution_intents", "account_lane, created_at DESC"),
            ("execution_orders", "account_lane, created_at DESC"),
            ("execution_structures", "account_lane, status, opened_at DESC"),
        ):
            cur = await conn.execute(f"PRAGMA table_info({tbl})")
            cols = {str(r["name"]) for r in await cur.fetchall()}
            if "account_lane" not in cols:
                await conn.execute(
                    f"ALTER TABLE {tbl} ADD COLUMN account_lane TEXT NOT NULL DEFAULT '5K'"
                )
            await conn.execute(
                f"""
                UPDATE {tbl}
                SET account_lane = COALESCE(json_extract(payload_json, '$.account_lane'), '5K')
                WHERE account_lane IS NULL
                   OR account_lane = ''
                   OR account_lane != COALESCE(json_extract(payload_json, '$.account_lane'), '5K')
                """
            )
            await conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{tbl}_lane ON {tbl}({idx_cols})"
            )

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database has not been initialized")
        return self._conn

    async def log_trade_ticket(
        self,
        timestamp: str,
        ticker: str,
        ticket: TradeTicket,
        spot: float,
        vix: float,
        vix1d: float,
        net_gex: float,
    ) -> int:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                """
                INSERT INTO trade_tickets (
                    timestamp, ticker, strategy, expiration, short_strike, long_strike,
                    short_delta, credit, max_risk, take_profit, stop_loss, status,
                    spot, vix, vix1d, net_gex
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    timestamp,
                    ticker,
                    ticket.strategy,
                    ticket.expiration,
                    ticket.short_strike,
                    ticket.long_strike,
                    ticket.short_delta,
                    ticket.credit,
                    ticket.max_risk,
                    ticket.take_profit,
                    ticket.stop_loss,
                    ticket.status,
                    spot,
                    vix,
                    vix1d,
                    net_gex,
                ),
            )
            await conn.commit()
            return int(cursor.lastrowid)

    async def create_position(
        self,
        ticker: str,
        ticket: TradeTicket,
        opened_at: str,
    ) -> TrackedPosition:
        entry_price = ticket.max_risk if ticket.strategy in ("LONG_CALL", "LONG_PUT") else ticket.credit
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                """
                INSERT INTO positions (
                    ticker, strategy, expiration, short_strike, long_strike, short_delta,
                    entry_credit, max_risk, take_profit, stop_loss, current_mark,
                    unrealized_pnl, pnl_pct_of_max, status, opened_at, closed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ticker,
                    ticket.strategy,
                    ticket.expiration,
                    ticket.short_strike,
                    ticket.long_strike,
                    ticket.short_delta,
                    entry_price,
                    ticket.max_risk,
                    ticket.take_profit,
                    ticket.stop_loss,
                    entry_price,
                    0.0,
                    0.0,
                    "OPEN",
                    opened_at,
                    None,
                ),
            )
            await conn.commit()
            pos_id = int(cursor.lastrowid)

        return TrackedPosition(
            id=pos_id,
            ticker=ticker,
            strategy=ticket.strategy,
            expiration=ticket.expiration,
            short_strike=ticket.short_strike,
            long_strike=ticket.long_strike,
            short_delta=ticket.short_delta,
            entry_credit=entry_price,
            max_risk=ticket.max_risk,
            take_profit=ticket.take_profit,
            stop_loss=ticket.stop_loss,
            current_mark=entry_price,
            unrealized_pnl=0.0,
            pnl_pct_of_max=0.0,
            status="OPEN",
            opened_at=opened_at,
            closed_at=None,
        )

    async def update_position_mark(
        self,
        position_id: int,
        current_mark: float,
        unrealized_pnl: float,
        pnl_pct_of_max: float,
        status: PositionStatus = "OPEN",
        closed_at: Optional[str] = None,
    ) -> None:
        conn = self._require_conn()
        async with self._lock:
            await conn.execute(
                """
                UPDATE positions
                SET current_mark = ?, unrealized_pnl = ?, pnl_pct_of_max = ?,
                    status = ?, closed_at = COALESCE(?, closed_at)
                WHERE id = ? AND status = 'OPEN'
                """,
                (current_mark, unrealized_pnl, pnl_pct_of_max, status, closed_at, position_id),
            )
            await conn.commit()

    async def get_open_positions(self, ticker: Optional[str] = None) -> list[TrackedPosition]:
        conn = self._require_conn()
        async with self._lock:
            if ticker:
                cursor = await conn.execute(
                    "SELECT * FROM positions WHERE status = 'OPEN' AND ticker = ? ORDER BY id DESC",
                    (ticker.upper(),),
                )
            else:
                cursor = await conn.execute(
                    "SELECT * FROM positions WHERE status = 'OPEN' ORDER BY id DESC"
                )
            rows = await cursor.fetchall()
        return [TrackedPosition(**dict(row)) for row in rows]

    async def get_positions(self, limit: int = 50) -> list[TrackedPosition]:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                "SELECT * FROM positions ORDER BY id DESC LIMIT ?",
                (limit,),
            )
            rows = await cursor.fetchall()
        return [TrackedPosition(**dict(row)) for row in rows]

    async def get_position_by_id(self, position_id: int) -> Optional[TrackedPosition]:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                "SELECT * FROM positions WHERE id = ?",
                (position_id,),
            )
            row = await cursor.fetchone()
        return TrackedPosition(**dict(row)) if row else None

    async def log_alert(self, event: AlertEvent) -> int:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                """
                INSERT INTO alert_events (
                    timestamp, ticker, event_type, strategy, title, message, details_json, webhook_sent
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.timestamp,
                    event.ticker,
                    event.event_type,
                    event.strategy,
                    event.title,
                    event.message,
                    json.dumps(event.details),
                    1 if event.webhook_sent else 0,
                ),
            )
            await conn.commit()
            return int(cursor.lastrowid)

    async def mark_alert_webhook_sent(self, alert_id: int) -> None:
        conn = self._require_conn()
        async with self._lock:
            await conn.execute(
                "UPDATE alert_events SET webhook_sent = 1 WHERE id = ?",
                (alert_id,),
            )
            await conn.commit()

    async def get_recent_tickets(self, limit: int = 50) -> list[dict]:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                "SELECT * FROM trade_tickets ORDER BY id DESC LIMIT ?",
                (limit,),
            )
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def get_recent_alerts(self, limit: int = 100) -> list[AlertEvent]:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                "SELECT * FROM alert_events ORDER BY id DESC LIMIT ?",
                (limit,),
            )
            rows = await cursor.fetchall()

        events: list[AlertEvent] = []
        for row in rows:
            item = dict(row)
            events.append(
                AlertEvent(
                    id=item["id"],
                    timestamp=item["timestamp"],
                    ticker=item["ticker"],
                    event_type=item["event_type"],
                    strategy=item["strategy"],
                    title=item["title"],
                    message=item["message"],
                    details=json.loads(item["details_json"]) if item["details_json"] else {},
                    webhook_sent=bool(item["webhook_sent"]),
                )
            )
        return events

    # ==========================================================================
    # Isolated Simulation Persistence (Never touches live tables or webhooks)
    # ==========================================================================

    async def create_sim_run(
        self,
        ticker: str,
        sim_date: str,
        interval: SimInterval,
        total_bars: int,
        created_at: str,
        status: SimStatus = "RUNNING",
    ) -> SimRunRecord:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                """
                INSERT INTO sim_runs (
                    ticker, sim_date, interval, status, total_bars, completed_bars,
                    total_alerts, tp_hits, sl_hits, net_pnl, error_message, created_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0, 0.0, NULL, ?, NULL)
                """,
                (ticker.upper(), sim_date, interval, status, total_bars, created_at),
            )
            await conn.commit()
            run_id = int(cursor.lastrowid)

        return SimRunRecord(
            id=run_id,
            ticker=ticker.upper(),
            sim_date=sim_date,
            interval=interval,
            status=status,
            total_bars=total_bars,
            completed_bars=0,
            total_alerts=0,
            tp_hits=0,
            sl_hits=0,
            net_pnl=0.0,
            error_message=None,
            created_at=created_at,
            completed_at=None,
        )

    async def update_sim_run(
        self,
        run_id: int,
        *,
        status: SimStatus,
        completed_bars: int,
        total_alerts: int,
        tp_hits: int,
        sl_hits: int,
        net_pnl: float,
        error_message: Optional[str] = None,
        completed_at: Optional[str] = None,
    ) -> None:
        conn = self._require_conn()
        async with self._lock:
            await conn.execute(
                """
                UPDATE sim_runs
                SET status = ?, completed_bars = ?, total_alerts = ?, tp_hits = ?,
                    sl_hits = ?, net_pnl = ?, error_message = ?,
                    completed_at = COALESCE(?, completed_at)
                WHERE id = ?
                """,
                (
                    status,
                    completed_bars,
                    total_alerts,
                    tp_hits,
                    sl_hits,
                    round(net_pnl, 2),
                    error_message,
                    completed_at,
                    run_id,
                ),
            )
            await conn.commit()

    async def list_sim_runs(self, limit: int = 20) -> list[SimRunRecord]:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                "SELECT * FROM sim_runs ORDER BY id DESC LIMIT ?",
                (limit,),
            )
            rows = await cursor.fetchall()
        return [SimRunRecord(**dict(row)) for row in rows]

    async def get_sim_run(self, run_id: int) -> Optional[SimRunRecord]:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute("SELECT * FROM sim_runs WHERE id = ?", (run_id,))
            row = await cursor.fetchone()
        return SimRunRecord(**dict(row)) if row else None

    async def create_sim_position(
        self,
        run_id: int,
        ticker: str,
        ticket: TradeTicket,
        opened_at: str,
    ) -> TrackedPosition:
        entry_price = ticket.max_risk if ticket.strategy in ("LONG_CALL", "LONG_PUT") else ticket.credit
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                """
                INSERT INTO sim_positions (
                    run_id, ticker, strategy, expiration, short_strike, long_strike, short_delta,
                    entry_credit, max_risk, take_profit, stop_loss, current_mark,
                    unrealized_pnl, pnl_pct_of_max, status, opened_at, closed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    ticker.upper(),
                    ticket.strategy,
                    ticket.expiration,
                    ticket.short_strike,
                    ticket.long_strike,
                    ticket.short_delta,
                    entry_price,
                    ticket.max_risk,
                    ticket.take_profit,
                    ticket.stop_loss,
                    entry_price,
                    0.0,
                    0.0,
                    "OPEN",
                    opened_at,
                    None,
                ),
            )
            await conn.commit()
            pos_id = int(cursor.lastrowid)

        return TrackedPosition(
            id=pos_id,
            ticker=ticker.upper(),
            strategy=ticket.strategy,
            expiration=ticket.expiration,
            short_strike=ticket.short_strike,
            long_strike=ticket.long_strike,
            short_delta=ticket.short_delta,
            entry_credit=entry_price,
            max_risk=ticket.max_risk,
            take_profit=ticket.take_profit,
            stop_loss=ticket.stop_loss,
            current_mark=entry_price,
            unrealized_pnl=0.0,
            pnl_pct_of_max=0.0,
            status="OPEN",
            opened_at=opened_at,
            closed_at=None,
        )

    async def update_sim_position_mark(
        self,
        position_id: int,
        current_mark: float,
        unrealized_pnl: float,
        pnl_pct_of_max: float,
        status: PositionStatus = "OPEN",
        closed_at: Optional[str] = None,
    ) -> None:
        conn = self._require_conn()
        async with self._lock:
            await conn.execute(
                """
                UPDATE sim_positions
                SET current_mark = ?, unrealized_pnl = ?, pnl_pct_of_max = ?,
                    status = ?, closed_at = COALESCE(?, closed_at)
                WHERE id = ?
                """,
                (current_mark, unrealized_pnl, pnl_pct_of_max, status, closed_at, position_id),
            )
            await conn.commit()

    async def get_sim_positions(self, run_id: int) -> list[TrackedPosition]:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                """
                SELECT id, ticker, strategy, expiration, short_strike, long_strike, short_delta,
                       entry_credit, max_risk, take_profit, stop_loss, current_mark,
                       unrealized_pnl, pnl_pct_of_max, status, opened_at, closed_at
                FROM sim_positions
                WHERE run_id = ?
                ORDER BY id DESC
                """,
                (run_id,),
            )
            rows = await cursor.fetchall()
        return [TrackedPosition(**dict(row)) for row in rows]

    async def log_sim_alert(self, run_id: int, event: AlertEvent) -> AlertEvent:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                """
                INSERT INTO sim_alerts (
                    run_id, timestamp, ticker, event_type, strategy, title, message, details_json, webhook_sent
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    run_id,
                    event.timestamp,
                    event.ticker,
                    event.event_type,
                    event.strategy,
                    event.title,
                    event.message,
                    json.dumps(event.details),
                ),
            )
            await conn.commit()
            alert_id = int(cursor.lastrowid)
        return event.model_copy(update={"id": alert_id, "webhook_sent": False})

    async def get_sim_alerts(self, run_id: int) -> list[AlertEvent]:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                """
                SELECT id, timestamp, ticker, event_type, strategy, title, message, details_json, webhook_sent
                FROM sim_alerts
                WHERE run_id = ?
                ORDER BY id DESC
                """,
                (run_id,),
            )
            rows = await cursor.fetchall()

        events: list[AlertEvent] = []
        for row in rows:
            item = dict(row)
            events.append(
                AlertEvent(
                    id=item["id"],
                    timestamp=item["timestamp"],
                    ticker=item["ticker"],
                    event_type=item["event_type"],
                    strategy=item["strategy"],
                    title=item["title"],
                    message=item["message"],
                    details=json.loads(item["details_json"]) if item["details_json"] else {},
                    webhook_sent=bool(item["webhook_sent"]),
                )
            )
        return events

    async def clear_sim_run_results(self, run_id: int) -> None:
        conn = self._require_conn()
        async with self._lock:
            await conn.execute("DELETE FROM sim_positions WHERE run_id = ?", (run_id,))
            await conn.execute("DELETE FROM sim_alerts WHERE run_id = ?", (run_id,))
            await conn.execute(
                """
                UPDATE sim_runs
                SET status = 'RUNNING', completed_bars = 0, total_alerts = 0,
                    tp_hits = 0, sl_hits = 0, net_pnl = 0.0, error_message = NULL, completed_at = NULL
                WHERE id = ?
                """,
                (run_id,),
            )
            await conn.commit()

    # ==========================================================================
    # Live ThetaData Session Alert Persistence (`live_alert_trades`)
    # ==========================================================================

    @staticmethod
    def _row_to_live_alert(row: aiosqlite.Row) -> LiveAlertRecord:
        item = dict(row)
        raw_reasons = item.get("signal_reasons_json")
        reasons = json.loads(raw_reasons) if raw_reasons else []
        return LiveAlertRecord(
            id=int(item["id"]),
            trade_date=str(item["trade_date"]),
            triggered_at=str(item["triggered_at"]),
            ticker=str(item["ticker"]),
            strategy=item["strategy"],
            contract=str(item["contract"]),
            expiration=str(item["expiration"]),
            strike=float(item["strike"]),
            delta=float(item["delta"]),
            macro_regime=item["macro_regime"],
            sub_regime=str(item["sub_regime"]),
            ticker_price_at_alert=float(item["ticker_price_at_alert"]),
            entry_price=float(item["entry_price"]),
            take_profit=float(item["take_profit"]),
            stop_loss=float(item["stop_loss"]),
            exit_price=float(item["exit_price"]) if item["exit_price"] is not None else None,
            exit_spot=float(item["exit_spot"]) if item["exit_spot"] is not None else None,
            profit_loss=float(item["profit_loss"]) if item["profit_loss"] is not None else None,
            profit_loss_pct=float(item["profit_loss_pct"]) if item["profit_loss_pct"] is not None else None,
            profit_loss_contract=(
                float(item["profit_loss_contract"]) if item["profit_loss_contract"] is not None else None
            ),
            exit_reason=item["exit_reason"],
            closed_at=item["closed_at"],
            conviction_score=int(item["conviction_score"]) if item["conviction_score"] is not None else None,
            signal_reasons=reasons,
            panic_mode=bool(item["panic_mode"]),
            status=item["status"],
        )

    async def create_live_alert(
        self,
        *,
        trade_date: str,
        triggered_at: str,
        ticker: str,
        strategy: Literal["LONG_CALL", "LONG_PUT", "IRON_CONDOR"],
        contract: str,
        expiration: str,
        strike: float,
        delta: float,
        macro_regime: RegimeType,
        sub_regime: str,
        ticker_price_at_alert: float,
        entry_price: float,
        take_profit: float,
        stop_loss: float,
        conviction_score: Optional[int] = None,
        signal_reasons: Optional[list[str]] = None,
        panic_mode: bool = False,
    ) -> LiveAlertRecord:
        conn = self._require_conn()
        reasons_list = list(signal_reasons or [])
        async with self._lock:
            cursor = await conn.execute(
                """
                INSERT INTO live_alert_trades (
                    trade_date, triggered_at, ticker, strategy, contract, expiration,
                    strike, delta, macro_regime, sub_regime, ticker_price_at_alert,
                    entry_price, take_profit, stop_loss, exit_price, exit_spot,
                    profit_loss, profit_loss_pct, profit_loss_contract, exit_reason,
                    closed_at, conviction_score, signal_reasons_json, panic_mode, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, NULL, NULL, NULL, ?, ?, ?, 'OPEN')
                """,
                (
                    trade_date,
                    triggered_at,
                    ticker.upper(),
                    strategy,
                    contract,
                    expiration,
                    float(strike),
                    float(delta),
                    macro_regime,
                    sub_regime,
                    round(float(ticker_price_at_alert), 2),
                    round(float(entry_price), 2),
                    round(float(take_profit), 2),
                    round(float(stop_loss), 2),
                    conviction_score,
                    json.dumps(reasons_list),
                    1 if panic_mode else 0,
                ),
            )
            await conn.commit()
            alert_id = int(cursor.lastrowid)
            read_cur = await conn.execute("SELECT * FROM live_alert_trades WHERE id = ?", (alert_id,))
            row = await read_cur.fetchone()
        assert row is not None
        return self._row_to_live_alert(row)

    async def close_live_alert(
        self,
        alert_id: int,
        *,
        exit_price: float,
        exit_spot: float,
        profit_loss: float,
        profit_loss_pct: float,
        profit_loss_contract: float,
        exit_reason: BacktestExitReason,
        closed_at: str,
    ) -> LiveAlertRecord:
        conn = self._require_conn()
        async with self._lock:
            await conn.execute(
                """
                UPDATE live_alert_trades
                SET exit_price = ?,
                    exit_spot = ?,
                    profit_loss = ?,
                    profit_loss_pct = ?,
                    profit_loss_contract = ?,
                    exit_reason = ?,
                    closed_at = ?,
                    status = 'CLOSED'
                WHERE id = ?
                """,
                (
                    round(float(exit_price), 2),
                    round(float(exit_spot), 2),
                    round(float(profit_loss), 2),
                    round(float(profit_loss_pct), 1),
                    round(float(profit_loss_contract), 2),
                    exit_reason,
                    closed_at,
                    alert_id,
                ),
            )
            await conn.commit()
            cursor = await conn.execute("SELECT * FROM live_alert_trades WHERE id = ?", (alert_id,))
            row = await cursor.fetchone()
        if row is None:
            raise KeyError(f"Live alert {alert_id} not found")
        return self._row_to_live_alert(row)

    async def get_live_alerts(
        self,
        trade_date: Optional[str] = None,
        ticker: Optional[str] = None,
        limit: int = 200,
    ) -> list[LiveAlertRecord]:
        conn = self._require_conn()
        clauses: list[str] = []
        params: list[object] = []
        if trade_date:
            clauses.append("trade_date = ?")
            params.append(trade_date)
        if ticker and ticker.upper() != "ALL":
            clauses.append("ticker = ?")
            params.append(ticker.upper())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM live_alert_trades {where_sql} ORDER BY id DESC LIMIT ?"
        params.append(limit)
        async with self._lock:
            cursor = await conn.execute(sql, tuple(params))
            rows = await cursor.fetchall()
        return [self._row_to_live_alert(row) for row in rows]

    async def get_open_live_alerts(self) -> list[LiveAlertRecord]:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                "SELECT * FROM live_alert_trades WHERE status = 'OPEN' ORDER BY id ASC"
            )
            rows = await cursor.fetchall()
        return [self._row_to_live_alert(row) for row in rows]

    async def get_live_alert_dates(self, limit: int = 60) -> list[str]:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                "SELECT DISTINCT trade_date FROM live_alert_trades ORDER BY trade_date DESC LIMIT ?",
                (limit,),
            )
            rows = await cursor.fetchall()
        return [str(row["trade_date"]) for row in rows]

    async def get_app_setting(self, key: str) -> Optional[str]:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                "SELECT value FROM app_settings WHERE key = ?",
                (key,),
            )
            row = await cursor.fetchone()
        return str(row["value"]) if row is not None else None

    async def set_app_setting(self, key: str, value: str, updated_at: str) -> None:
        conn = self._require_conn()
        async with self._lock:
            await conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, value, updated_at),
            )
            await conn.commit()

    async def upsert_mobile_push_token(
        self,
        token: str,
        platform: str,
        device_name: str,
        now_iso: str,
    ) -> None:
        conn = self._require_conn()
        async with self._lock:
            await conn.execute(
                """
                INSERT INTO mobile_push_tokens (token, platform, device_name, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(token) DO UPDATE SET
                    platform = excluded.platform,
                    device_name = excluded.device_name,
                    updated_at = excluded.updated_at
                """,
                (token, platform, device_name, now_iso, now_iso),
            )
            await conn.commit()

    async def delete_mobile_push_token(self, token: str) -> bool:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                "DELETE FROM mobile_push_tokens WHERE token = ?",
                (token,),
            )
            await conn.commit()
            return cursor.rowcount > 0

    async def list_mobile_push_tokens(self) -> list[dict[str, str]]:
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                "SELECT token, platform, device_name, created_at, updated_at FROM mobile_push_tokens ORDER BY updated_at DESC"
            )
            rows = await cursor.fetchall()
        return [
            {
                "token": str(row["token"]),
                "platform": str(row["platform"]),
                "device_name": str(row["device_name"]),
                "created_at": str(row["created_at"]),
                "updated_at": str(row["updated_at"]),
            }
            for row in rows
        ]

    # --- Alpaca Execution Engine Persistence ---

    async def upsert_execution_intent(self, rec: ExecutionIntentRecord) -> None:
        conn = self._require_conn()
        payload = rec.model_dump_json()
        async with self._lock:
            await conn.execute(
                """
                INSERT INTO execution_intents (
                    intent_id, session_date, created_at, source_tag, tranche_key, action, mode, verdict, payload_json, account_lane
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(intent_id) DO UPDATE SET
                    verdict = excluded.verdict,
                    payload_json = excluded.payload_json,
                    account_lane = excluded.account_lane
                """,
                (
                    rec.intent_id,
                    rec.session_date,
                    rec.created_at,
                    rec.source_tag,
                    rec.tranche_key,
                    rec.action,
                    rec.mode,
                    rec.verdict,
                    payload,
                    rec.account_lane,
                ),
            )
            await conn.commit()

    async def list_execution_intents(
        self,
        limit: int = 80,
        *,
        account_lane: Optional[str] = None,
    ) -> list[ExecutionIntentRecord]:
        conn = self._require_conn()
        async with self._lock:
            if account_lane:
                cursor = await conn.execute(
                    "SELECT payload_json FROM execution_intents WHERE account_lane = ? ORDER BY created_at DESC LIMIT ?",
                    (account_lane, limit),
                )
            else:
                cursor = await conn.execute(
                    "SELECT payload_json FROM execution_intents ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                )
            rows = await cursor.fetchall()
        out: list[ExecutionIntentRecord] = []
        for r in rows:
            try:
                rec = ExecutionIntentRecord.model_validate_json(str(r["payload_json"]))
                if account_lane and rec.account_lane != account_lane:
                    continue
                out.append(rec)
            except Exception:
                continue
        return out

    async def upsert_execution_order(self, rec: ExecutionOrderRecord) -> None:
        conn = self._require_conn()
        payload = rec.model_dump_json()
        async with self._lock:
            await conn.execute(
                """
                INSERT INTO execution_orders (
                    client_order_id, alpaca_order_id, intent_id, structure_id, env, source_tag,
                    status, created_at, updated_at, payload_json, account_lane
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(client_order_id) DO UPDATE SET
                    alpaca_order_id = excluded.alpaca_order_id,
                    structure_id = excluded.structure_id,
                    status = excluded.status,
                    updated_at = excluded.updated_at,
                    payload_json = excluded.payload_json,
                    account_lane = excluded.account_lane
                """,
                (
                    rec.client_order_id,
                    rec.alpaca_order_id,
                    rec.intent_id,
                    rec.structure_id,
                    rec.env,
                    rec.source_tag,
                    rec.status,
                    rec.created_at,
                    rec.updated_at,
                    payload,
                    rec.account_lane,
                ),
            )
            await conn.commit()

    async def list_execution_orders(
        self,
        limit: int = 80,
        *,
        account_lane: Optional[str] = None,
    ) -> list[ExecutionOrderRecord]:
        conn = self._require_conn()
        async with self._lock:
            if account_lane:
                cursor = await conn.execute(
                    "SELECT payload_json FROM execution_orders WHERE account_lane = ? ORDER BY created_at DESC LIMIT ?",
                    (account_lane, limit),
                )
            else:
                cursor = await conn.execute(
                    "SELECT payload_json FROM execution_orders ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                )
            rows = await cursor.fetchall()
        out: list[ExecutionOrderRecord] = []
        for r in rows:
            try:
                rec = ExecutionOrderRecord.model_validate_json(str(r["payload_json"]))
                if account_lane and rec.account_lane != account_lane:
                    continue
                out.append(rec)
            except Exception:
                continue
        return out

    async def upsert_execution_structure(self, rec: ExecutionStructureRecord) -> None:
        conn = self._require_conn()
        payload = rec.model_dump_json()
        async with self._lock:
            await conn.execute(
                """
                INSERT INTO execution_structures (
                    structure_id, session_date, env, source_tag, tranche_key, status,
                    opened_at, closed_at, payload_json, account_lane
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(structure_id) DO UPDATE SET
                    status = excluded.status,
                    closed_at = excluded.closed_at,
                    payload_json = excluded.payload_json,
                    account_lane = excluded.account_lane
                """,
                (
                    rec.structure_id,
                    rec.session_date,
                    rec.env,
                    rec.source_tag,
                    rec.tranche_key,
                    rec.status,
                    rec.opened_at,
                    rec.closed_at,
                    payload,
                    rec.account_lane,
                ),
            )
            await conn.commit()

    async def delete_execution_structure(self, structure_id: str) -> None:
        conn = self._require_conn()
        async with self._lock:
            await conn.execute(
                "DELETE FROM execution_structures WHERE structure_id = ?",
                (structure_id,),
            )
            await conn.commit()

    async def list_execution_structures(
        self,
        *,
        session_date: Optional[str] = None,
        only_open: bool = False,
        account_lane: Optional[str] = None,
        limit: Optional[int] = 100,
    ) -> list[ExecutionStructureRecord]:
        conn = self._require_conn()
        clauses: list[str] = []
        params: list[object] = []
        if only_open:
            clauses.append("status IN ('OPEN', 'CLOSING')")
        if session_date:
            clauses.append("session_date = ?")
            params.append(session_date)
        if account_lane:
            clauses.append("account_lane = ?")
            params.append(account_lane)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        limit_sql = ""
        if limit is not None:
            limit_sql = " LIMIT ?"
            params.append(limit)
        async with self._lock:
            cursor = await conn.execute(
                f"SELECT payload_json FROM execution_structures {where_sql} ORDER BY opened_at DESC{limit_sql}",
                tuple(params),
            )
            rows = await cursor.fetchall()
        out: list[ExecutionStructureRecord] = []
        for r in rows:
            try:
                rec = ExecutionStructureRecord.model_validate_json(str(r["payload_json"]))
                if account_lane and rec.account_lane != account_lane:
                    continue
                out.append(rec)
            except Exception:
                continue
        return out

    async def sum_execution_realized_pnl(
        self,
        *,
        account_lane: Optional[str] = None,
        env: Optional[str] = None,
        reset_cutoff: str = "",
    ) -> float:
        """Compute cumulative realized P&L in pure SQL with entry_order_id dedup & partial-close inclusion."""
        conn = self._require_conn()
        clauses: list[str] = [
            "json_extract(payload_json, '$.realized_pnl_usd') IS NOT NULL",
        ]
        params: list[object] = []
        if account_lane:
            clauses.append("account_lane = ?")
            params.append(account_lane)
        if env:
            clauses.append("env = ?")
            params.append(env)
        clauses.append(
            "("
            "(status IN ('CLOSED', 'CASH_SETTLED') AND (? = '' OR COALESCE(NULLIF(closed_at, ''), opened_at) >= ?)) "
            "OR "
            "(status IN ('OPEN', 'CLOSING') AND ABS(CAST(json_extract(payload_json, '$.realized_pnl_usd') AS REAL)) > 1e-9 "
            "AND (? = '' OR opened_at >= ?))"
            ")"
        )
        params.extend([reset_cutoff, reset_cutoff, reset_cutoff, reset_cutoff])
        where_sql = " AND ".join(clauses)
        sql = f"""
            WITH eligible AS (
                SELECT
                    CAST(json_extract(payload_json, '$.realized_pnl_usd') AS REAL) AS rpnl,
                    ROW_NUMBER() OVER (
                        PARTITION BY COALESCE(NULLIF(json_extract(payload_json, '$.entry_order_id'), ''), structure_id)
                        ORDER BY opened_at DESC, structure_id DESC
                    ) AS rn
                FROM execution_structures
                WHERE {where_sql}
            )
            SELECT COALESCE(SUM(rpnl), 0.0) AS total_pnl
            FROM eligible
            WHERE rn = 1
        """
        async with self._lock:
            cursor = await conn.execute(sql, tuple(params))
            row = await cursor.fetchone()
        return round(float(row["total_pnl"]) if row and row["total_pnl"] is not None else 0.0, 2)
