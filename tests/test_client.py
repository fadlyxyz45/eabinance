import hashlib
import hmac
from urllib.parse import urlencode

from eabinance.client import BinanceDemoReadOnlyClient
from eabinance.config import Settings


class FakeResponse:
    ok = True
    status_code = 200
    text = ""

    def json(self):
        return {"serverTime": 123456}


class FakeSession:
    def __init__(self):
        self.headers = {}
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params, timeout))
        return FakeResponse()


def test_server_time_uses_demo_endpoint_and_get_only():
    session = FakeSession()
    settings = Settings(api_key="demo-key", api_secret="demo-secret")
    client = BinanceDemoReadOnlyClient(settings, session=session)

    assert client.server_time() == {"serverTime": 123456}
    assert session.calls[0][0] == "https://demo-fapi.binance.com/fapi/v1/time"
    assert session.calls[0][1] is None
    assert session.headers["X-MBX-APIKEY"] == "demo-key"


def test_account_request_is_signed():
    session = FakeSession()
    settings = Settings(api_key="demo-key", api_secret="demo-secret")
    client = BinanceDemoReadOnlyClient(settings, session=session, clock_ms=lambda: 1000)

    client.account()

    url, params, timeout = session.calls[0]
    assert url.endswith("/fapi/v3/account")
    assert timeout == settings.timeout_seconds
    assert params["timestamp"] == 1000
    assert params["recvWindow"] == 5000
    signed_values = {key: value for key, value in params.items() if key != "signature"}
    expected = hmac.new(
        b"demo-secret", urlencode(signed_values).encode(), hashlib.sha256
    ).hexdigest()
    assert params["signature"] == expected
