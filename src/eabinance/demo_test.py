"""One-shot, guarded integration test against Binance USD-M Futures Demo."""

from __future__ import annotations

import json
import os
import re
import sys
from decimal import Decimal
from typing import Any

import requests

from eabinance.aggtrade_stream import AggregateTradeStream
from eabinance.capacity import MAX_OPEN_POSITIONS, count_open_positions
from eabinance.client import BinanceAPIError, BinanceDemoReadOnlyClient, api_bool
from eabinance.config import Settings
from eabinance.executor import ExecutionError, execute_candidates
from eabinance.position_manager import PositionManager
from eabinance.scanner import eligible_usdm_symbols, scan_market
from eabinance.transaction_delta import TransactionVolumeDelta
from eabinance.transaction_reconcile import AggregateTradeReconciler, ReconciliationError


def _active_positions(positions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        row for row in positions
        if Decimal(str(row.get("positionAmt", "0"))) != 0
    ]


def _algo_order_type(order: dict[str, Any]) -> str:
    """Return the explicit conditional order type without widening its semantics.

    Binance documents closePosition (close-all) for STOP_MARKET and
    TAKE_PROFIT_MARKET. STOP and TAKE_PROFIT are distinct conditional limit
    order types and must not be treated as equivalent protective market orders.
    """
    raw_type = order.get("orderType") or order.get("type") or ""
    return str(raw_type).strip().upper()


def _algo_status(order: dict[str, Any]) -> str:
    return str(order.get("algoStatus") or order.get("status") or "").strip().upper()


def _validate_position_protection(
    positions: list[dict[str, Any]], algo_orders: list[dict[str, Any]],
) -> None:
    """Fail closed unless every open position has correctly sided close-all SL and TP."""
    active = _active_positions(positions)
    by_symbol = {
        str(row.get("symbol", "")).strip().upper(): row
        for row in active
    }
    allowed_types = {"STOP_MARKET", "TAKE_PROFIT_MARKET"}

    for order in algo_orders:
        symbol = str(order.get("symbol", "")).strip().upper()
        position = by_symbol.get(symbol)
        if position is None:
            raise ExecutionError(
                f"Unassociated Algo Order for {symbol or 'unknown symbol'} blocks Demo execution."
            )
        amount = Decimal(str(position.get("positionAmt", "0")))
        closing_side = "SELL" if amount > 0 else "BUY"
        algo_type = str(order.get("algoType") or "CONDITIONAL").strip().upper()
        if (
            algo_type != "CONDITIONAL"
            or _algo_order_type(order) not in allowed_types
            or str(order.get("side", "")).strip().upper() != closing_side
            or _algo_status(order) != "NEW"
            or not api_bool(order.get("closePosition"))
        ):
            raise ExecutionError(
                f"{symbol} has an unrecognized or incorrectly sided Algo Order "
                f"(algoType={algo_type or 'missing'}, "
                f"orderType={order.get('orderType') or order.get('type') or 'missing'}, "
                f"status={_algo_status(order) or 'missing'}, "
                f"closePosition={order.get('closePosition')!r}); "
                "existing protection will not be modified."
            )

    for position in active:
        symbol = str(position.get("symbol", "")).strip().upper()
        amount = Decimal(str(position.get("positionAmt", "0")))
        closing_side = "SELL" if amount > 0 else "BUY"
        matching = [
            order for order in algo_orders
            if str(order.get("symbol", "")).strip().upper() == symbol
            and str(order.get("side", "")).strip().upper() == closing_side
            and _algo_status(order) == "NEW"
            and api_bool(order.get("closePosition"))
            and str(order.get("algoType") or "CONDITIONAL").strip().upper() == "CONDITIONAL"
        ]
        types = {_algo_order_type(order) for order in matching}
        missing = allowed_types - types
        if missing:
            raise ExecutionError(
                f"{symbol} existing position lacks protective Algo Orders: "
                f"{sorted(missing)}. No new order will be submitted."
            )


