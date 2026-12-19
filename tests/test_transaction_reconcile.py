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

    def agg_trades(self, symbol, *, from_id=None, start_time=None,
                   end_time=None, limit):
        self.calls.append((symbol, from_id, start_time, end_time, limit))
        rows = self.rows
        if from_id is not None:
            rows = [row for row in rows if row["a"] >= from_id]
        if start_time is not None:
            rows = [row for row in rows if start_time <= row["T"] <= end_time]
        return rows[:limit]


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
    assert store.aggregate("BTCUSDT", "5m", now_ms=302_000)[0]["reason"] == "partial_coverage"


def test_existing_store_reconciliation_stops_at_fixed_cutoff(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", trade(10, 100_000))
    store.ingest("BTCUSDT", trade(12, 200_000))
    client = FakeAggTradeClient([
        trade(10, 100_000),
        trade(11, 150_000),
        trade(12, 200_000),
        trade(13, 400_000),
    ])

    result = AggregateTradeReconciler(client, store, page_limit=2).reconcile(
        "BTCUSDT", through_ms=300_000
    )

    assert result == {"reconciled": True, "inserted": 1, "pages": 2}
    bounds = store.reconciliation_bounds("BTCUSDT")
    assert bounds["first_id"] == 10
    assert bounds["last_id"] == 12
    assert bounds["count"] == 3
    assert bounds["last_trade_time_ms"] == 200_000
    assert bounds["reconciled_through_ms"] == 300_000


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


def test_empty_store_bootstraps_from_bounded_rest_history(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    rows = [trade(100 + index, 14_900_000 + index * 1_000) for index in range(5)]
    client = FakeAggTradeClient(rows)

    result = AggregateTradeReconciler(
        client, store, page_limit=2, bootstrap_lookback_ms=4_000_000
    ).reconcile("BTCUSDT", through_ms=15_000_000)

    assert result == {"reconciled": True, "inserted": 5, "pages": 3}
    assert client.calls[0][1] is None
    assert client.calls[0][2:4] == (10_800_000, 15_000_000)
    bounds = store.reconciliation_bounds("BTCUSDT")
    assert bounds["first_id"] == 100
    assert bounds["last_id"] == 104
    assert bounds["count"] == 5
    assert bounds["reconciled_through_ms"] == 15_000_000


def test_empty_store_bootstrap_stops_at_fixed_cutoff_during_from_id_pagination(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    rows = [
        trade(300, 14_900_000),
        trade(301, 14_950_000),
        trade(302, 14_980_000),
        trade(303, 14_999_000),
        trade(304, 15_001_000),
    ]
    client = FakeAggTradeClient(rows)

    result = AggregateTradeReconciler(
        client, store, page_limit=2, bootstrap_lookback_ms=4_000_000
    ).reconcile("BTCUSDT", through_ms=15_000_000)

    assert result == {"reconciled": True, "inserted": 4, "pages": 3}
    bounds = store.reconciliation_bounds("BTCUSDT")
    assert bounds["first_id"] == 300
    assert bounds["last_id"] == 303
    assert bounds["count"] == 4
    assert bounds["last_trade_time_ms"] == 14_999_000
    assert bounds["reconciled_through_ms"] == 15_000_000


def test_empty_store_bootstrap_rejects_non_contiguous_ids(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    client = FakeAggTradeClient([trade(100, 14_900_000), trade(102, 14_950_000)])

    with pytest.raises(ReconciliationError, match="discontinuous"):
        AggregateTradeReconciler(
            client, store, bootstrap_lookback_ms=4_000_000
        ).reconcile("BTCUSDT", through_ms=15_000_000)

    # The first page is validated atomically before ingestion. A discontinuous
    # page must leave the initially empty store untouched and uncertified.
    assert store.reconciliation_bounds("BTCUSDT") is None
    assert store.aggregate("BTCUSDT", "5m", now_ms=15_002_000) == []


def test_empty_store_bootstrap_rejects_stale_history(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    client = FakeAggTradeClient([trade(200, 14_000_000)])

    result = AggregateTradeReconciler(
        client, store, bootstrap_lookback_ms=4_000_000
    ).reconcile("BTCUSDT", through_ms=15_000_000)

    assert result["reconciled"] is False
    assert store.reconciliation_bounds("BTCUSDT")["reconciled_through_ms"] == 0


def test_bootstrap_lookback_cannot_exceed_binance_history_window(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    with pytest.raises(ValueError, match="48 hours"):
        AggregateTradeReconciler(
            FakeAggTradeClient([]), store, bootstrap_lookback_ms=48 * 60 * 60 * 1000 + 1
        )

def test_bootstrap_certifies_zero_trade_intervals_before_first_trade(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    through_ms = 15_300_000
    lookback_ms = 4 * 60 * 60 * 1000
    client = FakeAggTradeClient([trade(500, through_ms - 60_000)])

    result = AggregateTradeReconciler(
        client, store, bootstrap_lookback_ms=lookback_ms
    ).reconcile("BTCUSDT", through_ms=through_ms)

    assert result["reconciled"] is True
    bars = store.aggregate("BTCUSDT", "15m", now_ms=through_ms + 2_000)
    assert len(bars) == 16
    assert all(bar["status"] == "VALID" for bar in bars)
    assert bars[0]["open_time_ms"] == 900_000
    assert bars[0]["cvd_start_time_ms"] == 900_000
    assert bars[0]["taker_buy_base"] == "0"
    assert bars[-1]["taker_buy_base"] == "1"




def test_existing_legacy_store_bootstraps_recent_window_and_recovers_legacy_gap(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", trade(100, 100_000))
    store.ingest("BTCUSDT", trade(102, 200_000))
    # Simulate a pre-migration database: only the stream-level gap flag
    # existed, so reopening the store must materialize an unbounded sentinel.
    with store._connect() as db:
        db.execute("DELETE FROM unresolved_gap WHERE symbol=?", ("BTCUSDT",))
        db.execute(
            "UPDATE stream_state SET gap_detected=1 WHERE symbol=?",
            ("BTCUSDT",),
        )
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    client = FakeAggTradeClient([trade(103, 1_400_000)])

    result = AggregateTradeReconciler(
        client, store, page_limit=2, bootstrap_lookback_ms=250_000
    ).reconcile("BTCUSDT", through_ms=1_500_000)

    assert result == {"reconciled": True, "inserted": 1, "pages": 1}
    bounds = store.reconciliation_bounds("BTCUSDT")
    assert bounds["reconciled_from_ms"] == 900_000
    assert bounds["reconciled_through_ms"] == 1_500_000
    assert bounds["unresolved_gaps"] == 1
    with store._connect() as db:
        legacy_gap = db.execute(
            "SELECT start_time_ms, end_time_ms FROM unresolved_gap WHERE symbol=?",
            ("BTCUSDT",),
        ).fetchone()
    assert legacy_gap == (0, 899_999)
    bars = store.aggregate("BTCUSDT", "5m", now_ms=1_502_000)
    # The old gap remains recorded, but it ends before the aligned certified
    # window and therefore cannot contaminate fully covered recent candles.
    assert [bar["open_time_ms"] for bar in bars] == [900_000, 1_200_000]
    assert all(bar["status"] == "VALID" for bar in bars)


def test_bounded_bootstrap_does_not_clear_gap_outside_coverage_window(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", trade(100, 10_000), source="rest")
    with store._connect() as db:
        db.execute(
            """INSERT INTO unresolved_gap
               (symbol, first_missing_id, last_missing_id, start_time_ms, end_time_ms)
               VALUES (?, ?, ?, ?, ?)""",
            ("BTCUSDT", 101, 101, 10_000, 40_000),
        )
    client = FakeAggTradeClient([trade(102, 1_400_000)])

    result = AggregateTradeReconciler(
        client, store, page_limit=2, bootstrap_lookback_ms=250_000
    ).reconcile("BTCUSDT", through_ms=1_500_000)

    assert result["reconciled"] is True
    bounds = store.reconciliation_bounds("BTCUSDT")
    assert bounds["reconciled_from_ms"] == 900_000
    assert bounds["unresolved_gaps"] == 1
    with store._connect() as db:
        gap = db.execute(
            "SELECT start_time_ms, end_time_ms FROM unresolved_gap WHERE symbol=?",
            ("BTCUSDT",),
        ).fetchone()
    assert gap == (10_000, 40_000)

def test_websocket_trade_arriving_during_rest_reconciliation_blocks_stale_certification(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", trade(10, 100_000))
    store.ingest("BTCUSDT", trade(12, 200_000))

    class InterleavingClient(FakeAggTradeClient):
        def agg_trades(self, symbol, *, from_id=None, start_time=None,
                       end_time=None, limit):
            rows = super().agg_trades(
                symbol, from_id=from_id, start_time=start_time,
                end_time=end_time, limit=limit,
            )
            if len(self.calls) == 2:
                # Simulate a live event committed after the REST page was
                # selected but before the reconciler validates its snapshot.
                store.ingest(
                    "BTCUSDT",
                    {"a": 13, "p": "100", "q": "1", "T": 250_000, "m": False},
                    source="websocket",
                )
            return rows

    client = InterleavingClient([
        trade(10, 100_000), trade(11, 150_000), trade(12, 200_000),
    ])

    with pytest.raises(ReconciliationError, match="does not prove a contiguous stored ID range"):
        AggregateTradeReconciler(client, store, page_limit=2).reconcile(
            "BTCUSDT", through_ms=300_000
        )

    bounds = store.reconciliation_bounds("BTCUSDT")
    assert bounds["last_id"] == 13
    assert bounds["count"] == 4
    assert bounds["reconciled_through_ms"] == 0
    assert bounds["unresolved_gaps"] == 1
    bars = store.aggregate("BTCUSDT", "5m", now_ms=302_000)
    assert bars
    assert all(bar["status"] == "INVALID" for bar in bars)

