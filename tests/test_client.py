import hashlib
import hmac
from urllib.parse import urlencode

import pytest
import requests

from eabinance.client import BinanceAPIError, BinanceDemoReadOnlyClient
from eabinance.config import DEMO_BASE_URL, Settings


class FakeResponse:
    def __init__(self, data=None, *, status_code=200, json_error=False):
        self.ok = 200 <= status_code < 400
        self.status_code = status_code
        self._data = {"serverTime": 123456} if data is None else data
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError("invalid JSON")
        return self._data


class FakeSession:
    def __init__(self, response=None, error=None):
        self.headers = {}
        self.calls = []
        self.post_calls = []
        self.delete_calls = []
        self.response = response if response is not None else FakeResponse()
        self.error = error

    def get(self, url, params=None, timeout=None, allow_redirects=True):
        self.calls.append((url, params, timeout, allow_redirects))
        if self.error:
            raise self.error
        return self.response

    def post(self, url, data=None, timeout=None, allow_redirects=True):
        self.post_calls.append((url, data, timeout, allow_redirects))
        if self.error:
            raise self.error
        return self.response

    def delete(self, url, params=None, timeout=None, allow_redirects=True):
        self.delete_calls.append((url, params, timeout, allow_redirects))
        if self.error:
            raise self.error
        return self.response


def make_client(session=None, **settings_kwargs):
    settings = Settings(api_key="demo-key", api_secret="demo-secret", **settings_kwargs)
    return BinanceDemoReadOnlyClient(
        settings,
        session=session if session is not None else FakeSession(),
        clock_ms=lambda: 1000,
    )


def test_server_time_uses_fixed_demo_endpoint_and_blocks_redirects():
    session = FakeSession()
    client = make_client(session)

    assert client.server_time() == {"serverTime": 123456}
    url, params, timeout, allow_redirects = session.calls[0]
    assert url == f"{DEMO_BASE_URL}/fapi/v1/time"
    assert params is None
    assert timeout == 10.0
    assert allow_redirects is False
    assert session.headers["X-MBX-APIKEY"] == "demo-key"


def test_settings_cannot_override_demo_base_url():
    settings = Settings(api_key="key", api_secret="secret")
    assert settings.base_url == DEMO_BASE_URL
    with pytest.raises(TypeError):
        Settings(api_key="key", api_secret="secret", base_url="https://fapi.binance.com")


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"timeout_seconds": 0}, "timeout_seconds"),
        ({"timeout_seconds": 61}, "timeout_seconds"),
        ({"recv_window_ms": 0}, "recv_window_ms"),
        ({"recv_window_ms": 60001}, "recv_window_ms"),
    ],
)
def test_settings_reject_unsafe_limits(kwargs, message):
    with pytest.raises(ValueError, match=message):
        Settings(api_key="key", api_secret="secret", **kwargs)


def test_signed_account_request_uses_fixed_demo_endpoint_and_hmac():
    session = FakeSession(FakeResponse({"assets": [], "positions": []}))
    client = make_client(session)

    client.account()

    url, params, timeout, allow_redirects = session.calls[0]
    assert url == f"{DEMO_BASE_URL}/fapi/v3/account"
    assert timeout == 10.0
    assert allow_redirects is False
    assert params["timestamp"] == 1000
    assert params["recvWindow"] == 5000
    signed_values = {key: value for key, value in params.items() if key != "signature"}
    expected = hmac.new(
        b"demo-secret", urlencode(signed_values).encode(), hashlib.sha256
    ).hexdigest()
    assert params["signature"] == expected


def test_account_config_is_a_signed_get():
    session = FakeSession(FakeResponse({"canTrade": True, "multiAssetsMargin": False}))
    client = make_client(session)

    assert client.account_config() == {"canTrade": True, "multiAssetsMargin": False}
    url, params, _, allow_redirects = session.calls[0]
    assert url == f"{DEMO_BASE_URL}/fapi/v1/accountConfig"
    assert "signature" in params
    assert allow_redirects is False


def test_open_orders_is_a_signed_get_and_accepts_list_response():
    session = FakeSession(FakeResponse([{"symbol": "BTCUSDT", "status": "NEW"}]))
    client = make_client(session)

    result = client.open_orders()

    assert result == [{"symbol": "BTCUSDT", "status": "NEW"}]
    url, params, _, allow_redirects = session.calls[0]
    assert url == f"{DEMO_BASE_URL}/fapi/v1/openOrders"
    assert params["timestamp"] == 1000
    assert "signature" in params
    assert allow_redirects is False


