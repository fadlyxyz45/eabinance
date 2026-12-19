from decimal import Decimal

import pytest

from eabinance.client import BinanceAPIError
from eabinance.position_manager import PositionManager, PositionStateStore, _round_stop


class FakeManagerClient:
    def __init__(
        self, *, mark="110", stop="95", fail_cancel=False,
        fail_replace=False, close_effective=True,
    ):
        self.mark = mark
        self.fail_cancel = fail_cancel
        self.fail_replace = fail_replace
        self.close_effective = close_effective
        self.orders = [{
            "symbol": "BTCUSDT", "algoId": 10, "orderType": "STOP_MARKET",
            "side": "SELL", "triggerPrice": stop, "algoStatus": "NEW",
            "closePosition": True,
        }, {
            "symbol": "BTCUSDT", "algoId": 20, "orderType": "TAKE_PROFIT_MARKET",
            "side": "SELL", "triggerPrice": "120", "algoStatus": "NEW",
            "closePosition": True,
        }]
        self.placed = []
        self.canceled = []
        self.closed = []

    def position_mode(self):
        return {"dualSidePosition": False}

    def position_risk(self):
        if self.closed and self.close_effective:
            return [{"symbol": "BTCUSDT", "positionAmt": "0"}]
        return [{
            "symbol": "BTCUSDT", "positionAmt": "0.5", "positionSide": "BOTH",
            "entryPrice": "100", "markPrice": self.mark,
        }]

    def open_algo_orders(self, symbol=None):
        return [o for o in self.orders if symbol is None or o["symbol"] == symbol]

    def exchange_info(self):
        return {"symbols": [{
            "symbol": "BTCUSDT",
            "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.1"}],
        }]}

    def place_algo_order(self, **kwargs):
        self.placed.append(kwargs)
        if self.fail_replace:
            return {"algoStatus": "REJECTED"}
        order = {
            "symbol": kwargs["symbol"], "algoId": 11, "orderType": "STOP_MARKET",
            "side": kwargs["side"], "triggerPrice": kwargs["trigger_price"],
            "algoStatus": "NEW", "closePosition": True,
            "clientAlgoId": kwargs.get("client_algo_id"),
        }
        self.orders.append(order)
        return {
            "algoId": 11, "algoStatus": "NEW",
            "clientAlgoId": kwargs.get("client_algo_id"),
        }

    def query_algo_order(self, symbol, *, client_algo_id):
        matches = [
            order for order in self.orders
            if order.get("symbol") == symbol
            and order.get("clientAlgoId") == client_algo_id
        ]
        if len(matches) != 1:
            raise BinanceAPIError(
                "Binance Demo returned HTTP 400; Binance code -2013; Order does not exist."
            )
        return dict(matches[0])

    def cancel_algo_order(self, **kwargs):
        self.canceled.append(kwargs)
        if self.fail_cancel:
            raise RuntimeError("cancel rejected")
        self.orders = [o for o in self.orders if o["algoId"] != kwargs["algo_id"]]
        return {"algoId": kwargs["algo_id"]}

    def close_market_position(self, **kwargs):
        self.closed.append(kwargs)
        return {"status": "FILLED"}


