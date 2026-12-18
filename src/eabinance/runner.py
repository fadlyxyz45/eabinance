"""Continuous Binance USD-M Futures Demo scanner and position manager."""

from __future__ import annotations

import json
import sys
import time

from eabinance.client import BinanceAPIError, BinanceDemoReadOnlyClient
from eabinance.config import Settings
from eabinance.executor import ExecutionError, execute_candidates
from eabinance.position_manager import PositionManager
from eabinance.scanner import scan_market

SCAN_INTERVAL_SECONDS = 300
POSITION_MONITOR_INTERVAL_SECONDS = 30


def main() -> int:
    try:
        settings = Settings.from_env()
        client = BinanceDemoReadOnlyClient(settings)
        position_manager = PositionManager() if settings.demo_order_execution_enabled else None
    except (ValueError, OSError) as exc:
        print(f"Scanner configuration failed: {exc}", file=sys.stderr)
        return 1

    mode = "MARKET EXECUTION ENABLED (DEMO ONLY)" if settings.demo_order_execution_enabled else "READ-ONLY"
    print(
        "Starting Binance USD-M Futures DEMO scanner; "
        f"scan_interval={SCAN_INTERVAL_SECONDS}s; "
        f"position_monitor_interval={POSITION_MONITOR_INTERVAL_SECONDS}s; mode={mode}."
    )
    next_scan = 0.0
    while True:
        started = time.monotonic()
        try:
            if position_manager is not None:
                # Monitor existing exposure more frequently than the market scan.
                trailing_results = position_manager.monitor(client)
            else:
                trailing_results = []

            if started >= next_scan:
                report = scan_market(client)
                if settings.demo_order_execution_enabled:
                    report["trailing_management"] = trailing_results
                    report["execution_results"] = execute_candidates(
                        client, report["selected_candidates"]
                    )
                    report["execution"] = "ATTEMPTED - DEMO MARKET EXECUTOR"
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
