import json

from eabinance import cli


class FakePreflightClient:
    def __init__(self, _settings):
        pass

    def server_time(self):
        return {"serverTime": 123}

    def exchange_info(self):
        return {"symbols": [{"symbol": "BTCUSDT"}]}

    def account_config(self):
        return {"canTrade": True}

    def account(self):
        return {
            "assets": [{
                "asset": "USDT",
                "walletBalance": "100",
                "availableBalance": "90",
            }],
            "positions": [{"symbol": "BTCUSDT", "positionAmt": "0"}],
            "availableBalance": "90",
            "totalWalletBalance": "100",
        }

    def open_orders(self):
        return []

    def open_algo_orders(self):
        return [{
            "symbol": "ETHUSDT",
            "algoId": 12,
            "algoStatus": "NEW",
        }]

    def position_mode(self):
        return {"dualSidePosition": False}

    def multi_assets_mode(self):
        return {"multiAssetsMargin": False}


def test_preflight_reports_regular_and_conditional_open_orders(monkeypatch, capsys):
    monkeypatch.setattr(cli.Settings, "from_env", lambda: object())
    monkeypatch.setattr(cli, "BinanceDemoReadOnlyClient", FakePreflightClient)

    assert cli.main() == 0
    output = json.loads(capsys.readouterr().out)

    assert output["open_order_count"] == 0
    assert output["open_order_symbols"] == []
    assert output["open_algo_order_count"] == 1
    assert output["open_algo_order_symbols"] == ["ETHUSDT"]
    assert output["order_execution"] == "NOT CALLED"
