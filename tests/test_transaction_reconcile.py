import pytest

from eabinance.transaction_delta import TransactionVolumeDelta
from eabinance.transaction_reconcile import AggregateTradeReconciler, ReconciliationError


def trade(aggregate_id, timestamp):
    return {
        "a": aggregate_id, "p": "100", "q": "1",
        "T": timestamp, "m": False,
    }


class FakeAggTradeClient:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def agg_trades(self, symbol, *, from_id, limit):
        self.calls.append((symbol, from_id, limit))
        return [row for row in self.rows if row["a"] >= from_id][:limit]


def test_reconciler_backfills_gap_and_marks_only_contiguous_data(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", trade(10, 100_000))
    store.ingest("BTCUSDT", trade(12, 200_000))
    client = FakeAggTradeClient([trade(10, 100_000), trade(11, 150_000), trade(12, 200_000)])

    result = AggregateTradeReconciler(client, store, page_limit=2).reconcile(
        "BTCUSDT", through_ms=300_000
    )

    assert result["reconciled"] is True
    assert result["inserted"] == 1
    assert result["pages"] == 2
    assert store.reconciliation_bounds("BTCUSDT")["unresolved_gaps"] == 0
    assert store.aggregate("BTCUSDT", "5m", now_ms=302_000)[0]["status"] == "VALID"


def test_reconciler_refuses_non_contiguous_rest_response(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", trade(20, 100_000))
    store.ingest("BTCUSDT", trade(22, 200_000))
    client = FakeAggTradeClient([trade(20, 100_000), trade(22, 200_000)])

    with pytest.raises(ReconciliationError, match="discontinuous"):
        AggregateTradeReconciler(client, store).reconcile("BTCUSDT", through_ms=300_000)

    assert store.aggregate("BTCUSDT", "5m", now_ms=302_000)[0]["status"] == "INVALID"



def test_reconciler_does_not_advance_cursor_on_empty_rest_response(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", trade(30, 100_000))
    before = store.reconciliation_bounds("BTCUSDT")
    client = FakeAggTradeClient([])

    result = AggregateTradeReconciler(client, store).reconcile(
        "BTCUSDT", through_ms=300_000
    )

    assert result == {"reconciled": False, "inserted": 0, "pages": 1}
    after = store.reconciliation_bounds("BTCUSDT")
    assert after["reconciled_through_ms"] == before["reconciled_through_ms"]
    assert store.aggregate("BTCUSDT", "5m", now_ms=302_000)[0]["status"] == "INVALID"


def test_reconciler_does_not_certify_stale_rest_trade_data(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", trade(40, 100_000))
    client = FakeAggTradeClient([trade(40, 100_000)])

    result = AggregateTradeReconciler(client, store).reconcile(
        "BTCUSDT", through_ms=500_000
    )

    assert result["reconciled"] is False
    assert store.reconciliation_bounds("BTCUSDT")["reconciled_through_ms"] == 0
    assert store.aggregate("BTCUSDT", "5m", now_ms=502_000)[0]["status"] == "INVALID"
