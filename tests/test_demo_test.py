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


def test_demo_test_rejects_existing_position_without_protective_bracket():
    client = FakeDemoTestClient(positions=[{"symbol": "BTCUSDT", "positionAmt": "0.1"}])
    try:
        run_demo_test(client)
    except ExecutionError as exc:
        assert "lacks protective Algo Orders" in str(exc)
    else:
        raise AssertionError("unprotected existing position must block capacity test")


def test_demo_test_requires_empty_conditional_orders():
    client = FakeDemoTestClient(algos=[{"symbol": "BTCUSDT", "algoId": 7}])
    try:
        run_demo_test(client)
    except ExecutionError as exc:
        assert "zero existing open positions" not in str(exc)
        assert "Unassociated Algo Order" in str(exc)
    else:
        raise AssertionError("existing Algo Order must block capacity test")


def test_demo_test_executes_at_most_three_candidates_and_verifies_all_positions(monkeypatch):
    from eabinance import demo_test

    client = FakeDemoTestClient()
    candidates = [
        {"symbol": "AAAUSDT", "direction": "LONG", "score": "0.9"},
        {"symbol": "BBBUSDT", "direction": "SHORT", "score": "0.8"},
        {"symbol": "CCCUSDT", "direction": "LONG", "score": "0.7"},
        {"symbol": "DDDUSDT", "direction": "SHORT", "score": "0.6"},
    ]
    monkeypatch.setattr(
        demo_test,
        "scan_market",
        lambda _client: {
            "symbols_scanned": 744,
            "selected_candidates": candidates,
        },
    )

    def execute(_client, selected):
        assert [item["symbol"] for item in selected] == [
            "AAAUSDT", "BBBUSDT", "CCCUSDT"
        ]
        for index, item in enumerate(selected, start=1):
            amount = str(index) if item["direction"] == "LONG" else f"-{index}"
            closing_side = "SELL" if amount.startswith("-") is False else "BUY"
            client.positions.append({
                "symbol": item["symbol"],
                "positionAmt": amount,
            })
            client.algos.extend([
                {
                    "symbol": item["symbol"], "algoId": index * 10,
                    "orderType": "STOP_MARKET", "side": closing_side,
                    "algoStatus": "NEW", "closePosition": "true",
                },
                {
                    "symbol": item["symbol"], "algoId": index * 10 + 1,
                    "orderType": "TAKE_PROFIT_MARKET", "side": closing_side,
                    "algoStatus": "NEW", "closePosition": "true",
                },
            ])
        return [
            {"symbol": item["symbol"], "status": "FILLED_AND_PROTECTED"}
            for item in selected
        ]

    class FakePositionManager:
        def __init__(self):
            pass

        def monitor(self, _client, *, symbols=None):
            assert symbols == {"AAAUSDT", "BBBUSDT", "CCCUSDT"}
            return [{"status": "STOP_UNCHANGED"}]

    monkeypatch.setattr(demo_test, "execute_candidates", execute)
    monkeypatch.setattr(demo_test, "PositionManager", FakePositionManager)

    result = run_demo_test(client, max_orders=3)

    assert result["status"] == "DEMO_POSITIONS_FILLED_AND_PROTECTED"
    assert result["open_position_count"] == 3
    assert result["remaining_position_slots"] == 0
    assert len(result["execution_results"]) == 3
    assert len(result["verified_open_positions"]) == 3


