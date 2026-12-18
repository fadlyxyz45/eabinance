"""Indicator-free M5/M15 taker-flow analysis from completed Binance candles."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

Direction = Literal["LONG", "SHORT"]


class InvalidCandleData(ValueError):
    """Raised when an exchange candle cannot be used for flow analysis."""


def _decimal(value: Any, field: str) -> Decimal:
    if isinstance(value, bool):
        raise TypeError(f"{field} must be numeric.")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field} must be a finite number.") from None
    if not result.is_finite():
        raise ValueError(f"{field} must be a finite number.")
    return result


def analyze_timeframe_flow(
    candles: Sequence[Sequence[Any]],
    *,
    min_delta_ratio: Decimal | str | float = Decimal("0.05"),
    lookback: int = 12,
) -> dict[str, Decimal | str]:
    """Analyze completed Binance klines; the caller must exclude the live candle.

    Binance kline fields used: open, close, total base volume, and taker-buy
    base volume. Delta is taker-buy volume minus estimated taker-sell volume.
    """
    if isinstance(lookback, bool) or not isinstance(lookback, int) or lookback < 3:
        raise ValueError("lookback must be an integer of at least 3.")
    threshold = _decimal(min_delta_ratio, "min_delta_ratio")
    if not 0 < threshold < 1:
        raise ValueError("min_delta_ratio must be between 0 and 1.")
    if len(candles) < lookback:
        raise ValueError(f"at least {lookback} completed candles are required.")

    selected = candles[-lookback:]
    total_volume = Decimal(0)
    total_delta = Decimal(0)
    bullish = 0
    bearish = 0
    for index, candle in enumerate(selected):
        if len(candle) < 11:
            raise ValueError(f"candles[{index}] is missing Binance kline fields.")
        try:
            open_price = _decimal(candle[1], f"candles[{index}].open")
            close_price = _decimal(candle[4], f"candles[{index}].close")
            volume = _decimal(candle[5], f"candles[{index}].volume")
            taker_buy = _decimal(candle[9], f"candles[{index}].taker_buy_base_volume")
        except (ValueError, TypeError) as exc:
            raise InvalidCandleData(f"candles[{index}] contains invalid numeric data.") from exc
        if open_price <= 0 or close_price <= 0 or volume <= 0:
            raise InvalidCandleData("candle prices and volume must be positive.")
        if taker_buy < 0 or taker_buy > volume:
            raise InvalidCandleData("taker-buy volume must be between zero and total volume.")
        total_volume += volume
        total_delta += (2 * taker_buy) - volume
        bullish += close_price > open_price
        bearish += close_price < open_price

    if total_volume <= 0:
        raise ValueError("aggregate volume must be positive.")
    delta_ratio = total_delta / total_volume
    candle_bias = Decimal(bullish - bearish) / Decimal(lookback)
    direction = "NEUTRAL"
    if delta_ratio >= threshold and candle_bias > 0:
        direction = "LONG"
    elif delta_ratio <= -threshold and candle_bias < 0:
        direction = "SHORT"

    return {
        "direction": direction,
        "delta_ratio": delta_ratio,
        "candle_bias": candle_bias,
        "total_volume": total_volume,
    }


def combine_order_flow(
    m5: dict[str, Decimal | str],
    m15: dict[str, Decimal | str],
) -> dict[str, Decimal | str] | None:
    """Return a ranked signal only when M5 and M15 agree directionally."""
    direction = m5["direction"]
    if direction not in {"LONG", "SHORT"} or m15["direction"] != direction:
        return None
    m5_delta = abs(_decimal(m5["delta_ratio"], "m5.delta_ratio"))
    m15_delta = abs(_decimal(m15["delta_ratio"], "m15.delta_ratio"))
    # M15 has the larger weight because it represents the higher timeframe.
    score = (m5_delta * Decimal("0.4")) + (m15_delta * Decimal("0.6"))
    return {
        "direction": direction,
        "score": score,
        "m5_delta_ratio": m5_delta,
        "m15_delta_ratio": m15_delta,
    }
