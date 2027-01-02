"""Dual-environment Alpaca Trading SDK (`alpaca-py`) client (`TradingClient` + `TradingStream`).

Strictly execution-only ($0/month Basic Tier):
- Never calls paid Alpaca market-data endpoints (quotes/Greeks come from ThetaData OPRA).
- Uses official `alpaca-py` `TradingClient` (via `asyncio.to_thread`) for typed `LimitOrderRequest`,
  `OptionLegRequest` (`OrderClass.MLEG` with signed `limit_price`: +debit / -credit, GCD-reduced
  `ratio_qty`), `ReplaceOrderRequest`, `GetOptionContractsRequest`, `GetOrdersRequest`, account,
  and position lifecycle calls.
- Uses official `alpaca-py` `TradingStream` (`subscribe_trade_updates` via `_run_forever()`) for
  real-time WebSocket fill streaming inside FastAPI's asyncio lifespan.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from datetime import datetime, timezone
from functools import reduce
from typing import Any, Awaitable, Callable, Literal, Optional

from alpaca.common.exceptions import APIError
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import (
    AssetStatus,
    OrderClass,
    OrderSide,
    PositionIntent,
    QueryOrderStatus,
    TimeInForce,
)
from alpaca.trading.requests import (
    GetOptionContractsRequest,
    GetOrdersRequest,
    LimitOrderRequest,
    OptionLegRequest,
    ReplaceOrderRequest,
)
from alpaca.trading.stream import TradingStream

from app.config import Settings
from app.models import (
    AlpacaAccountSnapshot,
    ExecutionAccountLane,
    ExecutionInstrument,
    ExecutionLegSpec,
    ExecutionOrderSide,
)

logger = logging.getLogger(__name__)

AlpacaEnv = Literal["PAPER", "LIVE"]
TradeUpdateCallback = Callable[[AlpacaEnv, dict[str, Any]], Awaitable[None]]

_OCC_RE = re.compile(r"^([A-Z]{1,6})(\d{6})([CP])(\d{8})$")
_DEFAULT_PAPER_URL = "https://paper-api.alpaca.markets"
_DEFAULT_LIVE_URL = "https://api.alpaca.markets"


def format_occ_symbol(root: str, expiration_iso: str, right: str, strike: float) -> str:
    """Format an OCC option symbol (e.g. SPXW261230C07330000 or XSP261230P00733000)."""
    clean_root = root.strip().upper()
    dt = expiration_iso.strip()[:10].replace("-", "")
    if len(dt) != 8:
        raise ValueError(f"Invalid expiration_iso for OCC symbol: {expiration_iso!r}")
    yymmdd = dt[2:]
    r_ch = "C" if right.strip().upper().startswith("C") else "P"
    strike_milli = int(round(float(strike) * 1000.0))
    return f"{clean_root}{yymmdd}{r_ch}{strike_milli:08d}"


def parse_occ_symbol(occ_symbol: str) -> Optional[tuple[str, str, str, float]]:
    """Parse OCC symbol -> (root, YYYY-MM-DD, 'C'|'P', strike) or None."""
    m = _OCC_RE.match((occ_symbol or "").strip().upper())
    if not m:
        return None
    root, yymmdd, right, milli = m.group(1), m.group(2), m.group(3), int(m.group(4))
    exp_iso = f"20{yymmdd[:2]}-{yymmdd[2:4]}-{yymmdd[4:6]}"
    return root, exp_iso, right, round(milli / 1000.0, 3)


def cboe_tick_size(
    price: float,
    instrument: ExecutionInstrument,
    *,
    is_mleg: bool = True,
) -> float:
    """Return Cboe minimum tick increment for SPXW or XSP."""
    abs_px = abs(float(price))
    if instrument == "XSP":
        return 0.01 if abs_px < 3.0 else 0.05
    if is_mleg:
        return 0.05
    return 0.05 if abs_px < 3.0 else 0.10


def round_cboe_tick(
    price: float,
    instrument: ExecutionInstrument,
    *,
    is_mleg: bool = True,
    favor_fill: bool = False,
    order_side: ExecutionOrderSide = "DEBIT",
) -> float:
    """Round an unsigned positive option/spread price to a valid Cboe tick increment."""
    min_tick = 0.01 if instrument == "XSP" else 0.05
    try:
        px_f = float(price)
    except (TypeError, ValueError):
        px_f = min_tick
    if not math.isfinite(px_f):
        px_f = min_tick
    raw = max(min_tick, abs(px_f))
    tick = cboe_tick_size(raw, instrument, is_mleg=is_mleg)
    steps = raw / tick
    if favor_fill:
        rounded_steps = math.ceil(steps - 1e-9) if order_side == "DEBIT" else math.floor(steps + 1e-9)
    else:
        rounded_steps = round(steps)
    val = max(tick, rounded_steps * tick)
    tick2 = cboe_tick_size(val, instrument, is_mleg=is_mleg)
    if tick2 > tick:
        val = round(val / tick2) * tick2
    return round(max(tick2, val), 2)


def reduce_leg_ratios(ratios: list[int]) -> tuple[int, list[int]]:
    """Reduce leg quantities by their GCD so Alpaca's GCD(ratio_qty)==1 rule holds."""
    clean = [max(1, int(r)) for r in ratios]
    if not clean:
        return 1, []
    g = reduce(math.gcd, clean)
    return g, [r // g for r in clean]


def snap_xsp_strikes(
    spx_strikes: list[float],
    available_xsp_strikes: Optional[list[float]] = None,
) -> dict[float, float]:
    """Map SPX strikes onto valid XSP (1/10th) strikes while preserving wing symmetry."""
    uniq = sorted({float(k) for k in spx_strikes})
    if not uniq:
        return {}

    avail_set = sorted({round(float(x), 2) for x in (available_xsp_strikes or []) if x > 0})

    def _nearest_listed(target: float) -> float:
        if not avail_set:
            return float(round(target))
        return min(avail_set, key=lambda x: (abs(x - target), x))

    if len(uniq) == 3 and abs((uniq[1] - uniq[0]) - (uniq[2] - uniq[1])) < 1e-6:
        wing_spx = uniq[1] - uniq[0]
        wing_xsp = max(1.0, round(wing_spx / 10.0))
        ctr_xsp = _nearest_listed(uniq[1] / 10.0)
        low_cand = round(ctr_xsp - wing_xsp, 2)
        high_cand = round(ctr_xsp + wing_xsp, 2)
        if not avail_set or (low_cand in avail_set and high_cand in avail_set):
            return {uniq[0]: low_cand, uniq[1]: ctr_xsp, uniq[2]: high_cand}

    if len(uniq) == 2:
        w_spx = uniq[1] - uniq[0]
        target_w = max(1.0, round(w_spx / 10.0))
        k0 = _nearest_listed(uniq[0] / 10.0)
        k1_cand = round(k0 + target_w, 2)
        if not avail_set or k1_cand in avail_set:
            return {uniq[0]: k0, uniq[1]: k1_cand}
        k1 = _nearest_listed(uniq[1] / 10.0)
        if abs(k1 - k0) < 0.5:
            higher = [x for x in avail_set if x > k0 + 1e-6]
            k1 = higher[0] if higher else round(k0 + max(1.0, target_w), 2)
        return {uniq[0]: k0, uniq[1]: k1}

    mapped = {k: _nearest_listed(k / 10.0) for k in uniq}
    if len(set(mapped.values())) < len(uniq):
        # Prevent collapsing distinct SPX strikes onto identical XSP strikes
        used: set[float] = set()
        resolved: dict[float, float] = {}
        for k in uniq:
            cand = mapped[k]
            if cand in used:
                higher = [x for x in avail_set if x > max(used) + 1e-6] if avail_set else []
                cand = higher[0] if higher else round(max(used) + 1.0, 2)
            used.add(cand)
            resolved[k] = cand
        return resolved
    return mapped


def build_alpaca_order_request(
    *,
    client_order_id: str,
    order_class: Literal["simple", "mleg"],
    order_side: ExecutionOrderSide,
    qty: int,
    limit_price: float,
    legs: list[ExecutionLegSpec],
) -> LimitOrderRequest:
    """Build an official `alpaca-py` `LimitOrderRequest` (`SIMPLE` or `MLEG`)."""
    abs_limit = round(abs(float(limit_price)), 2)
    if order_class == "simple" or len(legs) == 1:
        leg = legs[0]
        return LimitOrderRequest(
            symbol=leg.occ_symbol,
            qty=max(1, int(qty) * int(leg.ratio_qty)),
            side=OrderSide(leg.side),
            time_in_force=TimeInForce.DAY,
            order_class=OrderClass.SIMPLE,
            limit_price=abs_limit,
            position_intent=PositionIntent(leg.position_intent),
            client_order_id=client_order_id,
        )

    g_mult, reduced_ratios = reduce_leg_ratios([lg.ratio_qty for lg in legs])
    total_qty = max(1, int(qty) * g_mult)
    # Alpaca MLEG convention: positive limit_price = net DEBIT, negative = net CREDIT
    signed_limit = abs_limit if order_side == "DEBIT" else -abs_limit
    sdk_legs = [
        OptionLegRequest(
            symbol=lg.occ_symbol,
            side=OrderSide(lg.side),
            ratio_qty=r_qty,
            position_intent=PositionIntent(lg.position_intent),
        )
        for lg, r_qty in zip(legs, reduced_ratios)
    ]
    return LimitOrderRequest(
        qty=total_qty,
        order_class=OrderClass.MLEG,
        time_in_force=TimeInForce.DAY,
        limit_price=round(signed_limit, 2),
        client_order_id=client_order_id,
        legs=sdk_legs,
    )


def build_alpaca_order_payload(
    *,
    client_order_id: str,
    order_class: Literal["simple", "mleg"],
    order_side: ExecutionOrderSide,
    qty: int,
    limit_price: float,
    legs: list[ExecutionLegSpec],
) -> dict[str, Any]:
    """Build `LimitOrderRequest` via `alpaca-py` and return normalized JSON-ready dict fields."""
    req = build_alpaca_order_request(
        client_order_id=client_order_id,
        order_class=order_class,
        order_side=order_side,
        qty=qty,
        limit_price=limit_price,
        legs=legs,
    )
    raw = req.to_request_fields()
    # Normalize enum values & stringified decimals for consistent inspection/serialization
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if hasattr(v, "value"):
            out[k] = v.value
        elif k == "qty" and v is not None:
            out[k] = str(int(round(float(v))))
        elif k == "limit_price" and v is not None:
            out[k] = f"{float(v):.2f}"
        elif k == "legs" and isinstance(v, list):
            norm_legs = []
            for item in v:
                nl = {}
                for lk, lv in item.items():
                    if hasattr(lv, "value"):
                        nl[lk] = lv.value
                    elif lk == "ratio_qty" and lv is not None:
                        nl[lk] = str(int(round(float(lv))))
                    else:
                        nl[lk] = lv
                norm_legs.append(nl)
            out[k] = norm_legs
        else:
            out[k] = v
    return out


def _enum_val(val: Any) -> str:
    if val is None:
        return ""
    return str(val.value if hasattr(val, "value") else val)


def normalize_sdk_order(order: Any) -> dict[str, Any]:
    """Convert an `alpaca-py` `Order` model (or dict) into a normalized dictionary."""
    if isinstance(order, dict):
        return dict(order)
    return {
        "id": str(getattr(order, "id", "") or ""),
        "client_order_id": str(getattr(order, "client_order_id", "") or ""),
        "status": _enum_val(getattr(order, "status", "")).upper(),
        "order_class": _enum_val(getattr(order, "order_class", "")).lower(),
        "symbol": getattr(order, "symbol", None),
        "qty": str(getattr(order, "qty", "") or "0"),
        "filled_qty": str(getattr(order, "filled_qty", "") or "0"),
        "limit_price": (
            str(getattr(order, "limit_price"))
            if getattr(order, "limit_price", None) is not None
            else None
        ),
        "filled_avg_price": (
            str(getattr(order, "filled_avg_price"))
            if getattr(order, "filled_avg_price", None) is not None
            else None
        ),
    }


def normalize_sdk_position(pos: Any) -> dict[str, Any]:
    """Convert an `alpaca-py` `Position` model (or dict) into a normalized dictionary."""
    if isinstance(pos, dict):
        return dict(pos)
    return {
        "symbol": str(getattr(pos, "symbol", "") or "").upper(),
        "qty": str(getattr(pos, "qty", "0") or "0"),
        "side": _enum_val(getattr(pos, "side", "")).lower(),
        "market_value": str(getattr(pos, "market_value", "0") or "0"),
        "unrealized_pl": str(getattr(pos, "unrealized_pl", "0") or "0"),
    }


class AlpacaApiError(RuntimeError):
    def __init__(self, status_code: int, message: str, body: Any = None) -> None:
        super().__init__(f"Alpaca HTTP {status_code}: {message}")
        self.status_code = status_code
        self.message = message
        self.body = body


def _wrap_sdk_error(exc: Exception) -> AlpacaApiError:
    if isinstance(exc, AlpacaApiError):
        return exc
    if isinstance(exc, APIError):
        code = int(getattr(exc, "status_code", None) or 400)
        return AlpacaApiError(code, str(exc))
    return AlpacaApiError(500, str(exc))


class AlpacaTradingClient:
    """Async dual-environment (`PAPER` + `LIVE`) adapter around official `alpaca-py` SDK for a single Challenge lane (`5K` or `3K`)."""

    def __init__(
        self,
        settings: Settings,
        on_trade_update: Optional[TradeUpdateCallback] = None,
        on_reconnect: Optional[Callable[[AlpacaEnv], Awaitable[None]]] = None,
        *,
        account_lane: ExecutionAccountLane = "5K",
    ) -> None:
        self._settings = settings
        self._account_lane: ExecutionAccountLane = account_lane
        self._on_trade_update = on_trade_update
        self._on_reconnect = on_reconnect
        self._trading_clients: dict[AlpacaEnv, TradingClient] = {}
        self._streams: dict[AlpacaEnv, TradingStream] = {}
        self._ws_tasks: dict[AlpacaEnv, asyncio.Task[None]] = {}
        self._ws_connected: dict[AlpacaEnv, bool] = {"PAPER": False, "LIVE": False}
        self._contracts_cache: dict[tuple[str, str, str], dict[tuple[str, float], str]] = {}
        self._running = False

    async def _call_with_429_retry(
        self,
        fn: Callable[..., Any],
        *args: Any,
        max_retries: int = 3,
        timeout_seconds: float = 25.0,
        **kwargs: Any,
    ) -> Any:
        """Execute a synchronous `alpaca-py` SDK call in a worker thread with timeout and exponential backoff on HTTP 429."""
        for attempt in range(max_retries):
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(fn, *args, **kwargs),
                    timeout=timeout_seconds,
                )
            except asyncio.TimeoutError as exc:
                raise AlpacaApiError(
                    504,
                    f"Alpaca REST call timed out after {timeout_seconds:.0f}s ({self._account_lane}).",
                ) from exc
            except Exception as exc:
                wrapped = _wrap_sdk_error(exc)
                if wrapped.status_code == 429 and attempt < max_retries - 1:
                    delay = 0.5 * (2 ** attempt)
                    logger.warning(
                        "Alpaca HTTP 429 rate limit (%s); retrying in %.1fs (attempt %d/%d)",
                        self._account_lane,
                        delay,
                        attempt + 1,
                        max_retries,
                    )
                    await asyncio.sleep(delay)
                    continue
                raise wrapped from exc
        raise AlpacaApiError(429, "Alpaca HTTP 429 rate limit retries exhausted.")

    @property
    def account_lane(self) -> ExecutionAccountLane:
        return self._account_lane

    def is_configured(self, env: AlpacaEnv) -> bool:
        if self._settings.mock_mode:
            return False
        return self._settings.alpaca_lane_configured(self._account_lane, env)

    def ws_connected(self, env: AlpacaEnv) -> bool:
        if not self._ws_connected.get(env, False):
            return False
        stream = self._streams.get(env)
        if stream is None:
            return False
        ws = getattr(stream, "_ws", None)
        if ws is None:
            return False
        if getattr(ws, "closed", False):
            return False
        state = getattr(ws, "state", None)
        if state is not None and "OPEN" not in str(state).upper():
            return False
        return True

    def _creds(self, env: AlpacaEnv) -> tuple[str, str, str, bool]:
        base_url, key_id, secret = self._settings.alpaca_credentials_for(self._account_lane, env)
        return (base_url, key_id, secret, env == "PAPER")

    @staticmethod
    def _validate_env_credentials(env: AlpacaEnv, base_url: str, key_id: str) -> None:
        """Fail closed if PAPER/LIVE URL and API key prefixes disagree (prevents accidental live fills)."""
        url_l = (base_url or "").strip().lower()
        key_u = (key_id or "").strip().upper()
        if env == "PAPER":
            if url_l and "paper-api.alpaca.markets" not in url_l:
                raise AlpacaApiError(
                    400,
                    f"Refusing Alpaca PAPER client: base URL '{base_url}' is not a paper endpoint.",
                )
            if key_u.startswith("AK"):
                raise AlpacaApiError(
                    400,
                    "Refusing Alpaca PAPER client: API key has LIVE ('AK') prefix.",
                )
        else:
            if "paper-api.alpaca.markets" in url_l:
                raise AlpacaApiError(
                    400,
                    f"Refusing Alpaca LIVE client: base URL '{base_url}' points to paper-api.",
                )
            if key_u.startswith("PK"):
                raise AlpacaApiError(
                    400,
                    "Refusing Alpaca LIVE client: API key has PAPER ('PK') prefix.",
                )

    def _build_trading_client(self, env: AlpacaEnv) -> TradingClient:
        base_url, key_id, secret, is_paper = self._creds(env)
        self._validate_env_credentials(env, base_url, key_id)
        default_url = _DEFAULT_PAPER_URL if is_paper else _DEFAULT_LIVE_URL
        url_override = base_url if (base_url and base_url != default_url) else None
        tc = TradingClient(
            api_key=key_id,
            secret_key=secret,
            paper=is_paper,
            url_override=url_override,
        )
        # Enforce bounded HTTP socket timeouts (alpaca-py 0.45.0 RESTClient omits requests timeout)
        sess = getattr(tc, "_session", None)
        if sess is not None and hasattr(sess, "request"):
            orig_request = sess.request

            def _timed_request(method: str, url: str, **kwargs: Any) -> Any:
                kwargs.setdefault("timeout", (5.0, 15.0))
                return orig_request(method, url, **kwargs)

            sess.request = _timed_request  # type: ignore[method-assign]
        return tc

    def _require_trading_client(self, env: AlpacaEnv) -> TradingClient:
        tc = self._trading_clients.get(env)
        if tc is None:
            if not self.is_configured(env):
                raise AlpacaApiError(
                    401,
                    f"Alpaca {self._account_lane} {env} credentials are not configured in backend/.env.",
                )
            tc = self._build_trading_client(env)
            self._trading_clients[env] = tc
        return tc

    async def start(self) -> None:
        self._running = True
        for env_name in ("PAPER", "LIVE"):
            env: AlpacaEnv = env_name  # type: ignore[assignment]
            if not self.is_configured(env):
                continue
            self._trading_clients[env] = self._build_trading_client(env)
            if self._on_trade_update is not None:
                self._ws_tasks[env] = asyncio.create_task(
                    self._run_trading_stream(env),
                    name=f"alpaca-py-stream-{self._account_lane.lower()}-{env.lower()}",
                )

    async def stop(self) -> None:
        self._running = False
        for env, stream in list(self._streams.items()):
            try:
                await stream.stop_ws()
            except Exception:
                pass
            try:
                await stream.close()
            except Exception:
                pass
        for task in list(self._ws_tasks.values()):
            task.cancel()
        for task in list(self._ws_tasks.values()):
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        for tc in list(self._trading_clients.values()):
            sess = getattr(tc, "_session", None)
            if sess is not None and callable(getattr(sess, "close", None)):
                try:
                    sess.close()
                except Exception:
                    pass
        self._streams.clear()
        self._ws_tasks.clear()
        self._trading_clients.clear()
        self._ws_connected = {"PAPER": False, "LIVE": False}

    async def get_account_snapshot(
        self,
        env: AlpacaEnv,
        *,
        known_open_occ_symbols: Optional[set[str]] = None,
    ) -> AlpacaAccountSnapshot:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if not self.is_configured(env):
            key_hint = (
                f"ALPACA_3K_{env}_API_KEY / SECRET_KEY"
                if self._account_lane == "3K"
                else f"ALPACA_5K_{env}_API_KEY (or ALPACA_{env}_API_KEY)"
            )
            return AlpacaAccountSnapshot(
                env=env,
                configured=False,
                connected=False,
                ws_connected=False,
                error=f"{key_hint} not set in backend/.env",
                fetched_at=now_iso,
            )
        try:
            tc = self._require_trading_client(env)
            acct = await self._call_with_429_retry(tc.get_account)
            positions = await self.list_positions(env)
            broker_syms = [str(p.get("symbol") or "").upper() for p in positions if p.get("symbol")]
            known = {s.upper() for s in (known_open_occ_symbols or set())}
            orphans = (
                [s for s in broker_syms if len(s) >= 15 and s not in known]
                if known_open_occ_symbols is not None
                else []
            )

            opt_bp = getattr(acct, "options_buying_power", None)
            bp = getattr(acct, "buying_power", None)
            opt_lvl = getattr(acct, "options_approved_level", None)
            return AlpacaAccountSnapshot(
                env=env,
                configured=True,
                connected=True,
                account_number=str(getattr(acct, "account_number", "") or ""),
                status=_enum_val(getattr(acct, "status", "")).upper(),
                equity=float(getattr(acct, "equity", 0.0) or 0.0),
                cash=float(getattr(acct, "cash", 0.0) or 0.0),
                buying_power=float(bp or 0.0),
                options_buying_power=float(opt_bp if opt_bp is not None else (bp or 0.0)),
                options_approved_level=int(opt_lvl or 0),
                open_broker_positions_count=len(broker_syms),
                orphan_broker_symbols=orphans,
                ws_connected=self.ws_connected(env),
                fetched_at=now_iso,
            )
        except Exception as exc:
            wrapped = _wrap_sdk_error(exc)
            return AlpacaAccountSnapshot(
                env=env,
                configured=True,
                connected=False,
                ws_connected=self.ws_connected(env),
                error=str(wrapped),
                fetched_at=now_iso,
            )

    async def get_listed_contracts_map(
        self,
        env: Optional[AlpacaEnv],
        root_symbol: str,
        expiration_iso: str,
    ) -> dict[tuple[str, float], str]:
        """Fetch & cache listed option contracts via `TradingClient.get_option_contracts`."""
        root_u = root_symbol.strip().upper()
        exp_u = expiration_iso.strip()[:10]
        eff_env: Optional[AlpacaEnv] = env
        if eff_env is None or not self.is_configured(eff_env):
            if self.is_configured("PAPER"):
                eff_env = "PAPER"
            elif self.is_configured("LIVE"):
                eff_env = "LIVE"
            else:
                return {}

        cache_key = (eff_env, root_u, exp_u)
        if cache_key in self._contracts_cache:
            return self._contracts_cache[cache_key]

        mapping: dict[tuple[str, float], str] = {}
        page_token: Optional[str] = None
        underlying = "SPX" if root_u in ("SPX", "SPXW") else root_u
        try:
            tc = self._require_trading_client(eff_env)
            for _ in range(10):
                req = GetOptionContractsRequest(
                    underlying_symbols=[underlying],
                    root_symbol=root_u if root_u in ("SPXW", "XSP") else None,
                    expiration_date=exp_u,
                    status=AssetStatus.ACTIVE,
                    limit=1000,
                    page_token=page_token,
                )
                res = await self._call_with_429_retry(tc.get_option_contracts, req)
                items = getattr(res, "option_contracts", None) or []
                for item in items:
                    sym = str(getattr(item, "symbol", "") or "").strip().upper()
                    opt_t = _enum_val(getattr(item, "type", "")).lower()
                    r_ch = "C" if opt_t.startswith("c") else "P"
                    try:
                        k_val = round(float(getattr(item, "strike_price", 0.0) or 0.0), 3)
                    except (TypeError, ValueError):
                        continue
                    if sym and k_val > 0:
                        mapping[(r_ch, k_val)] = sym
                page_token = getattr(res, "next_page_token", None)
                if not page_token:
                    break
            if mapping:
                if len(self._contracts_cache) > 24:
                    self._contracts_cache.clear()
                self._contracts_cache[cache_key] = mapping
        except Exception as exc:
            logger.warning(
                "alpaca-py get_option_contracts fallback for %s %s: %s",
                root_u,
                exp_u,
                exc,
            )
        return mapping

    async def submit_order_request(
        self,
        env: AlpacaEnv,
        order_req: LimitOrderRequest,
    ) -> dict[str, Any]:
        """Submit a typed `alpaca-py` `LimitOrderRequest` via `TradingClient.submit_order`."""
        tc = self._require_trading_client(env)
        order = await self._call_with_429_retry(tc.submit_order, order_data=order_req)
        return normalize_sdk_order(order)

    async def submit_order(
        self,
        env: AlpacaEnv,
        order_or_payload: LimitOrderRequest | dict[str, Any],
    ) -> dict[str, Any]:
        """Submit either a typed `LimitOrderRequest` or a legacy payload dictionary via `alpaca-py`."""
        if isinstance(order_or_payload, LimitOrderRequest):
            return await self.submit_order_request(env, order_or_payload)

        p = order_or_payload
        if p.get("order_class") == "mleg" or "legs" in p:
            sdk_legs = [
                OptionLegRequest(
                    symbol=str(lg["symbol"]),
                    side=OrderSide(str(lg["side"]).lower()),
                    ratio_qty=int(float(lg["ratio_qty"])),
                    position_intent=PositionIntent(str(lg["position_intent"]).lower()),
                )
                for lg in p["legs"]
            ]
            req = LimitOrderRequest(
                qty=int(float(p["qty"])),
                order_class=OrderClass.MLEG,
                time_in_force=TimeInForce.DAY,
                limit_price=round(float(p["limit_price"]), 2),
                client_order_id=str(p["client_order_id"]),
                legs=sdk_legs,
            )
        else:
            req = LimitOrderRequest(
                symbol=str(p["symbol"]),
                qty=int(float(p["qty"])),
                side=OrderSide(str(p["side"]).lower()),
                order_class=OrderClass.SIMPLE,
                time_in_force=TimeInForce.DAY,
                limit_price=round(float(p["limit_price"]), 2),
                position_intent=PositionIntent(str(p["position_intent"]).lower()),
                client_order_id=str(p["client_order_id"]),
            )
        return await self.submit_order_request(env, req)

    async def replace_order_limit(
        self,
        env: AlpacaEnv,
        alpaca_order_id: str,
        *,
        new_signed_limit_price: str | float,
        qty: Optional[int] = None,
        client_order_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Modify an open order's limit price via `TradingClient.replace_order_by_id`."""
        tc = self._require_trading_client(env)
        replace_req = ReplaceOrderRequest(
            qty=int(qty) if qty is not None else None,
            limit_price=round(float(new_signed_limit_price), 2),
            client_order_id=client_order_id,
        )
        updated = await self._call_with_429_retry(
            tc.replace_order_by_id,
            order_id=alpaca_order_id,
            order_data=replace_req,
        )
        return normalize_sdk_order(updated)

    async def get_order(self, env: AlpacaEnv, alpaca_order_id: str) -> dict[str, Any]:
        tc = self._require_trading_client(env)
        order = await self._call_with_429_retry(tc.get_order_by_id, order_id=alpaca_order_id)
        return normalize_sdk_order(order)

    async def list_open_orders(self, env: AlpacaEnv) -> list[dict[str, Any]]:
        tc = self._require_trading_client(env)
        req = GetOrdersRequest(status=QueryOrderStatus.OPEN, limit=100, nested=True)
        orders = await self._call_with_429_retry(tc.get_orders, filter=req)
        return [normalize_sdk_order(o) for o in (orders or [])]

    async def cancel_order(self, env: AlpacaEnv, alpaca_order_id: str) -> None:
        tc = self._require_trading_client(env)
        await self._call_with_429_retry(tc.cancel_order_by_id, order_id=alpaca_order_id)

    async def cancel_all_orders(self, env: AlpacaEnv) -> list[dict[str, Any]]:
        tc = self._require_trading_client(env)
        res = await self._call_with_429_retry(tc.cancel_orders)
        return [{"id": str(getattr(r, "id", r))} for r in (res or [])]

    async def list_positions(self, env: AlpacaEnv) -> list[dict[str, Any]]:
        tc = self._require_trading_client(env)
        positions = await self._call_with_429_retry(tc.get_all_positions)
        return [normalize_sdk_position(p) for p in (positions or [])]

    async def close_all_positions(self, env: AlpacaEnv, *, cancel_orders: bool = True) -> list[dict[str, Any]]:
        tc = self._require_trading_client(env)
        res = await self._call_with_429_retry(
            tc.close_all_positions,
            cancel_orders=cancel_orders,
            max_retries=2,
        )
        return [{"symbol": str(getattr(r, "symbol", r))} for r in (res or [])]

    async def _run_trading_stream(self, env: AlpacaEnv) -> None:
        """Run official `alpaca-py` `TradingStream._run_forever()` inside FastAPI's event loop."""
        try:
            tc = self._require_trading_client(env)
            await self._call_with_429_retry(tc.get_account, max_retries=2)
        except Exception as auth_exc:
            wrapped = _wrap_sdk_error(auth_exc)
            if wrapped.status_code in (400, 401, 403):
                logger.info(
                    "alpaca-py %s TradingStream not started (credentials invalid/unauthorized: HTTP %s)",
                    env,
                    wrapped.status_code,
                )
                self._ws_connected[env] = False
                return

        base_url, key_id, secret, is_paper = self._creds(env)
        self._validate_env_credentials(env, base_url, key_id)
        default_url = _DEFAULT_PAPER_URL if is_paper else _DEFAULT_LIVE_URL
        ws_override: Optional[str] = None
        if base_url and base_url != default_url:
            ws_override = base_url.replace("https://", "wss://").replace("http://", "ws://") + "/stream"

        backoff = 2.0
        has_connected_once = False
        while self._running:
            stream = TradingStream(
                api_key=key_id,
                secret_key=secret,
                paper=is_paper,
                url_override=ws_override,
            )

            async def _on_update(data: Any) -> None:
                self._ws_connected[env] = True
                if self._on_trade_update is None:
                    return
                if isinstance(data, dict):
                    payload = data
                else:
                    ev_name = _enum_val(getattr(data, "event", ""))
                    order_obj = getattr(data, "order", None)
                    payload = {
                        "event": ev_name,
                        "order": normalize_sdk_order(order_obj) if order_obj is not None else {},
                    }
                try:
                    await self._on_trade_update(env, payload)
                except Exception as cb_exc:
                    logger.warning("alpaca-py TradingStream callback error: %s", cb_exc)

            # Mark WS connected only after handshake + auth actually succeed
            orig_auth = getattr(stream, "_auth", None)
            if callable(orig_auth):
                async def _tracked_auth(_orig=orig_auth) -> None:
                    await _orig()
                    self._ws_connected[env] = True

                stream._auth = _tracked_auth  # type: ignore[method-assign]

            stream.subscribe_trade_updates(_on_update)
            self._streams[env] = stream
            started_mono = asyncio.get_running_loop().time()
            try:
                if has_connected_once and self._on_reconnect is not None:
                    try:
                        await self._on_reconnect(env)
                    except Exception as rec_exc:
                        logger.warning("alpaca-py %s post-reconnect reconciliation warning: %s", env, rec_exc)
                has_connected_once = True
                await stream._run_forever()
            except asyncio.CancelledError:
                self._ws_connected[env] = False
                raise
            except Exception as exc:
                self._ws_connected[env] = False
                if not self._running:
                    break
                # Reset backoff if previous stream was healthy for >30s
                if (asyncio.get_running_loop().time() - started_mono) > 30.0:
                    backoff = 2.0
                logger.warning(
                    "alpaca-py %s TradingStream disconnected (%s); retrying in %.0fs",
                    env,
                    exc,
                    backoff,
                )
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 1.8)
            finally:
                self._ws_connected[env] = False
                self._streams.pop(env, None)
                try:
                    await stream.close()
                except Exception:
                    pass
