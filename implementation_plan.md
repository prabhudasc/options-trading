# SPX/SPY 0DTE & 1DTE Quantitative Options Engine & Alerting Dashboard

## Goal Description

Build a decoupled monorepo for a real-time SPX/SPY 0DTE & 1DTE options microstructure engine and alerting dashboard powered by ThetaData:

- **`backend/` (Python 3.12+ via `uv`)**: `FastAPI`, `Polars`, `asyncio`, official direct-connection `thetadata` Python client (no local Java terminal), `aiosqlite`, and `httpx` for Discord/Telegram webhooks.
- **`frontend/` (TypeScript)**: `Next.js` (App Router), `Tailwind CSS`, `TradingView Lightweight Charts` (v5), and native browser `WebSocket`s.

The architecture strictly decouples data ingestion, vectorized Polars quantitative computation, strategy/risk evaluation, SQLite persistence, webhook dispatch, and WebSocket fan-out so slow network I/O or UI clients never block real-time signal evaluation.

---

## Non-Negotiable Engineering Constraints

> [!IMPORTANT]
> Every module across `backend/` and `frontend/` will strictly adhere to the following constraints:
> 1. **Polars Only (Zero Pandas):** Do **NOT** import or use `pandas` anywhere in the codebase. All option chain transformations, GEX calculations, liquidity filtering, and candle aggregation use vectorized `polars` DataFrames/expressions.
> 2. **Non-Blocking FastAPI Event Loop:** Do **NOT** block the `asyncio` event loop with synchronous I/O or `time.sleep`. Use `asyncio.sleep`, `aiosqlite`, `httpx.AsyncClient`, and offload any synchronous `ThetaClient` SDK calls or file reads via `asyncio.to_thread(...)`.
> 3. **Zero Hardcoded Secrets:** Never hardcode ThetaData API keys, Discord webhook URLs, or Telegram tokens/chat IDs. Load all credentials/endpoints exclusively from `.env` via `pydantic-settings` and ship a complete `.env.example`.
> 4. **Deterministic, Unit-Tested Trading Math:** Keep all GEX, Volatility Regime, Expected Move, Delta/Liquidity selection, Circuit Breaker, and Mechanical Exit math 100% deterministic and covered by `pytest` (no LLM calls in the execution or alerting hot path).

---

## System Architecture

```mermaid
flowchart LR
    subgraph Ingestion ["1. Ingestion Layer (Non-Blocking)"]
        TD["ThetaData v3 Client\n(Direct HTTPS/gRPC, Polars)"]
        MOCK["Synthetic Mock Engine\n(MOCK_MODE=true + 1m/5m Bars)"]
        IW["IngestionWorker\n(asyncio + to_thread)"]
        TD --> IW
        MOCK --> IW
    end

    subgraph Engine ["2. Deterministic Quant & Strategy Pipeline"]
        Q["Bounded Latest-State Queue"]
        QE["Microstructure Quant Engine\n(Vectorized Polars GEX/Walls/Flip/EM)"]
        SG["Strategy & Risk Gatekeeper\n(10-15Δ Spreads, Liquidity, Circuit Breakers, Exits)"]
        IW --> Q --> QE --> SG
    end

    subgraph Delivery ["3. API, Persistence & Alerts"]
        WS["WebSocket Hub\nWS /ws/market-state"]
        REST["FastAPI REST API\n/api/candles, /api/alerts, /api/positions"]
        DB["SQLite (aiosqlite)\nTickets, Positions, Alerts"]
        WH["Webhook Dispatcher (httpx)\nDiscord & Telegram"]
        SG --> WS
        SG --> DB
        SG --> WH
        DB --> REST
    end

    subgraph UI ["4. Dark Institutional Terminal (frontend/)"]
        BAR["Top Status Bar\nSpot, VIX/VIX1D, Regime, Circuit Breaker"]
        MAIN["Main Chart (1m/5m Candlesticks)\n+ Side-by-Side Horizontal GEX Profile"]
        BOT["Top Trade Ticket Card\n+ Scrollable Alert History & Exits"]
        WS <--> BAR
        WS <--> MAIN
        WS <--> BOT
        REST <--> MAIN
        REST <--> BOT
    end
```

---

## User Review Required

