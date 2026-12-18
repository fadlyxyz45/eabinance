"""Continuous five-minute Binance USD-M Futures Demo scanner/runner."""

from __future__ import annotations

import json
import sys
import time

from eabinance.client import BinanceAPIError, BinanceDemoReadOnlyClient
from eabinance.config import Settings
from eabinance.executor import ExecutionError, execute_candidates
from eabinance.scanner import scan_market

SCAN_INTERVAL_SECONDS = 300


def main() -> int:
    try:
        settings = Settings.from_env()
        client = BinanceDemoReadOnlyClient(settings)
    except (ValueError, OSError) as exc:
        print(f"Scanner configuration failed: {exc}", file=sys.stderr)
        return 1

    mode = "MARKET EXECUTION ENABLED (DEMO ONLY)" if settings.demo_order_execution_enabled else "READ-ONLY"
    print(f"Starting Binance USD-M Futures DEMO scanner; interval=300s; mode={mode}.")
    while True:
        started = time.monotonic()
        try:
            report = scan_market(client)
            if settings.demo_order_execution_enabled:
                report["execution_results"] = execute_candidates(
                    client, report["selected_candidates"]
                )
                report["execution"] = "ATTEMPTED - DEMO MARKET EXECUTOR"
                report["execution_mode"] = "MARKET - DEMO ONLY"
            else:
                report["execution"] = "NOT CALLED - READ ONLY"
                report["execution_mode"] = "DISABLED - READ ONLY"
            print(json.dumps(report, indent=2), flush=True)
        except (BinanceAPIError, ExecutionError, ValueError, TypeError) as exc:
            print(f"Cycle failed; no further candidates will be acted on: {exc}", file=sys.stderr, flush=True)
        elapsed = time.monotonic() - started
        time.sleep(max(0.0, SCAN_INTERVAL_SECONDS - elapsed))


if __name__ == "__main__":
    raise SystemExit(main())
