"""Controlled MARKET execution for the Binance USD-M Futures Demo account."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import uuid4

from eabinance.bracket import build_bracket
from eabinance.capacity import MAX_OPEN_POSITIONS, count_open_positions
from eabinance.client import BinanceAPIError, BinanceDemoReadOnlyClient
from eabinance.sizing import calculate_order_size

TARGET_LEVERAGE = 3


class ExecutionError(RuntimeError):
    """An entry or its required protective orders could not be completed safely."""


def _symbol_info(exchange_info: dict[str, Any], symbol: str) -> dict[str, Any]:
    for item in exchange_info.get("symbols", []):
        if isinstance(item, dict) and item.get("symbol") == symbol:
            if item.get("status") != "TRADING" or item.get("contractType") != "PERPETUAL":
                break
            return item
    raise ExecutionError(f"{symbol} is not an active perpetual contract.")


def _filters(info: dict[str, Any]) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
    filters = {item.get("filterType"): item for item in info.get("filters", [])}
    lot = filters.get("LOT_SIZE")
    price = filters.get("PRICE_FILTER")
    notional = filters.get("MIN_NOTIONAL") or filters.get("NOTIONAL")
    if not isinstance(lot, dict) or not isinstance(price, dict):
        raise ExecutionError("Exchange metadata is missing LOT_SIZE or PRICE_FILTER.")
    min_notional = Decimal(str(notional.get("notional", notional.get("minNotional", "0")))) if notional else Decimal(0)
    return (
        Decimal(str(lot["stepSize"])),
        Decimal(str(lot["minQty"])),
        Decimal(str(lot["maxQty"])),
        Decimal(str(price["tickSize"])),
        min_notional,
    )


def _position_for_symbol(positions: list[dict[str, Any]], symbol: str) -> dict[str, Any] | None:
    return next(
        (
            row for row in positions
            if row.get("symbol") == symbol and Decimal(str(row.get("positionAmt", "0"))) != 0
        ),
        None,
    )


def _positive_response_decimal(value: Any) -> Decimal | None:
    """Parse a finite positive decimal from an exchange response."""
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return number if number.is_finite() and number > 0 else None


def _validate_trigger_against_mark(
    client: BinanceDemoReadOnlyClient,
    *,
    symbol: str,
    direction: str,
    order_type: str,
    trigger_price: Decimal,
) -> None:
    """Reject a conditional trigger already crossed by Binance MARK_PRICE."""
    try:
        mark = Decimal(str(client.mark_price(symbol)["markPrice"]))
    except (KeyError, InvalidOperation, TypeError, ValueError):
        raise ExecutionError(f"{symbol} MARK_PRICE is missing or invalid; refusing protective order.") from None
    if not mark.is_finite() or mark <= 0:
        raise ExecutionError(f"{symbol} MARK_PRICE is missing or invalid; refusing protective order.")
    if direction == "LONG":
        valid = trigger_price < mark if order_type == "STOP_MARKET" else trigger_price > mark
    else:
        valid = trigger_price > mark if order_type == "STOP_MARKET" else trigger_price < mark
    if not valid:
        raise ExecutionError(
            f"{symbol} {order_type} trigger {trigger_price} is not valid against "
            f"current MARK_PRICE {mark} for {direction}; refusing protective order."
        )


def _emergency_close(client: BinanceDemoReadOnlyClient, symbol: str) -> None:
    """Submit one reduce-only close and reconcile the exchange position exactly once."""
    row = _position_for_symbol(client.position_risk(), symbol)
    if row is None:
        return

    amount = Decimal(str(row["positionAmt"]))
    submission_error: Exception | None = None
    try:
        client.close_market_position(
            symbol=symbol,
            side="SELL" if amount > 0 else "BUY",
            quantity=format(abs(amount), "f"),
            client_order_id=f"safeclose-{uuid4().hex[:20]}",
        )
    except (BinanceAPIError, OSError) as exc:
        # A transport error does not establish whether Binance accepted the close.
        # Reconcile once; never submit a duplicate reduce-only order blindly.
        submission_error = exc

    try:
        remaining = _position_for_symbol(client.position_risk(), symbol)
    except (BinanceAPIError, OSError, TypeError, ValueError, KeyError, ArithmeticError) as exc:
        raise ExecutionError(
            f"{symbol} emergency-close outcome could not be verified; "
            "manual exchange reconciliation is required."
        ) from exc

    if remaining is not None:
        remaining_amount = Decimal(str(remaining.get("positionAmt", "0")))
        detail = (
            f"; submission_error={type(submission_error).__name__}"
            if submission_error is not None else ""
        )
        raise ExecutionError(
            f"{symbol} emergency close did not flatten the exchange position; "
            f"positionAmt={remaining_amount}{detail}. Manual intervention required."
        )


def execute_candidate(
    client: BinanceDemoReadOnlyClient,
    candidate: dict[str, Any],
    *,
    risk_reference_symbol: str = "BTCUSDT",
) -> dict[str, Any]:
    """Execute one aligned flow candidate with fixed margin and post-fill brackets.

    SL distance is referenced to BTCUSDT completed M5/M15 ranges, while bracket
    prices are anchored to the selected contract's actual average fill.
    """
    symbol = candidate.get("symbol")
    direction = candidate.get("direction")
    if not isinstance(symbol, str) or direction not in {"LONG", "SHORT"}:
        raise ValueError("candidate must contain a valid symbol and LONG/SHORT direction.")

    mode = client.position_mode()
    if mode.get("dualSidePosition") is not False:
        raise ExecutionError("Execution requires Binance ONE-WAY position mode.")
    multi_assets = client.multi_assets_mode()
    if multi_assets.get("multiAssetsMargin") is not False:
        raise ExecutionError("Execution requires Binance Multi-Assets Mode OFF.")

    account_config = client.account_config()
    if account_config.get("canTrade") is not True:
        raise ExecutionError("Binance Demo account trading permission is not enabled.")

    account = client.account()
    positions = account.get("positions")
    if not isinstance(positions, list):
        raise ExecutionError("Account response is missing positions.")
    if count_open_positions(positions) >= MAX_OPEN_POSITIONS:
        return {"symbol": symbol, "status": "SKIPPED", "reason": "global position cap reached"}
    if _position_for_symbol(positions, symbol):
        return {"symbol": symbol, "status": "SKIPPED", "reason": "position already open on symbol"}

    if any(row.get("symbol") == symbol for row in client.open_orders()):
        return {"symbol": symbol, "status": "SKIPPED", "reason": "open regular order exists on symbol"}
    if client.open_algo_orders(symbol):
        return {"symbol": symbol, "status": "SKIPPED", "reason": "open conditional order exists on symbol"}

    exchange_info = client.exchange_info()
    info = _symbol_info(exchange_info, symbol)
    step, min_qty, max_qty, tick, min_notional = _filters(info)

    # Set the requested leverage for this symbol before sizing or submitting entry.
    # The symbol is confirmed flat above, so this cannot alter an existing position.
    leverage_response = client.set_leverage(symbol=symbol, leverage=TARGET_LEVERAGE)
    try:
        leverage = Decimal(str(leverage_response["leverage"]))
    except (KeyError, InvalidOperation, TypeError, ValueError):
        raise ExecutionError(f"Binance did not confirm {TARGET_LEVERAGE}x leverage for {symbol}.") from None
    if not leverage.is_finite() or leverage != Decimal(TARGET_LEVERAGE):
        raise ExecutionError(f"Binance did not confirm {TARGET_LEVERAGE}x leverage for {symbol}.")
    market_price = Decimal(str(client.ticker_price(symbol)["price"]))
    sizing = calculate_order_size(
        reference_price=market_price,
        current_leverage=leverage,
        quantity_step=step,
        min_quantity=min_qty,
        max_quantity=max_qty,
        min_notional=min_notional if min_notional > 0 else None,
    )

    # Re-read global position state immediately before sending the MARKET order.
    latest_account = client.account()
    latest_positions = latest_account.get("positions")
    if not isinstance(latest_positions, list):
        raise ExecutionError("Latest account response is missing positions.")
    if count_open_positions(latest_positions) >= MAX_OPEN_POSITIONS:
        return {"symbol": symbol, "status": "SKIPPED", "reason": "global position cap reached before submit"}
    if _position_for_symbol(latest_positions, symbol):
        return {"symbol": symbol, "status": "SKIPPED", "reason": "position opened on symbol before submit"}

    order_side = "BUY" if direction == "LONG" else "SELL"
    client_order_id = f"flow-{uuid4().hex[:24]}"
    try:
        entry = client.place_market_order(
            symbol=symbol,
            side=order_side,
            quantity=format(sizing["quantity"], "f"),
            client_order_id=client_order_id,
        )
    except BinanceAPIError:
        # Never retry an uncertain MARKET submission. First reconcile by client ID;
        # if that read is unavailable, inspect live exposure and safely close it.
        try:
            entry = client.query_order(symbol, client_order_id=client_order_id)
        except BinanceAPIError as query_exc:
            try:
                _emergency_close(client, symbol)
            except (ExecutionError, BinanceAPIError, OSError, TypeError, ValueError) as close_exc:
                raise ExecutionError(
                    f"{symbol} MARKET submission outcome is unknown and emergency-close "
                    "reconciliation was not confirmed; immediate manual exchange "
                    "reconciliation is required."
                ) from close_exc
            raise ExecutionError(
                f"{symbol} MARKET submission outcome is unknown; exchange position "
                "was reconciled and any live exposure was closed. Do not retry blindly."
            ) from query_exc

    order_status = str(entry.get("status", "UNKNOWN")).upper()
    executed_quantity = _positive_response_decimal(entry.get("executedQty"))
    if executed_quantity is None:
        # An incomplete/malformed order response is not proof that no fill occurred.
        # Try one read-only order reconciliation, then close any live exposure found.
        try:
            if entry.get("orderId") is not None:
                reconciled_entry = client.query_order(
                    symbol, order_id=int(entry["orderId"])
                )
            else:
                reconciled_entry = client.query_order(
                    symbol, client_order_id=client_order_id
                )
            entry = reconciled_entry
            order_status = str(entry.get("status", "UNKNOWN")).upper()
            executed_quantity = _positive_response_decimal(entry.get("executedQty"))
        except (BinanceAPIError, OSError, AttributeError, KeyError, TypeError, ValueError):
            executed_quantity = None
    if executed_quantity is None:
        try:
            _emergency_close(client, symbol)
        except Exception as close_exc:
            raise ExecutionError(
                f"{symbol} MARKET fill quantity is invalid and any live exposure "
                "could not be safely closed; immediate manual reconciliation required."
            ) from close_exc
        raise ExecutionError(
            f"{symbol} MARKET order did not confirm a valid fill quantity; "
            "exchange position state was reconciled and the order must not be retried blindly."
        )

    # Any positive fill must receive protective orders, even if Binance reports
    # PARTIALLY_FILLED or another terminal status after a partial execution.
    # Never leave an already-open quantity unprotected merely because the
    # requested quantity was not completely filled.

    fill_price = _positive_response_decimal(entry.get("avgPrice"))
    if fill_price is None:
        try:
            if entry.get("orderId") is not None:
                reconciled_entry = client.query_order(
                    symbol, order_id=int(entry["orderId"])
                )
            else:
                reconciled_entry = client.query_order(
                    symbol, client_order_id=client_order_id
                )
            entry = reconciled_entry
            fill_price = _positive_response_decimal(entry.get("avgPrice"))
        except (BinanceAPIError, OSError, AttributeError, KeyError, TypeError, ValueError):
            fill_price = None
    if fill_price is None:
        try:
            _emergency_close(client, symbol)
        except Exception as close_exc:
            raise ExecutionError(
                f"{symbol} fill price is invalid or unavailable and emergency close "
                "could not be verified; immediate manual intervention required."
            ) from close_exc
        raise ExecutionError(
            f"{symbol} fill price is invalid or unavailable; any live position "
            "was reconciled and the order must not be retried blindly."
        )

    sl_order: dict[str, Any] | None = None
    tp_order: dict[str, Any] | None = None
    try:
        commission = client.commission_rate(symbol)
        fee = Decimal(str(commission["takerCommissionRate"]))
        m5 = client.klines(risk_reference_symbol, "5m", 13)[:-1]
        m15 = client.klines(risk_reference_symbol, "15m", 13)[:-1]
        reference_price = Decimal(str(m15[-1][4]))
        if reference_price <= 0:
            raise ExecutionError("BTC reference candle close must be positive.")
        # Transfer BTC volatility as a percentage to the selected contract's price scale.
        m5_ranges = []
        for row in m5[-12:]:
            distance = fill_price * (Decimal(str(row[2])) - Decimal(str(row[3]))) / reference_price
            m5_ranges.append((fill_price + distance / 2, fill_price - distance / 2))
        m15_ranges = []
        for row in m15[-12:]:
            distance = fill_price * (Decimal(str(row[2])) - Decimal(str(row[3]))) / reference_price
            m15_ranges.append((fill_price + distance / 2, fill_price - distance / 2))
        bracket = build_bracket(
            direction=direction,
            actual_entry_price=fill_price,
            m5_candles=m5_ranges,
            m15_candles=m15_ranges,
            tick_size=tick,
            entry_fee_rate=fee,
            exit_fee_rate=fee,
            reward_risk=Decimal(2),
        )
        protective_side = "SELL" if direction == "LONG" else "BUY"
        _validate_trigger_against_mark(
            client, symbol=symbol, direction=direction,
            order_type="STOP_MARKET", trigger_price=bracket["stop_loss"],
        )
        sl_order = client.place_algo_order(
            symbol=symbol,
            side=protective_side,
            order_type="STOP_MARKET",
            trigger_price=format(bracket["stop_loss"], "f"),
        )
        if sl_order.get("algoStatus") != "NEW" or sl_order.get("algoId") is None:
            raise ExecutionError(f"{symbol} STOP_MARKET acceptance could not be confirmed.")
        _validate_trigger_against_mark(
            client, symbol=symbol, direction=direction,
            order_type="TAKE_PROFIT_MARKET", trigger_price=bracket["take_profit"],
        )
        tp_order = client.place_algo_order(
            symbol=symbol,
            side=protective_side,
            order_type="TAKE_PROFIT_MARKET",
            trigger_price=format(bracket["take_profit"], "f"),
        )
        if tp_order.get("algoStatus") != "NEW" or tp_order.get("algoId") is None:
            raise ExecutionError(f"{symbol} TAKE_PROFIT_MARKET acceptance could not be confirmed.")

        # Keep the runtime trailing manager's durable state aligned with the
        # exchange-confirmed initial STOP_MARKET before reporting success.
        from eabinance.position_manager import PositionStateStore

        PositionStateStore().save(
            symbol=symbol, direction=direction, entry_price=fill_price,
            best_price=fill_price, stop_algo_id=int(sl_order["algoId"]),
            stop_price=bracket["stop_loss"],
        )
    except Exception as exc:
        # Keep any accepted STOP_MARKET active until the exchange confirms that
        # the position is flat. Canceling protection before a failed close would
        # leave the filled position unnecessarily exposed.
        try:
            _emergency_close(client, symbol)
        except Exception as close_exc:
            if isinstance(close_exc, (ExecutionError, BinanceAPIError)):
                close_detail = str(close_exc)
            else:
                close_detail = f"cause_type={type(close_exc).__name__}"
            raise ExecutionError(
                f"{symbol} post-fill protection failed and emergency close was not "
                "confirmed; accepted protective orders were retained where possible. "
                f"emergency_close_failure={close_detail}. "
                "Immediate manual intervention required."
            ) from close_exc

        cleanup_errors: list[str] = []
        for protective in (sl_order, tp_order):
            if protective and protective.get("algoId") is not None:
                try:
                    client.cancel_algo_order(symbol=symbol, algo_id=int(protective["algoId"]))
                except (BinanceAPIError, OSError, TypeError, ValueError, KeyError) as cancel_exc:
                    cleanup_errors.append(type(cancel_exc).__name__)

        # Preserve sanitized Binance API diagnostics so a Demo rejection can be
        # fixed from evidence. BinanceAPIError exposes only HTTP status, code and
        # the documented message; never include request parameters or response body.
        if isinstance(exc, (BinanceAPIError, ExecutionError)):
            cause_detail = str(exc)
        else:
            cause_detail = f"cause_type={type(exc).__name__}"
        raise ExecutionError(
            f"{symbol} post-fill protection failed; emergency close was submitted "
            "and exchange-confirmed flat. "
            f"protective-order cleanup errors={cleanup_errors}; "
            f"protection_failure={cause_detail}"
        ) from exc

    return {
        "symbol": symbol,
        "direction": direction,
        "status": (
            "FILLED_AND_PROTECTED"
            if order_status == "FILLED"
            else "PARTIALLY_FILLED_AND_PROTECTED"
        ),
        "order_status": order_status,
        "order_id": entry.get("orderId"),
        "executed_quantity": str(executed_quantity),
        "average_fill_price": str(fill_price),
        "current_leverage": str(leverage),
        "target_leverage": TARGET_LEVERAGE,
        "margin_target_usdt": str(sizing["margin"]),
        "estimated_notional_usdt": str(sizing["estimated_notional"]),
        "stop_loss": str(bracket["stop_loss"]),
        "take_profit": str(bracket["take_profit"]),
        "net_reward_risk": str(bracket["net_reward_risk"]),
        "stop_algo_id": sl_order.get("algoId"),
        "take_profit_algo_id": tp_order.get("algoId"),
        "risk_reference_symbol": risk_reference_symbol,
    }


def execute_candidates(
    client: BinanceDemoReadOnlyClient, candidates: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Fill available slots sequentially, rechecking the account before every entry."""
    results: list[dict[str, Any]] = []
    for candidate in candidates:
        positions = client.account().get("positions", [])
        if count_open_positions(positions) >= MAX_OPEN_POSITIONS:
            break
        results.append(execute_candidate(client, candidate))
    return results
