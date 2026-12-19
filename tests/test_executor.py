from decimal import Decimal

import pytest

from eabinance.client import BinanceAPIError
from eabinance.executor import ExecutionError, _filters, execute_candidate, execute_candidates


def candle_rows(interval="5m", *, open_price="100", close_price="101", taker_buy="60"):
    step = 300_000 if interval == "5m" else 900_000
    server_time = 11_900_000
    base = server_time - (12 * step) - 60_000 + 1
    return [
        [base + i * step, open_price, "102", "99", close_price, "100",
         base + (i + 1) * step - 1, "0", 10, taker_buy, "0", "0"]
        for i in range(13)
    ]


class FakeClient:
    def __init__(self, *, fail_tp=False, positions=None, available_balance="100"):
        self.fail_tp = fail_tp
        self.positions = positions or []
        self.available_balance = available_balance
        self.posts = []
        self.leverage_updates = []
        self.canceled = []
        self.closed = []
        self.algos = {}

    def server_time(self):
        return {"serverTime": 11_900_000}

    def position_mode(self):
        return {"dualSidePosition": False}

    def multi_assets_mode(self):
        return {"multiAssetsMargin": False}

    def account_config(self):
        return {"canTrade": True, "multiAssetsMargin": False}

    def account(self):
        account = {"positions": self.positions}
        if self.available_balance is not None:
            account["availableBalance"] = self.available_balance
        return account

    def open_orders(self):
        return []

    def open_algo_orders(self, symbol=None):
        return []

    def exchange_info(self):
        return {
            "symbols": [{
                "symbol": "BTCUSDT",
                "status": "TRADING",
                "contractType": "PERPETUAL",
                "filters": [
                    {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "1000"},
                    {"filterType": "PRICE_FILTER", "tickSize": "0.1"},
                    {"filterType": "MIN_NOTIONAL", "notional": "5"},
                ],
            }]
        }

    def set_leverage(self, *, symbol, leverage):
        self.leverage_updates.append({"symbol": symbol, "leverage": leverage})
        return {"symbol": symbol, "leverage": leverage}

    def position_risk(self):
        if self.closed:
            return [{"symbol": "BTCUSDT", "leverage": "3", "positionAmt": "0", "positionInitialMargin": "0"}]
        return [{
            "symbol": "BTCUSDT", "leverage": "3",
            "positionAmt": "0.5", "positionInitialMargin": "50",
        }]

    def ticker_price(self, symbol):
        return {"symbol": symbol, "price": "100"}

    def mark_price(self, symbol):
        return {"symbol": symbol, "markPrice": "100"}

    def place_market_order(self, **kwargs):
        self.posts.append(("MARKET", kwargs))
        return {"orderId": 1, "status": "FILLED", "executedQty": "5", "avgPrice": "100"}

    def commission_rate(self, symbol):
        return {"takerCommissionRate": "0.0004"}

    def klines(self, symbol, interval, limit):
        return candle_rows(interval)

    def place_algo_order(self, **kwargs):
        self.posts.append((kwargs["order_type"], kwargs))
        if self.fail_tp and kwargs["order_type"] == "TAKE_PROFIT_MARKET":
            raise RuntimeError("simulated TP rejection")
        algo_id = 22 if kwargs["order_type"] == "STOP_MARKET" else 23
        order = {
            "algoId": algo_id,
            "clientAlgoId": kwargs.get("client_algo_id"),
            "algoStatus": "NEW",
        }
        self.algos[kwargs.get("client_algo_id")] = order
        return order

    def query_algo_order(self, symbol, *, algo_id=None, client_algo_id=None):
        order = self.algos.get(client_algo_id)
        if order is None:
            raise BinanceAPIError("Binance Demo returned HTTP 400; Binance code -2013; Order does not exist.")
        return dict(order)

    def cancel_algo_order(self, **kwargs):
        self.canceled.append(kwargs)
        for order in self.algos.values():
            if order["algoId"] == kwargs["algo_id"]:
                order["algoStatus"] = "CANCELED"
        return {"algoId": kwargs["algo_id"]}

    def close_market_position(self, **kwargs):
        self.closed.append(kwargs)
        return {"status": "FILLED"}


