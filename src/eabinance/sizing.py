"""Fixed-margin order sizing that never changes the pair's configured leverage."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_DOWN

MARGIN_PER_POSITION = Decimal("50")


def _decimal(value: Decimal | str | int | float, field: str) -> Decimal:
    if isinstance(value, bool):
        raise TypeError(f"{field} must be numeric.")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field} must be a finite positive number.") from None
    if not number.is_finite() or number <= 0:
        raise ValueError(f"{field} must be a finite positive number.")
    return number


def calculate_order_size(
    *,
    reference_price: Decimal | str | int | float,
    current_leverage: Decimal | str | int | float,
    quantity_step: Decimal | str | int | float,
    min_quantity: Decimal | str | int | float,
    max_quantity: Decimal | str | int | float,
    min_notional: Decimal | str | int | float | None = None,
) -> dict[str, Decimal]:
    """Calculate quantity for 50 USDT margin using the pair's existing leverage.

    Quantity is rounded down to the exchange LOT_SIZE step. The function never
    changes leverage and rejects orders that cannot satisfy exchange filters.
    """
    price = _decimal(reference_price, "reference_price")
    leverage = _decimal(current_leverage, "current_leverage")
    step = _decimal(quantity_step, "quantity_step")
    minimum = _decimal(min_quantity, "min_quantity")
    maximum = _decimal(max_quantity, "max_quantity")
    floor_notional = _decimal(min_notional, "min_notional") if min_notional is not None else None

    target_notional = MARGIN_PER_POSITION * leverage
    raw_quantity = target_notional / price
    quantity = (raw_quantity / step).to_integral_value(rounding=ROUND_DOWN) * step
    if quantity < minimum:
        raise ValueError("50 USDT margin produces a quantity below the symbol minimum.")
    if quantity > maximum:
        raise ValueError("50 USDT margin produces a quantity above the symbol maximum.")

    notional = quantity * price
    if floor_notional is not None and notional < floor_notional:
        raise ValueError("50 USDT margin produces a notional below the symbol minimum.")

    return {
        "margin": MARGIN_PER_POSITION,
        "leverage": leverage,
        "target_notional": target_notional,
        "quantity": quantity,
        "estimated_notional": notional,
        "estimated_margin_used": notional / leverage,
    }
