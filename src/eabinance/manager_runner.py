"""Dedicated Binance USD-M Demo position-management loop; never opens entries."""

from __future__ import annotations

import json
import sys
import time
from typing import Any

from eabinance.client import BinanceAPIError, BinanceDemoReadOnlyClient
from eabinance.config import Settings
from eabinance.executor import ExecutionError
from eabinance.position_manager import PositionManager

POSITION_MONITOR_INTERVAL_SECONDS = 30


def manage_once(client: Any, position_manager: Any) -> list[dict[str, Any]]:
    """Run exactly one position-management cycle; no scanning or entry execution."""
    return position_manager.monitor(client)


def main() -> int:
    try:
        settings = Settings.from_env()
        if not settings.demo_order_execution_enabled:
            raise ValueError(
                "Position management is disabled. Set DEMO_ORDER_EXECUTION_ENABLED=true "
                "to explicitly enable Demo protective-order management."
            )
        client = BinanceDemoReadOnlyClient(settings)
        position_manager = PositionManager()
    except (ValueError, OSError) as exc:
        print(f"Position manager configuration failed: {exc}", file=sys.stderr)
        return 1

    print(
        "Starting Binance USD-M Futures DEMO position manager only; "
        f"interval={POSITION_MONITOR_INTERVAL_SECONDS}s; "
        "new entries=DISABLED; market scanner=DISABLED.",
        flush=True,
    )
    while True:
        started = time.monotonic()
        try:
            results = manage_once(client, position_manager)
            print(json.dumps({"position_management": results}), flush=True)
        except (BinanceAPIError, ExecutionError, ValueError, TypeError, OSError) as exc:
            print(f"Position-management cycle failed: {exc}", file=sys.stderr, flush=True)
        elapsed = time.monotonic() - started
        time.sleep(max(0.0, POSITION_MONITOR_INTERVAL_SECONDS - elapsed))


if __name__ == "__main__":
    raise SystemExit(main())
