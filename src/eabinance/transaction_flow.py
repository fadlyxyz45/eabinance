"""Signal analysis from reconciled transaction-level M5/M15 volume-delta bars."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from itertools import pairwise
from typing import Any


def _number(value: Any, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field} is not numeric") from None
    if not result.is_finite():
        raise ValueError(f"{field} is not finite")
    return result


def analyze_transaction_bars(
    bars: list[dict[str, Any]],
    interval: str,
    *,
    lookback: int = 12,
    min_delta_ratio: Decimal | str | float = Decimal("0.05"),
) -> dict[str, Decimal | str] | None:
    """Analyze a contiguous run of fully reconciled transaction-level bars.

    Missing intervals, invalid bars, or an insufficient warm-up window fail
    closed. Direction requires both aggregate taker delta and CVD change to
    agree; no kline-derived delta estimate is used.
    """
    widths = {"5m": 300_000, "15m": 900_000}
    if interval not in widths:
        raise ValueError("interval must be 5m or 15m")
    if isinstance(lookback, bool) or not isinstance(lookback, int) or lookback < 2:
        raise ValueError("lookback must be an integer of at least 2")
    threshold = _number(min_delta_ratio, "min_delta_ratio")
    if not 0 < threshold < 1:
        raise ValueError("min_delta_ratio must be between 0 and 1")
    selected = bars[-lookback:]
    if len(selected) != lookback:
        return None
    if any(bar.get("status") != "VALID" for bar in selected):
        return None
    starts = [bar.get("open_time_ms") for bar in selected]
    if any(isinstance(value, bool) or not isinstance(value, int) for value in starts):
        return None
    width = widths[interval]
    if any(right - left != width for left, right in pairwise(starts)):
        return None
    coverage_start = selected[0].get("cvd_start_time_ms")
    if (
        isinstance(coverage_start, bool)
        or not isinstance(coverage_start, int)
        or coverage_start > starts[0]
    ):
        return None

    try:
        buy_values = [
            _number(bar["taker_buy_base"], "taker_buy_base") for bar in selected
        ]
        sell_values = [
            _number(bar["taker_sell_base"], "taker_sell_base") for bar in selected
        ]
        cvd_values = [_number(bar["cvd_base"], "cvd_base") for bar in selected]
    except (KeyError, TypeError, ValueError):
        return None
    if any(value < 0 for value in (*buy_values, *sell_values)):
        return None
    buy = sum(buy_values, Decimal(0))
    sell = sum(sell_values, Decimal(0))
    if buy + sell <= 0:
        return None
    bar_deltas = [
        bar_buy - bar_sell for bar_buy, bar_sell in zip(buy_values, sell_values, strict=True)
    ]
    # CVD at each row is the cumulative value at that candle's close. The
    # difference between consecutive closes must equal the preceding candle's
    # taker delta; otherwise the series is internally inconsistent.
    if any(
        current_cvd - previous_cvd != previous_delta
        for previous_cvd, current_cvd, previous_delta in zip(
            cvd_values, cvd_values[1:], bar_deltas, strict=False
        )
    ):
        return None
    delta = buy - sell
    ratio = delta / (buy + sell)
    # Include the first selected candle: CVD[-1]-CVD[0] alone omits its delta.
    cvd_change = cvd_values[-1] - cvd_values[0] + bar_deltas[0]
    direction = "NEUTRAL"
    if ratio >= threshold and cvd_change > 0:
        direction = "LONG"
    elif ratio <= -threshold and cvd_change < 0:
        direction = "SHORT"
    return {
        "direction": direction,
        "delta_ratio": ratio,
        "cvd_change": cvd_change,
        "total_volume": buy + sell,
    }