def test_market_candidate_fills_and_gets_both_protective_orders():
    client = FakeClient()
    result = execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})
    assert result["status"] == "FILLED_AND_PROTECTED"
    assert result["average_fill_price"] == "100"
    assert client.leverage_updates == [{"symbol": "BTCUSDT", "leverage": 3}]
    assert result["current_leverage"] == "3"
    assert result["target_leverage"] == 3
    assert client.leverage_updates == [{"symbol": "BTCUSDT", "leverage": 3}]
    assert result["margin_target_usdt"] == "50"
    assert Decimal(result["net_reward_risk"]) >= Decimal(2)
    assert [item[0] for item in client.posts] == [
        "MARKET", "STOP_MARKET", "TAKE_PROFIT_MARKET"
    ]



def test_unknown_market_submission_reconciles_and_closes_live_exposure():
    class UnknownSubmissionClient(FakeClient):
        def place_market_order(self, **kwargs):
            self.posts.append(("MARKET", kwargs))
            raise BinanceAPIError("Binance Demo POST outcome is unknown")

        def query_order(self, symbol, order_id=None, client_order_id=None):
            raise BinanceAPIError("order lookup temporarily unavailable")

    client = UnknownSubmissionClient()
    with pytest.raises(ExecutionError, match="exchange position was reconciled"):
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert len(client.closed) == 1
    assert client.closed[0]["side"] == "SELL"


def test_partial_market_fill_is_protected_instead_of_left_open():
    class PartialFillClient(FakeClient):
        def place_market_order(self, **kwargs):
            self.posts.append(("MARKET", kwargs))
            return {
                "orderId": 2,
                "status": "PARTIALLY_FILLED",
                "executedQty": "2",
                "avgPrice": "100",
            }

    client = PartialFillClient()
    result = execute_candidate(
        client, {"symbol": "BTCUSDT", "direction": "LONG"}
    )

    assert result["status"] == "PARTIALLY_FILLED_AND_PROTECTED"
    assert result["order_status"] == "PARTIALLY_FILLED"
    assert result["executed_quantity"] == "2"
    assert [item[0] for item in client.posts] == [
        "MARKET", "STOP_MARKET", "TAKE_PROFIT_MARKET"
    ]

def test_invalid_market_fill_quantity_reconciles_and_closes_live_exposure():
    class InvalidQuantityClient(FakeClient):
        def place_market_order(self, **kwargs):
            self.posts.append(("MARKET", kwargs))
            return {
                "orderId": 3,
                "status": "FILLED",
                "executedQty": "NaN",
                "avgPrice": "100",
            }

    client = InvalidQuantityClient()
    with pytest.raises(ExecutionError, match="did not confirm a valid fill quantity"):
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert len(client.closed) == 1
    assert client.closed[0]["side"] == "SELL"


def test_invalid_market_fill_price_reconciles_and_closes_live_exposure():
    class InvalidPriceClient(FakeClient):
        def place_market_order(self, **kwargs):
            self.posts.append(("MARKET", kwargs))
            return {
                "orderId": 4,
                "status": "FILLED",
                "executedQty": "5",
                "avgPrice": "NaN",
            }

    client = InvalidPriceClient()
    with pytest.raises(ExecutionError, match="fill price is invalid or unavailable"):
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert len(client.closed) == 1
    assert client.closed[0]["side"] == "SELL"


def test_global_three_position_cap_prevents_market_order():
    client = FakeClient(positions=[
        {"symbol": "AUSDT", "positionAmt": "1"},
        {"symbol": "BUSDT", "positionAmt": "-1"},
        {"symbol": "CUSDT", "positionAmt": "2"},
    ])
    result = execute_candidate(client, {"symbol": "BTCUSDT", "direction": "SHORT"})
    assert result["status"] == "SKIPPED"
    assert not client.posts


