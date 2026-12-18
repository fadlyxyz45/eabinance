from eabinance.demo_test import run_demo_test
from eabinance.executor import ExecutionError


class FakeDemoTestClient:
    def __init__(self, *, positions=None, regular=None, algos=None):
        self.positions = positions or []
        self.regular = regular or []
        self.algos = algos or []

    def position_mode(self):
        return {"dualSidePosition": False}

    def multi_assets_mode(self):
        return {"multiAssetsMargin": False}

    def account_config(self):
        return {"canTrade": True}

    def account(self):
        return {"positions": self.positions}

    def open_orders(self):
        return self.regular

    def open_algo_orders(self, symbol=None):
        return [
            order for order in self.algos
            if symbol is None or order.get("symbol") == symbol
        ]

    def position_risk(self):
        return self.positions


def test_demo_test_requires_clean_account():
    client = FakeDemoTestClient(positions=[{"symbol": "BTCUSDT", "positionAmt": "0.1"}])
    try:
        run_demo_test(client)
    except ExecutionError as exc:
        assert "zero existing open positions" in str(exc)
    else:
        raise AssertionError("existing position must block one-shot test")


def test_demo_test_requires_empty_conditional_orders():
    client = FakeDemoTestClient(algos=[{"symbol": "BTCUSDT", "algoId": 7}])
    try:
        run_demo_test(client)
    except ExecutionError as exc:
        assert "zero existing Algo Orders" in str(exc)
    else:
        raise AssertionError("existing Algo Order must block one-shot test")
