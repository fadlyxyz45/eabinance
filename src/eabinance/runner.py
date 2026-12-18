"""Continuous five-minute read-only market scanner entry point."""

from __future__ import annotations

import json
import sys
import time

from eabinance.client import BinanceAPIError, BinanceDemoReadOnlyClient
from eabinance.config import Settings
from eabinance.scanner import scan_market

SCAN_INTERVAL_SECONDS = 300


def main() -> int:
    try:
        client = BinanceDemoReadOnlyClient(Settings.from_env())
    except (ValueError, OSError) as exc:
        print(f"Scanner configuration failed: {exc}", file=sys.stderr)
        return 1

    print("Starting Binance USD-M Futures DEMO read-only scanner; interval=300s.")
    while True:
        started = time.monotonic()
        try:
            report = scan_market(client)
            print(json.dumps(report, indent=2), flush=True)
        except (BinanceAPIError, ValueError, TypeError) as exc:
            # A failed/incomplete scan is never represented as a successful scan.
            print(f"Scan failed; no candidates will be acted on: {exc}", file=sys.stderr, flush=True)
        elapsed = time.monotonic() - started
        time.sleep(max(0.0, SCAN_INTERVAL_SECONDS - elapsed))


if __name__ == "__main__":
    raise SystemExit(main())