> [!NOTE]
> **Confirmed Design Defaults:**
> 1. **WebSocket Multi-Ticker Routing:** `WS /ws/market-state` preserves the exact single-ticker JSON contract (`"ticker": "SPX"`), defaulting to `SPX` and supporting `?ticker=SPX` or `?ticker=SPY` while the backend evaluates both tickers concurrently.
> 2. **1m/5m Candlestick Hydration + Live Streaming:** The backend maintains rolling 1m OHLC candles (seeded with realistic intraday history in `MOCK_MODE=true` or ThetaData intraday OHLC in live mode) exposed at `GET /api/candles/{ticker}?interval=1m|5m`, while the frontend updates the live forming 1m/5m bar in real time from each `/ws/market-state` tick.
> 3. **Spread Width & Credit Pricing:** Default spread widths of `$5` for `SPX` and `$1` for `SPY` (configurable via `.env`), priced from NBBO midpoints (`short_mid - long_mid`) after both legs pass the `(ask - bid) / mid <= 0.15` and `bid > 0` liquidity filter (`credit + max_risk = width`, `take_profit = round(0.5 * credit, 2)`, `stop_loss = round(2.0 * credit, 2)`).
> 4. **Python Environment:** Create `backend/.venv` targeting Python `3.12` via `uv` so native wheels (`polars`, `thetadata`) install cleanly on Windows while satisfying Python 3.11+ / ThetaData v3 requirements.

---

## Proposed Changes

### Workspace Root & Configuration

#### [NEW] `.env.example`
Template environment configuration (no hardcoded secrets):
- `THETADATA_API_KEY=`
- `MOCK_MODE=true`
- `POLL_INTERVAL_SECONDS=5` (5–15s chain snapshot cadence)
- `TICKERS=SPX,SPY`
- `SPX_SPREAD_WIDTH=5.0`, `SPY_SPREAD_WIDTH=1.0`
- `DISCORD_WEBHOOK_URL=`, `TELEGRAM_BOT_TOKEN=`, `TELEGRAM_CHAT_ID=`
- `DATABASE_PATH=data/zero_dte.db`
- `BLACKOUTS_CONFIG_PATH=config/blackouts.json`
- `CORS_ORIGINS=http://localhost:3000`

#### [NEW] `README.md`
Concise setup and quickstart guide with exact commands to configure `.env`, install dependencies, run `pytest`, start `backend/` (in `MOCK_MODE=true` or live ThetaData mode), and build/run `frontend/` locally.

---

### Backend Core & Data Contracts (`backend/`)

#### [NEW] `backend/pyproject.toml`
Dependencies (explicitly excluding `pandas`):
- `fastapi`, `uvicorn[standard]`, `pydantic>=2.7`, `pydantic-settings`
- `polars>=1.0`, `aiosqlite`, `httpx`, `python-dotenv`, `tzdata`
- `thetadata` (official direct-connection client)
- Dev/test: `pytest`, `pytest-asyncio`

#### [NEW] `backend/app/config.py`
`pydantic-settings` loader validating `.env` settings, spread widths, liquidity cutoff (`0.15`), delta band (`0.10`–`0.15`), exit multipliers (`0.50` TP / `2.0` SL), and polling cadence.

#### [NEW] `backend/app/models.py`
Strict Pydantic v2 schemas implementing the exact `/ws/market-state` JSON payload contract:
- `GexProfilePoint(strike: float, net_gex: float)`
- `GexMetrics(net_gex: float, call_wall: float, put_wall: float, gamma_flip: float, expected_move: float, profile: list[GexProfilePoint])`
- `TradeTicket(strategy: Literal["BULL_PUT_SPREAD", "BEAR_CALL_SPREAD"], expiration: str, short_strike: float, long_strike: float, short_delta: float, credit: float, max_risk: float, take_profit: float, stop_loss: float, status: Literal["ACTIONABLE", "BLOCKED", "MONITORING"])`
- `CircuitBreakerState(active: bool, reason: str | None)`
- `MarketStatePayload(timestamp: str, ticker: str, spot: float, vix: float, vix1d: float, regime: Literal["MEAN_REVERSION", "TREND_VOLATILE"], gex: GexMetrics, active_ticket: TradeTicket | None, circuit_breaker: CircuitBreakerState)`
- Supporting models: `CandleBar(time: int, open: float, high: float, low: float, close: float)`, `TrackedPosition`, `AlertEvent`, `RawMarketSnapshot`.

#### [NEW] `backend/config/blackouts.json`
Configurable macro event blackout windows (e.g., FOMC, CPI, NFP) loaded without blocking the event loop.

