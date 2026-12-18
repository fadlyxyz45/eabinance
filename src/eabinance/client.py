"""Minimal read-only USD-M Futures Demo REST client.

Only GET operations are exposed. No order, cancel, transfer, or configuration
mutation endpoint is implemented in this starter foundation.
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
    """Raised when Binance returns an unsuccessful HTTP response."""


class BinanceDemoReadOnlyClient:
    def __init__(
        self,
        settings: Settings,
        session: requests.Session | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._settings = settings
        self._session = session or requests.Session()
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._session.headers.update({"X-MBX-APIKEY": settings.api_key})

    def _get(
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

        response = self._session.get(
            f"{self._settings.base_url}{path}",
            params=query or None,
            timeout=self._settings.timeout_seconds,
        )
        if not response.ok:
            # Avoid logging request URLs or headers, which may contain signed data.
            raise BinanceAPIError(
                f"Binance Demo returned HTTP {response.status_code}: {response.text[:300]}"
            )
        return response.json()

    def server_time(self) -> dict[str, Any]:
        return self._get("/fapi/v1/time")

    def exchange_info(self) -> dict[str, Any]:
        return self._get("/fapi/v1/exchangeInfo")

    def account(self) -> dict[str, Any]:
        return self._get("/fapi/v3/account", signed=True)
