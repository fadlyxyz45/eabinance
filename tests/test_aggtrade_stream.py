import json

import pytest

from eabinance.aggtrade_stream import (
    DEMO_MARKET_STREAM_URL,
    AggregateTradeStream,
)
from eabinance.transaction_delta import TransactionVolumeDelta


class FakeWebSocketApp:
    def __init__(self, url, **callbacks):
        self.url = url
        self.callbacks = callbacks
        self.sent = []

    def send(self, message):
        self.sent.append(json.loads(message))


def test_stream_subscribes_in_batches_and_ingests_combined_aggtrade(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    app = FakeWebSocketApp(DEMO_MARKET_STREAM_URL)
    stream = AggregateTradeStream(
        ["ETHUSDT", "BTCUSDT"],
        store,
        app_factory=lambda url, **callbacks: FakeWebSocketApp(url, **callbacks),
    )
    app = stream._app_factory(DEMO_MARKET_STREAM_URL,
                              on_open=stream._on_open,
                              on_message=stream._on_message,
                              on_error=stream._on_error)

    app.callbacks["on_open"](app)
    assert app.url == DEMO_MARKET_STREAM_URL
    assert app.sent == [{
        "method": "SUBSCRIBE",
        "params": ["btcusdt@aggTrade", "ethusdt@aggTrade"],
        "id": 1,
    }]

    event = {
        "stream": "btcusdt@aggTrade",
        "data": {
            "e": "aggTrade", "s": "BTCUSDT", "a": 10,
            "p": "100", "q": "2", "T": 300_000, "m": False,
        },
    }
    app.callbacks["on_message"](app, json.dumps(event))
    app.callbacks["on_message"](app, json.dumps(event))

    assert stream.status()["ingested"] == 1
    assert stream.status()["duplicates"] == 1
    # WebSocket receipt alone never certifies completeness for signal use.
    bars = store.aggregate("BTCUSDT", "5m", now_ms=602_000)
    assert bars[0]["status"] == "INVALID"


def test_stream_rejects_invalid_or_excessive_symbol_sets(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    with pytest.raises(ValueError, match="uppercase alphanumeric"):
        AggregateTradeStream(["btcusdt"], store)
    with pytest.raises(ValueError, match="stream limit"):
        AggregateTradeStream(
            [f"COIN{i}USDT" for i in range(1_026)], store
        )
    with pytest.raises(ValueError, match="at least one symbol"):
        AggregateTradeStream([], store)