def test_emergency_close_requires_exchange_confirmation_of_flat_position(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    client = FakeManagerClient(mark="100", close_effective=False)
    client.orders = []

    with pytest.raises(Exception, match="emergency close did not flatten.*positionAmt=0.5"):
        PositionManager(store).monitor(client)

    assert len(client.closed) == 1
    assert client.position_risk()[0]["positionAmt"] == "0.5"


def test_uncertain_emergency_close_is_reconciled_without_retry(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    client = FakeManagerClient(mark="100")
    client.orders = []

    def submit_then_timeout(**kwargs):
        client.closed.append(kwargs)
        raise TimeoutError("simulated response loss")

    client.close_market_position = submit_then_timeout

    with pytest.raises(Exception, match="no confirmed STOP_MARKET.*exchange-confirmed flat"):
        PositionManager(store).monitor(client)

    assert len(client.closed) == 1
    assert client.position_risk()[0]["positionAmt"] == "0"


def test_trailing_stop_ratchets_long_and_replaces_before_cancel(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(95),
    )
    client = FakeManagerClient(mark="110")
    result = PositionManager(store).monitor(client)
    assert result[0]["status"] == "TRAILING_STOP_UPDATED"
    assert client.placed[0]["trigger_price"] == "107.5"
    assert client.canceled == [{"symbol": "BTCUSDT", "algo_id": 10}]
    assert store.get("BTCUSDT")["stop_algo_id"] == 11
    assert store.get("BTCUSDT")["stop_price"] == Decimal("107.5")


def test_rejected_replacement_keeps_old_stop_and_state(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(95),
    )
    client = FakeManagerClient(mark="110", fail_replace=True)
    with pytest.raises(Exception, match="replacement STOP_MARKET was not confirmed"):
        PositionManager(store).monitor(client)
    assert client.canceled == []
    assert store.get("BTCUSDT")["stop_algo_id"] == 10


def test_failed_old_stop_cancel_leaves_both_protective_orders(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(95),
    )
    client = FakeManagerClient(mark="110", fail_cancel=True)
    with pytest.raises(RuntimeError, match="cancel rejected"):
        PositionManager(store).monitor(client)
    assert {o["algoId"] for o in client.orders} == {10, 11, 20}
    assert store.get("BTCUSDT")["stop_algo_id"] == 11


def test_restart_recovers_state_from_exchange_stop(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    client = FakeManagerClient(mark="100")
    result = PositionManager(store).monitor(client)
    assert result[0]["status"] == "INITIAL_STOP_RETAINED"
    assert store.get("BTCUSDT")["stop_algo_id"] == 10


def test_missing_stop_closes_position_and_cleans_up_orphan_take_profit(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    client = FakeManagerClient(mark="100")
    client.orders = [client.orders[1]]
    with pytest.raises(Exception, match="no confirmed STOP_MARKET"):
        PositionManager(store).monitor(client)
    assert client.closed[0]["side"] == "SELL"
    assert client.closed[0]["quantity"] == "0.5"
    assert client.canceled == [{"symbol": "BTCUSDT", "algo_id": 20}]
    assert client.orders == []


def test_short_trailing_stop_tightens_downward(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="SHORT", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(105),
    )
    client = FakeManagerClient(mark="90", stop="105")
    client.position_risk = lambda: [{
        "symbol": "BTCUSDT", "positionAmt": "-0.5", "positionSide": "BOTH",
        "entryPrice": "100", "markPrice": "90",
    }]
    client.orders[0]["side"] = "BUY"
    client.orders[1]["side"] = "BUY"
    client.orders[1]["triggerPrice"] = "80"
    result = PositionManager(store).monitor(client)
    assert result[0]["stop_price"] == "92.5"
    assert client.placed[0]["side"] == "BUY"



def test_next_cycle_retries_cleanup_of_old_stop_after_cancel_failure(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(95),
    )
    client = FakeManagerClient(mark="110", fail_cancel=True)
    with pytest.raises(RuntimeError, match="cancel rejected"):
        PositionManager(store).monitor(client)

    client.fail_cancel = False
    result = PositionManager(store).monitor(client)
    assert result[0]["status"] == "STOP_UNCHANGED"
    assert {o["algoId"] for o in client.orders} == {11, 20}
    assert client.canceled[-1] == {"symbol": "BTCUSDT", "algo_id": 10}


def test_round_stop_uses_protective_tick_direction():
    price = Decimal("0.165075")
    tick = Decimal("0.001")

    assert _round_stop(price, tick, "LONG") == Decimal("0.165")
    assert _round_stop(price, tick, "SHORT") == Decimal("0.166")


def test_small_long_profit_does_not_round_trailing_stop_through_mark(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(95),
    )
    client = FakeManagerClient(mark="100.05")

    result = PositionManager(store).monitor(client)

    assert result[0]["status"] == "TRAILING_STOP_UPDATED"
    assert client.placed[0]["trigger_price"] == "100.0"
    assert client.closed == []


def test_small_short_profit_does_not_round_trailing_stop_through_mark(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="SHORT", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(105),
    )
    client = FakeManagerClient(mark="99.95", stop="105")
    client.position_risk = lambda: [{
        "symbol": "BTCUSDT", "positionAmt": "-0.5", "positionSide": "BOTH",
        "entryPrice": "100", "markPrice": "99.95",
    }]
    client.orders[0]["side"] = "BUY"
    client.orders[1]["side"] = "BUY"
    client.orders[1]["triggerPrice"] = "80"

    result = PositionManager(store).monitor(client)

    assert result[0]["status"] == "TRAILING_STOP_UPDATED"
    assert client.placed[0]["trigger_price"] == "100.0"
    assert client.closed == []


def test_genuinely_crossed_long_trailing_level_still_emergency_closes(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(110), stop_algo_id=10, stop_price=Decimal(95),
    )
    client = FakeManagerClient(mark="106")

    with pytest.raises(Exception, match="trailing level has crossed MARK_PRICE"):
        PositionManager(store).monitor(client)

    assert client.placed == []
    assert client.closed[0]["side"] == "SELL"
    assert client.closed[0]["quantity"] == "0.5"
    assert {item["algo_id"] for item in client.canceled} == {10, 20}
    assert client.orders == []

def test_missing_persisted_stop_adopts_confirmed_exchange_stop(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=9, stop_price=Decimal(94),
    )
    client = FakeManagerClient(mark="100", stop="96")
    client.orders[0]["algoId"] = 11

    result = PositionManager(store).monitor(client)

    assert result[0]["status"] == "INITIAL_STOP_RETAINED"
    assert store.get("BTCUSDT")["stop_algo_id"] == 11
    assert store.get("BTCUSDT")["stop_price"] == Decimal(96)
    assert client.closed == []


def test_untracked_tighter_exchange_stop_is_adopted_and_looser_stop_removed(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(95),
    )
    client = FakeManagerClient(mark="100", stop="95")
    client.orders.append({
        "symbol": "BTCUSDT", "algoId": 11, "orderType": "STOP_MARKET",
        "side": "SELL", "triggerPrice": "98", "algoStatus": "NEW",
        "closePosition": True,
    })

    result = PositionManager(store).monitor(client)

    assert result[0]["status"] == "INITIAL_STOP_RETAINED"
    assert store.get("BTCUSDT")["stop_algo_id"] == 11
    assert store.get("BTCUSDT")["stop_price"] == Decimal(98)
    assert client.canceled == [{"symbol": "BTCUSDT", "algo_id": 10}]
    assert [order["algoId"] for order in client.orders] == [20, 11]
    assert client.closed == []


def test_already_crossed_active_exchange_stop_triggers_emergency_close(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(105),
    )
    client = FakeManagerClient(mark="100", stop="105")

    with pytest.raises(Exception, match="active STOP_MARKET has crossed MARK_PRICE"):
        PositionManager(store).monitor(client)

    assert client.closed[0]["side"] == "SELL"
    assert client.placed == []
    assert {item["algo_id"] for item in client.canceled} == {10, 20}
    assert client.orders == []


def test_string_close_position_true_is_accepted_from_binance(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    client = FakeManagerClient(mark="100")
    client.orders[0]["closePosition"] = "true"

    result = PositionManager(store).monitor(client)

    assert result[0]["status"] == "INITIAL_STOP_RETAINED"
    assert store.get("BTCUSDT")["stop_algo_id"] == 10
    assert client.closed == []



def test_orphaned_position_cleanup_cancels_string_true_close_all_stop(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(95),
    )

    class FlatAccountClient(FakeManagerClient):
        def position_risk(self):
            return []

    client = FlatAccountClient(mark="100")
    client.orders[0]["closePosition"] = "true"

    result = PositionManager(store).monitor(client)

    assert result == []
    assert client.canceled == [
        {"symbol": "BTCUSDT", "algo_id": 10},
        {"symbol": "BTCUSDT", "algo_id": 20},
    ]
    assert client.orders == []
    assert store.get("BTCUSDT") is None


def test_entry_price_precision_difference_preserves_same_position_identity(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG",
        entry_price=Decimal("0.5953399"),
        best_price=Decimal("0.5953399"),
        stop_algo_id=10, stop_price=Decimal("0.593"),
    )

    class PrecisionDifferenceClient(FakeManagerClient):
        def position_risk(self):
            return [{
                "symbol": "BTCUSDT", "positionAmt": "0.5", "positionSide": "BOTH",
                "entryPrice": "0.5953399128022", "markPrice": "0.5946",
            }]

    client = PrecisionDifferenceClient(mark="0.5946", stop="0.593")
    result = PositionManager(store).monitor(client)

    assert result[0]["status"] == "INITIAL_STOP_RETAINED"
    assert client.closed == []
    assert store.get("BTCUSDT")["entry_price"] == Decimal("0.5953399128022")
    assert store.get("BTCUSDT")["best_price"] == Decimal("0.5953399128022")
    assert store.get("BTCUSDT")["stop_algo_id"] == 10


def test_material_entry_price_change_still_rejects_stale_state(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(95),
    )

    class ChangedEntryClient(FakeManagerClient):
        def position_risk(self):
            return [{
                "symbol": "BTCUSDT", "positionAmt": "0.5", "positionSide": "BOTH",
                "entryPrice": "101", "markPrice": "110",
            }]

    client = ChangedEntryClient(mark="110", stop="95")
    with pytest.raises(Exception, match="position identity changed"):
        PositionManager(store).monitor(client)

    assert client.closed == []


def test_missing_take_profit_emergency_closes_and_cleans_up_stop(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(95),
    )
    client = FakeManagerClient(mark="105")
    client.orders = [client.orders[0]]

    with pytest.raises(Exception, match="no active protective TAKE_PROFIT_MARKET"):
        PositionManager(store).monitor(client)

    assert len(client.closed) == 1
    assert client.closed[0]["side"] == "SELL"
    assert client.canceled == [{"symbol": "BTCUSDT", "algo_id": 10}]
    assert client.position_risk()[0]["positionAmt"] == "0"


def test_crossed_take_profit_emergency_closes_and_cleans_up_bracket(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(95),
    )
    client = FakeManagerClient(mark="125")

    with pytest.raises(Exception, match="TAKE_PROFIT_MARKET is invalid or crossed MARK_PRICE"):
        PositionManager(store).monitor(client)

    assert len(client.closed) == 1
    assert {item["algo_id"] for item in client.canceled} == {10, 20}
    assert client.position_risk()[0]["positionAmt"] == "0"


def test_trailing_replacement_timeout_is_reconciled_without_duplicate_post(tmp_path):
    class AcceptedThenTimeoutClient(FakeManagerClient):
        def place_algo_order(self, **kwargs):
            super().place_algo_order(**kwargs)
            raise BinanceAPIError("Binance Demo POST outcome is unknown")

    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(95),
    )
    client = AcceptedThenTimeoutClient(mark="110")

    result = PositionManager(store).monitor(client)

    assert result[0]["status"] == "TRAILING_STOP_UPDATED"
    assert len(client.placed) == 1
    assert client.placed[0]["client_algo_id"].startswith("trail-")
    assert store.get("BTCUSDT")["stop_algo_id"] == 11
    assert client.canceled == [{"symbol": "BTCUSDT", "algo_id": 10}]


def test_unknown_trailing_replacement_keeps_old_stop_and_never_retries(tmp_path):
    class UnknownOutcomeClient(FakeManagerClient):
        def place_algo_order(self, **kwargs):
            super().place_algo_order(**kwargs)
            raise BinanceAPIError("Binance Demo POST outcome is unknown")

        def query_algo_order(self, symbol, *, client_algo_id):
            raise BinanceAPIError("Binance Demo GET failed at the transport layer.")

    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(95),
    )
    client = UnknownOutcomeClient(mark="110")

    with pytest.raises(Exception, match="outcome is unknown"):
        PositionManager(store).monitor(client)

    assert len(client.placed) == 1
    assert client.canceled == []
    assert store.get("BTCUSDT")["stop_algo_id"] == 10
    assert {order["algoId"] for order in client.orders if order["orderType"] == "STOP_MARKET"} == {10, 11}


def test_unverified_old_stop_cancellation_keeps_both_stops_for_reconciliation(tmp_path):
    class CancelNotEffectiveClient(FakeManagerClient):
        def cancel_algo_order(self, **kwargs):
            self.canceled.append(kwargs)
            return {"algoId": kwargs["algo_id"]}

    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(95),
    )
    client = CancelNotEffectiveClient(mark="110")

    with pytest.raises(Exception, match="cancellation was not verified"):
        PositionManager(store).monitor(client)

    assert store.get("BTCUSDT")["stop_algo_id"] == 11
    assert {order["algoId"] for order in client.orders if order["orderType"] == "STOP_MARKET"} == {10, 11}

def test_sqlite_store_uses_wal_full_sync_and_bounded_busy_timeout(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")

    db = store._connect()
    try:
        assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert db.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
    finally:
        db.close()




def test_scoped_monitor_never_touches_preexisting_other_symbol_state_or_orders(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    store.save(
        symbol="BTCUSDT", direction="LONG", entry_price=Decimal(100),
        best_price=Decimal(100), stop_algo_id=10, stop_price=Decimal(95),
    )
    store.save(
        symbol="WALUSDT", direction="LONG", entry_price=Decimal("0.0212"),
        best_price=Decimal("0.0212"), stop_algo_id=30, stop_price=Decimal("0.0211"),
    )

    class MultiPositionClient(FakeManagerClient):
        def __init__(self):
            super().__init__(mark="100")
            self.orders.extend([
                {
                    "symbol": "WALUSDT", "algoId": 30, "orderType": "STOP_MARKET",
                    "side": "SELL", "triggerPrice": "0.0211", "algoStatus": "NEW",
                    "closePosition": True,
                },
                {
                    "symbol": "WALUSDT", "algoId": 31, "orderType": "TAKE_PROFIT_MARKET",
                    "side": "SELL", "triggerPrice": "0.0215", "algoStatus": "NEW",
                    "closePosition": True,
                },
            ])

        def position_risk(self):
            return [
                {
                    "symbol": "BTCUSDT", "positionAmt": "0.5", "positionSide": "BOTH",
                    "entryPrice": "100", "markPrice": "100",
                },
                {
                    "symbol": "WALUSDT", "positionAmt": "7109", "positionSide": "BOTH",
                    "entryPrice": "0.0212", "markPrice": "0.0212",
                },
            ]

    client = MultiPositionClient()
    result = PositionManager(store).monitor(client, symbols={"BTCUSDT"})

    assert result[0]["symbol"] == "BTCUSDT"
    assert store.get("WALUSDT")["stop_algo_id"] == 30
    assert store.get("WALUSDT")["stop_price"] == Decimal("0.0211")
    assert not any(item["symbol"] == "WALUSDT" for item in client.canceled)
    assert not any(item.get("symbol") == "WALUSDT" for item in client.placed)


def test_scoped_monitor_empty_symbol_set_is_a_noop(tmp_path):
    store = PositionStateStore(tmp_path / "state.sqlite3")
    client = FakeManagerClient()
    assert PositionManager(store).monitor(client, symbols=set()) == []
    assert client.placed == []
    assert client.canceled == []
    assert client.closed == []