def test_demo_test_allows_two_new_positions_while_preserving_existing_protected_position(monkeypatch):
    from eabinance import demo_test

    client = FakeDemoTestClient(
        positions=[{
            "symbol": "WALUSDT", "positionAmt": "7109",
            "positionSide": "BOTH",
        }],
        algos=[
            {
                "symbol": "WALUSDT", "algoId": 100, "orderType": "STOP_MARKET",
                "side": "SELL", "algoStatus": "NEW", "closePosition": True,
            },
            {
                "symbol": "WALUSDT", "algoId": 101, "orderType": "TAKE_PROFIT_MARKET",
                "side": "SELL", "algoStatus": "NEW", "closePosition": True,
            },
        ],
    )
    candidates = [
        {"symbol": "WALUSDT", "direction": "LONG"},
        {"symbol": "AAAUSDT", "direction": "SHORT"},
        {"symbol": "BBBUSDT", "direction": "LONG"},
        {"symbol": "CCCUSDT", "direction": "SHORT"},
    ]
    monkeypatch.setattr(
        demo_test, "scan_market",
        lambda _client: {"symbols_scanned": 744, "selected_candidates": candidates},
    )
    manager_calls = []

    def execute(_client, selected):
        assert [item["symbol"] for item in selected] == ["AAAUSDT", "BBBUSDT"]
        for index, item in enumerate(selected, start=1):
            amount = "-1" if index == 1 else "2"
            closing_side = "BUY" if amount.startswith("-") else "SELL"
            client.positions.append({
                "symbol": item["symbol"], "positionAmt": amount,
                "positionSide": "BOTH",
            })
            client.algos.extend([
                {
                    "symbol": item["symbol"], "algoId": index * 10,
                    "orderType": "STOP_MARKET", "side": closing_side,
                    "algoStatus": "NEW", "closePosition": True,
                },
                {
                    "symbol": item["symbol"], "algoId": index * 10 + 1,
                    "orderType": "TAKE_PROFIT_MARKET", "side": closing_side,
                    "algoStatus": "NEW", "closePosition": True,
                },
            ])
        return [
            {"symbol": item["symbol"], "status": "FILLED_AND_PROTECTED"}
            for item in selected
        ]

    class ScopedPositionManager:
        def __init__(self):
            pass

        def monitor(self, _client, *, symbols=None):
            manager_calls.append(symbols)
            return [{"status": "STOP_UNCHANGED"}]

    monkeypatch.setattr(demo_test, "execute_candidates", execute)
    monkeypatch.setattr(demo_test, "PositionManager", ScopedPositionManager)

    result = run_demo_test(client, max_orders=2)

    assert result["status"] == "DEMO_POSITIONS_FILLED_AND_PROTECTED"
    assert result["open_position_count"] == 3
    assert result["remaining_position_slots"] == 0
    assert manager_calls == [{"AAAUSDT", "BBBUSDT"}]
    assert [order["algoId"] for order in client.algos if order["symbol"] == "WALUSDT"] == [100, 101]
    assert client.positions[0]["positionAmt"] == "7109"


def test_demo_test_rejects_mis_sided_existing_protection_before_scan(monkeypatch):
    from eabinance import demo_test

    client = FakeDemoTestClient(
        positions=[{"symbol": "WALUSDT", "positionAmt": "7109"}],
        algos=[
            {
                "symbol": "WALUSDT", "algoId": 100, "orderType": "STOP_MARKET",
                "side": "BUY", "algoStatus": "NEW", "closePosition": True,
            },
            {
                "symbol": "WALUSDT", "algoId": 101, "orderType": "TAKE_PROFIT_MARKET",
                "side": "SELL", "algoStatus": "NEW", "closePosition": True,
            },
        ],
    )
    monkeypatch.setattr(
        demo_test, "scan_market",
        lambda _client: (_ for _ in ()).throw(AssertionError("scan must not run")),
    )
    try:
        run_demo_test(client, max_orders=2)
    except ExecutionError as exc:
        assert "unrecognized or incorrectly sided Algo Order" in str(exc)
    else:
        raise AssertionError("incorrectly sided protection must block execution")


def test_demo_test_does_not_run_manager_or_exceed_cap_when_no_candidates(monkeypatch):
    from eabinance import demo_test

    client = FakeDemoTestClient()
    monkeypatch.setattr(
        demo_test,
        "scan_market",
        lambda _client: {"symbols_scanned": 744, "selected_candidates": []},
    )
    monkeypatch.setattr(
        demo_test,
        "execute_candidates",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not execute")),
    )

    result = run_demo_test(client)

    assert result["status"] == "NO_SIGNAL"
    assert result["order_submitted"] is False
    assert result["open_position_count"] == 0



