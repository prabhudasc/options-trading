# SPX/SPY 0DTE & 1DTE Quantitative Options Engine & Alerting Dashboard

A decoupled, real-time quantitative options microstructure engine and institutional dark-mode alerting dashboard for `SPX` and `SPY` 0DTE & 1DTE credit spreads, powered by **ThetaData** (direct v3 Python client, no local Java terminal), **Polars**, **FastAPI**, and **Next.js + TradingView Lightweight Charts**.


## Architecture

- **`backend/` (Python 3.12+):**
  - `app/ingestion.py` — Non-blocking async ingestion worker streaming/polling `SPX`, `SPY`, `VIX`, `VIX1D` and 0DTE/1DTE option chain Greeks, NBBO quotes, and Open Interest directly into **Polars** DataFrames (`ThetaDataFeed`), plus a realistic Black-Scholes `MOCK_MODE=true` replay engine and Polars 1m/5m candle aggregator.
  - `app/quant_engine.py` — Vectorized **Polars** Dealer Gamma Exposure (GEX: `Gamma * OI * 100 * Spot^2 * 0.01`, `+Call / -Put`), Call Wall, Put Wall, Gamma Flip zero-crossing interpolation, ATM Straddle Expected Move, and Volatility Regime filter (`MEAN_REVERSION` iff `Net GEX > 0` and `VIX1D < VIX`; else `TREND_VOLATILE`).
  - `app/strategy.py` — Deterministic 10–15Δ 0DTE/1DTE credit spread scanner strictly outside Call/Put Walls and Expected Move bounds, `(ask - bid) / mid <= 0.15` & `bid > 0` liquidity filter, hard circuit breakers (`TREND_VOLATILE`, `09:30–10:00 AM ET` opening lockout, `config/blackouts.json`), and mechanical exit triggers (**50% max profit** / **2x credit stop-loss**).
  - `app/db.py` & `app/alerts.py` — Async SQLite persistence (`aiosqlite`, WAL mode) and non-blocking Discord/Telegram webhook dispatch (`httpx`).
  - `app/main.py` — FastAPI server exposing `WS /ws/market-state` and REST endpoints (`/api/health`, `/api/candles/{ticker}`, `/api/positions`, `/api/alerts`, `/api/mock/scenario`).
- **`frontend/` (TypeScript / Next.js App Router):**
  - Dark-mode institutional trading terminal built with Tailwind CSS, TradingView Lightweight Charts v5, a persistent WebSocket `MarketStreamProvider`, and a collapsible **left navigation panel** (`src/config/navigation.ts`) driving six dedicated screens:
    - `/` (**Live Terminal**): `1m`/`5m` candlesticks + Call Wall, Put Wall, Gamma Flip, and Expected Move horizontal price lines, side-by-side horizontal Net GEX profile, Top Trade Ticket card, and quick Alert/Position feed.
    - `/gex` (**GEX & Volatility**): Expanded strike-by-strike GEX ladder, distance-to-wall KPIs, gamma magnet tables, and VIX/VIX1D term-structure diagnostics.
    - `/simulation` (**Simulation**): Interactive ThetaData v3 historical intraday replay (`09:30–16:00 ET`) for `SPX`/`SPY` on any historical trading date (`1m`/`5m` step, Play/Pause/Reset, `1x`–`60x` speed, Instant Fast-Forward) running the exact live GEX/strategy/exit engine with isolated SQLite history, muted webhooks, and automatic local Polars Parquet caching (`backend/data/thetadata_cache/`).
    - `/backtest` (**OTM Backtest**): Focused day-trader backtester exclusively for 20–35Δ OTM Buy Calls & Buy Puts (`+50% TP / -35% SL`), sharing the local ThetaData Parquet cache, with Ticker text input, trading date picker, Regime Filter toggle, 1-row Session Scorecard, 5-column trade output table, and CSV export.
    - `/positions` (**Positions & Exits**): Tracked paper spreads with visual 2x SL ↔ 50% TP exit gauges and manual close controls.
    - `/alerts` (**Alert & Ticket Log**): Filterable SQLite audit trail of fired tickets and exit alerts.
    - `/risk` (**Risk & Blackouts**): Live circuit breaker status, deterministic risk rules, and scheduled macro blackout windows (`config/blackouts.json`).
    - `/settings` (**System & Feeds**): Backend health telemetry, webhook readiness, and interactive `MOCK_MODE` scenario simulator.
  - To add new screens later, register the link in `frontend/src/config/navigation.ts` and add `frontend/src/app/<route>/page.tsx`.

