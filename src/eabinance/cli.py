"""Command-line read-only connectivity preflight."""

from __future__ import annotations

import json
import sys

import requests

from eabinance.client import BinanceAPIError, BinanceDemoReadOnlyClient
from eabinance.config import Settings


def main() -> int:
    try:
        settings = Settings.from_env()
        client = BinanceDemoReadOnlyClient(settings)
        server = client.server_time()
        info = client.exchange_info()
        account = client.account()

        usdt_assets = [
            {
                "asset": item.get("asset"),
                "walletBalance": item.get("walletBalance"),
                "availableBalance": item.get("availableBalance"),
            }
            for item in account.get("assets", [])
            if item.get("asset") == "USDT"
        ]
        positions = [
            {
                "symbol": item.get("symbol"),
                "positionAmt": item.get("positionAmt"),
                "positionSide": item.get("positionSide"),
                "unRealizedProfit": item.get("unRealizedProfit"),
            }
            for item in account.get("positions", [])
            if float(item.get("positionAmt", "0") or "0") != 0
        ]
        output = {
            "environment": "BINANCE USD-M FUTURES DEMO",
            "base_url": settings.base_url,
            "server_time": server.get("serverTime"),
            "exchange_symbols": len(info.get("symbols", [])),
            "can_trade": account.get("canTrade"),
            "available_balance": account.get("availableBalance"),
            "total_wallet_balance": account.get("totalWalletBalance"),
            "usdt_assets": usdt_assets,
            "nonzero_positions": positions,
            "order_execution": "NOT IMPLEMENTED",
        }
        print(json.dumps(output, indent=2))
        return 0
    except (ValueError, BinanceAPIError, requests.RequestException, OSError) as exc:
        print(f"Preflight failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