def test_multi_assets_mode_is_a_signed_read_only_get():
    session = FakeSession(FakeResponse({"multiAssetsMargin": False}))
    client = make_client(session)

    assert client.multi_assets_mode() == {"multiAssetsMargin": False}
    url, params, _, allow_redirects = session.calls[0]
    assert url == f"{DEMO_BASE_URL}/fapi/v1/multiAssetsMargin"
    assert "signature" in params
    assert allow_redirects is False


def test_symbol_config_reads_leverage_for_flat_symbol():
    session = FakeSession(FakeResponse([{"symbol": "CYBERUSDT", "leverage": 20}]))
    client = make_client(session)

    assert client.symbol_config("CYBERUSDT") == [{"symbol": "CYBERUSDT", "leverage": 20}]
    url, params, _, allow_redirects = session.calls[0]
    assert url == f"{DEMO_BASE_URL}/fapi/v1/symbolConfig"
    assert params["symbol"] == "CYBERUSDT"
    assert "signature" in params
    assert allow_redirects is False


def test_symbol_config_rejects_invalid_symbol():
    with pytest.raises(ValueError, match="symbol"):
        make_client().symbol_config("cyberusdt")


def test_position_mode_is_a_signed_read_only_get():
    session = FakeSession(FakeResponse({"dualSidePosition": True}))
    client = make_client(session)

    assert client.position_mode() == {"dualSidePosition": True}
    url, params, _, _ = session.calls[0]
    assert url == f"{DEMO_BASE_URL}/fapi/v1/positionSide/dual"
    assert "signature" in params


@pytest.mark.parametrize("status_code", [301, 302, 307, 308])
def test_redirects_are_rejected(status_code):
    client = make_client(FakeSession(FakeResponse(status_code=status_code)))
    with pytest.raises(BinanceAPIError, match="redirects are blocked"):
        client.server_time()


@pytest.mark.parametrize("status_code", [400, 401, 403, 418, 429, 451, 500, 503])
def test_http_errors_do_not_expose_response_body(status_code):
    client = make_client(FakeSession(FakeResponse(status_code=status_code)))
    with pytest.raises(BinanceAPIError, match=f"HTTP {status_code}") as exc:
        client.server_time()
    assert "sensitive" not in str(exc.value)


def test_invalid_json_is_rejected():
    client = make_client(FakeSession(FakeResponse(json_error=True)))
    with pytest.raises(BinanceAPIError, match="invalid JSON"):
        client.server_time()


@pytest.mark.parametrize("data", [["not", "an", "object"], "ok", 123])
def test_object_endpoint_rejects_non_object_json(data):
    client = make_client(FakeSession(FakeResponse(data)))
    with pytest.raises(BinanceAPIError, match="unexpected response type"):
        client.server_time()


def test_list_endpoint_rejects_non_object_items():
    client = make_client(FakeSession(FakeResponse(["bad-entry"])))
    with pytest.raises(BinanceAPIError, match="unexpected list response"):
        client.open_orders()


def test_transport_error_is_sanitized():
    session = FakeSession(error=requests.Timeout("https://example.test/?signature=secret"))
    client = make_client(session)
    with pytest.raises(BinanceAPIError, match="transport layer") as exc:
        client.server_time()
    assert "secret" not in str(exc.value)


def test_klines_fetches_public_candles_with_validated_parameters():
    rows = [[0, "100", "102", "99", "101", "10", 0, "1000", 20, "6", "600", "0"]]
    session = FakeSession(FakeResponse(rows))
    client = make_client(session)

    assert client.klines("BTCUSDT", "5m", 30) == rows
    url, params, _, allow_redirects = session.calls[0]
    assert url == f"{DEMO_BASE_URL}/fapi/v1/klines"
    assert params == {"symbol": "BTCUSDT", "interval": "5m", "limit": 30}
    assert allow_redirects is False


@pytest.mark.parametrize(
    ("symbol", "interval", "limit"),
    [("", "5m", 30), ("btcusdt", "5m", 30), ("BTCUSDT", "1m", 30), ("BTCUSDT", "5m", 4)],
)
def test_klines_rejects_invalid_parameters(symbol, interval, limit):
    with pytest.raises(ValueError):
        make_client().klines(symbol, interval, limit)


