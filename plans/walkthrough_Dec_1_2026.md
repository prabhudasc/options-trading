# Walkthrough: SPX/SPY 0DTE & 1DTE Quantitative Options Engine & Alerting Dashboard

## Summary of Changes

Built the complete decoupled monorepo in `d:\vscode-projects\antigravity\zero-dte-options`:

### 1. Monorepo Configuration & Documentation
- [.env.example](file:///d:/vscode-projects/antigravity/zero-dte-options/.env.example) — Documents all ThetaData, strategy, SQLite, blackout, and Discord/Telegram webhook environment variables with zero hardcoded secrets.
- [.gitignore](file:///d:/vscode-projects/antigravity/zero-dte-options/.gitignore) — Excludes `.env`, `.venv`, SQLite databases, and Next.js build output.
- [README.md](file:///d:/vscode-projects/antigravity/zero-dte-options/README.md) — Concise setup guide with exact local commands to configure `.env`, run `pytest`, start `backend/`, and build/run `frontend/`.

### 2. Backend Quantitative Engine (`backend/`)
All DataFrame operations use **Polars** exclusively (zero `pandas` imports), all I/O is non-blocking (`asyncio`, `aiosqlite`, `httpx.AsyncClient`, `asyncio.to_thread`), and all trading math is 100% deterministic:
- [pyproject.toml](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/pyproject.toml) — Python 3.12+ manifest managed via `uv` (`fastapi`, `uvicorn`, `polars`, `thetadata`, `aiosqlite`, `httpx`, `pydantic-settings`, `tzdata`, `pytest`).
- [config.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/config.py) & [models.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/models.py) — Typed settings loader and strict Pydantic v2 models implementing the exact `/ws/market-state` JSON payload schema.
- [ingestion.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/ingestion.py) — Decoupled `IngestionWorker` publishing immutable `RawMarketSnapshot`s to a bounded latest-state queue, backed by:
  - `ThetaDataFeed`: Direct-connection ThetaData v3 Python client (`ThetaClient(..., dataframe_type="polars")`, no Java terminal) for `SPX`, `SPY`, `VIX`, `VIX1D` and 0DTE/1DTE option Greeks, NBBO quotes, and 15-min cached Open Interest.
  - `MockMarketFeed`: `MOCK_MODE=true` synthetic replay with analytic Black-Scholes Greeks, skew, realistic Call/Put Wall OI clusters, and scenario controls (`AUTO`, `MEAN_REVERSION`, `TREND_VOLATILE`, `OPENING_LOCKOUT`, `BLACKOUT`).
  - `CandleStore`: Rolling `1m` OHLC bar store with Polars aggregation for `1m` and `5m` candlestick hydration.
- [quant_engine.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/quant_engine.py) — Vectorized Polars GEX (`Gamma * OI * 100 * Spot^2 * 0.01`, `+Call / -Put`), Call Wall, Put Wall, linearly interpolated Gamma Flip, ATM straddle Expected Move, and Volatility Regime classifier (`MEAN_REVERSION` vs `TREND_VOLATILE`).
- [strategy.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/strategy.py) — 10–15Δ 0DTE/1DTE Bull Put / Bear Call Spread scanner strictly outside Call/Put Walls and Expected Move bounds, `(ask - bid) / mid <= 0.15` & `bid > 0` liquidity filter, hard circuit breakers (`TREND_VOLATILE`, `09:30–10:00 AM ET`, [blackouts.json](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/config/blackouts.json)), and mechanical exit detector (**50% TP** / **2x credit SL**).
- [db.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/db.py), [alerts.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/alerts.py), [simulation.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/simulation.py), and [main.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/main.py) — Async SQLite WAL persistence (including isolated `sim_runs`, `sim_positions`, and `sim_alerts` tables), non-blocking Discord/Telegram webhook queue (strictly muted during simulations), live `WS /ws/market-state`, **Historical Simulation** endpoints, and **OTM Backtest** (`POST /api/backtest/long-otm`).
  - `ThetaDataHistoricalLoader` caches every fetched historical session (`SPX`/`SPY` OHLC, `VIX`, `VIX1D`, and 0DTE/1DTE option chains) to local Polars Parquet files under `backend/data/thetadata_cache/<TICKER>_<DATE>_<INTERVAL>/` (`bars.parquet` + `chains.parquet`) so both `/simulation` and `/backtest` reuse local data across runs and app restarts without re-fetching from ThetaData.
  - `ThetaDataHistoricalLoader` strictly enforces `THETADATA_API_KEY` (zero synthetic fallback), fetches historical `09:30–16:00 ET` `SPX`/`SPY` OHLC, `VIX`/`VIX1D`, 0DTE/1DTE option Greeks + NBBO quotes, and Open Interest directly into **Polars** DataFrames (`asyncio.to_thread`), and surfaces clear errors for missing keys, weekends/holidays, or subscription tier limits.
  - `SimulationSession` replays each bar at `1x`, `5x`, `15x`, `60x`, or `INSTANT` with Play/Pause/Reset controls through the exact live GEX, Volatility Regime, Circuit Breaker (`09:30–10:00 AM ET` & `blackouts.json`), liquidity filter, credit spread selector, and 50% TP / 2x SL exit logic.

### 3. Dark-Mode Institutional Terminal Dashboard (`frontend/`)
- **Expandable Left Navigation & Persistent App Shell:**
  - [navigation.ts](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/config/navigation.ts) — Central typed route registry organized into `Live Desk`, `Execution & Risk`, and `System` sections. Adding future screens requires only adding a nav entry and creating `frontend/src/app/<route>/page.tsx`.
  - [MarketStreamContext.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/context/MarketStreamContext.tsx) — Root client provider lifting `useMarketStream`, candles, positions, alerts, blackouts, and non-secret engine config so switching left-nav screens **never drops the live WebSocket stream**.
  - [SidebarNav.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/components/SidebarNav.tsx) & [AppShell.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/components/AppShell.tsx) — Collapsible left navigation rail (`240px ↔ 68px`, persisted in `localStorage`) with mobile slide-over drawer, active route highlight, live open-position / alert counts, and pulsing crimson circuit breaker badge, paired with the pinned [TopStatusBar.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/components/TopStatusBar.tsx) via [layout.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/layout.tsx).
- **Seven Dedicated App Router Screens:**
  - `/` ([page.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/page.tsx)) — **Live Terminal**: [MainCandlestickChart.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/components/MainCandlestickChart.tsx) (`1m`/`5m` candlesticks + Call Wall, Put Wall, Gamma Flip, and Expected Move horizontal price lines), side-by-side [GexProfilePanel.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/components/GexProfilePanel.tsx), and [TradeTicketAndAlerts.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/components/TradeTicketAndAlerts.tsx).
  - `/gex` ([gex/page.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/gex/page.tsx)) — **GEX & Volatility**: Call/Put Wall distance metrics, Gamma Flip proximity, Expected Move implied range, VIX/VIX1D term-structure gate, expanded horizontal GEX profile, and top positive/negative gamma magnet tables.
  - `/simulation` ([simulation/page.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/simulation/page.tsx) & [useSimulation.ts](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/hooks/useSimulation.ts)) — **Simulation**: `SPX`/`SPY` ticker selector, trading date picker, `1m`/`5m` bar step, Play/Pause/Reset + Speed (`1x`, `5x`, `15x`, `60x`, `INSTANT`) controls, live replayed candlesticks + horizontal GEX profile + Trade Ticket & Alerts, strict ThetaData error banner, and clickable SQLite Saved Simulation Runs history table.
  - `/backtest` ([backtest/page.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/backtest/page.tsx)) — **OTM Backtest**: Focused OTM Buy Call & Buy Put backtest screen with editable Ticker text box, `TradingDatePicker`, Regime Filter toggle (`TREND_VOLATILE` vs `All Regimes`), Run Simulation button, 4-card Session Scorecard, CSV Export, and clean 5-column trade output table (`Ticker`, `Ticker Price at Alert`, `Entry Price`, `Exit Price`, `Profit / Loss`).
  - `/positions` ([positions/page.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/positions/page.tsx)) — **Positions & Exits**: Summary KPIs, status/ticker filters, visual 2x SL ↔ 50% TP progress gauges, and manual close controls.
  - `/alerts` ([alerts/page.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/alerts/page.tsx)) — **Alert & Ticket Log**: Filterable full-screen SQLite audit trail with structured detail chips and webhook dispatch status.
  - `/risk` ([risk/page.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/risk/page.tsx)) — **Risk & Blackouts**: Live circuit breaker diagnostics, active deterministic risk parameters from `GET /api/config`, and scheduled macro blackout windows from `GET /api/blackouts`.
  - `/settings` ([settings/page.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/settings/page.tsx)) — **System & Feeds**: Engine health telemetry, Discord/Telegram webhook readiness (no secrets exposed), and interactive `MOCK_MODE` scenario simulator.

---

## Verification Results

### 1. Backend Automated Test Suite (`pytest`)
Executed `uv run --directory backend pytest -v`:
- **26 / 26 tests passed in 2.95s** (including `test_long_otm_backtest_endpoint_returns_only_long_calls_and_puts` and `test_thetadata_local_parquet_cache_reused_across_loader_instances` verifying Parquet disk cache reuse across restarts and both backtest/simulation flows).

### 3. Frontend Unit Tests & Type Check
Executed `npm test --prefix frontend` and `tsc -p frontend\tsconfig.json --noEmit`:
- **5 / 5 Vitest unit tests passed** ([TradingDatePicker.test.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/components/__tests__/TradingDatePicker.test.tsx) and [backtest.test.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/backtest/__tests__/backtest.test.tsx)).
- TypeScript `tsc --noEmit` exited with code `0` (zero type errors). (`npm run build` hit `EPERM` on `.next/server/app/` due to the live `next dev` server holding `.next` open.)


---

## High-Conviction Greeks-Driven OTM Signal Engine (Nov 2026)

### What Changed
- **Analytic Greeks ([bs_math.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/bs_math.py#L109-L148)):** Added `bs_theta_per_min` and `bs_vega` (pure stdlib `math`, zero `pandas`).
- **Configurable Quality Thresholds ([config.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/config.py#L40-L56) & [models.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/models.py#L37-L234)):** Tightened OTM band to `25–35Δ`, max spread to `10%`, `min_conviction_score = 70`, `15m` Theta cap `<= 8%`, `6` max daily OTM trades, `15m` SL / `5m` TP cooldowns, `15:15 ET` cutoff, `+25%`-armed Trailing Profit Lock, and `30m` underwater Time-Decay Stop.
- **5-Pillar Conviction Engine & Intraday Tracker ([strategy.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/strategy.py#L293-L799)):**
  - `IntradayContextTracker` computes rolling `EMA-9/21/50`, `Session TWAP`, `ATR14`, `5-bar` impulse, `ATM IV` vs `15-bar` mean, `25Δ` Put-Call IV Skew + velocity, and `VIX1D` slope.
  - `select_long_otm_option` gates entries through multi-timeframe alignment, `1.0–3.0 ATR` impulse band, TWAP overextension guard (`<= 0.80 EM`), Dealer Gamma Wall clearance (`>= max(2 ATR, 0.20 EM)` unless broken), ATM IV panic spike guard (`<= 1.12x`), `15m` Theta burn cap, `|Δ|·ATR >= 8%` leverage floor, and scores `0–100` across all 5 pillars (minimum `70`).
  - `evaluate_mechanical_exit` adds Trailing Profit Lock and 30-min Losing Time Stop alongside `+50% TP / -35% SL`.
- **Unified Engine Discipline ([simulation.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/simulation.py#L956-L1630) & [main.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/main.py#L126-L385)):** Enforced max 1 active OTM directional position per ticker + post-exit epoch cooldowns + daily alert cap across Live Terminal, `/simulation`, and `/backtest`.
- **OTM Backtest UI ([backtest/page.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/backtest/page.tsx#L18-L450) & [market.ts](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/types/market.ts#L27-L227)):** Preserved the clean 5-column table while adding `Score` badges + reason tags inside the `Ticker` cell, `TRAIL` / `TIME` exit pills, and CSV export columns.

### Real Session Validation & Verification
- **Real ThetaData Cached Session (`SPX 2026-11-24 1m`, `TREND_VOLATILE_ONLY`):** Reduced from **67 noisy trades** (`40.3%` WR, `-$1,742`/contract) to **5 high-conviction trades** (`4W / 1L`, **`80.0%` WR**, **`+$33.40` pts / `+$3,340` per contract**).
- **Backend Tests (`uv run --directory backend pytest -v`):** **31/31 passed** (`2.85s`), including new Greeks/wall/theta/IV/cooldown unit tests and `test_no_pandas_imported_anywhere_in_backend`.
- **Frontend Tests (`npm test --prefix frontend` & `tsc --noEmit`):** **5/5 passed** (`2.22s`) and TypeScript exited `0`.


---

## OTM Backtest Simulated Ticker Chart & Entry/Exit Signals (Nov 2026)

### What Changed
- **Backend Chart & Indicator Payload ([models.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/models.py#L201-L246) & [simulation.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/simulation.py#L1511-L1765)):** Enriched `LongOtmBacktestResponse` with `candles`, `indicators` (`ema9`, `ema21`, `twap`), and `session_levels` (median `call_wall`, `put_wall`, `gamma_flip`), plus `entry_epoch`, `exit_epoch`, and `exit_spot` on every `LongOtmTradeRow` (zero extra ThetaData calls).
- **Dedicated `BacktestChart` Component ([BacktestChart.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/components/BacktestChart.tsx)):** Built on TradingView Lightweight Charts v5 with `America/New_York` (`09:30–16:00 ET`) axis formatting:
  - Color-coded **Entry & Exit Signal Markers** via `createSeriesMarkers` (`▲ CALL` / `▼ PUT` with Conviction Score + `TP` / `TR` / `SL` / `TIME` / `EOD` exit P&L badges).
  - Toggleable **`EMA / TWAP`** overlays (`EMA-9`, `EMA-21`, `Session TWAP`) and **`GEX Walls`** (`Call Wall`, `Put Wall`, `Gamma Flip`).
  - Live hover OHLC + indicator readout strip.
  - Client-side **`1m` / `5m`** visual candle resampling without re-querying ThetaData.
  - **Click-a-Trade Spotlight:** Clicking any row in [backtest/page.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/backtest/page.tsx#L373-L460) smoothly zooms the chart to that trade's entry–exit window with a recap banner and **Full Day** reset button.

### Verification Results
- **Backend (`uv run --directory backend pytest -v`):** **31/31 passed**, including enriched chart/indicator/epoch assertions in [test_simulation.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/tests/test_simulation.py#L515-L556).
- **Frontend (`npm test --prefix frontend` & `tsc --noEmit`):** **6/6 passed** (`3.49s`, including new `BacktestChart` marker/resampling/click-to-zoom tests in [backtest.test.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/backtest/__tests__/backtest.test.tsx)) and TypeScript exited `0`.


---

## Sub-Regime Refinement: Adaptive Panic Mode, 10:05 Start, 2-Loss Halt & Sweet Spot Filter (Nov 2026)

### What Changed
- **Configuration & Models ([config.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/config.py#L46-L56), [models.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/models.py#L48-L236)):** Added `long_otm_entry_start_et = "10:05"`, `long_otm_max_consecutive_losses = 2`, `long_otm_panic_vix1d_threshold = 30.0`, `long_otm_panic_min_conviction_score = 85`, and `long_otm_panic_stop_loss_multiplier = 0.55`; added `"SWEET_SPOT_ONLY"` to `BacktestRegimeMode` and `panic_mode` flag to `TradeTicket` & `LongOtmTradeRow`.
- **Strategy & Execution Parity ([strategy.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/strategy.py#L477-L780), [simulation.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/simulation.py#L1187-L1730), [main.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/main.py#L256-L410)):**
  - Enforced the `10:05 AM ET` start window for OTM Long Calls/Puts (leaving Credit Spreads at `10:00 AM ET`).
  - Added Adaptive Panic Mode (`is_panic_volatility`: `VIX1D >= VIX` or `VIX1D >= 30`), requiring `Score >= 85`, widening SL to `-45%` (`0.55x`), and tagging `"PANIC-VOL"`.
  - Enforced the 2-consecutive-loss daily kill-switch across Live Terminal, Interactive Simulation, and OTM Backtest.
- **OTM Backtest UI ([backtest/page.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/backtest/page.tsx#L230-L495), [market.ts](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/types/market.ts#L38-L215)):** Added the 3rd **`Sweet Spot (Neg GEX)`** toggle button, rendered a **`PANIC-VOL`** pill on panic-regime trades, and added `Panic Mode` to CSV export.

### 10-Day Real Cached SPX Benchmark (`2026-10-15` to `2026-11-27`)
| Regime Filter | Before | After | Win Rate Change | Net P&L / Contract |
|---|---:|---:|---:|---:|
| **`TREND_VOLATILE_ONLY`** | 26t (17W / 9L) | 23t (16W / 7L) | `65.4%` → **`69.6%`** | `+$5,425` → **`+$6,450`** |
| **`SWEET_SPOT_ONLY`** | — | 22t (16W / 6L) | **`72.7%`** | **`+$6,865`** |
| **`ALL_REGIMES`** | 31t (20W / 11L) | 27t (20W / 7L) | `64.5%` → **`74.1%`** | `+$6,080` → **`+$7,570`** |

### Verification Results
- **Backend Tests (`uv run --directory backend pytest -v`):** **33/33 passed** (`3.18s`).
- **Frontend Tests & Typecheck (`npm test --prefix frontend` & `tsc --noEmit`):** **6/6 passed** (`2.31s`) and TypeScript exited `0`.


---

## Simulated Live Alerts Parity Upgrade — Option B (Nov 30, 2026)

### Root Cause Diagnosed on Nov 30 (`+\$458` Live vs. `-\$366` 5s Simulated)
1. **5-Second Minute-Rollover `bar_body` Coin Flip (`\$460` of the gap):** At `10:18:00 CST`, a `-0.35` tick across the minute boundary (`7342.77 → 7342.42`) froze `bar_body < 0`, blocking `SPX 7365 C` (which Live won `+\$10`), forcing Simulation to enter 1 minute late (`10:19:00`, `SPX 7370 C`, `-\$315` `STOP_LOSS`), and tripping the 2-loss halt.
2. **Missed `09:33:30 CST` Low (`7304.94`) & IV Expansion on Trade #2 (`\$383` of the gap):** `index_history_price(5s)` sampled `7306.03` instead of the intrabar low `7304.94`, and constant-IV Delta-Gamma peaked at `\$16.13` instead of `+50%` `TAKE_PROFIT` (`\$16.88`).

### Changes Implemented (Zero changes to `LiveAlertEngine` math or `/live-alerts` UI)
- **Passive Live Tick Recorder ([live_ticks.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/live_ticks.py), [config.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/config.py), [live_alerts.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/live_alerts.py#L527-L547)):** Passively logs each live `THETADATA` snapshot during `08:30–15:00 CST` to `backend/data/live_ticks/{TICKER}_{DATE}_ticks.jsonl` & `_chains.jsonl`, enabling **100% exact tick-for-tick replay** (`RECORDED_LIVE`) for every future live session.
- **`5s` OHLC + Real `5s` Single-Strike Exit Quotes ([simulation.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/simulation.py#L852-L895)):** Switched sub-minute index loading to `index_history_ohlc(5s)` (preserving true intrabar `high`/`low` with `spot = candle.open`), added `ThetaDataHistoricalLoader.load_contract_quotes_5s` (disk-cached single-strike `option_history_quote(5s)` for opened trades), and added intrabar `high`/`low` extreme TP evaluation in `LiveAlertReplaySession`.
- **Frontend Indicator ([market.ts](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/types/market.ts#L438-L485), [simulated-live-alerts/page.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/simulated-live-alerts/page.tsx#L429-L448)):** Added `data_source` (`HISTORICAL` vs `RECORDED_LIVE`) and a **`5s · RECORDED LIVE`** header badge when replaying recorded live ticks.

### Verification Results
- **Backend (`backend\.venv\Scripts\pytest.exe backend\tests -v`):** **47 passed** (1 warning), including `test_live_tick_recorder_and_exact_recorded_live_replay` (asserting 100% identical alert timestamps, strikes, entry/exit prices, exit reasons, and P&L), `test_simulated_live_alerts_5s_real_contract_quotes_and_intrabar_high_tp`, `test_loader_5s_point_in_time_alignment_and_strike_range`, and `test_no_pandas_imported_anywhere_in_backend`.
- **Frontend (`npm --prefix frontend test` & `tsc --noEmit`):** **16 passed** across 6 test files; `tsc --noEmit` exited **`0`**.
- **Real Nov 30, 2026 (`SPX`, `5s`) Cache Refresh & Replay Check:**
  - Load times: **4.33s** initial (`index_history_ohlc(5s)` + cached `1m` chains) and **2.51s** from disk cache across 4,681 bars.
  - Trade #2 (`SPX 7295 P` at `09:29:00 CST`) now captures the exact `09:33:30 CST` low (`7304.94`) and fills **`+50.0%` `TAKE_PROFIT` (`\$16.80`, `+\$560`)**, turning the Nov 30 historical `5s` replay from **`-\$366` to `+\$40`** (`+\$406` swing). Future sessions will automatically record live ticks for **100% `RECORDED_LIVE` parity**.

---

## Live Alerts History Screen & Daily SQLite Query API

### Changes Implemented (Zero changes to `/live-alerts` or `LiveAlertEngine` strategy/write logic)
- **Daily SQLite Persistence & Index ([db.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/db.py#L141-L173)):** Live alerts continue persisting daily in `live_alert_trades` (keyed by `trade_date` in CST); added composite index `idx_live_alert_trades_date_ticker` on `(trade_date, ticker)` for fast archive queries.
- **History API Endpoints ([models.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/models.py#L410-L422), [main.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/main.py#L633-L685)):**
  - `GET /api/live-alerts/history/dates` returns distinct stored `trade_date` values (descending) and `latest_date`.
  - `GET /api/live-alerts/history?date=YYYY-MM-DD&ticker=SPX` validates the `YYYY-MM-DD` date, queries `live_alert_trades` directly for any stored ticker (unaffected by `live_alert_tickers`), and returns computed `LiveAlertsSummary` alongside the stored `LiveAlertRecord` rows.
- **Left Navigation & UI ([navigation.ts](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/config/navigation.ts#L58-L73), [market.ts](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/types/market.ts#L415-L427), [live-alerts-history/page.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/live-alerts-history/page.tsx)):**
  - Added **`Live Alerts History`** (`/live-alerts-history`) under **`Live Desk`** directly below **`Simulated Live Alerts`**.
  - Built the UI to match **`Simulated Live Alerts`** (`Ticker` quick buttons + custom input, `TradingDatePicker` initialized to the latest SQLite date, `SessionTimeBar`, 6 KPI summary cards, CSV export, and the exact 12-column alert table) while omitting replay-only controls and fetching SQLite rows only when **`Run History`** is clicked.

### Verification Results
- **Backend ([test_live_alerts.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/tests/test_live_alerts.py)):** `backend\.venv\Scripts\pytest.exe backend\tests -v` — **48 passed** (1 warning), including `test_live_alerts_history_endpoints_and_db_index`.
- **Frontend ([liveAlertsHistory.test.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/live-alerts-history/__tests__/liveAlertsHistory.test.tsx)):** `npm --prefix frontend test` — **18 passed** across **7** test files; `tsc --noEmit` exited **`0`**.

---

## Repository Cleanup: `scripts/` & `plans/` Reorganization

- **Launcher Scripts (`scripts/`):** Moved `start.bat`, `start.ps1`, `stop.bat`, `stop.ps1`, `restart.bat`, and `restart.ps1` via `git mv` into `scripts/`. Updated `$ScriptDir` / `$RepoRoot` resolution and `.EXAMPLE` comments in [start.ps1](file:///d:/vscode-projects/antigravity/zero-dte-options/scripts/start.ps1), [stop.ps1](file:///d:/vscode-projects/antigravity/zero-dte-options/scripts/stop.ps1), and [restart.ps1](file:///d:/vscode-projects/antigravity/zero-dte-options/scripts/restart.ps1).
- **Planning & Report Docs (`plans/`):** Moved `implementation_plan.md`, `spx_6m_regime_report.md`, and `TECH_STACK.md` via `git mv` into `plans/`. Updated Quickstart paths in [README.md](file:///d:/vscode-projects/antigravity/zero-dte-options/README.md) and relative links in [TECH_STACK.md](file:///d:/vscode-projects/antigravity/zero-dte-options/plans/TECH_STACK.md).
- **Verification:** PowerShell AST syntax checks (`0` errors on all 3 `.ps1` files), `backend\.venv\Scripts\pytest.exe backend\tests -v` (**48 passed**), `npm --prefix frontend test` (**18 passed** across **7** files), and `tsc --noEmit` (exit **`0`**).

---

## ThetaData Single-Session Recovery, Market-Hours Gate & `SPX`-Only Default

- **Default Ticker (`SPX` only):** Updated default `tickers` to `"SPX"` in [config.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/config.py#L29) and [.env.example](file:///d:/vscode-projects/antigravity/zero-dte-options/.env.example#L16).
- **Single Shared `ThetaClient` & Session Auto-Recovery ([ingestion.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/ingestion.py#L27-L76), [simulation.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/simulation.py#L804-L865)):**
  - Added thread-safe `get_shared_theta_client()` and `reset_shared_theta_client()` so live polling (`ThetaDataFeed`) and historical simulation/backtest fetches (`ThetaDataHistoricalLoader`) share one process-wide `ThetaClient` session instead of kicking each other.
  - Detected `UNAUTHENTICATED` / `Invalid session ID` errors via `is_thetadata_session_error()` across both live and historical paths, resetting the stale session immediately and backing off cleanly (`max(15s, interval)`) before reconnecting.
- **After-Hours Live Polling Pause ([ingestion.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/ingestion.py#L31-L39)):** Gated live ThetaData `IngestionWorker` polling (`mock_mode=false`) to Mon–Fri `08:25–15:05 CST` (`is_live_market_hours()`), keeping `mock_mode=true` running 24/7.
- **Verification:** `backend\.venv\Scripts\pytest.exe backend\tests -v` — **53 passed** (including 5 new tests in [test_ingestion.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/tests/test_ingestion.py)); `npm --prefix frontend test` — **18 passed** across **7** test files; `tsc --noEmit` exited **`0`**.

---

## Live Alerts 3-Way Execution Mode Flag (`HYBRID` Default, `PURE_1M`, `LIVE_5S`)

- **Models & Config ([models.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/models.py#L331-L429), [config.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/config.py#L30-L37), [.env.example](file:///d:/vscode-projects/antigravity/zero-dte-options/.env.example#L16-L17)):** Added `LiveAlertExecutionMode = Literal["HYBRID", "PURE_1M", "LIVE_5S"]`, `live_alert_execution_mode = "HYBRID"` startup default, `execution_mode` on `LiveSessionStatus`, and `LiveExecutionModeRequest`.
- **Engine Cadence & Forming-Bar Buffer ([live_alerts.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/live_alerts.py#L578-L674)):**
  - `HYBRID` (default): builds completed `1m` OHLC candles before scanning entries (`bar_closed == True`), while running mechanical exits (`TP`, `SL`, `Trail`, `Time Stop`, `EOD`) on every `5s` tick.
  - `PURE_1M`: evaluates both entries and mechanical exits only on completed `1m` closes (preserving immediate `15:00 CST` EOD close).
  - `LIVE_5S`: preserves legacy `5s` entry + `5s` exit behavior; mid-session mode switches preserve open positions, warmup bars, and risk counters.
- **API & Frontend ([main.py](file:///d:/vscode-projects/antigravity/zero-dte-options/backend/app/main.py#L694-L697), [market.ts](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/types/market.ts#L337-L393), [live-alerts/page.tsx](file:///d:/vscode-projects/antigravity/zero-dte-options/frontend/src/app/live-alerts/page.tsx#L427-L449)):** Added `POST /api/live-alerts/execution-mode` (with `/ws/live-alerts` status broadcast) and the 3-way **`Hybrid 1m/5s` / `Pure 1m` / `Live 5s`** toggle in the Live Alerts header.
- **Verification:** `backend\.venv\Scripts\pytest.exe backend\tests -v` — **54 passed** (`8.90s`), including `test_live_alert_execution_modes_hybrid_pure1m_and_api_toggle`; `npm --prefix frontend test` — **19 passed** across **7** test files; `tsc --noEmit` exited **`0`**.