---

### Backend Ingestion Worker (`backend/app/ingestion.py`)

#### [NEW] `backend/app/ingestion.py`
Decoupled non-blocking ingestion pipeline:
- **Live ThetaData Adapter (`ThetaDataFeed`)**:
  - Uses `ThetaClient(api_key=settings.thetadata_api_key, dataframe_type="polars")` directly (no Java terminal, no `pandas`).
  - Resolves 0DTE and 1DTE trading expirations.
  - Polls `SPX`, `SPY`, `VIX`, and `VIX1D` live prices plus 0DTE/1DTE option chain Greeks, NBBO quotes, and cached Open Interest into normalized Polars DataFrames (`["expiration", "strike", "right", "bid", "ask", "mid", "delta", "gamma", "iv", "open_interest"]`).
  - Wraps synchronous SDK calls in `asyncio.to_thread(...)` so the FastAPI event loop is never blocked.
- **Synthetic Market Generator (`MockMarketFeed`)**:
  - Enabled when `MOCK_MODE=true`.
  - Pre-seeds realistic intraday 1m OHLC candle history (so 1m/5m candlesticks render immediately on load) and evolves `SPX`, `SPY`, `VIX`, `VIX1D`, and full 0DTE/1DTE option chains with deterministic-seeded analytic Black-Scholes Greeks, vol skew, institutional Call/Put Wall OI clusters, and realistic NBBO spreads (including illiquid/zero-bid wings).
  - Supports runtime mock scenario triggers (`AUTO`, `MEAN_REVERSION`, `TREND_VOLATILE`, `OPENING_LOCKOUT`, `BLACKOUT`) via `POST /api/mock/scenario`.
- **Candle Aggregator (`CandleStore`)**:
  - Maintains rolling 1m candles per ticker and uses Polars resampling (`group_by_dynamic` / floor-bucket aggregation) to serve clean `1m` and `5m` OHLC bars via `GET /api/candles/{ticker}?interval=1m|5m`.
- **Worker (`IngestionWorker`)**:
  - Pushes `RawMarketSnapshot` objects into a bounded latest-state `asyncio.Queue` so ingestion never blocks evaluation or WebSocket fan-out.

---

### Backend Microstructure Quant Engine (`backend/app/quant_engine.py`)

#### [NEW] `backend/app/quant_engine.py`
Pure, stateless, deterministic Polars quantitative functions:
1. **Dealer Gamma Exposure (GEX)** via vectorized Polars expressions:
   ```python
   gex_df = chain_df.with_columns(
       pl.when(pl.col("right") == "C")
       .then(pl.col("gamma") * pl.col("open_interest") * 100.0 * (spot ** 2) * 0.01)
       .otherwise(-pl.col("gamma") * pl.col("open_interest") * 100.0 * (spot ** 2) * 0.01)
       .alias("contract_gex")
   )
   ```
   - Aggregates strike-level `net_gex` sorted by strike.
   - **Net GEX:** sum of `contract_gex` across the chain.
   - **Call Wall:** strike with maximum positive strike GEX.
   - **Put Wall:** strike with maximum negative strike GEX.
   - **Gamma Flip:** linear interpolation of the zero-crossing level closest to `spot`.
   - **Profile:** strike window around `spot` returned as `[{"strike": ..., "net_gex": ...}]`.
2. **Volatility Regime Filter:**
   - `MEAN_REVERSION` iff `net_gex > 0` AND `vix1d < vix` (contango).
   - `TREND_VOLATILE` iff `net_gex <= 0` OR `vix1d >= vix` (backwardation).
3. **Expected Move:**
   - Intraday expected move from live ATM straddle midpoint (`atm_call_mid + atm_put_mid`) on the active nearest expiration.

---

### Backend Strategy, Risk Gatekeeper & Mechanical Exits (`backend/app/strategy.py`)

#### [NEW] `backend/app/strategy.py`
Deterministic strategy and risk gatekeeper:
1. **Hard Circuit Breakers:**
   - Block if `regime == "TREND_VOLATILE"` (`Net GEX <= 0` or `VIX1D >= VIX`).
   - Block between `09:30–10:00 AM America/New_York` (opening volatility lockout).
   - Block during any active macro blackout window from `config/blackouts.json`.
   - Returns `CircuitBreakerState(active=True, reason="...")` and suppresses actionable trade tickets.
