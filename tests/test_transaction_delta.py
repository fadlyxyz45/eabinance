from decimal import Decimal

import pytest

from eabinance.transaction_delta import InvalidTrade, TransactionVolumeDelta


def payload(a, timestamp, *, quantity="1", maker=False):
    return {"a": a, "p": "100", "q": quantity, "T": timestamp, "m": maker}


def test_aggtrade_classifies_taker_side_and_deduplicates(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    assert store.ingest("BTCUSDT", payload(1, 100_000, quantity="2", maker=False))
    assert not store.ingest("BTCUSDT", payload(1, 100_000, quantity="2", maker=False))
    assert store.ingest("BTCUSDT", payload(2, 200_000, quantity="0.5", maker=True))
    bars = store.aggregate("BTCUSDT", "5m", now_ms=602_000)
    assert bars[0]["status"] == "INVALID"
    assert Decimal(bars[0]["taker_buy_base"]) == Decimal(2)
    assert Decimal(bars[0]["taker_sell_base"]) == Decimal("0.5")
    assert Decimal(bars[0]["delta_base"]) == Decimal("1.5")


def test_reconciled_closed_bars_become_valid_and_cvd_is_cumulative(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", payload(10, 300_000, quantity="2"))
    store.ingest("BTCUSDT", payload(11, 700_000, quantity="1", maker=True))
    store.mark_reconciled("BTCUSDT", through_ms=900_000, last_aggregate_id=11)
    bars = store.aggregate("BTCUSDT", "5m", now_ms=902_000)
    assert [bar["status"] for bar in bars] == ["VALID", "VALID"]
    assert [Decimal(bar["cvd_base"]) for bar in bars] == [Decimal(2), Decimal(1)]
    assert [bar["cvd_start_time_ms"] for bar in bars] == [300_000, 300_000]


def test_aggregate_materializes_zero_trade_intervals_after_reconciliation(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", payload(1, 900_000, quantity="2"))
    store.ingest("BTCUSDT", payload(2, 1_900_000, quantity="1", maker=True))
    store.mark_reconciled("BTCUSDT", through_ms=2_100_000, last_aggregate_id=2)

    bars = store.aggregate("BTCUSDT", "5m", now_ms=2_102_000)

    assert [bar["open_time_ms"] for bar in bars] == [
        900_000, 1_200_000, 1_500_000, 1_800_000
    ]
    assert all(bar["status"] == "VALID" for bar in bars)
    assert bars[0]["taker_buy_base"] == "2"
    assert bars[1]["taker_buy_base"] == "0"
    assert bars[1]["taker_sell_base"] == "0"
    assert bars[2]["delta_base"] == "0"
    assert bars[3]["taker_sell_base"] == "1"
    assert [bar["cvd_base"] for bar in bars] == ["2", "2", "2", "1"]


def test_aggregate_id_gap_invalidates_until_rest_reconciliation(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", payload(20, 300_000))
    store.ingest("BTCUSDT", payload(22, 500_000))
    assert store.aggregate("BTCUSDT", "5m", now_ms=602_000)[0]["status"] == "INVALID"
    inserted = store.ingest_rest_rows(
        "BTCUSDT", [payload(21, 400_000)], through_ms=600_000, last_aggregate_id=22
    )
    assert inserted == 1
    assert store.aggregate("BTCUSDT", "5m", now_ms=602_000)[0]["status"] == "VALID"




def test_new_gap_does_not_invalidate_preceding_closed_bar(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", payload(1, 300_000))
    store.ingest("BTCUSDT", payload(2, 800_000))
    store.mark_reconciled("BTCUSDT", through_ms=900_000, last_aggregate_id=2)

    store.ingest("BTCUSDT", payload(4, 1_300_000))
    bars = store.aggregate("BTCUSDT", "5m", now_ms=1_502_000)
    by_open = {bar["open_time_ms"]: bar for bar in bars}
    assert by_open[300_000]["status"] == "VALID"
    assert by_open[600_000]["status"] == "VALID"
    assert by_open[1_200_000]["status"] == "INVALID"
    assert by_open[1_200_000]["reason"] == "gap_overlap"


def test_reconciliation_refuses_to_clear_gap_without_all_ids(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", payload(30, 300_000))
    store.ingest("BTCUSDT", payload(32, 500_000))
    with pytest.raises(ValueError, match="missing aggregate trade IDs"):
        store.mark_reconciled("BTCUSDT", through_ms=600_000, last_aggregate_id=32)
    assert store.aggregate("BTCUSDT", "5m", now_ms=602_000)[0]["status"] == "INVALID"

    store.ingest("BTCUSDT", payload(31, 400_000), source="rest")
    store.mark_reconciled("BTCUSDT", through_ms=600_000, last_aggregate_id=32)
    assert store.aggregate("BTCUSDT", "5m", now_ms=602_000)[0]["status"] == "VALID"


@pytest.mark.parametrize("bad", [
    {"a": True, "p": "1", "q": "1", "T": 100, "m": False},
    {"a": 1, "p": "NaN", "q": "1", "T": 100, "m": False},
    {"a": 1, "p": "1", "q": "0", "T": 100, "m": False},
    {"a": 1, "p": "1", "q": "1", "T": 100, "m": "false"},
])
def test_invalid_trade_payload_rejected(tmp_path, bad):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    with pytest.raises(InvalidTrade):
        store.ingest("BTCUSDT", bad)


def test_only_supported_intervals_are_accepted(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    with pytest.raises(ValueError):
        store.aggregate("BTCUSDT", "1m", now_ms=1_000_000)



def test_reconciliation_batches_rotate_without_skipping_symbols(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    symbols = [f"COIN{index:03d}USDT" for index in range(235)]

    first = store.next_reconciliation_batch(symbols, batch_size=100)
    second = store.next_reconciliation_batch(symbols, batch_size=100)
    third = store.next_reconciliation_batch(symbols, batch_size=100)
    fourth = store.next_reconciliation_batch(symbols, batch_size=100)

    assert len(first) == 100
    assert len(second) == 100
    assert len(third) == 35
    assert fourth == first
    assert set(first).isdisjoint(second)
    assert set(first).isdisjoint(third)
    assert set(second).isdisjoint(third)
    assert set(first + second + third) == set(symbols)


def test_reconciliation_batch_cursor_survives_store_reopen(tmp_path):
    path = tmp_path / "delta.sqlite3"
    symbols = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]
    first_store = TransactionVolumeDelta(path)
    assert first_store.next_reconciliation_batch(symbols, batch_size=1) == ["AAAUSDT"]

    reopened_store = TransactionVolumeDelta(path)
    assert reopened_store.next_reconciliation_batch(symbols, batch_size=1) == ["BBBUSDT"]


def test_reconciliation_batch_rejects_invalid_size(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    with pytest.raises(ValueError, match="batch_size"):
        store.next_reconciliation_batch(["BTCUSDT"], batch_size=0)


def test_late_websocket_trade_does_not_create_inverted_gap_or_move_cursor(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", payload(10, 100_000))
    store.ingest("BTCUSDT", payload(12, 200_000))
    assert store.ingest("BTCUSDT", payload(11, 150_000))

    with store._connect() as db:
        gaps = db.execute(
            "SELECT first_missing_id, last_missing_id FROM unresolved_gap WHERE symbol=?",
            ("BTCUSDT",),
        ).fetchall()
        cursor = db.execute(
            "SELECT last_aggregate_id, last_event_time_ms FROM stream_state WHERE symbol=?",
            ("BTCUSDT",),
        ).fetchone()

    assert gaps == [(11, 11)]
    assert cursor == (12, 200_000)


def test_conflicting_duplicate_aggregate_id_is_rejected_without_overwrite(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    original = payload(10, 100_000, quantity="1")
    assert store.ingest("BTCUSDT", original)
    with pytest.raises(InvalidTrade, match="conflicts with stored payload"):
        store.ingest("BTCUSDT", payload(10, 100_000, quantity="9"))

    with store._connect() as db:
        row = db.execute(
            "SELECT trade_time_ms, price, quantity, buyer_is_maker FROM agg_trade "
            "WHERE symbol=? AND aggregate_id=?",
            ("BTCUSDT", 10),
        ).fetchone()
    assert row == (100_000, "100", "1", 0)
    assert store.reconciliation_bounds("BTCUSDT")["unresolved_gaps"] == 1


def test_rest_reconciliation_repairs_conflicting_stored_payload(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    original = payload(10, 100_000, quantity="1")
    store.ingest("BTCUSDT", original)
    with store._connect() as db:
        db.execute(
            "UPDATE agg_trade SET quantity=? WHERE symbol=? AND aggregate_id=?",
            ("9", "BTCUSDT", 10),
        )

    assert store.ingest("BTCUSDT", original, source="rest")
    store.mark_reconciled("BTCUSDT", through_ms=200_000, last_aggregate_id=10)

    with store._connect() as db:
        row = db.execute(
            "SELECT quantity FROM agg_trade WHERE symbol=? AND aggregate_id=?",
            ("BTCUSDT", 10),
        ).fetchone()
    assert row == ("1",)
    assert store.reconciliation_bounds("BTCUSDT")["unresolved_gaps"] == 0


def test_bounded_aggregation_returns_only_recent_bars_and_rebases_cvd(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    rows = [
        payload(index + 1, 100_000 + index * 300_000)
        for index in range(13)
    ]
    for row in rows:
        store.ingest("BTCUSDT", row, source="rest")
    store.mark_reconciled(
        "BTCUSDT", through_ms=4_000_000, last_aggregate_id=13
    )

    bars = store.aggregate("BTCUSDT", "5m", now_ms=4_002_000, max_bars=3)

    assert len(bars) == 3
    assert [bar["open_time_ms"] for bar in bars] == [3_000_000, 3_300_000, 3_600_000]
    assert [bar["cvd_base"] for bar in bars] == ["1", "2", "3"]
    assert all(bar["status"] == "VALID" for bar in bars)


def test_partial_first_reconciliation_candle_is_not_certified(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", payload(1, 1_100_000), source="rest")
    store.mark_reconciled(
        "BTCUSDT", through_ms=1_500_000, last_aggregate_id=1,
        from_ms=1_000_000,
    )

    bars = store.aggregate("BTCUSDT", "5m", now_ms=1_502_000)

    assert [bar["open_time_ms"] for bar in bars] == [900_000, 1_200_000]
    assert bars[0]["status"] == "INVALID"
    assert bars[0]["reason"] == "partial_coverage"
    assert bars[1]["status"] == "VALID"


@pytest.mark.parametrize("max_bars", [0, -1, True, 1.5])
def test_bounded_aggregation_rejects_invalid_window_size(tmp_path, max_bars):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    with pytest.raises(ValueError, match="max_bars"):
        store.aggregate("BTCUSDT", "5m", now_ms=1_000_000, max_bars=max_bars)


def test_reconciliation_without_explicit_start_uses_first_trade_as_coverage_bound(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", payload(1, 100_000), source="rest")
    store.ingest("BTCUSDT", payload(2, 400_000), source="rest")
    store.mark_reconciled("BTCUSDT", through_ms=600_000, last_aggregate_id=2)

    bars = store.aggregate("BTCUSDT", "5m", now_ms=602_000)

    assert bars[0]["open_time_ms"] == 0
    assert bars[0]["status"] == "INVALID"
    assert bars[0]["reason"] == "partial_coverage"
    assert store.reconciliation_bounds("BTCUSDT")["reconciled_from_ms"] == 100_000


def test_reconciliation_rejects_regressing_aggregate_trade_timestamps(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", payload(10, 200_000), source="rest")
    store.ingest("BTCUSDT", payload(11, 100_000), source="rest")

    with pytest.raises(ValueError, match="regressing aggregate-trade timestamps"):
        store.mark_reconciled(
            "BTCUSDT", through_ms=300_000, last_aggregate_id=11
        )

    assert store.aggregate("BTCUSDT", "5m", now_ms=302_000)[0]["status"] == "INVALID"


def test_full_reconciliation_keeps_websocket_cursor_at_last_trade_not_cutoff(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", payload(10, 100_000), source="rest")
    store.mark_reconciled(
        "BTCUSDT", through_ms=200_000, last_aggregate_id=10
    )

    assert store.ingest("BTCUSDT", payload(11, 150_000), source="websocket")
    with store._connect() as db:
        cursor = db.execute(
            "SELECT last_aggregate_id, last_event_time_ms FROM stream_state WHERE symbol=?",
            ("BTCUSDT",),
        ).fetchone()
    assert cursor == (11, 150_000)


def test_bounded_reconciliation_advances_websocket_cursor_to_rest_snapshot(tmp_path):
    store = TransactionVolumeDelta(tmp_path / "delta.sqlite3")
    store.ingest("BTCUSDT", payload(100, 100_000))
    store.ingest("BTCUSDT", payload(102, 200_000))
    with store._connect() as db:
        db.execute(
            """INSERT INTO unresolved_gap
               (symbol, first_missing_id, last_missing_id, start_time_ms, end_time_ms)
               VALUES (?, ?, ?, ?, ?)""",
            ("BTCUSDT", 0, 0, 0, 9223372036854775807),
        )

    store.ingest("BTCUSDT", payload(103, 1_400_000), source="rest")
    store.mark_reconciled_window(
        "BTCUSDT", from_ms=900_000, through_ms=1_500_000,
        first_aggregate_id=103, last_aggregate_id=103,
    )

    assert store.ingest("BTCUSDT", payload(104, 1_450_000), source="websocket")
    with store._connect() as db:
        cursor = db.execute(
            "SELECT last_aggregate_id, last_event_time_ms FROM stream_state WHERE symbol=?",
            ("BTCUSDT",),
        ).fetchone()
        gaps = db.execute(
            "SELECT COUNT(*) FROM unresolved_gap WHERE symbol=?", ("BTCUSDT",)
        ).fetchone()[0]
    assert cursor == (104, 1_450_000)
    assert gaps == 1
