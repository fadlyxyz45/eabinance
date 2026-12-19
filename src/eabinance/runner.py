"""Continuous Binance USD-M Futures Demo scanner and position manager."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time

from eabinance.aggtrade_stream import AggregateTradeStream
from eabinance.capacity import count_open_positions
from eabinance.client import BinanceAPIError, BinanceDemoReadOnlyClient
from eabinance.config import Settings
from eabinance.executor import ExecutionError, execute_candidates
from eabinance.market_memory import MarketBehaviorMemory
from eabinance.position_manager import PositionManager
from eabinance.runtime_lock import acquire_single_instance_lock
from eabinance.scanner import eligible_usdm_symbols, scan_market
from eabinance.transaction_delta import TransactionVolumeDelta
from eabinance.transaction_reconcile import AggregateTradeReconciler, ReconciliationError

SCAN_INTERVAL_SECONDS = 300
POSITION_MONITOR_INTERVAL_SECONDS = 30
RECONCILE_SYMBOLS_PER_CYCLE = 100


def capacity_released(previous_count: int | None, current_count: int) -> bool:
    """Return true when a closed position has made an entry slot available."""
    return previous_count is not None and current_count < previous_count


def main() -> int:
    try:
        settings = Settings.from_env()
        # Keep this handle alive for the process lifetime; the OS releases the
        # advisory lock automatically after a normal exit or process crash.
        _lock_file = acquire_single_instance_lock(
            os.getenv("BOT_LOCK_FILE", ".runtime/eabinance-scan.lock")
        )
        client = BinanceDemoReadOnlyClient(settings)
        transaction_store = TransactionVolumeDelta(
            os.getenv("TRANSACTION_DELTA_DB", ".runtime/transaction-volume-delta.sqlite3")
        )
        stream_symbols = eligible_usdm_symbols(client.exchange_info())
        market_stream = AggregateTradeStream(stream_symbols, transaction_store)
        market_stream.start()
        reconciler = AggregateTradeReconciler(client, transaction_store)
        position_manager = PositionManager() if settings.demo_order_execution_enabled else None
        try:
            market_memory = MarketBehaviorMemory()
        except (OSError, sqlite3.Error) as exc:
            market_memory = None
            print(f"Market behavior memory unavailable; continuing without advisory memory: {exc}", file=sys.stderr)
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"Scanner configuration failed: {exc}", file=sys.stderr)
        return 1

    mode = "MARKET EXECUTION ENABLED (DEMO ONLY)" if settings.demo_order_execution_enabled else "READ-ONLY"
    print(
        "Starting Binance USD-M Futures DEMO scanner; "
        f"scan_interval={SCAN_INTERVAL_SECONDS}s; "
        f"position_monitor_interval={POSITION_MONITOR_INTERVAL_SECONDS}s; mode={mode}."
    )
    next_scan = 0.0
    previous_open_count: int | None = None
    reconcile_offset = 0
    while True:
        started = time.monotonic()
        try:
            if position_manager is not None:
                # Monitor existing exposure more frequently than the market scan.
                trailing_results = position_manager.monitor(client)
                account_positions = client.account().get("positions")
                if not isinstance(account_positions, list):
                    raise ExecutionError("Account response is missing positions during capacity check.")
                current_open_count = count_open_positions(account_positions)
                if capacity_released(previous_open_count, current_open_count):
                    # A TP/SL close frees capacity; do not wait for the next 5-minute scan.
                    next_scan = 0.0
                previous_open_count = current_open_count
            else:
                trailing_results = []

            if started >= next_scan:
                reconciliation_failures: list[str] = []
                through_ms = int(client.server_time()["serverTime"])
                batch = [
                    stream_symbols[(reconcile_offset + index) % len(stream_symbols)]
                    for index in range(min(RECONCILE_SYMBOLS_PER_CYCLE, len(stream_symbols)))
                ]
                for reconcile_symbol in batch:
                    try:
                        reconciler.reconcile(reconcile_symbol, through_ms=through_ms)
                    except (BinanceAPIError, ReconciliationError, ValueError, TypeError, OSError):
                        reconciliation_failures.append(reconcile_symbol)
                if stream_symbols:
                    reconcile_offset = (reconcile_offset + len(batch)) % len(stream_symbols)
                report = scan_market(
                    client, memory=market_memory, transaction_delta=transaction_store
                )
                report["aggregate_trade_stream"] = market_stream.status()
                report["rest_reconciliation"] = {
                    "symbols_checked": len(batch),
                    "symbols_failed": reconciliation_failures,
                    "rotation_symbols_per_cycle": RECONCILE_SYMBOLS_PER_CYCLE,
                }
                if settings.demo_order_execution_enabled:
                    report["trailing_management"] = trailing_results
                    transaction_signals_only = (
                        report.get("signal_source") == "RECONCILED_AGGTRADES"
                        and all(
                            candidate.get("signal_source") == "RECONCILED_AGGTRADES"
                            for candidate in report["ranked_candidates"]
                        )
                    )
                    if transaction_signals_only:
                        report["execution_results"] = execute_candidates(
                            client, report["ranked_candidates"],
                            transaction_delta=transaction_store,
                        )
                        report["execution"] = "ATTEMPTED - DEMO MARKET EXECUTOR"
                    else:
                        report["execution_results"] = []
                        report["execution"] = "BLOCKED - TRANSACTION DATA NOT VERIFIED"
                    report["execution_mode"] = "MARKET - DEMO ONLY"
                else:
                    report["execution"] = "NOT CALLED - READ ONLY"
                    report["execution_mode"] = "DISABLED - READ ONLY"
                print(json.dumps(report, indent=2), flush=True)
                next_scan = started + SCAN_INTERVAL_SECONDS
            elif trailing_results:
                print(json.dumps({"trailing_management": trailing_results}), flush=True)
        except (BinanceAPIError, ExecutionError, ValueError, TypeError, OSError) as exc:
            # A management failure blocks new entries for this cycle.
            print(f"Cycle failed; no further candidates will be acted on: {exc}", file=sys.stderr, flush=True)

        interval = POSITION_MONITOR_INTERVAL_SECONDS if position_manager is not None else SCAN_INTERVAL_SECONDS
        elapsed = time.monotonic() - started
        time.sleep(max(0.0, interval - elapsed))


if __name__ == "__main__":
    raise SystemExit(main())
