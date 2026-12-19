"""Controlled MARKET execution for the Binance USD-M Futures Demo account."""

from __future__ import annotations

import re
from decimal import ROUND_UP, Decimal, InvalidOperation
from typing import Any
from uuid import uuid4

from eabinance.bracket import build_bracket
from eabinance.capacity import MAX_OPEN_POSITIONS, count_open_positions
from eabinance.client import BinanceAPIError, BinanceDemoReadOnlyClient
from eabinance.flow import analyze_timeframe_flow, combine_order_flow
from eabinance.order_audit import OrderAuditJournal
from eabinance.scanner import _transaction_bar_rejection_reason
from eabinance.sizing import calculate_order_size
from eabinance.transaction_delta import TransactionVolumeDelta
from eabinance.transaction_flow import analyze_transaction_bars

TARGET_LEVERAGE = 3


class ExecutionError(RuntimeError):
    """An entry or its required protective orders could not be completed safely."""


def _audit_event(
    journal: OrderAuditJournal,
    *,
    correlation_id: str,
    symbol: str,
    event_type: str,
    details: dict[str, Any] | None = None,
    required: bool = False,
) -> None:
    """Record an event; only pre-submit intent is fail-closed."""
    try:
        journal.append(
            correlation_id=correlation_id,
            symbol=symbol,
            event_type=event_type,
            details=details,
        )
    except Exception as exc:
        if required:
            raise ExecutionError(
                f"{symbol} audit journal unavailable before MARKET submission; refusing entry."
            ) from exc


