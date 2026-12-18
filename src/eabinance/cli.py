"""Command-line read-only connectivity preflight."""

from __future__ import annotations

import json
import math
import sys

import requests

from eabinance.client import BinanceAPIError, BinanceDemoReadOnlyClient
from eabinance.config import Settings


def _require_list(payload: dict, field: str) -> list:
    value = payload.get(field)
    if not isinstance(value, list):
        raise BinanceAPIError(f"Binance Demo response is missing a valid {field} list.")
    return value


def _number(value: object, field: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise BinanceAPIError(
            f"Binance Demo returned an invalid numeric field: {field}."
        ) from None
    if not math.isfinite(number):
        raise BinanceAPIError(
            f"Binance Demo returned a non-finite numeric field: {field}."
        )
    return number


def main() -> int:
    try:
        settings = Settings.from_env()
        client = BinanceDemoReadOnlyClient(settings)
        server = client.server_time()
        info = client.exchange_info()
        account = client.account()

        server_time = server.get("serverTime")
        if not isinstance(server_time, int) or isinstance(server_time, bool):
            raise BinanceAPIError("Binance Demo returned an invalid serverTime.")

        symbols = _require_list(info, "symbols")
        assets = _require_list(account, "assets")
        account_positions = _require_list(account, "positions")

        usdt_assets = []
        for item in assets:
            if not isinstance(item, dict):
                raise BinanceAPIError("Binance Demo returned an invalid asset entry.")
            if item.get("asset") == "USDT":
                usdt_assets.append(
                    {
                        "asset": item.get("asset"),
                        "walletBalance": item.get("walletBalance"),
                        "availableBalance": item.get("availableBalance"),
                    }
                )

        positions = []
        for item in account_positions:
            if not isinstance(item, dict):
                raise BinanceAPIError("Binance Demo returned an invalid position entry.")
            if _number(item.get("positionAmt", "0"), "positionAmt") != 0:
                positions.append(
                    {
                        "symbol": item.get("symbol"),
                        "positionAmt": item.get("positionAmt"),
                        "positionSide": item.get("positionSide"),
                        "unRealizedProfit": item.get("unRealizedProfit"),
                    }
                )

        output = {
            "environment": "BINANCE USD-M FUTURES DEMO",
            "base_url": settings.base_url,
            "server_time": server_time,
            "exchange_symbols": len(symbols),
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