2. **Liquidity Filter (Vectorized Polars):**
   - Rejects any leg where `bid <= 0`, `mid <= 0`, or `(ask - bid) / mid > 0.15`.
3. **10–15 Delta 0DTE/1DTE Credit Spread Scanner:**
   - **Bull Put Spread:** short put `-0.15 <= delta <= -0.10` with `short_strike < min(put_wall, spot - expected_move)`, paired with liquid long put at `short_strike - spread_width`.
   - **Bear Call Spread:** short call `0.10 <= delta <= 0.15` with `short_strike > max(call_wall, spot + expected_move)`, paired with liquid long call at `short_strike + spread_width`.
   - Computes `credit`, `max_risk = width - credit`, `take_profit = round(0.50 * credit, 2)`, `stop_loss = round(2.00 * credit, 2)`.
4. **Mechanical Exit Alerts:**
   - Tracks active paper/alerted positions and marks them to market on every snapshot.
   - Fires `EXIT_TAKE_PROFIT` when `current_mark <= take_profit` (50% max profit) or `EXIT_STOP_LOSS` when `current_mark >= stop_loss` (2x credit stop-loss).

---

### Backend Persistence, Webhooks & FastAPI Server (`backend/app/db.py`, `alerts.py`, `main.py`)

#### [NEW] `backend/app/db.py`
Async SQLite repository via `aiosqlite` (WAL mode) storing `trade_tickets`, `positions`, and `alert_events`.

#### [NEW] `backend/app/alerts.py`
Async webhook dispatcher using `httpx.AsyncClient` and a non-blocking background queue for formatted Discord embeds and Telegram messages (configured solely via `.env`, graceful no-op if unset).

#### [NEW] `backend/app/main.py`
FastAPI app with async `lifespan` orchestrating `IngestionWorker`, `QuantEngine`, `StrategyGatekeeper`, `WebSocketHub`, `Database`, and `AlertDispatcher`:
- `WS /ws/market-state` (accepts `?ticker=SPX` or `?ticker=SPY`, defaults to `SPX`, emits the exact JSON payload contract).
- `GET /api/health` — status, `mock_mode`, connected clients.
- `GET /api/state/{ticker}` — latest `MarketStatePayload`.
- `GET /api/candles/{ticker}?interval=1m|5m` — Polars-aggregated OHLC bars for candlestick chart hydration.
- `GET /api/tickets`, `GET /api/positions`, `POST /api/positions/{id}/close`, `GET /api/alerts`, `GET /api/blackouts`.
- `POST /api/mock/scenario` (only active when `MOCK_MODE=true`).

---

### Rich Frontend Dashboard (`frontend/`)

Scaffolded with Next.js (App Router), TypeScript, Tailwind CSS, and `lightweight-charts` v5, styled as a **dark-mode institutional trading terminal** (obsidian/slate canvas `#090d14`, hairline borders, monospace `tabular-nums`, crisp emerald/rose/amber semantic accents).

#### [NEW] `frontend/src/types/market.ts`
Strict TypeScript contracts matching `/ws/market-state`, `/api/candles`, `/api/positions`, and `/api/alerts`.

#### [NEW] `frontend/src/hooks/useMarketStream.ts`
Native browser `WebSocket` hook with exponential-backoff reconnect, live `1m`/`5m` forming candle updates, REST candle hydration on ticker/timeframe switch, and live alert/position sync.

#### [NEW] `frontend/src/components/TopStatusBar.tsx`
- Ticker toggle (`SPX` / `SPY`) + live spot price & tick change.
- `VIX`, `VIX1D`, and `VIX - VIX1D` spread pill (Contango vs Backwardation).
- **Regime Badge:** `MEAN_REVERSION` (green/emerald) vs `TREND_VOLATILE` (red/rose).
- **Circuit Breaker Status Indicator:** `CLEAR` vs `LOCKED` (with hover/inline reason).
- WebSocket live status + UTC/ET clock + mock scenario selector (only rendered in mock mode).

#### [NEW] `frontend/src/components/MainCandlestickChart.tsx`
- **TradingView Lightweight Charts v5** (`createChart`, `CandlestickSeries`, `createPriceLine`).
- `1m` / `5m` timeframe toggle toolbar + live OHLC legend.
- Dynamic horizontal price lines directly on the candlestick chart:
  - **Call Wall** (emerald dashed)
  - **Put Wall** (rose dashed)
  - **Gamma Flip** (amber dotted)
  - **Expected Move Upper & Lower** (`spot ± expected_move`, cyan subtle lines)

