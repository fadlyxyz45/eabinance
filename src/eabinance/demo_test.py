"""One-shot, guarded integration test against Binance USD-M Futures Demo."""

from __future__ import annotations

import json
import os
import sys
from decimal import Decimal
from typing import Any

import requests

from eabinance.capacity import MAX_OPEN_POSITIONS, count_open_positions
from eabinance.client import BinanceAPIError, BinanceDemoReadOnlyClient, api_bool
from eabinance.config import Settings
from eabinance.executor import ExecutionError, execute_candidates
from eabinance.position_manager import PositionManager
from eabinance.scanner import scan_market


def run_demo_test(client: Any, max_orders: int = MAX_OPEN_POSITIONS) -> dict[str, Any]:
    """Open at most max_orders positions on a clean Demo account."""
    if isinstance(max_orders, bool) or not isinstance(max_orders, int):
        raise ValueError("max_orders must be an integer.")
    if not 1 <= max_orders <= MAX_OPEN_POSITIONS:
        raise ValueError(f"max_orders must be between 1 and {MAX_OPEN_POSITIONS}.")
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
    if count_open_positions(positions) != 0:
        raise ExecutionError("Maximum-capacity test requires zero existing open positions.")
    if client.open_orders():
        raise ExecutionError("Maximum-capacity test requires zero existing regular orders.")
    if client.open_algo_orders():
        raise ExecutionError("Maximum-capacity test requires zero existing Algo Orders.")

    print(
        f"[2/4] Account is clean. Scanning all eligible symbols for up to "
        f"{max_orders} M5/M15 candidates...",
        flush=True,
    )
    report = scan_market(client)
    candidates = report.get("selected_candidates")
    if not isinstance(candidates, list):
        raise ExecutionError("Market scan did not return a valid selected candidate list.")
    candidates = candidates[:max_orders]
    print(
        f"[3/4] Scan finished: {report.get('symbols_scanned', 0)} symbols; "
        f"{len(candidates)} candidate slots selected.",
        flush=True,
    )
    if not candidates:
        return {
            "environment": "BINANCE USD-M FUTURES DEMO",
            "status": "NO_SIGNAL",
            "order_submitted": False,
            "symbols_scanned": report.get("symbols_scanned"),
            "open_position_count": 0,
            "max_open_positions": MAX_OPEN_POSITIONS,
            "max_orders_requested": max_orders,
        }

    print(
        f"[4/4] Executing up to {len(candidates)} Demo MARKET orders sequentially; "
        "rechecking account capacity before every order...",
        flush=True,
    )
    executions = execute_candidates(client, candidates)

    # Reconcile all fills together. This runs only after the executor has
    # attached and persisted each position's initial protective stop.
    active_positions = [
        row for row in client.position_risk()
        if Decimal(str(row.get("positionAmt", "0"))) != 0
    ]
    if len(active_positions) > MAX_OPEN_POSITIONS:
        raise ExecutionError(
            f"Account reports {len(active_positions)} open positions, above the "
            f"configured cap of {MAX_OPEN_POSITIONS}."
        )

    trailing = PositionManager().monitor(client) if active_positions else []
    verified: list[dict[str, Any]] = []
    for position in active_positions:
        symbol = str(position["symbol"])
        active_algos = client.open_algo_orders(symbol)
        confirmed_types = {
            str(order.get("orderType", order.get("type", ""))).upper()
            for order in active_algos
            if order.get("algoStatus", "NEW") == "NEW"
            and api_bool(order.get("closePosition"))
        }
        missing = {"STOP_MARKET", "TAKE_PROFIT_MARKET"} - confirmed_types
        if missing:
            raise ExecutionError(
                f"{symbol} position is open but protective Algo Orders are missing: "
                f"{sorted(missing)}. Immediate review is required."
            )
        verified.append({
            "symbol": symbol,
            "positionAmt": str(position.get("positionAmt")),
            "protective_orders": ["STOP_MARKET", "TAKE_PROFIT_MARKET"],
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
        "symbols_scanned": report.get("symbols_scanned"),
        "max_open_positions": MAX_OPEN_POSITIONS,
        "max_orders_requested": max_orders,
        "execution_results": executions,
        "position_manager_check": trailing,
        "verified_open_positions": verified,
        "open_position_count": len(active_positions),
        "remaining_position_slots": max(0, MAX_OPEN_POSITIONS - len(active_positions)),
    }


def main() -> int:
    try:
        print("Starting guarded Binance USD-M Futures DEMO capacity test.", flush=True)
        settings = Settings.from_env()
        if not settings.demo_order_execution_enabled:
            raise ValueError(
                "Set DEMO_ORDER_EXECUTION_ENABLED=true locally to explicitly run "
                "this Demo capacity test."
            )
        raw_max_orders = os.environ.get("DEMO_MAX_ORDERS", str(MAX_OPEN_POSITIONS))
        try:
            max_orders = int(raw_max_orders)
        except ValueError as exc:
            raise ValueError("DEMO_MAX_ORDERS must be an integer from 1 to 3.") from exc
        if not 1 <= max_orders <= MAX_OPEN_POSITIONS:
            raise ValueError(f"DEMO_MAX_ORDERS must be between 1 and {MAX_OPEN_POSITIONS}.")
        client = BinanceDemoReadOnlyClient(settings)
        result = run_demo_test(client, max_orders=max_orders)
        print(json.dumps(result, indent=2), flush=True)
        return 0
    except (ValueError, BinanceAPIError, ExecutionError, requests.RequestException, OSError) as exc:
        print(f"Demo capacity test failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
