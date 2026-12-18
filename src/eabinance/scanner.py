"""Read-only all-symbol USD-M Demo scanner with a global position cap."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from eabinance.capacity import MAX_OPEN_POSITIONS, available_position_slots, count_open_positions
from eabinance.client import BinanceDemoReadOnlyClient
from eabinance.flow import InvalidCandleData, analyze_timeframe_flow, combine_order_flow

KLINE_LIMIT = 13  # 12 completed candles plus the currently forming candle.


def eligible_usdm_symbols(exchange_info: dict[str, Any]) -> list[str]:
    """Return all active USDT-margined perpetual contracts from exchangeInfo."""
    symbols = exchange_info.get("symbols")
    if not isinstance(symbols, list):
        raise TypeError("exchangeInfo is missing its symbols list.")
    eligible: list[str] = []
    for item in symbols:
        if not isinstance(item, dict):
            continue
        if (
            item.get("status") == "TRADING"
            and item.get("contractType") == "PERPETUAL"
            and item.get("quoteAsset") == "USDT"
            and isinstance(item.get("symbol"), str)
        ):
            eligible.append(item["symbol"])
    return sorted(set(eligible))


def scan_market(
    client: BinanceDemoReadOnlyClient,
    *,
    min_delta_ratio: Decimal | str | float = Decimal("0.05"),
) -> dict[str, Any]:
    """Scan every eligible symbol and rank aligned M5/M15 taker-flow candidates.

    Binance's final kline is treated as the still-forming candle and excluded.
    A public API failure aborts the scan instead of silently reporting a partial
    market scan as complete. This function never submits or changes an order.
    """
    info = client.exchange_info()
    symbols = eligible_usdm_symbols(info)
    account = client.account()
    positions = account.get("positions")
    if not isinstance(positions, list):
        raise TypeError("account response is missing its positions list.")
    slots = available_position_slots(positions, max_positions=MAX_OPEN_POSITIONS)

    candidates: list[dict[str, Any]] = []
    rejected = 0
    invalid_candle_symbols: list[str] = []
    for symbol in symbols:
        m5_rows = client.klines(symbol, "5m", KLINE_LIMIT)
        m15_rows = client.klines(symbol, "15m", KLINE_LIMIT)
        if len(m5_rows) < KLINE_LIMIT or len(m15_rows) < KLINE_LIMIT:
            rejected += 1
            continue
        # Exclude the current, incomplete candle on both timeframes.
        try:
            m5 = analyze_timeframe_flow(m5_rows[:-1], min_delta_ratio=min_delta_ratio)
            m15 = analyze_timeframe_flow(m15_rows[:-1], min_delta_ratio=min_delta_ratio)
        except InvalidCandleData:
            # Illiquid/newly listed contracts can return zero-volume candles.
            # Reject that symbol only; do not abort the entire market scan.
            rejected += 1
            invalid_candle_symbols.append(symbol)
            continue
        signal = combine_order_flow(m5, m15)
        if signal is None:
            rejected += 1
            continue
        candidates.append(
            {
                "symbol": symbol,
                "direction": signal["direction"],
                "score": str(signal["score"]),
                "m5_delta_ratio": str(signal["m5_delta_ratio"]),
                "m15_delta_ratio": str(signal["m15_delta_ratio"]),
            }
        )

    candidates.sort(key=lambda item: Decimal(item["score"]), reverse=True)
    return {
        "environment": "BINANCE USD-M FUTURES DEMO",
        "scan_complete": True,
        "symbols_scanned": len(symbols),
        "signals_found": len(candidates),
        "signals_rejected_or_unaligned": rejected,
        "invalid_candle_symbols": invalid_candle_symbols,
        "open_positions": count_open_positions(positions),
        "max_open_positions": MAX_OPEN_POSITIONS,
        "available_slots": slots,
        "selected_candidates": candidates[:slots],
        "ranked_candidates": candidates,
        "execution": "NOT IMPLEMENTED - READ ONLY",
    }
