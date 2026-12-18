"""Deterministic, exchange-independent trailing-stop calculations."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Literal

Direction = Literal["LONG", "SHORT"]


def _decimal(value: Decimal | str | int | float, field: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a finite positive number.")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field} must be a finite positive number.") from None
    if not result.is_finite() or result <= 0:
        raise ValueError(f"{field} must be a finite positive number.")
    return result


def trailing_stop_price(
    *,
    direction: Direction,
    entry_price: Decimal | str | int | float,
    best_price: Decimal | str | int | float,
    lock_fraction: Decimal | str | int | float = Decimal("0.75"),
) -> Decimal | None:
    """Return the stop locking a fraction of peak favorable gross price profit.

    best_price is the highest observed price for LONG, or lowest for SHORT.
    Returns None until the position is profitable. The caller must round to
    tick size and update the stop as the favorable extreme improves. This
    function performs no network requests and never submits an order.
    """
    if direction not in ("LONG", "SHORT"):
        raise ValueError("direction must be LONG or SHORT.")
    entry = _decimal(entry_price, "entry_price")
    best = _decimal(best_price, "best_price")
    fraction = _decimal(lock_fraction, "lock_fraction")
    if fraction > 1:
        raise ValueError("lock_fraction must be in the interval (0, 1].")
    if direction == "LONG":
        if best < entry:
            raise ValueError("best_price for LONG cannot be below entry_price.")
        if best == entry:
            return None
        return entry + fraction * (best - entry)
    if best > entry:
        raise ValueError("best_price for SHORT cannot be above entry_price.")
    if best == entry:
        return None
    return entry - fraction * (entry - best)