def _validate_fresh_order_flow(
    client: BinanceDemoReadOnlyClient,
    *,
    symbol: str,
    expected_direction: str,
) -> dict[str, str]:
    """Independently revalidate aligned M5/M15 flow immediately before entry."""
    try:
        server_time_ms = int(client.server_time()["serverTime"])
        m5_rows = client.klines(symbol, "5m", 13)
        m15_rows = client.klines(symbol, "15m", 13)
        if server_time_ms <= 0 or len(m5_rows) < 13 or len(m15_rows) < 13:
            raise ExecutionError(f"{symbol} fresh flow data is incomplete; refusing MARKET entry.")
        m5_age = server_time_ms - int(m5_rows[-2][6])
        m15_age = server_time_ms - int(m15_rows[-2][6])
        if m5_age < 0 or m5_age > 600_000 or m15_age < 0 or m15_age > 1_800_000:
            raise ExecutionError(f"{symbol} fresh flow candles are stale or future-dated; refusing MARKET entry.")
        m5 = analyze_timeframe_flow(m5_rows[:-1], min_delta_ratio=Decimal("0.05"))
        m15 = analyze_timeframe_flow(m15_rows[:-1], min_delta_ratio=Decimal("0.05"))
        signal = combine_order_flow(m5, m15)
    except ExecutionError:
        raise
    except (BinanceAPIError, OSError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise ExecutionError(f"{symbol} fresh M5/M15 flow could not be validated; refusing MARKET entry.") from exc
    if signal is None or signal["direction"] != expected_direction:
        raise ExecutionError(
            f"{symbol} M5/M15 order flow no longer confirms {expected_direction}; refusing MARKET entry."
        )
    return {
        "direction": str(signal["direction"]),
        "score": str(signal["score"]),
        "m5_delta_ratio": str(signal["m5_delta_ratio"]),
        "m15_delta_ratio": str(signal["m15_delta_ratio"]),
    }




def _validate_fresh_transaction_flow(
    client: BinanceDemoReadOnlyClient,
    transaction_delta: TransactionVolumeDelta,
    *,
    symbol: str,
    expected_direction: str,
) -> dict[str, str]:
    """Revalidate the same certified aggTrade source used to create the candidate."""
    try:
        server_time_ms = int(client.server_time()["serverTime"])
        if server_time_ms <= 0:
            raise ExecutionError(f"{symbol} Binance server time is invalid; refusing MARKET entry.")
        analyses = {}
        for interval in ("5m", "15m"):
            bars = transaction_delta.aggregate(symbol, interval, now_ms=server_time_ms, max_bars=12)
            reason = _transaction_bar_rejection_reason(bars, interval, now_ms=server_time_ms)
            if reason:
                raise ExecutionError(
                    f"{symbol} {interval} reconciled transaction bars rejected ({reason}); "
                    "refusing MARKET entry."
                )
            analysis = analyze_transaction_bars(bars, interval)
            if analysis is None:
                raise ExecutionError(
                    f"{symbol} {interval} transaction flow is inconsistent or incomplete; "
                    "refusing MARKET entry."
                )
            analyses[interval] = analysis
        signal = combine_order_flow(analyses["5m"], analyses["15m"])
    except ExecutionError:
        raise
    except Exception as exc:
        raise ExecutionError(
            f"{symbol} reconciled M5/M15 transaction flow could not be validated; "
            "refusing MARKET entry."
        ) from exc
    if signal is None or signal["direction"] != expected_direction:
        raise ExecutionError(
            f"{symbol} reconciled M5/M15 transaction flow no longer confirms "
            f"{expected_direction}; refusing MARKET entry."
        )
    return {
        "direction": str(signal["direction"]),
        "score": str(signal["score"]),
        "m5_delta_ratio": str(signal["m5_delta_ratio"]),
        "m15_delta_ratio": str(signal["m15_delta_ratio"]),
        "signal_source": "RECONCILED_AGGTRADES",
    }

def _symbol_info(exchange_info: dict[str, Any], symbol: str) -> dict[str, Any]:
    for item in exchange_info.get("symbols", []):
        if isinstance(item, dict) and item.get("symbol") == symbol:
            if item.get("status") != "TRADING" or item.get("contractType") != "PERPETUAL":
                break
            return item
    raise ExecutionError(f"{symbol} is not an active perpetual contract.")


def _filters(info: dict[str, Any]) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
    filters = {item.get("filterType"): item for item in info.get("filters", [])}
    market_lot = filters.get("MARKET_LOT_SIZE")
    lot = filters.get("LOT_SIZE")
    price = filters.get("PRICE_FILTER")
    notional = filters.get("MIN_NOTIONAL") or filters.get("NOTIONAL")
    if not isinstance(price, dict):
        raise ExecutionError("Exchange metadata is missing PRICE_FILTER.")

    def valid_lot(candidate: Any) -> tuple[Decimal, Decimal, Decimal] | None:
        if not isinstance(candidate, dict):
            return None
        try:
            step = Decimal(str(candidate["stepSize"]))
            minimum = Decimal(str(candidate["minQty"]))
            maximum = Decimal(str(candidate["maxQty"]))
        except (KeyError, InvalidOperation, TypeError, ValueError):
            return None
        if (
            not step.is_finite() or step <= 0
            or not minimum.is_finite() or minimum <= 0
            or not maximum.is_finite() or maximum <= 0
            or minimum > maximum
        ):
            return None
        return step, minimum, maximum

    # Prefer MARKET_LOT_SIZE only when all sizing bounds are valid.
    # Fall back to LOT_SIZE when Binance publishes unusable MARKET bounds.
    lot_values = valid_lot(market_lot) or valid_lot(lot)
    if lot_values is None:
        raise ExecutionError(
            "Exchange metadata has no valid positive MARKET_LOT_SIZE or LOT_SIZE bounds."
        )
    try:
        tick = Decimal(str(price["tickSize"]))
        min_notional = Decimal(
            str(notional.get("notional", notional.get("minNotional", "0")))
        ) if notional else Decimal(0)
    except (KeyError, InvalidOperation, TypeError, ValueError):
        raise ExecutionError("Exchange PRICE_FILTER or minimum-notional metadata is invalid.") from None
    if not tick.is_finite() or tick <= 0 or not min_notional.is_finite() or min_notional < 0:
        raise ExecutionError("Exchange PRICE_FILTER or minimum-notional metadata is invalid.")
    step, minimum, maximum = lot_values
    return step, minimum, maximum, tick, min_notional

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

def _correct_post_fill_margin(
    client: BinanceDemoReadOnlyClient,
    *,
    symbol: str,
    direction: str,
    quantity_step: Decimal,
    min_quantity: Decimal,
    max_quantity: Decimal,
    min_notional: Decimal,
    target_margin: Decimal,
) -> dict[str, str]:
    """Reduce excess initial margin once, then verify the remaining exchange position."""
    try:
        positions = client.position_risk()
    except (BinanceAPIError, OSError, TypeError, ValueError) as exc:
        raise ExecutionError(
            f"{symbol} post-fill margin could not be read; protective orders remain active."
        ) from exc
    if not isinstance(positions, list):
        raise ExecutionError(f"{symbol} position-risk response is invalid; protective orders remain active.")

    row = next((item for item in positions if item.get("symbol") == symbol), None)
    if row is None:
        raise ExecutionError(f"{symbol} position disappeared during post-fill margin verification.")
    try:
        signed_quantity = Decimal(str(row.get("positionAmt", "0")))
        actual_margin = Decimal(str(row.get("positionInitialMargin")))
    except (InvalidOperation, TypeError, ValueError):
        raise ExecutionError(f"{symbol} post-fill position quantity or initial margin is invalid.") from None
    if (
        not signed_quantity.is_finite() or signed_quantity == 0
        or not actual_margin.is_finite() or actual_margin <= 0
    ):
        raise ExecutionError(f"{symbol} post-fill position quantity or initial margin is invalid.")

    expected_positive = direction == "LONG"
    if (signed_quantity > 0) != expected_positive:
        raise ExecutionError(f"{symbol} post-fill position direction does not match the submitted entry.")
    original_quantity = abs(signed_quantity)
    if actual_margin <= target_margin:
        return {
            "actual_margin_usdt": format(actual_margin, "f"),
            "position_quantity": format(original_quantity, "f"),
            "margin_reduced": "false",
        }

    if quantity_step <= 0 or min_quantity <= 0 or max_quantity <= 0 or target_margin <= 0:
        raise ExecutionError(f"{symbol} exchange quantity filters or target margin are invalid.")
    raw_reduction = original_quantity * (actual_margin - target_margin) / actual_margin
    reduction_quantity = (
        (raw_reduction / quantity_step).to_integral_value(rounding=ROUND_UP) * quantity_step
    )
    if reduction_quantity < min_quantity:
        reduction_quantity = (
            (min_quantity / quantity_step).to_integral_value(rounding=ROUND_UP) * quantity_step
        )
    remaining_quantity = original_quantity - reduction_quantity
    if (
        reduction_quantity < min_quantity or reduction_quantity > max_quantity
        or reduction_quantity >= original_quantity or remaining_quantity < min_quantity
        or reduction_quantity % quantity_step != 0 or remaining_quantity % quantity_step != 0
    ):
        raise ExecutionError(
            f"{symbol} cannot reduce excess margin to {target_margin} USDT "
            "without violating MARKET quantity filters; protective orders remain active."
        )

    try:
        mark_price = _positive_response_decimal(client.mark_price(symbol).get("markPrice"))
    except (BinanceAPIError, OSError, AttributeError, TypeError, ValueError):
        mark_price = None
    if mark_price is None:
        raise ExecutionError(f"{symbol} MARK_PRICE is unavailable for margin-reduction validation.")
    if min_notional > 0 and reduction_quantity * mark_price < min_notional:
        raise ExecutionError(
            f"{symbol} required margin reduction is below the MARKET minimum notional; "
            "protective orders remain active."
        )

    reduction_client_id = f"mrg-{uuid4().hex[:24]}"
    submission_error: Exception | None = None
    try:
        client.close_market_position(
            symbol=symbol,
            side="SELL" if signed_quantity > 0 else "BUY",
            quantity=format(reduction_quantity, "f"),
            client_order_id=reduction_client_id,
        )
    except (BinanceAPIError, OSError) as exc:
        submission_error = exc
        try:
            client.query_order(symbol, client_order_id=reduction_client_id)
        except (BinanceAPIError, OSError, AttributeError, TypeError, ValueError):
            pass

    try:
        updated_positions = client.position_risk()
    except (BinanceAPIError, OSError, TypeError, ValueError) as exc:
        raise ExecutionError(
            f"{symbol} margin-reduction outcome is unverified; protective orders remain active."
        ) from (submission_error or exc)
    if not isinstance(updated_positions, list):
        raise ExecutionError(f"{symbol} updated position-risk response is invalid.")
    updated_row = next((item for item in updated_positions if item.get("symbol") == symbol), None)
    if updated_row is None:
        raise ExecutionError(
            f"{symbol} position disappeared after partial margin reduction; "
            "protective orders remain active for reconciliation."
        )
    try:
        updated_signed_quantity = Decimal(str(updated_row.get("positionAmt", "0")))
        updated_margin = Decimal(str(updated_row.get("positionInitialMargin")))
    except (InvalidOperation, TypeError, ValueError):
        raise ExecutionError(f"{symbol} updated position quantity or margin is invalid.") from None
    if (
        not updated_signed_quantity.is_finite() or updated_signed_quantity == 0
        or (updated_signed_quantity > 0) != expected_positive
        or not updated_margin.is_finite() or updated_margin <= 0
        or abs(updated_signed_quantity) >= original_quantity
    ):
        raise ExecutionError(
            f"{symbol} partial margin reduction was not exchange-confirmed; protective orders remain active."
        )
    if updated_margin > target_margin:
        raise ExecutionError(
            f"{symbol} actual initial margin remains {updated_margin} USDT after reduction "
            f"(target {target_margin} USDT); protective orders remain active."
        )
    return {
        "actual_margin_usdt": format(updated_margin, "f"),
        "position_quantity": format(abs(updated_signed_quantity), "f"),
        "margin_reduced": "true",
    }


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


def _query_algo_by_client_id(
    client: BinanceDemoReadOnlyClient, *, symbol: str, client_algo_id: str,
) -> dict[str, Any]:
    """Resolve an Algo Order by exact ID, with an open-order-list fallback."""
    try:
        return client.query_algo_order(symbol, client_algo_id=client_algo_id)
    except BinanceAPIError as exc:
        if "Binance code -2013" not in str(exc):
            raise
        # A just-accepted conditional order may not yet be visible to the
        # single-order endpoint. Search only for the exact clientAlgoId.
        matches = [
            order for order in client.open_algo_orders(symbol)
            if order.get("clientAlgoId") == client_algo_id
        ]
        if len(matches) > 1:
            raise ExecutionError(
                f"{symbol} multiple Algo Orders share clientAlgoId {client_algo_id}."
            ) from exc
        if matches:
            return matches[0]
        raise


def _submit_protective_order(
    client: BinanceDemoReadOnlyClient, *, symbol: str, side: str,
    order_type: str, trigger_price: str, client_algo_id: str,
) -> dict[str, Any]:
    """Submit once; reconcile an ambiguous POST by its stable client Algo ID."""
    try:
        response = client.place_algo_order(
            symbol=symbol, side=side, order_type=order_type,
            trigger_price=trigger_price, client_algo_id=client_algo_id,
        )
    except BinanceAPIError as submit_error:
        # A documented HTTP 4xx response is a definitive rejection; preserve its
        # diagnostic. Transport errors and server-side failures are ambiguous.
        if re.search(r"HTTP 4\d{2}", str(submit_error)):
            raise
        # Never repeat the POST: query the exact clientAlgoId instead.
        try:
            response = _query_algo_by_client_id(
                client, symbol=symbol, client_algo_id=client_algo_id
            )
        except (BinanceAPIError, OSError, AttributeError, TypeError, ValueError) as query_error:
            raise ExecutionError(
                f"{symbol} {order_type} submission outcome is unknown and "
                "clientAlgoId reconciliation failed; immediate exchange review required."
            ) from query_error
        if response.get("clientAlgoId") not in (None, client_algo_id):
            raise ExecutionError(
                f"{symbol} {order_type} reconciliation returned a different clientAlgoId."
            ) from submit_error
    if (
        response.get("algoStatus") != "NEW"
        or response.get("algoId") is None
        or response.get("clientAlgoId", client_algo_id) != client_algo_id
    ):
        raise ExecutionError(
            f"{symbol} {order_type} was not exchange-confirmed active by clientAlgoId."
        )
    return response


def _cancel_and_verify_protective_order(
    client: BinanceDemoReadOnlyClient, *, symbol: str, client_algo_id: str,
) -> None:
    """Cancel only the exact order created by this execution and verify terminal state."""
    try:
        current = _query_algo_by_client_id(
            client, symbol=symbol, client_algo_id=client_algo_id
        )
    except BinanceAPIError as exc:
        # Binance -2013 means this exact order does not exist; other failures
        # are inconclusive and must not be treated as successful cleanup.
        if "Binance code -2013" in str(exc):
            return
        raise
    if current.get("clientAlgoId") not in (None, client_algo_id):
        raise ExecutionError(f"{symbol} Algo Order identity mismatch during cleanup.")
    status = str(current.get("algoStatus", "")).upper()
    if status == "NEW":
        algo_id = current.get("algoId")
        if isinstance(algo_id, bool) or not isinstance(algo_id, int):
            raise ExecutionError(f"{symbol} active protective order has no valid algoId.")
        client.cancel_algo_order(symbol=symbol, algo_id=algo_id)
        try:
            current = _query_algo_by_client_id(
                client, symbol=symbol, client_algo_id=client_algo_id
            )
        except BinanceAPIError as exc:
            if "Binance code -2013" in str(exc):
                return
            raise
        if current.get("clientAlgoId") not in (None, client_algo_id):
            raise ExecutionError(f"{symbol} Algo Order identity mismatch after cancellation.")
        status = str(current.get("algoStatus", "")).upper()
    if status not in {"CANCELED", "FINISHED", "EXPIRED", "REJECTED"}:
        raise ExecutionError(
            f"{symbol} protective order cleanup is unverified (algoStatus={status or 'UNKNOWN'})."
        )


def execute_candidate(
    client: BinanceDemoReadOnlyClient,
    candidate: dict[str, Any],
    *,
    transaction_delta: TransactionVolumeDelta | None = None,
) -> dict[str, Any]:
    """Execute one aligned flow candidate with fixed margin and post-fill brackets.

    SL distance uses the selected contract's own completed M5/M15 candle ranges,
    while bracket prices are anchored to its actual average fill.
    """
    symbol = candidate.get("symbol")
    direction = candidate.get("direction")
    if not isinstance(symbol, str) or direction not in {"LONG", "SHORT"}:
        raise ValueError("candidate must contain a valid symbol and LONG/SHORT direction.")

    audit = OrderAuditJournal()
    correlation_id = f"exec-{uuid4().hex}"
    _audit_event(
        audit, correlation_id=correlation_id, symbol=symbol,
        event_type="CANDIDATE_RECEIVED",
        details={"direction": direction},
    )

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

    # Validate exchange filters and calculate sizing before changing symbol leverage.
    # Invalid metadata must never cause an account configuration mutation.
    market_price = _positive_response_decimal(client.ticker_price(symbol).get("price"))
    if market_price is None:
        raise ExecutionError(f"{symbol} MARKET reference price is missing or invalid.")
    sizing = calculate_order_size(
        reference_price=market_price,
        current_leverage=Decimal(TARGET_LEVERAGE),
        quantity_step=step,
        min_quantity=min_qty,
        max_quantity=max_qty,
        min_notional=min_notional if min_notional > 0 else None,
    )

    leverage_response = client.set_leverage(symbol=symbol, leverage=TARGET_LEVERAGE)
    try:
        leverage = Decimal(str(leverage_response["leverage"]))
    except (KeyError, InvalidOperation, TypeError, ValueError):
        raise ExecutionError(f"Binance did not confirm {TARGET_LEVERAGE}x leverage for {symbol}.") from None
    if not leverage.is_finite() or leverage != Decimal(TARGET_LEVERAGE):
        raise ExecutionError(f"Binance did not confirm {TARGET_LEVERAGE}x leverage for {symbol}.")

    # Re-read global position state immediately before sending the MARKET order.
    latest_account = client.account()
    latest_positions = latest_account.get("positions")
    if not isinstance(latest_positions, list):
        raise ExecutionError("Latest account response is missing positions.")
    available_balance = _positive_response_decimal(latest_account.get("availableBalance"))
    if available_balance is None or available_balance < sizing["margin"]:
        raise ExecutionError(
            f"{symbol} availableBalance is missing, invalid, or below the required "
            f"{sizing['margin']} USDT margin; refusing MARKET submission."
        )
    if count_open_positions(latest_positions) >= MAX_OPEN_POSITIONS:
        return {"symbol": symbol, "status": "SKIPPED", "reason": "global position cap reached before submit"}
    if _position_for_symbol(latest_positions, symbol):
        return {"symbol": symbol, "status": "SKIPPED", "reason": "position opened on symbol before submit"}

    # Recheck pending regular and conditional orders at the final entry boundary.
    # A stale first read must never allow a second entry on the same symbol.
    if any(row.get("symbol") == symbol for row in client.open_orders()):
        return {"symbol": symbol, "status": "SKIPPED", "reason": "open regular order appeared before submit"}
    if client.open_algo_orders(symbol):
        return {"symbol": symbol, "status": "SKIPPED", "reason": "open conditional order appeared before submit"}

    # Revalidate the original strategy on fresh exchange data at the
    # final entry boundary. A previously valid scan signal may have expired.
    try:
        if candidate.get("signal_source") == "RECONCILED_AGGTRADES":
            if transaction_delta is None:
                raise ExecutionError(
                    f"{symbol} candidate requires its reconciled transaction store; "
                    "refusing fallback to kline-derived flow."
                )
            validated_flow = _validate_fresh_transaction_flow(
                client, transaction_delta, symbol=symbol, expected_direction=direction
            )
        else:
            validated_flow = _validate_fresh_order_flow(
                client, symbol=symbol, expected_direction=direction
            )
    except ExecutionError as exc:
        _audit_event(
            audit, correlation_id=correlation_id, symbol=symbol,
            event_type="SIGNAL_REVALIDATION_FAILED",
            details={"reason": str(exc)},
        )
        raise
    _audit_event(
        audit, correlation_id=correlation_id, symbol=symbol,
        event_type="SIGNAL_REVALIDATION_PASSED",
        details=validated_flow,
    )

    order_side = "BUY" if direction == "LONG" else "SELL"
    client_order_id = f"flow-{uuid4().hex[:24]}"
    _audit_event(
        audit, correlation_id=correlation_id, symbol=symbol,
        event_type="MARKET_SUBMISSION_INTENT",
        details={
            "side": order_side,
            "quantity": format(sizing["quantity"], "f"),
            "client_order_id": client_order_id,
            "leverage": str(leverage),
            "target_margin_usdt": str(sizing["margin"]),
        },
        required=True,
    )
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

    _audit_event(
        audit, correlation_id=correlation_id, symbol=symbol,
        event_type="ENTRY_FILL_CONFIRMED",
        details={
            "order_id": entry.get("orderId"),
            "order_status": order_status,
            "executed_quantity": str(executed_quantity),
            "average_fill_price": str(fill_price),
        },
    )

    sl_order: dict[str, Any] | None = None
    tp_order: dict[str, Any] | None = None
    try:
        commission = client.commission_rate(symbol)
        fee = Decimal(str(commission["takerCommissionRate"]))
        m5 = client.klines(symbol, "5m", 13)[:-1]
        m15 = client.klines(symbol, "15m", 13)[:-1]
        m5_ranges = [
            (Decimal(str(row[2])), Decimal(str(row[3])))
            for row in m5[-12:]
        ]
        m15_ranges = [
            (Decimal(str(row[2])), Decimal(str(row[3])))
            for row in m15[-12:]
        ]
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
        sl_client_id = f"sl-{uuid4().hex}"
        sl_order = _submit_protective_order(
            client, symbol=symbol, side=protective_side,
            order_type="STOP_MARKET",
            trigger_price=format(bracket["stop_loss"], "f"),
            client_algo_id=sl_client_id,
        )
        _audit_event(
            audit, correlation_id=correlation_id, symbol=symbol,
            event_type="STOP_LOSS_CONFIRMED",
            details={"algo_id": sl_order.get("algoId"), "trigger_price": str(bracket["stop_loss"])},
        )
        _validate_trigger_against_mark(
            client, symbol=symbol, direction=direction,
            order_type="TAKE_PROFIT_MARKET", trigger_price=bracket["take_profit"],
        )
        tp_client_id = f"tp-{uuid4().hex}"
        tp_order = _submit_protective_order(
            client, symbol=symbol, side=protective_side,
            order_type="TAKE_PROFIT_MARKET",
            trigger_price=format(bracket["take_profit"], "f"),
            client_algo_id=tp_client_id,
        )
        _audit_event(
            audit, correlation_id=correlation_id, symbol=symbol,
            event_type="TAKE_PROFIT_CONFIRMED",
            details={"algo_id": tp_order.get("algoId"), "trigger_price": str(bracket["take_profit"])},
        )

        # Keep the runtime trailing manager's durable state aligned with the
        # exchange-confirmed initial STOP_MARKET before reporting success.
        from eabinance.position_manager import PositionStateStore

        PositionStateStore().save(
            symbol=symbol, direction=direction, entry_price=fill_price,
            best_price=fill_price, stop_algo_id=int(sl_order["algoId"]),
            stop_price=bracket["stop_loss"],
        )
        _audit_event(
            audit, correlation_id=correlation_id, symbol=symbol,
            event_type="PROTECTIVE_STATE_PERSISTED",
            details={"stop_algo_id": sl_order.get("algoId"), "take_profit_algo_id": tp_order.get("algoId")},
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
        for client_algo_id in (
            locals().get("sl_client_id"), locals().get("tp_client_id")
        ):
            if client_algo_id is None:
                continue
            try:
                _cancel_and_verify_protective_order(
                    client, symbol=symbol, client_algo_id=client_algo_id
                )
            except (BinanceAPIError, OSError, ExecutionError, TypeError, ValueError, KeyError) as cancel_exc:
                cleanup_errors.append(type(cancel_exc).__name__)

        # Preserve sanitized Binance API diagnostics so a Demo rejection can be
        # fixed from evidence. BinanceAPIError exposes only HTTP status, code and
        # the documented message; never include request parameters or response body.
        if isinstance(exc, (BinanceAPIError, ExecutionError)):
            cause_detail = str(exc)
        else:
            cause_detail = f"cause_type={type(exc).__name__}"
        cleanup_detail = (
            f"protective-order cleanup errors={cleanup_errors}; "
            "manual exchange reconciliation is required. "
            if cleanup_errors else "protective-order cleanup verified. "
        )
        raise ExecutionError(
            f"{symbol} post-fill protection failed; emergency close was submitted "
            "and exchange-confirmed flat. "
            f"{cleanup_detail}protection_failure={cause_detail}"
        ) from exc

    _audit_event(
        audit, correlation_id=correlation_id, symbol=symbol,
        event_type="BRACKET_SETUP_COMPLETED",
        details={"stop_algo_id": sl_order.get("algoId"), "take_profit_algo_id": tp_order.get("algoId")},
    )
    margin_verification = _correct_post_fill_margin(
        client,
        symbol=symbol,
        direction=direction,
        quantity_step=step,
        min_quantity=min_qty,
        max_quantity=max_qty,
        min_notional=min_notional,
        target_margin=sizing["margin"],
    )
    _audit_event(
        audit, correlation_id=correlation_id, symbol=symbol,
        event_type="POST_FILL_MARGIN_VERIFIED",
        details={
            "actual_margin_usdt": margin_verification["actual_margin_usdt"],
            "position_quantity": margin_verification["position_quantity"],
            "margin_reduced": margin_verification["margin_reduced"],
        },
    )
    _audit_event(
        audit, correlation_id=correlation_id, symbol=symbol,
        event_type="EXECUTION_COMPLETED",
        details={"status": order_status, "net_reward_risk": str(bracket["net_reward_risk"])},
    )
    return {
        "symbol": symbol,
        "direction": direction,
        "validated_flow_score": validated_flow["score"],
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
        "actual_margin_usdt": margin_verification["actual_margin_usdt"],
        "post_fill_position_quantity": margin_verification["position_quantity"],
        "margin_reduced": margin_verification["margin_reduced"],
        "estimated_notional_usdt": str(sizing["estimated_notional"]),
        "stop_loss": str(bracket["stop_loss"]),
        "take_profit": str(bracket["take_profit"]),
        "net_reward_risk": str(bracket["net_reward_risk"]),
        "stop_algo_id": sl_order.get("algoId"),
        "take_profit_algo_id": tp_order.get("algoId"),
        "risk_reference_symbol": symbol,
        "audit_correlation_id": correlation_id,
    }


def execute_candidates(
    client: BinanceDemoReadOnlyClient,
    candidates: list[dict[str, Any]],
    *,
    transaction_delta: TransactionVolumeDelta | None = None,
) -> list[dict[str, Any]]:
    """Fill available slots sequentially, rechecking the account before every entry."""
    if not isinstance(candidates, list):
        raise TypeError("candidates must be a list.")

    results: list[dict[str, Any]] = []
    seen_symbols: set[str] = set()
    for candidate in candidates:
        symbol = candidate.get("symbol") if isinstance(candidate, dict) else None
        if isinstance(symbol, str):
            if symbol in seen_symbols:
                results.append({
                    "symbol": symbol,
                    "status": "SKIPPED",
                    "reason": "duplicate candidate in the same scan",
                })
                continue
            seen_symbols.add(symbol)

        account = client.account()
        positions = account.get("positions")
        if not isinstance(positions, list):
            raise ExecutionError("Account response is missing positions during candidate allocation.")
        if count_open_positions(positions) >= MAX_OPEN_POSITIONS:
            break
        results.append(execute_candidate(client, candidate, transaction_delta=transaction_delta))
    return results
