# SPX 6-Month OTM Options Regime Backtest Report (`2026-05-28` to `2026-11-27`)

> [!NOTE]
> **Executive Summary:** Over 66 sampled SPX trading sessions (`2026-05-28` → `2026-11-27`), **`CALM_CONTANGO`** (`VIX1D < VIX` and `VIX1D < 30`) — rather than Negative GEX alone — is the primary performance driver. Under `ALL_REGIMES`, **`POS_GEX + CALM_CONTANGO`** achieved the highest win rate at **`65.4%`** (`3.33` profit factor, `+\$10,689`/ct across `81` trades), while **`NEG_GEX + CALM_CONTANGO`** delivered the highest total profit at **`+\$18,424`/ct** (`61.2%` WR, `2.74` PF across `147` trades). Combining both via **`ALL_REGIMES`** produced **`62.2%` WR**, **`2.67` PF**, and **`+\$28,568`/ct** across `233` trades — outperforming both `TREND_VOLATILE_ONLY` (`60.9%` WR, `+\$18,657`/ct) and `SWEET_SPOT_ONLY` (`61.2%` WR, `+\$18,427`/ct).

---

## 1. Data Coverage & Sampling Scope

- **Window:** `2026-05-28` through `2026-11-27` (6 months)
- **Sample Size:** `66` evenly spaced trading days (~2–3 sessions per week across every month in the window)
- **Data Resolution & Source:** `1m` ThetaData historical option Greeks + underlying OHLC bars
- **Integrity:** `66 / 66` targeted days loaded (`0` skipped holidays, `0` permission-denied responses, `0` failed dates)
- **Observed 1-Minute Bar Distribution (`25,629` total regime-classified bars):**
  - **Coarse Macro Regime:** `TREND_VOLATILE`: `15,303` bars | `MEAN_REVERSION`: `10,326` bars
  - **Microstructure Sub-Regimes:** `NEG_GEX + CALM_CONTANGO`: `13,028` bars | `POS_GEX + CALM_CONTANGO`: `10,391` bars | `NEG_GEX + PANIC_VOL`: `1,714` bars | `POS_GEX + PANIC_VOL`: `496` bars

> [!TIP]
> Note on Win/Loss counts: Trades closing at exact breakeven (`$0.00`) count toward `Trades` but are excluded from `Wins` (`> 0`) and `Losses` (`< 0`). For example, `ALL_REGIMES` has `145` wins + `83` losses + `5` flat = `233` total trades.

---

## 2. Engine Filter Modes Comparison

| Filter Mode | Trades | W / L (Flat) | Win Rate | Profit Factor | Expectancy (pts) | Net P&L (pts) | Net P&L (1 ct) | Max DD (pts) | Max Loss Streak | Exit Mix (TP / Trail / SL / Time) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`ALL_REGIMES`** | `233` | `145 / 83 (5)` | **`62.2%`** | **`2.67`** | `+1.23` | **`+285.68`** | **`+\$28,568`** | `13.67` | `5` | `91 / 78 / 52 / 12` |
| **`SWEET_SPOT_ONLY`** | `152` | `93 / 56 (3)` | `61.2%` | `2.61` | `+1.21` | `+184.27` | `+\$18,427` | **`9.65`** | `5` | `54 / 56 / 32 / 10` |
| **`TREND_VOLATILE_ONLY`** | `156` | `95 / 58 (3)` | `60.9%` | `2.48` | `+1.20` | `+186.57` | `+\$18,657` | `11.90` | `5` | `56 / 56 / 33 / 11` |

**Key Observation:** `SWEET_SPOT_ONLY` (excluding `PANIC_VOL` from `TREND_VOLATILE`) reduced max drawdown from `11.90` pts to `9.65` pts while improving profit factor from `2.48` to `2.61` with virtually identical net profit (`+\$18,427` vs `+\$18,657`). Allowing high-conviction setups in all regimes (`ALL_REGIMES`) added `+\$9,911`–`+\$10,141`/ct in additional profit while lifting both overall win rate (`62.2%`) and profit factor (`2.67`).

---

## 3. Entry-Bar Microstructure Sub-Regimes (Under `ALL_REGIMES`)