#### [NEW] `frontend/src/components/GexProfilePanel.tsx`
- Positioned **directly next to the Main Chart Panel** (`grid-cols-12`: 8 cols candlestick chart, 4 cols GEX profile).
- **Horizontal bar chart** displaying strike-by-strike `net_gex` sorted from high strike (top) to low strike (bottom) so levels align visually with the price axis:
  - Positive GEX bars extend right in emerald; negative GEX bars extend left in rose.
  - Inline visual callouts/tags for **Call Wall**, **Put Wall**, **Gamma Flip**, and **Spot** strike.
  - Compact header KPIs for total **Net GEX** (`$B/$M`) and **Expected Move** (`±$`).

#### [NEW] `frontend/src/components/TradeTicketAndAlerts.tsx`
- **Top Trade Ticket Card:** Actionable card showing strategy (`BULL_PUT_SPREAD` / `BEAR_CALL_SPREAD`), 0DTE/1DTE expiration, Short & Long strikes, Short Delta, Credit, Max Risk, **50% Take Profit**, and **2x Stop Loss** levels, plus a prominent circuit breaker lock banner when trading is blocked.
- **Tracked Positions Strip & Scrollable Alert History Log:** Live mechanical exit progress (current mark vs 50% TP and 2x SL) alongside a scrollable chronological history of fired entry tickets and exit alerts from SQLite.

#### [NEW] `frontend/src/app/page.tsx`, `layout.tsx`, `globals.css`
Responsive institutional terminal layout wiring all panels together cleanly with zero TypeScript errors.

---

## Verification Plan & Definition of Done

### 1. Deterministic Backend Unit & Integration Tests (`backend/tests/`)
Create and run `pytest` covering:
- **`test_quant_engine.py`:**
  - Exact Polars GEX formula (`Gamma * OI * 100 * Spot^2 * 0.01`, +Call / -Put).
  - Call Wall, Put Wall, Gamma Flip zero-crossing, and ATM straddle Expected Move calculation.
  - Regime switching: `Net GEX > 0` & `VIX1D < VIX` → `MEAN_REVERSION`; `VIX1D >= VIX` or `Net GEX <= 0` → `TREND_VOLATILE`.
- **`test_strategy.py`:**
  - `VIX1D > VIX` (`TREND_VOLATILE`) hard circuit breaker blocks trades.
  - `09:30–10:00 AM ET` opening window and `blackouts.json` windows block trades.
  - Liquidity filter rejects legs with `(ask - bid) / mid > 0.15` or `bid == 0`.
  - Valid 10–15Δ Bull Put Spread strictly below Put Wall & lower EM, and Bear Call Spread strictly above Call Wall & upper EM.
  - Mechanical exit triggers at **50% max profit** (`mark <= 0.5 * credit`) and **2x credit stop-loss** (`mark >= 2.0 * credit`).
- **`test_api_ws.py`:**
  - Backend starts cleanly in `MOCK_MODE=true`.
  - `WS /ws/market-state` streams valid JSON matching the exact schema contract (all required keys & types).
  - `GET /api/candles/SPX?interval=1m` and `5m` return valid OHLC bars; SQLite logs generated tickets & exit alerts.
  - Static check confirming zero `pandas` imports in `backend/`.

Command:
```powershell
cd backend
uv run pytest -v
```

### 2. Live Backend Startup & WebSocket Stream Check
Start the backend in `MOCK_MODE=true` (`uvicorn app.main:app --port 8000`) and verify live JSON payloads streaming over `ws://localhost:8000/ws/market-state` and HTTP health/candle endpoints.

### 3. Frontend Production Build & Type Check
Run production build in `frontend/` and verify zero TypeScript or Next.js build errors:
```powershell
cd frontend
npm run build
```

### 4. Visual & Interactive Dashboard Verification + Documentation
- Launch both services locally in `MOCK_MODE=true` and verify the rendered dark-mode terminal UI in a browser (Top Status Bar, 1m/5m Candlesticks with Call Wall/Put Wall/Gamma Flip/EM price lines, side-by-side Horizontal GEX Profile bars, Top Trade Ticket card, and scrollable Alert History).
- Confirm `README.md` provides clear, exact local commands to run both services and `.env.example` documents all environment variables with zero hardcoded secrets.