def test_demo_test_honors_one_order_limit(monkeypatch):
    from eabinance import demo_test

    client = FakeDemoTestClient()
    candidates = [
        {"symbol": "AAAUSDT", "direction": "LONG"},
        {"symbol": "BBBUSDT", "direction": "SHORT"},
    ]
    monkeypatch.setattr(
        demo_test,
        "scan_market",
        lambda _client: {"symbols_scanned": 744, "selected_candidates": candidates},
    )
    selected_symbols = []

    def execute(_client, selected):
        selected_symbols.extend(item["symbol"] for item in selected)
        return []

    monkeypatch.setattr(demo_test, "execute_candidates", execute)
    result = run_demo_test(client)

    assert selected_symbols == ["AAAUSDT"]
    assert result["max_orders_requested"] == 1
    assert result["order_submitted"] is False


def test_demo_test_rejects_invalid_order_limit():
    client = FakeDemoTestClient()
    for invalid in (0, 4, True, "1"):
        try:
            run_demo_test(client, max_orders=invalid)
        except (TypeError, ValueError) as exc:
            assert "max_orders" in str(exc)
            if isinstance(invalid, (bool, str)):
                assert isinstance(exc, TypeError)
            else:
                assert isinstance(exc, ValueError)
        else:
            raise AssertionError(f"invalid max_orders value accepted: {invalid!r}")


def test_targeted_demo_test_executes_only_requested_candidate_and_preserves_existing_position(monkeypatch):
    from eabinance import demo_test

    client = FakeDemoTestClient(
        positions=[{
            "symbol": "WALUSDT", "positionAmt": "7109", "positionSide": "BOTH",
        }],
        algos=[
            {
                "symbol": "WALUSDT", "algoId": 100, "orderType": "STOP_MARKET",
                "side": "SELL", "algoStatus": "NEW", "closePosition": True,
            },
            {
                "symbol": "WALUSDT", "algoId": 101, "orderType": "TAKE_PROFIT_MARKET",
                "side": "SELL", "algoStatus": "NEW", "closePosition": True,
            },
        ],
    )
    monkeypatch.setattr(
        demo_test, "scan_market",
        lambda _client: (_ for _ in ()).throw(AssertionError("targeted mode must not scan")),
    )
    selected = []

    def execute(_client, candidates):
        selected.extend(candidates)
        client.positions.append({
            "symbol": "BTCUSDT", "positionAmt": "-0.01", "positionSide": "BOTH",
        })
        client.algos.extend([
            {
                "symbol": "BTCUSDT", "algoId": 200, "orderType": "STOP_MARKET",
                "side": "BUY", "algoStatus": "NEW", "closePosition": True,
            },
            {
                "symbol": "BTCUSDT", "algoId": 201, "orderType": "TAKE_PROFIT_MARKET",
                "side": "BUY", "algoStatus": "NEW", "closePosition": True,
            },
        ])
        return [{"symbol": "BTCUSDT", "status": "FILLED_AND_PROTECTED"}]

    class ScopedPositionManager:
        def monitor(self, _client, *, symbols=None):
            assert symbols == {"BTCUSDT"}
            return [{"status": "STOP_UNCHANGED"}]

    monkeypatch.setattr(demo_test, "execute_candidates", execute)
    monkeypatch.setattr(demo_test, "PositionManager", ScopedPositionManager)

    result = run_demo_test(client, max_orders=1, symbol="BTCUSDT", direction="SHORT")

    assert selected == [{"symbol": "BTCUSDT", "direction": "SHORT"}]
    assert result["requested_candidate"] == {"symbol": "BTCUSDT", "direction": "SHORT"}
    assert result["symbols_scanned"] is None
    assert result["status"] == "DEMO_POSITIONS_FILLED_AND_PROTECTED"
    assert client.positions[0]["positionAmt"] == "7109"
    assert [order["algoId"] for order in client.algos if order["symbol"] == "WALUSDT"] == [100, 101]


def test_targeted_demo_test_requires_symbol_and_direction_together():
    client = FakeDemoTestClient()
    try:
        run_demo_test(client, symbol="BTCUSDT")
    except ValueError as exc:
        assert "supplied together" in str(exc)
    else:
        raise AssertionError("partial targeted candidate must be rejected")


