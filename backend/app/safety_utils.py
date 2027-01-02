"""Shared pre-live safety utilities: atomic JSON persistence & OPRA quote glitch guards."""

from __future__ import annotations

import json
import logging
import math
import os
import threading
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)


def atomic_write_json(path: Path, payload: Any, *, indent: int = 2) -> None:
    """Atomically write JSON via a PID/thread-unique sibling temp file + fsync + os.replace()."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    data = json.dumps(payload, indent=indent)
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def safe_read_json(path: Path, *, context: str = "") -> Optional[Any]:
    """Read and parse a JSON file, logging CRITICAL on corruption instead of silent pass."""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        label = f" ({context})" if context else ""
        logger.critical("Corrupt or unreadable JSON state file%s at %s: %s", label, path, exc)
        return None


def is_valid_live_option_quote(bid: Optional[float], ask: Optional[float]) -> bool:
    """Return True iff bid/ask are finite, non-negative, ask > 0, and market is uncrossed (ask >= bid)."""
    if bid is None or ask is None:
        return False
    try:
        b = float(bid)
        a = float(ask)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(b) and math.isfinite(a)):
        return False
    return b >= 0.0 and a > 0.0 and a >= b


def resolve_live_exit_bid(
    bid: Optional[float],
    ask: Optional[float],
    zero_bid_streak: int,
    *,
    near_worthless_ask_cap: float = 0.15,
    confirm_polls: int = 2,
) -> tuple[Optional[float], int]:
    """Filter transient OPRA zero-bid / crossed-market / NaN glitches before live exit triggers.

    Policy:
    - Missing, non-finite, zero-ask, or crossed (`ask < bid`) quotes return `(None, 0)` (hold last valid mark).
    - Positive `bid > 0` returns `(bid, 0)` (normal live quote, resets streak).
    - `bid == 0.0` with `0 < ask <= near_worthless_ask_cap` (`$0.15`): increments `zero_bid_streak`.
      Returns `(0.0, streak)` only once `streak >= confirm_polls` (default: 2 consecutive polls);
      otherwise returns `(None, streak)` to wait for confirmation.
    - `bid == 0.0` with `ask > near_worthless_ask_cap`: transient feed drop (e.g. `$0.00 / $4.00`);
      returns `(None, 0)` so stops never fire on broken ticks.
    """
    if not is_valid_live_option_quote(bid, ask):
        return None, 0
    b = float(bid)  # type: ignore[arg-type]
    a = float(ask)  # type: ignore[arg-type]
    if b > 0.0:
        return b, 0
    if a <= near_worthless_ask_cap:
        nxt = zero_bid_streak + 1
        if nxt >= confirm_polls:
            return 0.0, nxt
        return None, nxt
    return None, 0
