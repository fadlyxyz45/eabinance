"""Binance USD-M Futures Demo REST client with constrained trade operations.

The endpoint is pinned to Demo. Only explicitly defined account reads, MARKET
entry, and conditional protective-order operations are exposed. Redirects are
blocked and API errors never include signed parameters or response bodies.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlencode

import requests

from eabinance.config import Settings


def api_bool(value: Any) -> bool:
    """Normalize Binance boolean fields returned as JSON booleans or strings."""
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() == "true"
    if isinstance(value, int) and not isinstance(value, bool):
        return value == 1
    return False


class BinanceAPIError(RuntimeError):
    """Raised when Binance returns an unsuccessful or invalid API response."""


class BinanceDemoReadOnlyClient:
    """Demo-only client. The historical class name is retained for compatibility."""

    def __init__(
        self,
        settings: Settings,
        session: requests.Session | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._settings = settings
        self._session = session if session is not None else requests.Session()
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._session.headers.update({"X-MBX-APIKEY": settings.api_key})

    def _signed_params(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        query = dict(params or {})
        query["recvWindow"] = self._settings.recv_window_ms
        query["timestamp"] = self._clock_ms()
        payload = urlencode(query)
        query["signature"] = hmac.new(
            self._settings.api_secret.encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return query

    def _request_json(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        signed: bool = False,
    ) -> Any:
        # GET is idempotent, so transient transport/overload failures may be
        # retried. Signed timestamps are regenerated for each attempt. POST and
        # DELETE paths deliberately do not use this retry loop.
        for attempt in range(3):
            query = self._signed_params(params) if signed else dict(params or {})
            try:
                response = self._session.get(
                    f"{self._settings.base_url}{path}",
                    params=query or None,
                    timeout=self._settings.timeout_seconds,
                    allow_redirects=False,
                )
            except requests.RequestException:
                if attempt == 2:
                    raise BinanceAPIError(
                        "Binance Demo GET failed at the transport layer after safe retries."
                    ) from None
                time.sleep(0.25 * (2 ** attempt))
                continue

            if response.status_code in {429, 500, 502, 503, 504} and attempt < 2:
                delay = self._retry_after_seconds(response)
                if delay is None:
                    delay = 0.25 * (2 ** attempt)
                if delay <= 5:
                    time.sleep(delay)
                    continue
            return self._decode_response(response)
        raise BinanceAPIError("Binance Demo GET exhausted its safe retry budget.")

    @staticmethod
    def _retry_after_seconds(response: requests.Response) -> float | None:
        """Parse Retry-After; decline a retry when the requested wait is too long."""
        headers = getattr(response, "headers", {}) or {}
        value = headers.get("Retry-After")
        if value is None:
            return None
        try:
            delay = float(value)
        except (TypeError, ValueError):
            try:
                retry_at = parsedate_to_datetime(str(value))
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=UTC)
                delay = (retry_at - datetime.now(UTC)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                return None
        if delay < 0:
            return 0.0
        return delay

    def _delete_json(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        signed = self._signed_params(params)
        try:
            response = self._session.delete(
                f"{self._settings.base_url}{path}",
                params=signed,
                timeout=self._settings.timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise BinanceAPIError("Binance Demo DELETE failed at the transport layer.") from None
        data = self._decode_response(response)
        if not isinstance(data, dict):
            raise BinanceAPIError("Binance Demo returned an unexpected response type.")
        return data

    def _post_json(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        signed = self._signed_params(params)
        try:
            response = self._session.post(
                f"{self._settings.base_url}{path}",
                data=signed,
                timeout=self._settings.timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise BinanceAPIError(
                "Binance Demo POST outcome is unknown; reconcile order state before retrying."
            ) from None
        data = self._decode_response(response)
        if not isinstance(data, dict):
            raise BinanceAPIError("Binance Demo returned an unexpected response type.")
        return data

    @staticmethod
    def _decode_response(response: requests.Response) -> Any:
        if 300 <= response.status_code < 400:
            raise BinanceAPIError(
                f"Binance Demo returned HTTP {response.status_code}; redirects are blocked."
            )
        if not response.ok:
            # Expose only Binance's documented error code and message.
            # Never expose the raw response body or request authentication data.
            code = None
            message = None
            try:
                payload = response.json()
            except (ValueError, TypeError):
                payload = None

            if isinstance(payload, dict):
                raw_code = payload.get("code")
                if isinstance(raw_code, int) and not isinstance(raw_code, bool):
                    code = str(raw_code)
                elif (
                    isinstance(raw_code, str)
                    and len(raw_code) <= 32
                    and raw_code.lstrip("-").isdigit()
                ):
                    code = raw_code

                raw_message = payload.get("msg")
                if isinstance(raw_message, str):
                    safe_message = "".join(
                        char if char.isprintable() else " "
                        for char in raw_message
                    )
                    message = " ".join(safe_message.split())[:200]

            detail = ""
            if code is not None:
                detail += f"; Binance code {code}"
            if message:
                detail += f"; message: {message}"

            raise BinanceAPIError(
                f"Binance Demo returned HTTP {response.status_code}{detail}."
            )
        try:
            return response.json()
        except ValueError:
            raise BinanceAPIError("Binance Demo returned invalid JSON.") from None

    def _get(self, path: str, params: dict[str, Any] | None = None, *, signed: bool = False) -> dict[str, Any]:
        data = self._request_json(path, params, signed=signed)
        if not isinstance(data, dict):
            raise BinanceAPIError("Binance Demo returned an unexpected response type.")
        return data

    def _get_list(self, path: str, params: dict[str, Any] | None = None, *, signed: bool = False) -> list[dict[str, Any]]:
        data = self._request_json(path, params, signed=signed)
        if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
            raise BinanceAPIError("Binance Demo returned an unexpected list response.")
        return data

    def _get_rows(self, path: str, params: dict[str, Any]) -> list[list[Any]]:
        data = self._request_json(path, params)
        if not isinstance(data, list) or any(not isinstance(row, list) for row in data):
            raise BinanceAPIError("Binance Demo returned an unexpected rows response.")
        return data

    def server_time(self) -> dict[str, Any]:
        return self._get("/fapi/v1/time")

    def exchange_info(self) -> dict[str, Any]:
        return self._get("/fapi/v1/exchangeInfo")

    def account(self) -> dict[str, Any]:
        return self._get("/fapi/v3/account", signed=True)

    def account_config(self) -> dict[str, Any]:
        """Read explicit account trading and multi-assets configuration."""
        return self._get("/fapi/v1/accountConfig", signed=True)

    def open_orders(self) -> list[dict[str, Any]]:
        return self._get_list("/fapi/v1/openOrders", signed=True)

    def open_algo_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        params = {"symbol": symbol} if symbol else None
        return self._get_list("/fapi/v1/openAlgoOrders", params, signed=True)

    def position_mode(self) -> dict[str, Any]:
        return self._get("/fapi/v1/positionSide/dual", signed=True)

    def multi_assets_mode(self) -> dict[str, Any]:
        """Read whether USD-M Futures Multi-Assets Mode is enabled."""
        return self._get("/fapi/v1/multiAssetsMargin", signed=True)

    def position_risk(self) -> list[dict[str, Any]]:
        return self._get_list("/fapi/v3/positionRisk", signed=True)

    def symbol_config(self, symbol: str) -> list[dict[str, Any]]:
        """Read configured leverage for a symbol, including when it has no position."""
        if not symbol or not symbol.isalnum() or symbol != symbol.upper():
            raise ValueError("symbol must be an uppercase alphanumeric Binance symbol.")
        return self._get_list("/fapi/v1/symbolConfig", {"symbol": symbol}, signed=True)

    def set_leverage(self, *, symbol: str, leverage: int) -> dict[str, Any]:
        """Set the configured leverage for one USD-M Futures symbol."""
        if not symbol or not symbol.isalnum() or symbol != symbol.upper():
            raise ValueError("symbol must be an uppercase alphanumeric Binance symbol.")
        if isinstance(leverage, bool) or not isinstance(leverage, int) or not 1 <= leverage <= 125:
            raise ValueError("leverage must be an integer between 1 and 125.")
        return self._post_json(
            "/fapi/v1/leverage", {"symbol": symbol, "leverage": leverage}
        )

    def commission_rate(self, symbol: str) -> dict[str, Any]:
        return self._get("/fapi/v1/commissionRate", {"symbol": symbol}, signed=True)

    def ticker_price(self, symbol: str) -> dict[str, Any]:
        return self._get("/fapi/v1/ticker/price", {"symbol": symbol})

    def mark_price(self, symbol: str) -> dict[str, Any]:
        """Read the MARK_PRICE used by conditional protective orders."""
        return self._get("/fapi/v1/premiumIndex", {"symbol": symbol})

    def query_order(
        self, symbol: str, order_id: int | None = None, client_order_id: str | None = None
    ) -> dict[str, Any]:
        if (order_id is None) == (client_order_id is None):
            raise ValueError("provide exactly one order identifier.")
        params = {"symbol": symbol}
        params["orderId" if order_id is not None else "origClientOrderId"] = (
            order_id if order_id is not None else client_order_id
        )
        return self._get("/fapi/v1/order", params, signed=True)

    def place_market_order(self, *, symbol: str, side: str, quantity: str, client_order_id: str) -> dict[str, Any]:
        if side not in {"BUY", "SELL"}:
            raise ValueError("side must be BUY or SELL.")
        return self._post_json(
            "/fapi/v1/order",
            {
                "symbol": symbol,
                "side": side,
                "type": "MARKET",
                "quantity": quantity,
                "newClientOrderId": client_order_id,
                "newOrderRespType": "RESULT",
            },
        )

    @staticmethod
    def _validate_client_algo_id(client_algo_id: str) -> None:
        if (
            not isinstance(client_algo_id, str)
            or not 1 <= len(client_algo_id) <= 36
            or re.fullmatch(r"[.A-Z:/a-z0-9_-]+", client_algo_id) is None
        ):
            raise ValueError("client_algo_id must match Binance's 1-36 character Algo ID format.")

    def query_algo_order(
        self, symbol: str, *, algo_id: int | None = None,
        client_algo_id: str | None = None,
    ) -> dict[str, Any]:
        """Query one conditional order by its exchange ID or client-generated ID."""
        if not symbol or not symbol.isalnum() or symbol != symbol.upper():
            raise ValueError("symbol must be an uppercase alphanumeric Binance symbol.")
        if (algo_id is None) == (client_algo_id is None):
            raise ValueError("provide exactly one Algo Order identifier.")
        params: dict[str, Any] = {"symbol": symbol}
        if algo_id is not None:
            if isinstance(algo_id, bool) or not isinstance(algo_id, int) or algo_id <= 0:
                raise ValueError("algo_id must be a positive integer.")
            params["algoId"] = algo_id
        else:
            self._validate_client_algo_id(client_algo_id)
            params["clientAlgoId"] = client_algo_id
        return self._get("/fapi/v1/algoOrder", params, signed=True)

    def place_algo_order(
        self, *, symbol: str, side: str, order_type: str, trigger_price: str,
        client_algo_id: str | None = None,
    ) -> dict[str, Any]:
        if side not in {"BUY", "SELL"}:
            raise ValueError("side must be BUY or SELL.")
        if order_type not in {"STOP_MARKET", "TAKE_PROFIT_MARKET"}:
            raise ValueError("unsupported protective order type.")
        if client_algo_id is not None:
            self._validate_client_algo_id(client_algo_id)
        params: dict[str, Any] = {
            "algoType": "CONDITIONAL",
            "symbol": symbol,
            "side": side,
            "type": order_type,
            "triggerPrice": trigger_price,
            "workingType": "MARK_PRICE",
            "closePosition": "true",
            "priceProtect": "TRUE",
        }
        if client_algo_id is not None:
            params["clientAlgoId"] = client_algo_id
        return self._post_json("/fapi/v1/algoOrder", params)

    def cancel_algo_order(self, *, symbol: str, algo_id: int) -> dict[str, Any]:
        return self._delete_json(
            "/fapi/v1/algoOrder", {"symbol": symbol, "algoId": algo_id}
        )

    def close_market_position(self, *, symbol: str, side: str, quantity: str, client_order_id: str) -> dict[str, Any]:
        if side not in {"BUY", "SELL"}:
            raise ValueError("side must be BUY or SELL.")
        return self._post_json(
            "/fapi/v1/order",
            {
                "symbol": symbol,
                "side": side,
                "type": "MARKET",
                "quantity": quantity,
                "reduceOnly": "true",
                "newClientOrderId": client_order_id,
                "newOrderRespType": "RESULT",
            },
        )

    def agg_trades(
        self, symbol: str, *, from_id: int | None = None,
        start_time: int | None = None, end_time: int | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """Read USD-M aggregate trades for gap backfill (maximum 48h lookback)."""
        if not symbol or not symbol.isalnum() or symbol != symbol.upper():
            raise ValueError("symbol must be an uppercase alphanumeric Binance symbol.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000.")
        if from_id is not None and (isinstance(from_id, bool) or not isinstance(from_id, int) or from_id < 0):
            raise ValueError("from_id must be a non-negative integer.")
        for name, value in (("start_time", start_time), ("end_time", end_time)):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value <= 0):
                raise ValueError(f"{name} must be a positive integer.")
        if from_id is not None and (start_time is not None or end_time is not None):
            raise ValueError("from_id cannot be combined with start_time or end_time.")
        if start_time is not None and end_time is not None and start_time > end_time:
            raise ValueError("start_time must not exceed end_time.")
        params: dict[str, Any] = {"symbol": symbol, "limit": limit}
        if from_id is not None:
            params["fromId"] = from_id
        if start_time is not None:
            params["startTime"] = start_time
        if end_time is not None:
            params["endTime"] = end_time
        return self._get_list("/fapi/v1/aggTrades", params)

    def klines(self, symbol: str, interval: str, limit: int = 31) -> list[list[Any]]:
        if not symbol or not symbol.isalnum() or symbol != symbol.upper():
            raise ValueError("symbol must be an uppercase alphanumeric Binance symbol.")
        if interval not in {"5m", "15m"}:
            raise ValueError("interval must be 5m or 15m.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 5 <= limit <= 1500:
            raise ValueError("limit must be an integer between 5 and 1500.")
        return self._get_rows(
            "/fapi/v1/klines", {"symbol": symbol, "interval": interval, "limit": limit}
        )