def run_demo_test(
    client: Any,
    max_orders: int = 1,
    *,
    symbol: str | None = None,
    direction: str | None = None,
    transaction_delta: TransactionVolumeDelta | None = None,
    read_only: bool = False,
) -> dict[str, Any]:
    """Open at most max_orders Demo positions, optionally for one explicit candidate."""
    if isinstance(max_orders, bool) or not isinstance(max_orders, int):
        raise TypeError("max_orders must be an integer.")
    if not 1 <= max_orders <= MAX_OPEN_POSITIONS:
        raise ValueError(f"max_orders must be between 1 and {MAX_OPEN_POSITIONS}.")
    if (symbol is None) != (direction is None):
        raise ValueError("symbol and direction must be supplied together.")
    if symbol is not None:
        if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9]{5,30}", symbol):
            raise ValueError("symbol must be an uppercase Binance symbol.")
        if direction not in {"LONG", "SHORT"}:
            raise ValueError("direction must be LONG or SHORT.")
        if max_orders != 1:
            raise ValueError("an explicit symbol/direction test requires max_orders=1.")
    target_symbol = symbol
    target_direction = direction
    print("[1/4] Checking Demo account mode and trading permission...", flush=True)
    if client.position_mode().get("dualSidePosition") is not False:
        raise ExecutionError("Test requires ONE-WAY position mode.")
    if client.multi_assets_mode().get("multiAssetsMargin") is not False:
        raise ExecutionError("Test requires Multi-Assets Mode OFF.")
    if client.account_config().get("canTrade") is not True:
        raise ExecutionError("Demo account trading permission is not enabled.")

    account = client.account()
    positions = account.get("positions")
    if not isinstance(positions, list):
        raise ExecutionError("Account response is missing positions.")
    open_position_count = count_open_positions(positions)
    if open_position_count > MAX_OPEN_POSITIONS:
        raise ExecutionError(
            f"Account already has {open_position_count} positions, above the "
            f"configured cap of {MAX_OPEN_POSITIONS}."
        )
    if read_only:
        existing_algos = []
    else:
        regular_orders = client.open_orders()
        if not isinstance(regular_orders, list):
            raise ExecutionError("Open regular-order response is invalid.")
        if regular_orders:
            raise ExecutionError(
                "Open regular orders must be reconciled before the Demo capacity test."
            )
        existing_algos = client.open_algo_orders()
        if not isinstance(existing_algos, list):
            raise ExecutionError("Open Algo Order response is invalid.")
    if symbol is not None:
        occupied_symbols = {
            str(row.get("symbol")) for row in _active_positions(positions)
        }
        algo_symbols = {str(order.get("symbol")) for order in existing_algos}
        if symbol in occupied_symbols or symbol in algo_symbols:
            raise ExecutionError(
                f"{symbol} already has a position or open Algo Order; refusing targeted entry."
            )
    if not read_only:
        _validate_position_protection(positions, existing_algos)

    available_slots = MAX_OPEN_POSITIONS - open_position_count
    order_budget = min(max_orders, available_slots)
    if order_budget == 0:
        raise ExecutionError("No free position slots remain; no MARKET order will be submitted.")

    symbols_scanned: int | None = None
    scan_diagnostics: dict[str, Any] | None = None
    if symbol is not None:
        occupied_symbols = {
            str(row.get("symbol")) for row in _active_positions(positions)
        }
        algo_symbols = {str(order.get("symbol")) for order in existing_algos}
        if symbol in occupied_symbols or symbol in algo_symbols:
            raise ExecutionError(
                f"{symbol} already has a position or open Algo Order; refusing targeted entry."
            )
        candidates = [{"symbol": symbol, "direction": direction}]
        if transaction_delta is not None:
            candidates[0]["signal_source"] = "RECONCILED_AGGTRADES"
        print(
            f"[2/4] Existing positions and protections verified. "
            f"Validating explicit {symbol} {direction} candidate...",
            flush=True,
        )
    else:
        print(
            f"[2/4] Existing positions and their protective orders verified. "
            f"Scanning all eligible symbols for up to {order_budget} free slots...",
            flush=True,
        )
        report = (
            scan_market(client, transaction_delta=transaction_delta)
            if transaction_delta is not None else scan_market(client)
        )
        candidates = report.get("selected_candidates")
        if not isinstance(candidates, list):
            raise ExecutionError("Market scan did not return a valid selected candidate list.")
        symbols_scanned = report.get("symbols_scanned")
        scan_diagnostics = {
            "signals_found": report.get("signals_found", 0),
            "signals_rejected_or_unaligned": report.get("signals_rejected_or_unaligned", 0),
            "transaction_data_rejected_count": len(report.get("transaction_data_rejected", [])),
            "transaction_data_rejected_sample": report.get("transaction_data_rejected", [])[:20],
            "transaction_data_rejection_reasons": report.get(
                "transaction_data_rejection_reasons", {}
            ),
            "signal_source": report.get("signal_source"),
        }
    if read_only:
        return {
            "environment": "BINANCE USD-M FUTURES DEMO",
            "status": "READ_ONLY_DIAGNOSTIC",
            "order_submitted": False,
            "symbols_scanned": symbols_scanned,
            "open_position_count": open_position_count,
            "max_open_positions": MAX_OPEN_POSITIONS,
            "remaining_position_slots": available_slots,
            "scan_diagnostics": scan_diagnostics,
            "candidate_count": len(candidates),
        }

    occupied_symbols = {
        str(row.get("symbol")) for row in _active_positions(positions)
    }
    algo_symbols = {str(order.get("symbol")) for order in existing_algos}
    seen_symbols: set[str] = set()
    eligible_candidates: list[dict[str, Any]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        candidate_symbol = candidate.get("symbol")
        if not isinstance(candidate_symbol, str) or not candidate_symbol:
            continue
        if (
            candidate_symbol in occupied_symbols
            or candidate_symbol in algo_symbols
            or candidate_symbol in seen_symbols
        ):
            continue
        seen_symbols.add(candidate_symbol)
        eligible_candidates.append(candidate)
        if len(eligible_candidates) >= order_budget:
            break
    candidates = eligible_candidates
    print(
        f"[3/4] Candidate selection complete: {len(candidates)} candidate slots selected.",
        flush=True,
    )
    if not candidates:
        return {
            "environment": "BINANCE USD-M FUTURES DEMO",
            "status": "NO_SIGNAL",
            "order_submitted": False,
            "symbols_scanned": symbols_scanned,
            "open_position_count": open_position_count,
            "max_open_positions": MAX_OPEN_POSITIONS,
            "remaining_position_slots": available_slots,
            "max_orders_requested": max_orders,
            "scan_diagnostics": scan_diagnostics,
        }

    print(
        f"[4/4] Executing up to {len(candidates)} Demo MARKET orders sequentially; "
        "rechecking account capacity before every order...",
        flush=True,
    )
    if transaction_delta is None:
        executions = execute_candidates(client, candidates)
    else:
        executions = execute_candidates(
            client, candidates, transaction_delta=transaction_delta
        )

    # Reconcile all fills together. This runs only after the executor has
    # attached and persisted each position's initial protective stop.
    risk_rows = client.position_risk()
    if not isinstance(risk_rows, list):
        raise ExecutionError("Position-risk response is invalid after execution.")
    active_positions = _active_positions(risk_rows)
    if len(active_positions) > MAX_OPEN_POSITIONS:
        raise ExecutionError(
            f"Account reports {len(active_positions)} open positions, above the "
            f"configured cap of {MAX_OPEN_POSITIONS}."
        )

    _validate_position_protection(risk_rows, client.open_algo_orders())
    filled_symbols = {
        str(item["symbol"])
        for item in executions
        if item.get("status") in {
            "FILLED_AND_PROTECTED",
            "PARTIALLY_FILLED_AND_PROTECTED",
        }
        and item.get("symbol")
    }
    # The trailing manager is explicitly scoped to positions opened by this run.
    # Pre-existing positions and their Algo Orders are never inspected for mutation.
    trailing = (
        PositionManager().monitor(client, symbols=filled_symbols)
        if filled_symbols else []
    )

    final_risk_rows = client.position_risk()
    if not isinstance(final_risk_rows, list):
        raise ExecutionError("Final position-risk response is invalid.")
    active_positions = _active_positions(final_risk_rows)
    if len(active_positions) > MAX_OPEN_POSITIONS:
        raise ExecutionError("Final account position count exceeds the configured cap.")
    final_algos = client.open_algo_orders()
    _validate_position_protection(final_risk_rows, final_algos)
    verified: list[dict[str, Any]] = []
    for position in active_positions:
        symbol = str(position["symbol"])
        amount = Decimal(str(position.get("positionAmt", "0")))
        side = "SELL" if amount > 0 else "BUY"
        matching = [
            order for order in final_algos
            if order.get("symbol") == symbol
            and str(order.get("side", "")).upper() == side
            and order.get("algoStatus", "NEW") == "NEW"
            and api_bool(order.get("closePosition"))
        ]
        verified.append({
            "symbol": symbol,
            "positionAmt": str(position.get("positionAmt")),
            "protective_orders": sorted({
                str(order.get("orderType", order.get("type", ""))).upper()
                for order in matching
            }),
        })

    filled = [
        item for item in executions
        if item.get("status") in {
            "FILLED_AND_PROTECTED",
            "PARTIALLY_FILLED_AND_PROTECTED",
        }
    ]
    return {
        "environment": "BINANCE USD-M FUTURES DEMO",
        "status": "DEMO_POSITIONS_FILLED_AND_PROTECTED" if filled else "NO_ORDER_EXECUTED",
        "order_submitted": bool(filled),
        "symbols_scanned": symbols_scanned,
        "requested_candidate": (
            {"symbol": target_symbol, "direction": target_direction}
            if target_symbol is not None else None
        ),
        "max_open_positions": MAX_OPEN_POSITIONS,
        "max_orders_requested": max_orders,
        "execution_results": executions,
        "position_manager_check": trailing,
        "verified_open_positions": verified,
        "open_position_count": len(active_positions),
        "remaining_position_slots": max(0, MAX_OPEN_POSITIONS - len(active_positions)),
        "scan_diagnostics": scan_diagnostics,
    }


def main() -> int:
    try:
        print("Starting guarded Binance USD-M Futures DEMO capacity test.", flush=True)
        settings = Settings.from_env()
        read_only = os.environ.get("DEMO_READ_ONLY_DIAGNOSTIC", "").strip().lower() == "true"
        if read_only:
            if settings.demo_order_execution_enabled:
                raise ValueError(
                    "Read-only diagnostic requires DEMO_ORDER_EXECUTION_ENABLED=false."
                )
        elif not settings.demo_order_execution_enabled:
            raise ValueError(
                "Set DEMO_ORDER_EXECUTION_ENABLED=true locally to explicitly run "
                "this Demo capacity test, or use DEMO_READ_ONLY_DIAGNOSTIC=true "
                "with order execution disabled for diagnostics."
            )
        raw_max_orders = os.environ.get("DEMO_MAX_ORDERS", "1")
        try:
            max_orders = int(raw_max_orders)
        except ValueError as exc:
            raise ValueError("DEMO_MAX_ORDERS must be an integer from 1 to 3.") from exc
        if not 1 <= max_orders <= MAX_OPEN_POSITIONS:
            raise ValueError(f"DEMO_MAX_ORDERS must be between 1 and {MAX_OPEN_POSITIONS}.")
        client = BinanceDemoReadOnlyClient(settings)
        symbol = os.environ.get("DEMO_TEST_SYMBOL")
        direction = os.environ.get("DEMO_TEST_DIRECTION")
        if (symbol is None) != (direction is None):
            raise ValueError("Set both DEMO_TEST_SYMBOL and DEMO_TEST_DIRECTION, or neither.")
        if symbol is not None:
            symbol = symbol.strip().upper()
            direction = direction.strip().upper()
        transaction_store = None
        market_stream = None
        if symbol is None:
            transaction_store = TransactionVolumeDelta(
                os.getenv("TRANSACTION_DELTA_DB", ".runtime/transaction-volume-delta.sqlite3")
            )
            stream_symbols = eligible_usdm_symbols(client.exchange_info())
            market_stream = AggregateTradeStream(stream_symbols, transaction_store)
            try:
                # Bootstrap/reconcile REST history before starting the live
                # WebSocket writer. Otherwise newer stream rows can race the
                # bootstrap cursor and make a valid REST snapshot appear
                # discontinuous in the shared SQLite store.
                reconciler = AggregateTradeReconciler(client, transaction_store)
                through_ms = int(client.server_time()["serverTime"])
                reconciliation_batch = transaction_store.next_reconciliation_batch(
                    stream_symbols, batch_size=100
                )
                reconciliation_succeeded = 0
                reconciliation_failed: list[dict[str, str]] = []
                for reconcile_symbol in reconciliation_batch:
                    try:
                        outcome = reconciler.reconcile(reconcile_symbol, through_ms=through_ms)
                        if outcome.get("reconciled") is True:
                            reconciliation_succeeded += 1
                        else:
                            reconciliation_failed.append({
                                "symbol": reconcile_symbol,
                                "reason": "not_certified",
                            })
                    except (BinanceAPIError, ReconciliationError, ValueError, TypeError, OSError) as exc:
                        reconciliation_failed.append({
                            "symbol": reconcile_symbol,
                            "reason": type(exc).__name__,
                            "detail": str(exc)[:200],
                        })
                market_stream.start()
                result = run_demo_test(
                    client,
                    max_orders=max_orders,
                    transaction_delta=transaction_store,
                    read_only=read_only,
                )
                certified_symbols = sum(
                    1 for item in stream_symbols
                    if (
                        (bounds := transaction_store.reconciliation_bounds(item))
                        and bounds["reconciled_through_ms"] > 0
                        and bounds["unresolved_gaps"] == 0
                    )
                )
                result["reconciliation"] = {
                    "eligible_symbols": len(stream_symbols),
                    "certified_symbols_total": certified_symbols,
                    "batch_size": len(reconciliation_batch),
                    "batch_symbols": reconciliation_batch,
                    "reconciled": reconciliation_succeeded,
                    "not_reconciled": len(reconciliation_failed),
                    "failures": reconciliation_failed[:20],
                    "all_symbols_reconciled_this_run": len(reconciliation_batch) == len(stream_symbols)
                    and not reconciliation_failed,
                }
                result["aggregate_trade_stream"] = market_stream.status()
                print(json.dumps(result, indent=2), flush=True)
                return 0
            finally:
                market_stream.stop()
        result = run_demo_test(
            client,
            max_orders=max_orders,
            symbol=symbol,
            direction=direction,
            read_only=read_only,
        )
        print(json.dumps(result, indent=2), flush=True)
        return 0
    except (ValueError, BinanceAPIError, ExecutionError, requests.RequestException, OSError) as exc:
        print(f"Demo capacity test failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
