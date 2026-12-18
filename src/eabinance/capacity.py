"""Global open-position capacity guard for the Demo trading engine."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

MAX_OPEN_POSITIONS = 3


def count_open_positions(positions: Sequence[Mapping[str, Any]]) -> int:
    """Count non-zero position rows across the entire USD-M Futures account."""
    count = 0
    for index, position in enumerate(positions):
        if not isinstance(position, Mapping):
            raise TypeError(f"positions[{index}] must be a mapping.")
        raw_amount = position.get("positionAmt", "0")
        if isinstance(raw_amount, bool):
            raise ValueError(f"positions[{index}].positionAmt must be numeric.")
        try:
            amount = Decimal(str(raw_amount))
        except (InvalidOperation, ValueError):
            raise ValueError(
                f"positions[{index}].positionAmt must be a finite number."
            ) from None
        if not amount.is_finite():
            raise ValueError(f"positions[{index}].positionAmt must be a finite number.")
        if amount != 0:
            count += 1
    return count


def available_position_slots(
    positions: Sequence[Mapping[str, Any]],
    *,
    max_positions: int = MAX_OPEN_POSITIONS,
) -> int:
    """Return remaining global slots; never return a negative capacity."""
    if isinstance(max_positions, bool) or not isinstance(max_positions, int):
        raise TypeError("max_positions must be an integer.")
    if max_positions < 1:
        raise ValueError("max_positions must be at least 1.")
    return max(0, max_positions - count_open_positions(positions))
