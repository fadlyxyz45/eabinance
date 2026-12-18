"""Simple volatility-based SL/TP planning from the actual filled entry price."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR
from collections.abc import Sequence
from statistics import median
from typing import Literal

Direction = Literal["LONG", "SHORT"]
CandleRange = tuple[Decimal | str | float, Decimal | str | float]


def _positive(value: Decimal | str | float, field: str, *, allow_zero: bool = False) -> Decimal:
    if isinstance(value, bool):
        raise TypeError(f"{field} must be numeric.")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(
            f"{field} must be a finite {qualifier} number."
        ) from None
    if not number.is_finite() or number < 0 or (number == 0 and not allow_zero):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{field} must be a finite {qualifier} number.")
    return number


def _median_range(candles: Sequence[CandleRange], field: str) -> Decimal:
    if not 5 <= len(candles) <= 20:
        raise ValueError(f"{field} must contain between 5 and 20 completed candles.")
    ranges: list[Decimal] = []
    for high_value, low_value in candles:
        high = _positive(high_value, f"{field}.high")
        low = _positive(low_value, f"{field}.low")
        if high < low:
            raise ValueError(f"{field} candle high cannot be below low.")
        ranges.append(high - low)
    result = Decimal(str(median(ranges)))
    if result <= 0:
        raise ValueError(f"{field} median candle range must be positive.")
    return result


def _round_to_tick(price: Decimal, tick: Decimal, rounding: str) -> Decimal:
    units = (price / tick).to_integral_value(rounding=rounding)
    return units * tick


def build_bracket(
    *,
    direction: Direction,
    actual_entry_price: Decimal | str | float,
    m5_candles: Sequence[CandleRange],
    m15_candles: Sequence[CandleRange],
    tick_size: Decimal | str | float,
    entry_fee_rate: Decimal | str | float,
    exit_fee_rate: Decimal | str | float,
    reward_risk: Decimal | str | float = Decimal(2),
) -> dict[str, Decimal]:
    """Plan a simple bracket using completed M5/M15 candle ranges.

    SL distance is the larger median high-low range from the supplied recent
    completed M5 and M15 candles. Prices are anchored to the actual fill.
    TP is solved for the requested net reward/risk after entry and exit fees.
    The caller must supply exchange-validated fees and tick size.
    """
    if direction not in ("LONG", "SHORT"):
        raise ValueError("direction must be LONG or SHORT.")
    entry = _positive(actual_entry_price, "actual_entry_price")
    tick = _positive(tick_size, "tick_size")
    fee_in = _positive(entry_fee_rate, "entry_fee_rate", allow_zero=True)
    fee_out = _positive(exit_fee_rate, "exit_fee_rate", allow_zero=True)
    rr = _positive(reward_risk, "reward_risk")
    if fee_in >= 1 or fee_out >= 1:
        raise ValueError("fee rates must be less than 1.")

    m5_range = _median_range(m5_candles, "m5_candles")
    m15_range = _median_range(m15_candles, "m15_candles")
    stop_distance = max(m5_range, m15_range)

    if direction == "LONG":
        stop = _round_to_tick(entry - stop_distance, tick, ROUND_FLOOR)
        if stop <= 0:
            raise ValueError("calculated stop price must be positive.")
        net_loss = (entry - stop) + entry * fee_in + stop * fee_out
        target_unrounded = (entry * (1 + fee_in) + rr * net_loss) / (1 - fee_out)
        target = _round_to_tick(target_unrounded, tick, ROUND_CEILING)
        net_profit = (target - entry) - entry * fee_in - target * fee_out
    else:
        stop = _round_to_tick(entry + stop_distance, tick, ROUND_CEILING)
        net_loss = (stop - entry) + entry * fee_in + stop * fee_out
        target_unrounded = (entry * (1 - fee_in) - rr * net_loss) / (1 + fee_out)
        if target_unrounded <= 0:
            raise ValueError("calculated take-profit price must be positive.")
        target = _round_to_tick(target_unrounded, tick, ROUND_FLOOR)
        net_profit = (entry - target) - entry * fee_in - target * fee_out

    if target <= 0 or net_profit <= 0:
        raise ValueError("calculated take-profit does not produce positive net profit.")
    net_rr = net_profit / net_loss
    if net_rr < rr:
        raise ValueError("rounded bracket does not meet the requested net reward/risk.")

    return {
        "entry_price": entry,
        "stop_loss": stop,
        "take_profit": target,
        "stop_distance": abs(entry - stop),
        "net_reward_risk": net_rr,
        "m5_median_range": m5_range,
        "m15_median_range": m15_range,
    }