def test_agg_trades_uses_public_demo_endpoint_and_validated_query():
    rows = [{"a": 17, "p": "100", "q": "0.25", "T": 123456, "m": False}]
    session = FakeSession(FakeResponse(rows))
    client = make_client(session)

    assert client.agg_trades(
        "BTCUSDT", from_id=17, limit=250
    ) == rows
    url, params, _, allow_redirects = session.calls[0]
    assert url == f"{DEMO_BASE_URL}/fapi/v1/aggTrades"
    assert params == {"symbol": "BTCUSDT", "fromId": 17, "limit": 250}
    assert allow_redirects is False


@pytest.mark.parametrize(
    "kwargs",
    [
        {"from_id": -1},
        {"from_id": True},
        {"start_time": 0},
        {"end_time": True},
        {"start_time": 200, "end_time": 100},
        {"from_id": 1, "start_time": 100},
        {"limit": 0},
        {"limit": 1001},
    ],
)
def test_agg_trades_rejects_invalid_query_parameters(kwargs):
    with pytest.raises(ValueError):
        make_client().agg_trades("BTCUSDT", **kwargs)


def test_agg_trades_rejects_invalid_symbol():
    with pytest.raises(ValueError, match="symbol"):
        make_client().agg_trades("btcusdt")


def test_client_exposes_only_supported_methods():
    public_methods = {
        name
        for name in dir(BinanceDemoReadOnlyClient)
        if not name.startswith("_") and callable(getattr(BinanceDemoReadOnlyClient, name))
    }
    assert public_methods == {
        "account",
        "account_config",
        "agg_trades",
        "cancel_algo_order",
        "close_market_position",
        "commission_rate",
        "exchange_info",
        "klines",
        "mark_price",
        "multi_assets_mode",
        "open_algo_orders",
        "open_orders",
        "place_algo_order",
        "query_algo_order",
        "place_market_order",
        "position_mode",
        "position_risk",
        "query_order",
        "server_time",
        "set_leverage",
        "symbol_config",
        "ticker_price",
    }



def test_market_order_is_signed_post_to_fixed_demo_endpoint():
    session = FakeSession(FakeResponse({"orderId": 7, "status": "FILLED"}))
    client = make_client(session)
    result = client.place_market_order(
        symbol="BTCUSDT", side="BUY", quantity="0.01", client_order_id="test-entry-1"
    )
    assert result["status"] == "FILLED"
    url, data, _, allow_redirects = session.post_calls[0]
    assert url == f"{DEMO_BASE_URL}/fapi/v1/order"
    assert data["type"] == "MARKET"
    assert data["side"] == "BUY"
    assert data["newClientOrderId"] == "test-entry-1"
    assert data["signature"]
    assert allow_redirects is False


def test_protective_orders_use_new_algo_service():
    session = FakeSession(FakeResponse({"algoId": 99, "algoStatus": "NEW"}))
    client = make_client(session)
    client.place_algo_order(
        symbol="BTCUSDT", side="SELL", order_type="STOP_MARKET", trigger_price="90000"
    )
    url, data, _, _ = session.post_calls[0]
    assert url == f"{DEMO_BASE_URL}/fapi/v1/algoOrder"
    assert data["algoType"] == "CONDITIONAL"
    assert data["type"] == "STOP_MARKET"
    assert data["closePosition"] == "true"


def test_algo_cancel_uses_signed_delete():
    session = FakeSession(FakeResponse({"algoId": 99}))
    client = make_client(session)
    client.cancel_algo_order(symbol="BTCUSDT", algo_id=99)
    url, params, _, allow_redirects = session.delete_calls[0]
    assert url == f"{DEMO_BASE_URL}/fapi/v1/algoOrder"
    assert params["algoId"] == 99
    assert params["signature"]
    assert allow_redirects is False


def test_http_error_includes_safe_binance_code_and_message():
    response = FakeResponse(
        {"code": -1021, "msg": "Timestamp for this request was outside"},
        status_code=400,
    )
    client = make_client(FakeSession(response))

    with pytest.raises(BinanceAPIError) as exc:
        client.server_time()

    message = str(exc.value)
    assert "HTTP 400" in message
    assert "Binance code -1021" in message
    assert "Timestamp for this request" in message


def test_http_error_does_not_expose_other_response_fields():
    response = FakeResponse(
        {
            "code": -2019,
            "msg": "Margin is insufficient",
            "apiKey": "sensitive-key",
            "signature": "sensitive-signature",
        },
        status_code=400,
    )
    client = make_client(FakeSession(response))

    with pytest.raises(BinanceAPIError) as exc:
        client.server_time()

    message = str(exc.value)
    assert "Binance code -2019" in message
    assert "Margin is insufficient" in message
    assert "sensitive-key" not in message
    assert "sensitive-signature" not in message
    assert "apiKey" not in message
    assert "signature" not in message