---

## Quickstart

### One-Command Startup (Recommended on Windows)

Launch both the FastAPI backend and Next.js frontend together with a single script (auto-bootstraps `backend/.env`, Python venv, and `node_modules` if missing, and cleanly stops both on `Ctrl+C`):

```powershell
.\scripts\start.ps1
```

Or double-click `scripts\start.bat`. If `8000` or `3000` are already in use, the script automatically selects the next available free ports and wires CORS/WebSocket URLs to match. You can also specify preferred starting ports explicitly:

```powershell
.\scripts\start.ps1 -BackendPort 8010 -FrontendPort 3005
```

Optional flags: `-Prod` (uses `next start` production server), `-NoBrowser` (don't auto-open browser).

To stop both services from another terminal (or double-click `scripts\stop.bat`):

```powershell
.\scripts\stop.ps1
```

To restart cleanly (`scripts\stop.bat` followed by `scripts\start.bat`):

```powershell
.\scripts\restart.bat
```

### Manual Setup (Two Terminals)

#### 1. Configure Environment Variables

Copy `.env.example` to `backend/.env`:

```powershell
Copy-Item .env.example backend\.env
```

- Leave `MOCK_MODE=true` to test the full pipeline and UI outside market hours with synthetic `SPX`/`SPY`/`VIX`/`VIX1D` data.
- For live ThetaData streaming, set `MOCK_MODE=false` and add your `THETADATA_API_KEY` (and optional `DISCORD_WEBHOOK_URL` / `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`) in `backend/.env`.

### 2. Run the Backend (`backend/`)

Install dependencies (using `uv`) and run the deterministic test suite:

```powershell
uv sync --directory backend --python 3.12
uv run --directory backend pytest -v
```

Start the FastAPI + WebSocket server on `http://localhost:8000`:

```powershell
uv run --directory backend uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### 3. Run the Frontend (`frontend/`)

In a second terminal, install dependencies and start the Next.js dashboard on `http://localhost:3000`:

```powershell
cd frontend
npm install
npm run dev
```

For a production build check:

```powershell
cd frontend
npm run build
```

---

## Key Endpoints

| Protocol | Endpoint | Description |
| :--- | :--- | :--- |
| `WS` | `/ws/market-state?ticker=SPX` | Real-time JSON stream (`SPX` or `SPY`) with spot, VIX/VIX1D, regime, GEX profile, active ticket, and circuit breaker state |
| `GET` | `/api/health` | Service health, active mode, connected WS client count |
| `GET` | `/api/candles/{ticker}?interval=1m\|5m` | Polars-resampled intraday OHLC candlesticks |
| `GET` | `/api/positions` | Active & closed tracked paper positions with live mark-to-market P&L |
| `GET` | `/api/alerts` | Chronological SQLite log of fired trade tickets and 50% TP / 2x SL exit alerts |
| `GET` | `/api/blackouts` | Configured macro blackout windows from `config/blackouts.json` |
| `GET` | `/api/config` | Non-secret risk thresholds and feed/webhook readiness flags |
| `POST` | `/api/simulation/start` | Launch a ThetaData historical intraday replay (`SPX`/`SPY`, `YYYY-MM-DD`, `1m`/`5m`, speed) |
| `POST` | `/api/simulation/{run_id}/control` | Control active replay (`play`, `pause`, `reset`, `instant`, or live speed switch) |
| `POST` | `/api/backtest/long-otm` | Run focused OTM Buy Call / Buy Put historical backtest via ThetaData |
| `WS` | `/ws/simulation/{run_id}` | Stream bar-by-bar simulated candles, GEX, tickets, positions, and alerts |
| `GET` | `/api/simulation/runs` | List persisted simulation runs from isolated SQLite tables (`sim_runs`, `sim_positions`, `sim_alerts`) |
| `POST` | `/api/mock/scenario` | Switch synthetic scenario (`AUTO`, `MEAN_REVERSION`, `TREND_VOLATILE`, `OPENING_LOCKOUT`, `BLACKOUT`) in `MOCK_MODE=true` |
