"""Demo USD-M Futures aggregate-trade WebSocket collector.

This component records raw aggTrade events only. It deliberately does not
mark data reconciled: REST backfill must prove aggregate-ID continuity before
TransactionVolumeDelta bars can become eligible for strategy use.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable, Iterable
from typing import Any

import websocket

from eabinance.transaction_delta import TransactionVolumeDelta

DEMO_MARKET_STREAM_URL = "wss://fstream.binancefuture.com/market/stream"
MAX_STREAMS_PER_SUBSCRIPTION = 200
MAX_STREAMS_PER_CONNECTION = 1_024


class AggregateTradeStream:
    """Collect public Demo aggTrade streams into the durable transaction store."""

    def __init__(
        self,
        symbols: Iterable[str],
        store: TransactionVolumeDelta,
        *,
        app_factory: Callable[..., Any] | None = None,
        reconnect_delay_seconds: float = 2.0,
    ) -> None:
        normalized = sorted(set(symbols))
        if not normalized:
            raise ValueError("at least one symbol is required for aggTrade collection")
        if any(
            not isinstance(symbol, str)
            or not symbol
            or not symbol.isalnum()
            or symbol != symbol.upper()
            for symbol in normalized
        ):
            raise ValueError("symbols must be uppercase alphanumeric Binance symbols")
        if len(normalized) > MAX_STREAMS_PER_CONNECTION:
            raise ValueError("symbol count exceeds the Binance WebSocket stream limit")
        if reconnect_delay_seconds <= 0:
            raise ValueError("reconnect delay must be positive")
        self.symbols = tuple(normalized)
        self.store = store
        self._app_factory = app_factory or websocket.WebSocketApp
        self._reconnect_delay = reconnect_delay_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._app: Any | None = None
        self._lock = threading.Lock()
        self.last_error: str | None = None
        self.ingested = 0
        self.duplicates = 0
        self.ingest_failures = 0

    def _on_open(self, app: Any) -> None:
        for batch_number, offset in enumerate(
            range(0, len(self.symbols), MAX_STREAMS_PER_SUBSCRIPTION), start=1
        ):
            batch = self.symbols[offset:offset + MAX_STREAMS_PER_SUBSCRIPTION]
            request = {
                "method": "SUBSCRIBE",
                "params": [f"{symbol.lower()}@aggTrade" for symbol in batch],
                "id": batch_number,
            }
            app.send(json.dumps(request))

    def _on_message(self, _app: Any, message: str) -> None:
        try:
            envelope = json.loads(message)
            payload = envelope.get("data", envelope)
            if not isinstance(payload, dict) or payload.get("e") != "aggTrade":
                return
            symbol = payload.get("s")
            if not isinstance(symbol, str) or symbol not in self.symbols:
                raise ValueError("aggTrade event contains an unsubscribed symbol")
            inserted = self.store.ingest(symbol, payload, source="websocket")
            with self._lock:
                if inserted:
                    self.ingested += 1
                else:
                    self.duplicates += 1
        except sqlite3.Error as exc:
            # A failed durable write must be visible and must not kill the
            # collector callback. The next event's aggregate-ID jump, or the
            # periodic REST reconciliation, will recover the missed trade.
            with self._lock:
                self.ingest_failures += 1
                self.last_error = f"SQLite ingest failure: {type(exc).__name__}"
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            with self._lock:
                self.last_error = f"Rejected aggTrade event: {exc}"

    def _on_error(self, _app: Any, error: Any) -> None:
        with self._lock:
            self.last_error = f"WebSocket error: {type(error).__name__}"

    def _run(self) -> None:
        while not self._stop.is_set():
            app = None
            try:
                app = self._app_factory(
                    DEMO_MARKET_STREAM_URL,
                    on_open=self._on_open,
                    on_message=self._on_message,
                    on_error=self._on_error,
                )
                with self._lock:
                    self._app = app
                app.run_forever(ping_interval=120, ping_timeout=30)
            except (websocket.WebSocketException, OSError, RuntimeError, TypeError, ValueError, sqlite3.Error) as exc:
                self._on_error(app, exc)
            finally:
                with self._lock:
                    self._app = None
            if not self._stop.is_set():
                self._stop.wait(self._reconnect_delay)

    def start(self) -> None:
        """Start the reconnecting collector in a daemon thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="eabinance-aggtrade-stream", daemon=True
        )
        self._thread.start()

    def stop(self, timeout_seconds: float = 5.0) -> None:
        """Request shutdown and close the active socket."""
        self._stop.set()
        with self._lock:
            app = self._app
        if app is not None:
            app.close()
        if self._thread is not None:
            self._thread.join(timeout_seconds)

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": bool(self._thread and self._thread.is_alive()),
                "symbols": len(self.symbols),
                "ingested": self.ingested,
                "duplicates": self.duplicates,
                "ingest_failures": self.ingest_failures,
                "last_error": self.last_error,
                "reconciliation": "REQUIRED_BEFORE_SIGNAL_USE",
            }
