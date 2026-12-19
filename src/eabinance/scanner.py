"""Read-only all-symbol USD-M Demo scanner with a global position cap."""

from __future__ import annotations

import itertools
import sqlite3
from decimal import Decimal
from typing import Any

from eabinance.capacity import MAX_OPEN_POSITIONS, available_position_slots, count_open_positions
from eabinance.client import BinanceDemoReadOnlyClient
from eabinance.flow import InvalidCandleData, analyze_timeframe_flow, combine_order_flow
from eabinance.market_memory import MarketBehaviorMemory
from eabinance.transaction_delta import TransactionVolumeDelta
from eabinance.transaction_flow import analyze_transaction_bars

KLINE_LIMIT = 13  # 12 completed candles plus the currently forming candle.
MAX_M5_CANDLE_AGE_MS = 600_000
MAX_M15_CANDLE_AGE_MS = 1_800_000


def _transaction_bar_rejection_reason(
    bars: list[dict[str, Any]], interval: str, *, now_ms: int, lookback: int = 12
) -> str | None:
    """Explain why a transaction-bar window cannot be used for a signal."""
    selected = bars[-lookback:]
    if len(selected) < lookback:
        return "insufficient_bars"
    if any(bar.get("status") != "VALID" for bar in selected):
        reasons = sorted({
            str(bar.get("reason") or "invalid_status")
            for bar in selected if bar.get("status") != "VALID"
        })
        return "invalid_bars:" + ",".join(reasons)
    starts = [bar.get("open_time_ms") for bar in selected]
    if any(isinstance(value, bool) or not isinstance(value, int) for value in starts):
        return "invalid_timestamps"
    width = 300_000 if interval == "5m" else 900_000
    if any(right - left != width for left, right in itertools.pairwise(starts)):
        return "non_contiguous_bars"
    close_times = [bar.get("close_time_ms") for bar in selected]
    if any(
        isinstance(value, bool) or not isinstance(value, int)
        or value != start + width
        for start, value in zip(starts, close_times, strict=True)
    ):
        return "invalid_bar_timestamps"
    latest_close = close_times[-1]
    age_ms = now_ms - latest_close
    max_age_ms = MAX_M5_CANDLE_AGE_MS if interval == "5m" else MAX_M15_CANDLE_AGE_MS
    if age_ms < 0:
        return "future_bars"
    if age_ms > max_age_ms:
        return "stale_bars"
    coverage_start = selected[0].get("cvd_start_time_ms")
    if (
        isinstance(coverage_start, bool)
        or not isinstance(coverage_start, int)
        or coverage_start > starts[0]
    ):
        return "insufficient_cvd_coverage"
    try:
        buy = sum((Decimal(str(bar["taker_buy_base"])) for bar in selected), Decimal(0))
        sell = sum((Decimal(str(bar["taker_sell_base"])) for bar in selected), Decimal(0))
        cvd = [Decimal(str(bar["cvd_base"])) for bar in selected]
        if not all(value.is_finite() for value in [buy, sell, *cvd]):
            return "non_finite_values"
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return "invalid_numeric_values"
    if buy < 0 or sell < 0 or buy + sell <= 0:
        return "no_positive_volume"
    return None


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
    memory: MarketBehaviorMemory | None = None,
    transaction_delta: TransactionVolumeDelta | None = None,
) -> dict[str, Any]:
    """Scan every eligible symbol and rank aligned M5/M15 taker-flow candidates.

    Binance's final kline is treated as the still-forming candle and excluded.
    A public API failure aborts the scan instead of silently reporting a partial
    market scan as complete. This function never submits or changes an order.
    """
    server_clock = client.server_time()
    try:
        server_time_ms = int(server_clock["serverTime"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("Binance server time is missing or invalid; refusing stale-data assessment.") from None
    if server_time_ms <= 0:
        raise ValueError("Binance server time is invalid; refusing stale-data assessment.")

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
    market_memory_errors: list[str] = []
    stale_candle_symbols: list[str] = []
    transaction_data_rejected: list[str] = []
    transaction_data_rejection_reasons: dict[str, int] = {}
    for symbol in symbols:
        if transaction_delta is not None:
            m5_bars = transaction_delta.aggregate(symbol, "5m", now_ms=server_time_ms, max_bars=12)
            m15_bars = transaction_delta.aggregate(symbol, "15m", now_ms=server_time_ms, max_bars=12)
            m5_reason = _transaction_bar_rejection_reason(
                m5_bars, "5m", now_ms=server_time_ms
            )
            m15_reason = _transaction_bar_rejection_reason(
                m15_bars, "15m", now_ms=server_time_ms
            )
            m5 = (
                None if m5_reason else
                analyze_transaction_bars(m5_bars, "5m", min_delta_ratio=min_delta_ratio)
            )
            m15 = (
                None if m15_reason else
                analyze_transaction_bars(m15_bars, "15m", min_delta_ratio=min_delta_ratio)
            )
            if m5 is None or m15 is None:
                rejected += 1
                transaction_data_rejected.append(symbol)
                for interval, reason, analysis in (
                    ("5m", m5_reason, m5), ("15m", m15_reason, m15)
                ):
                    if analysis is None:
                        key = f"{interval}:{reason or 'analysis_rejected'}"
                        transaction_data_rejection_reasons[key] = (
                            transaction_data_rejection_reasons.get(key, 0) + 1
                        )
                continue
            signal = combine_order_flow(m5, m15)
            if signal is None:
                rejected += 1
                continue
            candidates.append({
                "symbol": symbol,
                "direction": signal["direction"],
                "score": str(signal["score"]),
                "m5_delta_ratio": str(signal["m5_delta_ratio"]),
                "m15_delta_ratio": str(signal["m15_delta_ratio"]),
                "m5_cvd_change": str(m5["cvd_change"]),
                "m15_cvd_change": str(m15["cvd_change"]),
                "signal_source": "RECONCILED_AGGTRADES",
            })
            continue

        m5_rows = client.klines(symbol, "5m", KLINE_LIMIT)
        m15_rows = client.klines(symbol, "15m", KLINE_LIMIT)
        if len(m5_rows) < KLINE_LIMIT or len(m15_rows) < KLINE_LIMIT:
            rejected += 1
            continue
        # Exclude the current, incomplete candle and reject stale/future data.
        try:
            m5_close_time = int(m5_rows[-2][6])
            m15_close_time = int(m15_rows[-2][6])
        except (IndexError, TypeError, ValueError):
            rejected += 1
            invalid_candle_symbols.append(symbol)
            continue
        m5_age = server_time_ms - m5_close_time
        m15_age = server_time_ms - m15_close_time
        if (
            m5_age < 0 or m15_age < 0
            or m5_age > MAX_M5_CANDLE_AGE_MS
            or m15_age > MAX_M15_CANDLE_AGE_MS
        ):
            rejected += 1
            stale_candle_symbols.append(symbol)
            continue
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
        candidate = {
            "symbol": symbol,
            "direction": signal["direction"],
            "score": str(signal["score"]),
            "m5_delta_ratio": str(signal["m5_delta_ratio"]),
            "m15_delta_ratio": str(signal["m15_delta_ratio"]),
        }
        if memory is not None:
            # Binance kline index 0 is open time and index 4 is close price.
            # Use the last completed M5 candle, never the forming candle.
            try:
                candidate["market_memory"] = memory.observe(
                    symbol=symbol,
                    observed_at_ms=int(m5_rows[-2][0]),
                    direction=str(signal["direction"]),
                    reference_price=str(m5_rows[-2][4]),
                    m5_delta_ratio=str(signal["m5_delta_ratio"]),
                    m15_delta_ratio=str(signal["m15_delta_ratio"]),
                )
            except (OSError, sqlite3.Error, ValueError, TypeError):
                # Memory is advisory; a memory-store outage must not turn a
                # valid market scan into a false execution veto or approval.
                market_memory_errors.append(symbol)
        candidates.append(candidate)

    candidates.sort(key=lambda item: Decimal(item["score"]), reverse=True)
    return {
        "environment": "BINANCE USD-M FUTURES DEMO",
        "scan_complete": True,
        "symbols_scanned": len(symbols),
        "signals_found": len(candidates),
        "signals_rejected_or_unaligned": rejected,
        "invalid_candle_symbols": invalid_candle_symbols,
        "stale_candle_symbols": stale_candle_symbols,
        "transaction_data_rejected": transaction_data_rejected,
        "transaction_data_rejection_reasons": transaction_data_rejection_reasons,
        "signal_source": "RECONCILED_AGGTRADES" if transaction_delta is not None else "KLINE_ESTIMATE_LEGACY",
        "market_memory_errors": market_memory_errors,
        "open_positions": count_open_positions(positions),
        "max_open_positions": MAX_OPEN_POSITIONS,
        "available_slots": slots,
        "selected_candidates": candidates[:slots],
        "ranked_candidates": candidates,
        "execution": "NOT IMPLEMENTED - READ ONLY",
    }
