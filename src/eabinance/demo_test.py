"""One-shot, guarded integration test against Binance USD-M Futures Demo."""

from __future__ import annotations

import json
import sys
from typing import Any

import requests

from eabinance.capacity import count_open_positions
from eabinance.client import BinanceAPIError, BinanceDemoReadOnlyClient
from eabinance.config import Settings
from eabinance.executor import ExecutionError, execute_candidate
from eabinance.position_manager import PositionManager
from eabinance.scanner import scan_market


def run_demo_test(client: Any) -> dict[str, Any]:
    """Place at most one top-ranked Demo candidate on an otherwise clean account."""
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
    if count_open_positions(positions):
        raise ExecutionError("One-shot test requires zero existing open positions.")
    if client.open_orders():
        raise ExecutionError("One-shot test requires zero existing regular orders.")
    if client.open_algo_orders():
        raise ExecutionError("One-shot test requires zero existing Algo Orders.")

    print("[2/4] Account is clean. Starting full M5/M15 market scan; this can take time.", flush=True)
    report = scan_market(client)
    print(
        f"[3/4] Scan finished: {report.get('symbols_scanned', 0)} symbols, "
        f"{len(report.get('ranked_candidates', []))} candidates.",
        flush=True,
    )
    candidates = report.get("ranked_candidates")
    if not isinstance(candidates, list):
        raise ExecutionError("Market scan did not return a valid ranked candidate list.")
    if not candidates:
        return {
            "environment": "BINANCE USD-M FUTURES DEMO",
            "status": "NO_SIGNAL",
            "order_submitted": False,
            "symbols_scanned": report.get("symbols_scanned"),
        }

    # Exactly one candidate: the highest-ranked aligned M5/M15 flow signal.
    print("[4/4] Submitting one eligible Demo MARKET order and attaching protection...", flush=True)
    execution = execute_candidate(client, candidates[0])
    symbol = execution["symbol"]

    # Exercise the real runtime manager once immediately after initial protection.
    trailing = PositionManager().monitor(client)
    live_position = next(
        (
            row for row in client.position_risk()
            if row.get("symbol") == symbol and float(row.get("positionAmt", "0")) != 0
        ),
        None,
    )
    if live_position is None:
        raise ExecutionError(f"{symbol} position was not visible after the Demo fill.")

    active_algos = client.open_algo_orders(symbol)
    confirmed_types = {
        str(order.get("orderType", order.get("type", ""))).upper()
        for order in active_algos
        if order.get("algoStatus", "NEW") == "NEW"
        and order.get("closePosition") is True
    }
    missing = {"STOP_MARKET", "TAKE_PROFIT_MARKET"} - confirmed_types
    if missing:
        raise ExecutionError(
            f"{symbol} Demo order filled, but protective Algo Orders are not both visible: "
            f"{sorted(missing)}. The position requires immediate review."
        )

    return {
        "environment": "BINANCE USD-M FUTURES DEMO",
        "status": "DEMO_ORDER_FILLED_AND_PROTECTED",
        "order_submitted": True,
        "symbols_scanned": report.get("symbols_scanned"),
        "selected_candidate": {
            "symbol": execution["symbol"],
            "direction": execution["direction"],
            "score": candidates[0].get("score"),
        },
        "execution": execution,
        "position_manager_check": trailing,
        "protective_orders_confirmed": sorted({"STOP_MARKET", "TAKE_PROFIT_MARKET"}),
        "open_position_count": count_open_positions(
            [live_position]
        ),
    }


def main() -> int:
    try:
        print("Starting one-shot Binance USD-M Futures DEMO integration test.", flush=True)
        settings = Settings.from_env()
        if not settings.demo_order_execution_enabled:
            raise ValueError(
                "Set DEMO_ORDER_EXECUTION_ENABLED=true locally to explicitly run "
                "this one-shot Demo order test."
            )
        client = BinanceDemoReadOnlyClient(settings)
        result = run_demo_test(client)
        print(json.dumps(result, indent=2), flush=True)
        return 0
    except (ValueError, BinanceAPIError, ExecutionError, requests.RequestException, OSError) as exc:
        print(f"Demo integration test failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
