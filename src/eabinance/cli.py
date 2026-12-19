"""Command-line read-only Binance USD-M Futures Demo account preflight."""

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

        # Public connectivity is checked before any signed account request.
        server = client.server_time()
        info = client.exchange_info()
        server_time = server.get("serverTime")
        if not isinstance(server_time, int) or isinstance(server_time, bool):
            raise BinanceAPIError("Binance Demo returned an invalid serverTime.")
        symbols = _require_list(info, "symbols")

        account_config = client.account_config()
        account = client.account()
        assets = _require_list(account, "assets")
        account_positions = _require_list(account, "positions")
        open_orders = client.open_orders()
        open_algo_orders = client.open_algo_orders()
        position_mode = client.position_mode()
        multi_assets_mode = client.multi_assets_mode()

        usdt_assets = []
        for item in assets:
            if not isinstance(item, dict):
                raise BinanceAPIError("Binance Demo returned an invalid asset entry.")
            if item.get("asset") == "USDT":
                usdt_assets.append(
                    {
                        "asset": "USDT",
                        "wallet_balance": item.get("walletBalance"),
                        "available_balance": item.get("availableBalance"),
                    }
                )

        positions = []
        for item in account_positions:
            if not isinstance(item, dict):
                raise BinanceAPIError("Binance Demo returned an invalid position entry.")
            amount = _number(item.get("positionAmt", "0"), "positionAmt")
            if amount != 0:
                positions.append(
                    {
                        "symbol": item.get("symbol"),
                        "position_side": item.get("positionSide"),
                        "position_amount": item.get("positionAmt"),
                        "unrealized_pnl": item.get("unRealizedProfit"),
                    }
                )

        order_symbols = sorted(
            {str(order.get("symbol")) for order in open_orders if order.get("symbol")}
        )
        algo_order_symbols = sorted(
            {str(order.get("symbol")) for order in open_algo_orders if order.get("symbol")}
        )
        dual_side = position_mode.get("dualSidePosition")
        if not isinstance(dual_side, bool):
            raise BinanceAPIError("Binance Demo returned an invalid position mode.")

        output = {
            "environment": "BINANCE USD-M FUTURES DEMO",
            "connectivity": "OK",
            "server_time": server_time,
            "exchange_symbols": len(symbols),
            "authentication": "OK",
            "can_trade": account_config.get("canTrade"),
            "multi_assets_margin": multi_assets_mode.get("multiAssetsMargin"),
            "available_balance": account.get("availableBalance"),
            "total_wallet_balance": account.get("totalWalletBalance"),
            "usdt_assets": usdt_assets,
            "nonzero_position_count": len(positions),
            "nonzero_positions": positions,
            "open_order_count": len(open_orders),
            "open_order_symbols": order_symbols,
            "open_algo_order_count": len(open_algo_orders),
            "open_algo_order_symbols": algo_order_symbols,
            "position_mode": "HEDGE" if dual_side else "ONE-WAY",
            "order_execution": "NOT CALLED",
            "order_mutation": "AVAILABLE IN DEMO EXECUTOR; NOT CALLED BY PREFLIGHT",
        }
        print(json.dumps(output, indent=2))
        return 0
    except (ValueError, BinanceAPIError, requests.RequestException, OSError) as exc:
        print(f"Preflight failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
