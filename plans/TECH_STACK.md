# Tech Stack Overview (Frontend to Backend)

Sourced from [`frontend/package.json`](../frontend/package.json) and [`backend/pyproject.toml`](../backend/pyproject.toml).

---

## 1. Frontend (`frontend/`)
- **Framework:** Next.js `15.3.2` (App Router) + React `19.1.0`
- **Language:** TypeScript `5.8.3`
- **Styling & Icons:** Tailwind CSS `4.1.0` (`@tailwindcss/postcss`) + `lucide-react` `0.511.0`
- **Financial Charting:** TradingView `lightweight-charts` `5.0.7` (candlesticks, EMA/TWAP overlays, GEX wall lines, entry/exit markers) + custom SVG/DOM visualizations (GEX profile, equity curves, `SessionTimeBar`)
- **State & Real-Time Client:** React Context (`MarketStreamContext`) + native browser `WebSocket` & `fetch` (including NDJSON streaming for multi-day backtests)

---

## 2. Transport & API Layer
- **REST API:** FastAPI `>=0.115.0` running on Uvicorn (`uvicorn[standard]>=0.32.0`, ASGI)
- **Real-Time Streaming:** Native WebSockets (`WS /ws/market-state`, `WS /ws/live-alerts`, `WS /ws/simulation/{run_id}`, `WS /ws/simulated-live-alerts/{session_id}`) + NDJSON streaming (`POST /api/backtest/long-otm/range-stream`)
- **Schema Validation & Config:** Pydantic v2 (`>=2.9.0`), `pydantic-settings` (`>=2.6.0`), `python-dotenv` (`>=1.0.1`)

---

## 3. Backend Quantitative & Strategy Engine (`backend/`)
- **Runtime:** Python `3.12+` with `asyncio` non-blocking concurrency (`asyncio.to_thread` for blocking SDK/disk I/O)
- **Data Processing:** **Polars** (`>=1.12.0`) exclusively for all DataFrames, option chain filtering, GEX aggregation, resampling, and Delta-Gamma repricing *(zero `pandas` imports)*
- **Options Math:** Pure Python `math` analytic Black-Scholes solver ([`bs_math.py`](../backend/app/bs_math.py) — IV, Delta, Gamma, Theta, Vega)
- **Timezones:** Python `zoneinfo` + `tzdata` (`>=2024.2`) for `America/Chicago` (CST) & `America/New_York` (ET) market session gating

---

## 4. Market Data & External Integrations
- **Market Data Provider:** ThetaData v3 Python gRPC SDK (`thetadata`) — direct connection (no local Java terminal) for live & historical index prices/OHLC (`SPX`, `SPY`, `VIX`, `VIX1D`), 0DTE/1DTE option Greeks, NBBO quotes, and Open Interest
- **Alert Webhooks:** `httpx` (`>=0.27.0`, async `httpx.AsyncClient`) for non-blocking Discord & Telegram alert dispatch

---

## 5. Storage & Local Caching (`backend/data/`)
- **Relational Database:** SQLite (WAL mode) accessed asynchronously via `aiosqlite` (`>=0.20.0`) — stores live trades, alerts, simulation runs, and `live_alert_trades` (`backend/data/zero_dte.db`)
- **Historical Data Cache:** Apache Parquet files (via Polars) under `backend/data/thetadata_cache/` (`bars.parquet`, `chains.parquet`, and per-contract `5s` quote caches)
- **Live Tick Audit Recorder:** Append-only JSONL logs under `backend/data/live_ticks/` for exact `RECORDED_LIVE` session replay
- **Macro Blackout Config:** JSON config ([`blackouts.json`](../backend/config/blackouts.json))

---

## 6. Testing & Developer Tooling
- **Backend Package Manager & Tests:** `uv` virtual environment + `pytest` (`>=8.3.0`), `pytest-asyncio` (`>=0.24.0`), `websockets` (`>=13.0`), FastAPI `TestClient`
- **Frontend Tests & Typecheck:** Vitest `5.1.2` + `@testing-library/react` `16.3.3` + `@testing-library/jest-dom` `8.0.0` + `jsdom` `29.1.1` + `tsc --noEmit`
- **Local Orchestration:** Windows batch launchers ([`scripts/start.bat`](../scripts/start.bat), [`scripts/stop.bat`](../scripts/stop.bat)) running FastAPI on `:8000` and Next.js on `:3000`