Breaking down every `ALL_REGIMES` trade by the exact GEX + Volatility Term-Structure regime active at entry reveals where the true edge lives:

| Entry Sub-Regime | Trades | W / L (Flat) | Win Rate | Profit Factor | Avg Win / Avg Loss (pts) | Expectancy (pts) | Net P&L (pts) | Net P&L (1 ct) | Max DD (pts) | Exits (TP / Trail / SL / Time) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`POS_GEX + CALM_CONTANGO`** | `81` | `53 / 26 (2)` | **`65.4%`** | **`3.33`** | `+2.88 / -1.76` | **`+1.32`** | `+106.89` | `+\$10,689` | **`7.87`** | `37 / 23 / 20 / 1` |
| **`NEG_GEX + CALM_CONTANGO`** | `147` | `90 / 54 (3)` | `61.2%` | `2.74` | `+3.23 / -1.96` | `+1.25` | **`+184.24`** | **`+\$18,424`** | `9.65` | `52 / 55 / 30 / 10` |
| **`NEG_GEX + PANIC_VOL`** | `4` | `2 / 2 (0)` | `50.0%` | `1.17` | `+6.95 / -5.95` | `+0.50` | `+2.00` | `+\$200` | `11.90` | `2 / 0 / 1 / 1` |
| **`POS_GEX + PANIC_VOL`** | `1` | `0 / 1 (0)` | `0.0%` | `0.00` | `0.00 / -7.45` | `-7.45` | `-7.45` | `-\$745` | `7.45` | `0 / 0 / 1 / 0` |

> [!IMPORTANT]
> **Why did `POS_GEX + CALM_CONTANGO` (`MEAN_REVERSION`) perform so well (`65.4%` WR, `3.33` PF)?**
> In earlier engine iterations, trading inside Positive GEX (`MEAN_REVERSION`) suffered from dealer-pinned chop. Under the upgraded 5-pillar engine (`1.0–3.0 ATR` expansion, Dealer Call/Put Wall clearance, and Conviction Score `>= 70`), weak pinned noise is filtered out. The `81` trades that *do* clear all gates in `POS_GEX + CALM_CONTANGO` are genuine structural breakouts occurring while short-dated implied volatility is inexpensive (`VIX1D < VIX` & `< 30`).
> Meanwhile, Adaptive Panic Mode (`Score >= 85`, 2-loss daily halt) gated `PANIC_VOL` down to just **5 trades total over 6 months** (`40.0%` combined win rate, `-\$545`/ct net), protecting capital during vol-spike sessions.

---

## 4. Direction Split: Buy Calls (`LONG_CALL`) vs. Buy Puts (`LONG_PUT`)

| Filter Mode | Direction | Trades | W / L (Flat) | Win Rate | Profit Factor | Expectancy (pts) | Net P&L (pts) | Net P&L (1 ct) | Max DD (pts) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`ALL_REGIMES`** | `LONG_CALL` | `100` | `60 / 37 (3)` | **`60.0%`** | **`2.48`** | `+0.97` | `+96.93` | `+\$9,693` | `8.90` |
| **`ALL_REGIMES`** | `LONG_PUT` | `133` | `85 / 46 (2)` | `63.9%` | `2.79` | `+1.42` | **`+188.75`** | **`+\$18,875`** | `11.90` |
| **`SWEET_SPOT_ONLY`** | `LONG_CALL` | `58` | `31 / 26 (1)` | `53.4%` | `1.57` | `+0.47` | `+27.40` | `+\$2,740` | `8.90` |
| **`SWEET_SPOT_ONLY`** | `LONG_PUT` | `94` | `62 / 30 (2)` | **`66.0%`** | **`3.35`** | **`+1.67`** | `+156.87` | `+\$15,687` | `9.00` |
| **`TREND_VOLATILE_ONLY`** | `LONG_CALL` | `58` | `31 / 26 (1)` | `53.4%` | `1.57` | `+0.47` | `+27.40` | `+\$2,740` | — |
| **`TREND_VOLATILE_ONLY`** | `LONG_PUT` | `98` | `64 / 32 (2)` | `65.3%` | `3.03` | `+1.62` | `+159.17` | `+\$15,917` | — |

