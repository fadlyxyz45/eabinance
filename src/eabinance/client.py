"""Minimal read-only USD-M Futures Demo REST client.

Only GET operations are exposed. Redirects are blocked to prevent forwarding
the API-key header to another host. No trading or account-mutation endpoint
is implemented.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

import requests

from eabinance.config import Settings


class BinanceAPIError(RuntimeError):
    """Raised when Binance returns an unsuccessful or invalid API response."""


class BinanceDemoReadOnlyClient:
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

    def _request_json(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        signed: bool = False,
    ) -> Any:
        query = dict(params or {})
        if signed:
            query["recvWindow"] = self._settings.recv_window_ms
            query["timestamp"] = self._clock_ms()
            payload = urlencode(query)
            query["signature"] = hmac.new(
                self._settings.api_secret.encode("utf-8"),
                payload.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()

        try:
            response = self._session.get(
                f"{self._settings.base_url}{path}",
                params=query or None,
                timeout=self._settings.timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise BinanceAPIError(
                "Binance Demo request failed at the transport layer."
            ) from None

        if 300 <= response.status_code < 400:
            raise BinanceAPIError(
                f"Binance Demo returned HTTP {response.status_code}; redirects are blocked."
            )
        if not response.ok:
            raise BinanceAPIError(f"Binance Demo returned HTTP {response.status_code}.")

        try:
            return response.json()
        except ValueError:
            raise BinanceAPIError("Binance Demo returned invalid JSON.") from None

    def _get(self, path: str, *, signed: bool = False) -> dict[str, Any]:
        data = self._request_json(path, signed=signed)
        if not isinstance(data, dict):
            raise BinanceAPIError("Binance Demo returned an unexpected response type.")
        return data

    def _get_list(self, path: str, *, signed: bool = False) -> list[dict[str, Any]]:
        data = self._request_json(path, signed=signed)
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

    def open_orders(self) -> list[dict[str, Any]]:
        return self._get_list("/fapi/v1/openOrders", signed=True)

    def position_mode(self) -> dict[str, Any]:
        return self._get("/fapi/v1/positionSide/dual", signed=True)

    def klines(self, symbol: str, interval: str, limit: int = 31) -> list[list[Any]]:
        """Fetch public USD-M Futures candles; no account mutation is possible."""
        if not symbol or not symbol.isalnum() or symbol != symbol.upper():
            raise ValueError("symbol must be an uppercase alphanumeric Binance symbol.")
        if interval not in {"5m", "15m"}:
            raise ValueError("interval must be 5m or 15m.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 5 <= limit <= 1500:
            raise ValueError("limit must be an integer between 5 and 1500.")
        return self._get_rows(
            "/fapi/v1/klines", {"symbol": symbol, "interval": interval, "limit": limit}
        )