def test_protective_order_failure_cancels_stop_and_emergency_closes():
    client = FakeClient(fail_tp=True)
    with pytest.raises(ExecutionError, match="emergency close was submitted"):
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})
    assert client.canceled == [{"symbol": "BTCUSDT", "algo_id": 22}]
    assert len(client.closed) == 1
    assert client.closed[0]["side"] == "SELL"
    assert client.closed[0]["quantity"] == "0.5"


def test_entry_is_blocked_when_binance_does_not_confirm_three_x():
    class WrongLeverageClient(FakeClient):
        def set_leverage(self, *, symbol, leverage):
            self.leverage_updates.append({"symbol": symbol, "leverage": leverage})
            return {"symbol": symbol, "leverage": 5}

    client = WrongLeverageClient()
    with pytest.raises(ExecutionError, match="did not confirm 3x leverage"):
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})
    assert client.leverage_updates == [{"symbol": "BTCUSDT", "leverage": 3}]
    assert client.posts == []

def test_protection_failure_preserves_safe_binance_api_diagnostic():
    class BinanceRejectingClient(FakeClient):
        def place_algo_order(self, **kwargs):
            self.posts.append((kwargs["order_type"], kwargs))
            if kwargs["order_type"] == "STOP_MARKET":
                raise BinanceAPIError(
                    "Binance Demo returned HTTP 400; Binance code -4130; "
                    "The closePosition order conflicts with an existing order."
                )
            return {"algoId": 23, "algoStatus": "NEW"}

    client = BinanceRejectingClient()
    with pytest.raises(ExecutionError) as exc:
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    message = str(exc.value)
    assert "Binance code -4130" in message
    assert "closePosition order conflicts" in message
    assert "emergency close was submitted" in message
    assert len(client.closed) == 1

def test_uncertain_emergency_close_is_reconciled_without_retry():
    class CloseResponseLostClient(FakeClient):
        def close_market_position(self, **kwargs):
            self.closed.append(kwargs)
            raise BinanceAPIError("Binance Demo POST outcome is unknown")

    client = CloseResponseLostClient(fail_tp=True)
    with pytest.raises(ExecutionError, match="emergency close was submitted and exchange-confirmed flat"):
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert len(client.closed) == 1
    assert client.canceled == [{"symbol": "BTCUSDT", "algo_id": 22}]


def test_uncertain_emergency_close_keeps_stop_when_exchange_still_reports_position():
    class CloseResponseLostAndStillOpenClient(FakeClient):
        def position_risk(self):
            return [{"symbol": "BTCUSDT", "positionAmt": "0.5"}]

        def close_market_position(self, **kwargs):
            self.closed.append(kwargs)
            raise BinanceAPIError("Binance Demo POST outcome is unknown")

    client = CloseResponseLostAndStillOpenClient(fail_tp=True)
    with pytest.raises(ExecutionError, match="emergency close was not confirmed"):
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert len(client.closed) == 1
    assert client.canceled == []


def test_emergency_close_requires_exchange_confirmation_that_position_is_flat():
    class CloseNotEffectiveClient(FakeClient):
        def position_risk(self):
            return [{"symbol": "BTCUSDT", "positionAmt": "0.5"}]

    client = CloseNotEffectiveClient(fail_tp=True)
    with pytest.raises(ExecutionError, match="emergency close was not confirmed") as exc:
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert "positionAmt=0.5" in str(exc.value)
    assert len(client.closed) == 1
    # The accepted STOP_MARKET must remain active when the close is unconfirmed.
    assert client.canceled == []



def test_invalid_stop_trigger_is_blocked_before_algo_submission_and_emergency_closes():
    class CrossedStopClient(FakeClient):
        def mark_price(self, symbol):
            return {"symbol": symbol, "markPrice": "96"}

    client = CrossedStopClient()
    with pytest.raises(ExecutionError, match="STOP_MARKET trigger.*not valid against current MARK_PRICE"):
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert [item[0] for item in client.posts] == ["MARKET"]
    assert len(client.closed) == 1
    assert client.closed[0]["side"] == "SELL"