**Takeaway on Calls vs. Puts:**
- **`LONG_PUT`** is consistently strong across all modes (`63.9%–66.0%` WR, `2.79–3.35` PF). Best pure Put quality occurs in `SWEET_SPOT_ONLY` (`66.0%` WR, `3.35` PF, `+\$15,687`/ct).
- **`LONG_CALL`** benefits dramatically from enabling `POS_GEX + CALM_CONTANGO` via `ALL_REGIMES`: Call trades increased from `58` to `100`, win rate jumped from **`53.4%` → `60.0%`**, profit factor climbed from **`1.57` → `2.48`**, and Call net P&L more than tripled from **`+\$2,740` → `+\$9,693`/ct** (bullish breakouts often occur after Spot rises back into Positive GEX territory).

---

## 5. Monthly Performance Breakdown (`2026-05` – `2026-11`)

| Month | `ALL_REGIMES` (Trades / WR / PF / Net) | `SWEET_SPOT_ONLY` (Trades / WR / PF / Net) | `TREND_VOLATILE_ONLY` (Trades / WR / PF / Net) |
| :--- | :---: | :---: | :---: |
| **`2026-05`** *(tail)* | `8` / `75.0%` / `7.51` / `+\$2,323` | `0` / `—` / `—` / `\$0` | `0` / `—` / `—` / `\$0` |
| **`2026-06`** | `58` / `56.9%` / `2.14` / `+\$6,320` | `40` / `55.0%` / `2.30` / `+\$4,575` | `43` / `55.8%` / `2.22` / `+\$5,220` |
| **`2026-07`** | `35` / `62.9%` / `2.71` / `+\$3,610` | `24` / `62.5%` / `1.59` / `+\$938` | `24` / `62.5%` / `1.59` / `+\$938` |
| **`2026-08`** | `30` / `56.7%` / `1.89` / `+\$1,907` | `11` / `63.6%` / `2.79` / `+\$915` | `11` / `63.6%` / `2.79` / `+\$915` |
| **`2026-09`** | `31` / `58.1%` / `1.42` / `+\$894` | `26` / `57.7%` / `1.39` / `+\$774` | `26` / `57.7%` / `1.39` / `+\$774` |
| **`2026-10`** | `38` / `63.2%` / `2.57` / `+\$2,939` | `28` / `64.3%` / `2.96` / `+\$2,560` | `28` / `64.3%` / `2.96` / `+\$2,560` |
| **`2026-11`** | `33` / `75.8%` / `4.55` / `+\$10,575` | `23` / `69.6%` / `4.38` / `+\$8,665` | `24` / `66.7%` / `3.77` / `+\$8,250` |

Every single sampled month across the 6-month window finished positive under all three modes.

---

## 6. Conclusions & Next-Step Options

1. **Best Overall Win Rate Sub-Regime:** **`POS_GEX + CALM_CONTANGO`** (`65.4%` WR, `3.33` PF), driven heavily by high-conviction breakouts passing the 5-pillar Dealer Wall clearance gate during calm volatility.
2. **Best Combined Portfolio Mode:** **`ALL_REGIMES`** (`62.2%` WR, `2.67` PF, `+\$28,568`/ct) — especially strong because it recovers `LONG_CALL` opportunities (`60.0%` WR vs `53.4%`) while Adaptive Panic Mode restricts `PANIC_VOL` to just `5` trades in 6 months.
3. **Strictest Risk-Controlled Mode (`TREND_VOLATILE` only):** **`SWEET_SPOT_ONLY`** (`61.2%` WR, `2.61` PF, lowest mode-level Max DD at `9.65` pts, and `66.0%` WR / `3.35` PF on `LONG_PUT`).
4. **Potential Engine Enhancement:** Combining the two Calm Contango buckets while excluding `PANIC_VOL` (`CALM_CONTANGO_ONLY` = `POS_GEX + CALM_CONTANGO` + `NEG_GEX + CALM_CONTANGO`) represents `228` trades (`143` wins / `80` losses / `5` flat = `62.7%` WR) and `+\$29,113`/ct combined across those two observed entry buckets (`+\$10,689 + +\$18,424`). Note: exact simulated portfolio equity/drawdown under a dedicated `CALM_CONTANGO_ONLY` toggle depends on 2-loss daily halt ordering across days, so wiring it as a mode option would allow direct verification.