def test_targeted_demo_test_rejects_existing_target_position_or_algo_before_execution(monkeypatch):
    from eabinance import demo_test

    client = FakeDemoTestClient(
        positions=[{"symbol": "BTCUSDT", "positionAmt": "-0.01"}],
    )
    monkeypatch.setattr(
        demo_test, "execute_candidates",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not execute")),
    )
    try:
        run_demo_test(client, symbol="BTCUSDT", direction="SHORT")
    except ExecutionError as exc:
        assert "already has a position or open Algo Order" in str(exc)
    else:
        raise AssertionError("existing target exposure must block targeted entry")



def test_demo_test_accepts_explicit_close_all_market_algo_orders():
    from eabinance.demo_test import _validate_position_protection

    positions = [{"symbol": "DEXEUSDT", "positionAmt": "-12.5"}]
    algo_orders = [
        {
            "algoId": 501,
            "algoType": "CONDITIONAL",
            "orderType": "STOP_MARKET",
            "symbol": "DEXEUSDT",
            "side": "BUY",
            "algoStatus": "NEW",
            "closePosition": True,
        },
        {
            "algoId": 502,
            "algoType": "CONDITIONAL",
            "orderType": "TAKE_PROFIT_MARKET",
            "symbol": "DEXEUSDT",
            "side": "BUY",
            "algoStatus": "NEW",
            "closePosition": True,
        },
    ]

    _validate_position_protection(positions, algo_orders)


def test_demo_test_does_not_treat_conditional_limit_orders_as_close_all_market_protection():
    from eabinance.demo_test import _validate_position_protection

    positions = [{"symbol": "DEXEUSDT", "positionAmt": "-12.5"}]
    algo_orders = [
        {
            "algoType": "CONDITIONAL",
            "orderType": "STOP",
            "symbol": "DEXEUSDT",
            "side": "BUY",
            "algoStatus": "NEW",
            "closePosition": True,
        },
        {
            "algoType": "CONDITIONAL",
            "orderType": "TAKE_PROFIT",
            "symbol": "DEXEUSDT",
            "side": "BUY",
            "algoStatus": "NEW",
            "closePosition": True,
        },
    ]

    try:
        _validate_position_protection(positions, algo_orders)
    except ExecutionError as exc:
        assert "unrecognized or incorrectly sided Algo Order" in str(exc)
    else:
        raise AssertionError("conditional limit types must not satisfy close-all market protection")


def test_demo_test_rejects_algo_order_without_explicit_open_status():
    from eabinance.demo_test import _validate_position_protection

    positions = [{"symbol": "DEXEUSDT", "positionAmt": "12.5"}]
    algo_orders = [
        {
            "algoType": "CONDITIONAL",
            "orderType": "STOP",
            "symbol": "DEXEUSDT",
            "side": "SELL",
            "closePosition": True,
        },
        {
            "algoType": "CONDITIONAL",
            "orderType": "TAKE_PROFIT",
            "symbol": "DEXEUSDT",
            "side": "SELL",
            "algoStatus": "NEW",
            "closePosition": True,
        },
    ]

    try:
        _validate_position_protection(positions, algo_orders)
    except ExecutionError as exc:
        assert "status=missing" in str(exc)
    else:
        raise AssertionError("Algo Order without explicit open status must fail closed")


def test_read_only_diagnostic_scans_without_calling_executor(monkeypatch):
    from eabinance import demo_test

    client = FakeDemoTestClient()
    monkeypatch.setattr(
        demo_test,
        "scan_market",
        lambda _client: {
            "symbols_scanned": 528,
            "selected_candidates": [{"symbol": "AAAUSDT", "direction": "SHORT"}],
            "transaction_data_rejection_reasons": {"insufficient_bars": 528},
        },
    )
    monkeypatch.setattr(
        demo_test,
        "execute_candidates",
        lambda *_args: (_ for _ in ()).throw(AssertionError("read-only mode must never execute")),
    )

    result = run_demo_test(client, max_orders=3, read_only=True)

    assert result["status"] == "READ_ONLY_DIAGNOSTIC"
    assert result["order_submitted"] is False
    assert result["symbols_scanned"] == 528
    assert result["candidate_count"] == 1
    assert result["scan_diagnostics"]["transaction_data_rejection_reasons"] == {
        "insufficient_bars": 528
    }