def test_set_leverage_is_signed_post_to_fixed_demo_endpoint():
    session = FakeSession(FakeResponse({"symbol": "BTCUSDT", "leverage": 3}))
    client = make_client(session)

    assert client.set_leverage(symbol="BTCUSDT", leverage=3) == {
        "symbol": "BTCUSDT", "leverage": 3
    }
    url, data, _, allow_redirects = session.post_calls[0]
    assert url == f"{DEMO_BASE_URL}/fapi/v1/leverage"
    assert data["symbol"] == "BTCUSDT"
    assert data["leverage"] == 3
    assert data["signature"]
    assert allow_redirects is False


@pytest.mark.parametrize(
    ("symbol", "leverage"),
    [("btcusdt", 3), ("BTCUSDT", 0), ("BTCUSDT", 126), ("BTCUSDT", True)],
)
def test_set_leverage_rejects_invalid_parameters(symbol, leverage):
    with pytest.raises(ValueError):
        make_client().set_leverage(symbol=symbol, leverage=leverage)


def test_query_algo_order_by_client_id_uses_signed_demo_get():
    session = FakeSession(FakeResponse({
        "algoId": 99, "clientAlgoId": "sl-test-123", "algoStatus": "NEW"
    }))
    client = make_client(session)

    result = client.query_algo_order("BTCUSDT", client_algo_id="sl-test-123")

    assert result["algoId"] == 99
    url, params, _, allow_redirects = session.calls[0]
    assert url == f"{DEMO_BASE_URL}/fapi/v1/algoOrder"
    assert params["symbol"] == "BTCUSDT"
    assert params["clientAlgoId"] == "sl-test-123"
    assert params["signature"]
    assert allow_redirects is False


def test_query_algo_order_rejects_missing_or_multiple_identifiers():
    client = make_client()
    with pytest.raises(ValueError, match="exactly one"):
        client.query_algo_order("BTCUSDT")
    with pytest.raises(ValueError, match="exactly one"):
        client.query_algo_order("BTCUSDT", algo_id=1, client_algo_id="sl-test")


@pytest.mark.parametrize("client_algo_id", ["", "bad id", "x" * 37, "bad?value"])
def test_algo_client_id_rejects_invalid_format(client_algo_id):
    with pytest.raises(ValueError, match="client_algo_id"):
        make_client().place_algo_order(
            symbol="BTCUSDT", side="SELL", order_type="STOP_MARKET",
            trigger_price="90000", client_algo_id=client_algo_id,
        )


def test_protective_algo_order_includes_client_algo_id():
    session = FakeSession(FakeResponse({
        "algoId": 99, "clientAlgoId": "sl-test-123", "algoStatus": "NEW"
    }))
    client = make_client(session)
    client.place_algo_order(
        symbol="BTCUSDT", side="SELL", order_type="STOP_MARKET",
        trigger_price="90000", client_algo_id="sl-test-123",
    )
    _, data, _, _ = session.post_calls[0]
    assert data["clientAlgoId"] == "sl-test-123"

def test_idempotent_get_honors_retry_after_before_retrying(monkeypatch):
    responses = [
        FakeResponse({"code": -1003, "msg": "too many requests"}, status_code=429),
        FakeResponse({"serverTime": 456}),
    ]
    responses[0].headers = {"Retry-After": "1"}

    class SequenceSession(FakeSession):
        def get(self, url, params=None, timeout=None, allow_redirects=True):
            self.calls.append((url, params, timeout, allow_redirects))
            return responses.pop(0)

    delays = []
    monkeypatch.setattr("eabinance.client.time.sleep", delays.append)
    session = SequenceSession()
    client = make_client(session)

    assert client.server_time() == {"serverTime": 456}
    assert len(session.calls) == 2
    assert delays == [1.0]


def test_market_post_is_never_retried_after_server_error():
    session = FakeSession(FakeResponse({"code": -1001, "msg": "internal error"}, status_code=503))
    client = make_client(session)

    with pytest.raises(BinanceAPIError, match="HTTP 503"):
        client.place_market_order(
            symbol="BTCUSDT", side="BUY", quantity="0.01", client_order_id="one-shot-entry"
        )

    assert len(session.post_calls) == 1