def test_market_order_sizing_prefers_market_lot_size_filter():
    step, minimum, maximum, tick, notional = _filters({
        "filters": [
            {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "1000"},
            {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.1", "minQty": "0.1", "maxQty": "100"},
            {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
            {"filterType": "MIN_NOTIONAL", "notional": "5"},
        ]
    })
    assert (step, minimum, maximum, tick, notional) == (
        Decimal("0.1"), Decimal("0.1"), Decimal(100),
        Decimal("0.01"), Decimal(5),
    )

def test_market_order_sizing_falls_back_when_market_lot_minimum_is_zero():
    step, minimum, maximum, tick, notional = _filters({
        "filters": [
            {"filterType": "LOT_SIZE", "stepSize": "1", "minQty": "1", "maxQty": "10000000"},
            {"filterType": "MARKET_LOT_SIZE", "stepSize": "1", "minQty": "0", "maxQty": "10000000"},
            {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
            {"filterType": "MIN_NOTIONAL", "notional": "5"},
        ]
    })
    assert (step, minimum, maximum, tick, notional) == (
        Decimal(1), Decimal(1), Decimal(10000000),
        Decimal("0.01"), Decimal(5),
    )


def test_market_order_sizing_rejects_when_both_lot_filters_are_invalid():
    with pytest.raises(ExecutionError, match="no valid positive"):
        _filters({
            "filters": [
                {"filterType": "LOT_SIZE", "stepSize": "1", "minQty": "0", "maxQty": "10000000"},
                {"filterType": "MARKET_LOT_SIZE", "stepSize": "1", "minQty": "0", "maxQty": "10000000"},
                {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
            ]
        })



@pytest.mark.parametrize("balance", ["0", "49.99", None, "NaN", "-1"])
def test_market_entry_is_blocked_when_available_balance_is_not_sufficient(balance):
    client = FakeClient(available_balance=balance)

    with pytest.raises(ExecutionError, match="availableBalance"):
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert client.posts == []


@pytest.mark.parametrize("order_type", ["STOP_MARKET", "TAKE_PROFIT_MARKET"])
def test_ambiguous_algo_post_is_reconciled_by_client_algo_id_without_retry(order_type):
    class AcceptedThenTimeoutClient(FakeClient):
        def place_algo_order(self, **kwargs):
            response = super().place_algo_order(**kwargs)
            if kwargs["order_type"] == order_type:
                raise BinanceAPIError(
                    "Binance Demo POST outcome is unknown; reconcile order state before retrying."
                )
            return response

    client = AcceptedThenTimeoutClient()
    result = execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert result["status"] == "FILLED_AND_PROTECTED"
    submitted = [item for item in client.posts if item[0] == order_type]
    assert len(submitted) == 1
    assert submitted[0][1]["client_algo_id"].startswith(
        "sl-" if order_type == "STOP_MARKET" else "tp-"
    )


def test_ambiguous_algo_post_with_unavailable_query_closes_position_and_verifies_cleanup():
    class UnknownAlgoOutcomeClient(FakeClient):
        def place_algo_order(self, **kwargs):
            if kwargs["order_type"] == "STOP_MARKET":
                # Simulate Binance accepting the order while its response is lost.
                super().place_algo_order(**kwargs)
                raise BinanceAPIError("Binance Demo POST outcome is unknown")
            return super().place_algo_order(**kwargs)

        def query_algo_order(self, symbol, *, algo_id=None, client_algo_id=None):
            raise BinanceAPIError("Binance Demo GET failed at the transport layer.")

    client = UnknownAlgoOutcomeClient()
    with pytest.raises(ExecutionError, match="cleanup errors"):
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert len(client.closed) == 1
    assert client.canceled == []



@pytest.mark.parametrize("order_type", ["STOP_MARKET", "TAKE_PROFIT_MARKET"])
def test_algo_timeout_reconciliation_falls_back_to_exact_open_algo_list(order_type):
    class DelayedQueryVisibilityClient(FakeClient):
        def open_algo_orders(self, symbol=None):
            return [
                {**order, "symbol": symbol}
                for order in self.algos.values()
                if order["algoStatus"] == "NEW"
            ]

        def query_algo_order(self, symbol, *, algo_id=None, client_algo_id=None):
            raise BinanceAPIError(
                "Binance Demo returned HTTP 400; Binance code -2013; Order does not exist."
            )

        def place_algo_order(self, **kwargs):
            response = super().place_algo_order(**kwargs)
            if kwargs["order_type"] == order_type:
                raise BinanceAPIError("Binance Demo POST outcome is unknown")
            return response

    client = DelayedQueryVisibilityClient()
    result = execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert result["status"] == "FILLED_AND_PROTECTED"
    assert len([item for item in client.posts if item[0] == order_type]) == 1


def test_post_fill_margin_above_target_is_partially_reduced():
    class ExcessMarginClient(FakeClient):
        def __init__(self):
            super().__init__()
            self.position_quantity = Decimal("0.600")
            self.position_margin = Decimal(60)

        def position_risk(self):
            return [{
                "symbol": "BTCUSDT", "leverage": "3",
                "positionAmt": str(self.position_quantity),
                "positionInitialMargin": str(self.position_margin),
            }]

        def close_market_position(self, **kwargs):
            self.closed.append(kwargs)
            before = self.position_quantity
            self.position_quantity -= Decimal(kwargs["quantity"])
            self.position_margin *= self.position_quantity / before
            return {"status": "FILLED"}

    client = ExcessMarginClient()
    result = execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert result["margin_reduced"] == "true"
    assert Decimal(result["actual_margin_usdt"]) <= Decimal(50)
    assert Decimal(result["post_fill_position_quantity"]) < Decimal("0.600")
    assert len(client.closed) == 1
    assert client.closed[0]["side"] == "SELL"
    assert Decimal(client.closed[0]["quantity"]) == Decimal("0.100")
    assert client.canceled == []


def test_post_fill_margin_at_target_does_not_reduce_position():
    client = FakeClient()
    result = execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert result["margin_reduced"] == "false"
    assert result["actual_margin_usdt"] == "50"
    assert client.closed == []


def test_ambiguous_partial_margin_reduction_is_reconciled_without_retry():
    class LostReductionResponseClient(FakeClient):
        def __init__(self):
            super().__init__()
            self.position_quantity = Decimal("0.600")
            self.position_margin = Decimal(60)
            self.queries = []

        def position_risk(self):
            return [{
                "symbol": "BTCUSDT", "leverage": "3",
                "positionAmt": str(self.position_quantity),
                "positionInitialMargin": str(self.position_margin),
            }]

        def close_market_position(self, **kwargs):
            self.closed.append(kwargs)
            before = self.position_quantity
            self.position_quantity -= Decimal(kwargs["quantity"])
            self.position_margin *= self.position_quantity / before
            raise BinanceAPIError("Binance Demo POST outcome is unknown")

        def query_order(self, symbol, order_id=None, client_order_id=None):
            self.queries.append((symbol, client_order_id))
            return {"status": "FILLED", "origClientOrderId": client_order_id}

    client = LostReductionResponseClient()
    result = execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert result["margin_reduced"] == "true"
    assert len(client.closed) == 1
    assert len(client.queries) == 1
    assert client.queries[0][1] == client.closed[0]["client_order_id"]


def test_post_fill_margin_reduction_refuses_to_violate_minimum_remaining_quantity():
    class UnreducibleMarginClient(FakeClient):
        def exchange_info(self):
            info = super().exchange_info()
            info["symbols"][0]["filters"][0]["minQty"] = "0.2"
            return info

        def position_risk(self):
            return [{
                "symbol": "BTCUSDT", "leverage": "3",
                "positionAmt": "0.3", "positionInitialMargin": "60",
            }]

    client = UnreducibleMarginClient()
    with pytest.raises(ExecutionError, match="without violating MARKET quantity filters"):
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert client.closed == []
    assert client.canceled == []

def test_execute_candidates_backfills_when_top_ranked_symbol_is_already_open():
    class MultiSymbolClient(FakeClient):
        def klines(self, symbol, interval, limit):
            if symbol == "ETHUSDT":
                return candle_rows(
                    interval, open_price="101", close_price="100", taker_buy="40"
                )
            return super().klines(symbol, interval, limit)

        def position_risk(self):
            return [{
                "symbol": "ETHUSDT", "leverage": "3",
                "positionAmt": "-0.5", "positionInitialMargin": "50",
            }]

        def exchange_info(self):
            info = super().exchange_info()
            info["symbols"].append({
                "symbol": "ETHUSDT",
                "status": "TRADING",
                "contractType": "PERPETUAL",
                "filters": [
                    {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "1000"},
                    {"filterType": "PRICE_FILTER", "tickSize": "0.1"},
                    {"filterType": "MIN_NOTIONAL", "notional": "5"},
                ],
            })
            return info

    client = MultiSymbolClient(positions=[{"symbol": "BTCUSDT", "positionAmt": "1"}])
    results = execute_candidates(client, [
        {"symbol": "BTCUSDT", "direction": "LONG"},
        {"symbol": "ETHUSDT", "direction": "SHORT"},
    ])

    assert results[0]["status"] == "SKIPPED"
    assert results[1]["status"] == "FILLED_AND_PROTECTED"
    assert [item[1]["symbol"] for item in client.posts if item[0] == "MARKET"] == ["ETHUSDT"]


def test_final_entry_boundary_rechecks_pending_orders_before_market_submit():
    class PendingOrderAppearsClient(FakeClient):
        def __init__(self):
            super().__init__()
            self.open_order_reads = 0

        def open_orders(self):
            self.open_order_reads += 1
            if self.open_order_reads == 1:
                return []
            return [{"symbol": "BTCUSDT", "status": "NEW"}]

    client = PendingOrderAppearsClient()
    result = execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert result["status"] == "SKIPPED"
    assert "appeared before submit" in result["reason"]
    assert not client.posts

def test_executor_revalidates_m5_m15_direction_before_market_submission():
    class FlowReversalClient(FakeClient):
        def klines(self, symbol, interval, limit):
            if interval == "5m":
                return candle_rows(interval, open_price="101", close_price="100", taker_buy="40")
            return candle_rows(interval)

    client = FlowReversalClient()
    with pytest.raises(ExecutionError, match="no longer confirms LONG"):
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert client.posts == []


def test_executor_rejects_stale_flow_at_final_entry_boundary():
    class StaleFlowClient(FakeClient):
        def klines(self, symbol, interval, limit):
            rows = candle_rows(interval)
            rows[-2][6] = 1
            return rows

    client = StaleFlowClient()
    with pytest.raises(ExecutionError, match="stale or future-dated"):
        execute_candidate(client, {"symbol": "BTCUSDT", "direction": "LONG"})

    assert client.posts == []



def test_aggtrade_candidate_requires_transaction_store_before_market_submission():
    client = FakeClient()
    with pytest.raises(ExecutionError, match="requires its reconciled transaction store"):
        execute_candidate(client, {
            "symbol": "BTCUSDT",
            "direction": "LONG",
            "signal_source": "RECONCILED_AGGTRADES",
        })
    assert client.posts == []


def test_aggtrade_candidate_is_blocked_when_fresh_transaction_flow_disagrees():
    class FreshTransactionStore:
        def aggregate(self, symbol, interval, *, now_ms, max_bars=None):
            width = 300_000 if interval == "5m" else 900_000
            first_start = (now_ms // width) * width - 12 * width
            cvd = Decimal(0)
            bars = []
            for index in range(12):
                cvd += Decimal(20)
                start = first_start + index * width
                bars.append({
                    "status": "VALID",
                    "open_time_ms": start,
                    "close_time_ms": start + width,
                    "cvd_start_time_ms": first_start,
                    "taker_buy_base": "60",
                    "taker_sell_base": "40",
                    "cvd_base": str(cvd),
                })
            return bars

    client = FakeClient()
    with pytest.raises(ExecutionError, match="no longer confirms SHORT"):
        execute_candidate(
            client,
            {
                "symbol": "BTCUSDT",
                "direction": "SHORT",
                "signal_source": "RECONCILED_AGGTRADES",
            },
            transaction_delta=FreshTransactionStore(),
        )
    assert client.posts == []
