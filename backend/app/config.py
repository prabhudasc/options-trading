from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import List, Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Application settings loaded exclusively from environment variables / .env."""

    model_config = SettingsConfigDict(
        env_file=(BACKEND_ROOT / ".env", BACKEND_ROOT.parent / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ThetaData credentials (direct connection, no local Java terminal)
    thetadata_api_key: str = Field(default="", description="ThetaData v3 API key")

    # Mode & polling cadence
    mock_mode: bool = Field(default=True, description="Replay synthetic data outside market hours")
    poll_interval_seconds: float = Field(default=5.0, ge=1.0, le=60.0)
    mock_tick_interval_seconds: float = Field(default=2.0, ge=0.25, le=30.0)
    tickers: str = Field(default="SPX")
    live_alert_tickers: str = Field(
        default="SPX",
        description="Comma-separated tickers monitored by Live Alerts",
    )
    live_alert_execution_mode: Literal["HYBRID", "PURE_1M", "LIVE_5S"] = Field(
        default="HYBRID",
        description="Live Alerts execution cadence: HYBRID (1m entry / 5s exit), PURE_1M (1m/1m), LIVE_5S (5s/5s)",
    )
    live_alert_strategy_mode: Literal["BOTH", "IRON_CONDOR", "LONG_OTM"] = Field(
        default="IRON_CONDOR",
        description="Live Alerts strategy mode: IRON_CONDOR (default; Long OTM runs in standalone long_otm desk), BOTH, or LONG_OTM",
    )

    # 2-Tranche Cash-Settled 0DTE Iron Condor parameters (10-wide SPX wings, <= $1,000 max risk/ct)
    ic_wing_width: float = Field(default=10.0, gt=0.0)
    ic_morning_entry_cst: str = Field(default="09:45")
    ic_morning_delta_min: float = Field(default=0.10, gt=0.0, lt=0.50)
    ic_morning_delta_max: float = Field(default=0.15, gt=0.0, lt=0.50)
    ic_afternoon_entry_cst: str = Field(default="12:45")
    ic_afternoon_delta_min: float = Field(default=0.12, gt=0.0, lt=0.50)
    ic_afternoon_delta_max: float = Field(default=0.18, gt=0.0, lt=0.50)
    ic_entry_window_minutes: int = Field(default=4, ge=1, le=30)
    ic_min_side_credit: float = Field(default=0.25, gt=0.0)
    ic_fee_per_leg: float = Field(default=1.30, ge=0.0)
    # Iron Condor G3+ Robustness Guards (5Y validated: 5/5 green years Limit & Natural, PF 1.60, t=+6.08)
    ic_skip_thursday: bool = Field(default=True, description="Skip Thursday IC entries (5/5 losing years)")
    ic_skip_month_end: bool = Field(default=True, description="Skip last trading day of month rebalance flows")
    ic_skip_nfp_morning: bool = Field(
        default=True,
        description="Skip Morning 09:45 IC on 1st Friday of month (US NFP employment release)",
    )
    ic_max_morning_eff_ratio: float = Field(
        default=0.28,
        ge=0.0,
        le=1.0,
        description="Max 08:30-09:45 CST Kaufman Efficiency Ratio for Morning IC (blocks straight-line trend days)",
    )
    ic_min_short_dist_pct: float = Field(
        default=0.40,
        ge=0.0,
        le=5.0,
        description="Min % OTM cushion from spot to nearest short strike on Morning IC (blocks vol-compressed traps)",
    )
    ic_afternoon_skip_morning_breach: bool = Field(
        default=True,
        description="Skip Afternoon 12:45 IC if spot has already breached Morning 09:45 10-15d short strike",
    )
    ic_afternoon_max_vix_chg: float = Field(
        default=1.0,
        ge=0.0,
        le=20.0,
        description="Max intraday 30-day VIX increase (12:45 - 08:30 CST) allowed for Afternoon IC (0 = disabled)",
    )
    ic_require_contango: bool = Field(
        default=False,
        description="Optional G4 gate: require VIX1D < VIX contango",
    )

    # Strategy & risk gatekeeper parameters
    spx_spread_width: float = Field(default=5.0, gt=0.0)
    spy_spread_width: float = Field(default=1.0, gt=0.0)
    target_delta_min: float = Field(default=0.10, gt=0.0, lt=0.50)
    target_delta_max: float = Field(default=0.15, gt=0.0, lt=0.50)
    max_spread_liquidity_ratio: float = Field(default=0.15, gt=0.0, le=1.0)
    take_profit_pct: float = Field(default=0.50, gt=0.0, lt=1.0)
    stop_loss_multiplier: float = Field(default=2.0, gt=1.0)

    # Long OTM Call/Put parameters (Pack L-Balanced: Completed 1m Level-Conquest + 2-Stage Wide Profit-Lock)
    long_otm_require_level_conquest: bool = Field(
        default=True,
        description="Pack L-Balanced: require completed 1m candle close conquering PDH/PDL, Dealer Wall, or Coiled ORB30 + Pre-Bar Session HOD/LOD",
    )
    long_otm_default_regime_mode: Literal[
        "POS_GEX_ONLY",
        "CALM_CONTANGO_ONLY",
        "TREND_VOLATILE_ONLY",
        "SWEET_SPOT_ONLY",
        "ALL_REGIMES",
    ] = Field(
        default="CALM_CONTANGO_ONLY",
        description="Default volatility/GEX regime gate for Long OTM (CALM_CONTANGO_ONLY = VIX1D < VIX & VIX1D < 28)",
    )
    long_otm_delta_min: float = Field(default=0.25, gt=0.0, lt=0.50)
    long_otm_delta_max: float = Field(default=0.35, gt=0.0, lt=0.50)
    long_otm_max_spread_ratio: float = Field(default=0.10, gt=0.0, le=1.0)
    long_otm_min_conviction_score: int = Field(default=70, ge=0, le=100)
    long_otm_max_theta_15m_pct: float = Field(default=0.18, gt=0.0, le=1.0)
    long_otm_max_mom_atr: float = Field(default=2.2, gt=0.0, le=10.0)
    long_otm_max_twap_em_ratio: float = Field(default=0.35, gt=0.0, le=5.0)
    long_otm_min_close_strength: float = Field(
        default=0.70,
        ge=0.0,
        le=1.0,
        description="Pack L-Balanced: min candle close strength (top/bottom 30% of 1m bar, blocks rejection wicks)",
    )
    long_otm_min_ker15: float = Field(
        default=0.35,
        ge=0.0,
        le=1.0,
        description="Pack L-Balanced: min 15-bar Kaufman Efficiency Ratio for clean directional thrust",
    )
    long_otm_max_vix1d: float = Field(
        default=28.0,
        gt=0.0,
        description="Pack L-Balanced: max VIX1D allowed for calm contango level-conquest entries",
    )
    long_otm_min_norm_gamma_per_dollar: float = Field(
        default=45000.0,
        ge=0.0,
        description="Pack L-Balanced: min spot-normalized convexity Gamma * Spot^2 / Mid on SPX 0DTE contracts",
    )
    long_otm_max_daily_trades: int = Field(default=1, ge=1, le=50)
    long_otm_cooldown_sl_minutes: int = Field(default=15, ge=0, le=120)
    long_otm_cooldown_tp_minutes: int = Field(default=5, ge=0, le=120)
    long_otm_entry_start_et: str = Field(default="10:00")
    long_otm_entry_cutoff_et: str = Field(default="12:00")
    long_otm_min_warmup_bars: int = Field(default=20, ge=1, le=60)
    long_otm_max_consecutive_losses: int = Field(default=2, ge=1, le=20)
    long_otm_panic_vix1d_threshold: float = Field(default=30.0, gt=0.0)
    long_otm_panic_min_conviction_score: int = Field(default=85, ge=0, le=100)
    long_otm_panic_stop_loss_multiplier: float = Field(default=0.52, gt=0.0, lt=1.0)
    long_otm_trailing_arm_multiplier: float = Field(default=1.30, gt=1.0)
    long_otm_trailing_pullback_pct: float = Field(default=0.24, gt=0.0, lt=1.0)
    long_otm_trailing_floor_multiplier: float = Field(default=1.10, gt=1.0)
    long_otm_trailing_stage2_arm_multiplier: float = Field(
        default=1.75,
        ge=0.0,
        description="Pack L-Balanced Stage-2 runner trail arm multiplier (0 = disabled)",
    )
    long_otm_trailing_stage2_pullback_pct: float = Field(
        default=0.20,
        gt=0.0,
        lt=1.0,
        description="Pack L-Balanced Stage-2 runner trail pullback pct once peak >= stage2 arm",
    )
    long_otm_time_stop_minutes: int = Field(default=0, ge=0, le=240)
    long_otm_take_profit_multiplier: float = Field(
        default=0.0,
        ge=0.0,
        description="0.0 = Uncapped runner via 2-stage trailing stop; >1.0 sets a hard TP ceiling",
    )
    long_otm_stop_loss_multiplier: float = Field(default=0.52, gt=0.0, lt=1.0)
    long_otm_fee_per_leg: float = Field(default=1.30, ge=0.0)
    momentum_lookback_bars: int = Field(default=5, ge=1, le=60)

    # Paths
    database_path: str = Field(default="data/zero_dte.db")
    blackouts_config_path: str = Field(default="config/blackouts.json")
    thetadata_cache_dir: str = Field(default="data/thetadata_cache")
    live_ticks_dir: str = Field(default="data/live_ticks")

    # Alert webhooks & email
    discord_webhook_url: str = Field(default="")
    telegram_bot_token: str = Field(default="")
    telegram_chat_id: str = Field(default="")
    gmail_smtp_user: str = Field(default="", description="Gmail sender address (e.g. you@gmail.com)")
    gmail_app_password: str = Field(default="", description="16-char Google App Password for SMTP")
    gmail_alert_to: str = Field(
        default="",
        description="Comma-separated recipient emails; defaults to gmail_smtp_user if blank",
    )
    gmail_alert_scope: Literal["THREE_K_CHALLENGE", "ALL", "OFF", "LAST_30_MINS", "ENTRIES_ONLY"] = Field(
        default="THREE_K_CHALLENGE",
        description="Which alerts to email: THREE_K_CHALLENGE (Rank 1-5 only), ALL, OFF, LAST_30_MINS, or ENTRIES_ONLY",
    )

    # Server & CORS
    api_host: str = Field(default="127.0.0.1")
    api_port: int = Field(default=8000)
    cors_origins: str = Field(default="http://localhost:3000,http://127.0.0.1:3000")
    api_auth_key: str = Field(
        default="",
        description="Shared Bearer API key protecting mutating & sensitive endpoints (required when REQUIRE_API_AUTH=true)",
    )
    require_api_auth: bool = Field(
        default=False,
        description="Fail-closed on startup if API_AUTH_KEY is empty while bound to 0.0.0.0 in live mode",
    )
    skip_startup_ks_seed: bool = Field(
        default=False,
        description="Skip heavy multi-year Parquet kill-switch seeding on startup (recommended in Docker)",
    )

    # Alpaca Trading API — Dual Environment & Dual Challenge Accounts (5K + 3K; OPRA quotes come from ThetaData)
    alpaca_paper_api_key: str = Field(default="", description="Alpaca Paper API Key ID (5K default/fallback)")
    alpaca_paper_secret_key: str = Field(default="", description="Alpaca Paper Secret Key (5K default/fallback)")
    alpaca_paper_base_url: str = Field(
        default="https://paper-api.alpaca.markets",
        description="Alpaca Paper Trading REST base URL",
    )
    alpaca_live_api_key: str = Field(default="", description="Alpaca Live API Key ID (5K default/fallback)")
    alpaca_live_secret_key: str = Field(default="", description="Alpaca Live Secret Key (5K default/fallback)")
    alpaca_live_base_url: str = Field(
        default="https://api.alpaca.markets",
        description="Alpaca Live Trading REST base URL",
    )

    # Dedicated 5K Challenge Account overrides (falls back to ALPACA_PAPER_* / ALPACA_LIVE_* when blank)
    alpaca_5k_paper_api_key: str = Field(default="", description="Alpaca 5K Challenge Paper API Key ID")
    alpaca_5k_paper_secret_key: str = Field(default="", description="Alpaca 5K Challenge Paper Secret Key")
    alpaca_5k_paper_base_url: str = Field(default="https://paper-api.alpaca.markets")
    alpaca_5k_live_api_key: str = Field(default="", description="Alpaca 5K Challenge Live API Key ID")
    alpaca_5k_live_secret_key: str = Field(default="", description="Alpaca 5K Challenge Live Secret Key")
    alpaca_5k_live_base_url: str = Field(default="https://api.alpaca.markets")

    # Dedicated 3K Challenge Account credentials (strictly isolated from 5K account)
    alpaca_3k_paper_api_key: str = Field(default="", description="Alpaca 3K Challenge Paper API Key ID")
    alpaca_3k_paper_secret_key: str = Field(default="", description="Alpaca 3K Challenge Paper Secret Key")
    alpaca_3k_paper_base_url: str = Field(default="https://paper-api.alpaca.markets")
    alpaca_3k_live_api_key: str = Field(default="", description="Alpaca 3K Challenge Live API Key ID")
    alpaca_3k_live_secret_key: str = Field(default="", description="Alpaca 3K Challenge Live Secret Key")
    alpaca_3k_live_base_url: str = Field(default="https://api.alpaca.markets")

    def alpaca_credentials_for(
        self,
        lane: Literal["5K", "3K"],
        env: Literal["PAPER", "LIVE"],
    ) -> tuple[str, str, str]:
        """Return `(base_url, api_key, secret_key)` for `(lane, env)`.

        `5K` uses `ALPACA_5K_*` if set, otherwise falls back to `ALPACA_PAPER_*` / `ALPACA_LIVE_*`.
        `3K` strictly uses `ALPACA_3K_*` so it never collides with the 5K account.
        """
        if lane == "3K":
            if env == "PAPER":
                return (
                    self.alpaca_3k_paper_base_url.rstrip("/"),
                    self.alpaca_3k_paper_api_key.strip(),
                    self.alpaca_3k_paper_secret_key.strip(),
                )
            return (
                self.alpaca_3k_live_base_url.rstrip("/"),
                self.alpaca_3k_live_api_key.strip(),
                self.alpaca_3k_live_secret_key.strip(),
            )

        if env == "PAPER":
            k5 = self.alpaca_5k_paper_api_key.strip()
            s5 = self.alpaca_5k_paper_secret_key.strip()
            if k5 and s5:
                return (self.alpaca_5k_paper_base_url.rstrip("/"), k5, s5)
            return (
                self.alpaca_paper_base_url.rstrip("/"),
                self.alpaca_paper_api_key.strip(),
                self.alpaca_paper_secret_key.strip(),
            )
        k5_l = self.alpaca_5k_live_api_key.strip()
        s5_l = self.alpaca_5k_live_secret_key.strip()
        if k5_l and s5_l:
            return (self.alpaca_5k_live_base_url.rstrip("/"), k5_l, s5_l)
        return (
            self.alpaca_live_base_url.rstrip("/"),
            self.alpaca_live_api_key.strip(),
            self.alpaca_live_secret_key.strip(),
        )

    def alpaca_lane_configured(
        self,
        lane: Literal["5K", "3K"],
        env: Literal["PAPER", "LIVE"],
    ) -> bool:
        _, key_id, secret = self.alpaca_credentials_for(lane, env)
        return bool(key_id and secret)

    @property
    def ticker_list(self) -> List[str]:
        return [t.strip().upper() for t in self.tickers.split(",") if t.strip()]

    @property
    def live_alert_ticker_list(self) -> List[str]:
        return [t.strip().upper() for t in self.live_alert_tickers.split(",") if t.strip()]

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def gmail_recipients(self) -> List[str]:
        raw = self.gmail_alert_to.strip() or self.gmail_smtp_user.strip()
        return [addr.strip() for addr in raw.split(",") if addr.strip()]

    @property
    def gmail_configured(self) -> bool:
        return bool(
            self.gmail_smtp_user.strip()
            and self.gmail_app_password.strip()
            and self.gmail_recipients
        )

    @property
    def alpaca_paper_configured(self) -> bool:
        return bool(self.alpaca_paper_api_key.strip() and self.alpaca_paper_secret_key.strip())

    @property
    def alpaca_live_configured(self) -> bool:
        return bool(self.alpaca_live_api_key.strip() and self.alpaca_live_secret_key.strip())

    @property
    def resolved_database_path(self) -> Path:
        path = Path(self.database_path)
        resolved = path if path.is_absolute() else (BACKEND_ROOT / path)
        if self.mock_mode and resolved.name == "zero_dte.db":
            return resolved.with_name("zero_dte_mock.db")
        return resolved

    @property
    def resolved_blackouts_path(self) -> Path:
        path = Path(self.blackouts_config_path)
        return path if path.is_absolute() else (BACKEND_ROOT / path)

    @property
    def resolved_cache_dir(self) -> Path:
        path = Path(self.thetadata_cache_dir)
        return path if path.is_absolute() else (BACKEND_ROOT / path)

    @property
    def resolved_live_ticks_dir(self) -> Path:
        path = Path(self.live_ticks_dir)
        return path if path.is_absolute() else (BACKEND_ROOT / path)

    def spread_width_for(self, ticker: str) -> float:
        return self.spx_spread_width if ticker.upper() == "SPX" else self.spy_spread_width


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
