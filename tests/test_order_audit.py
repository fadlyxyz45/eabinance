import pytest

from eabinance.order_audit import OrderAuditJournal


def test_order_audit_journal_persists_ordered_events(tmp_path):
    journal = OrderAuditJournal(tmp_path / "audit.sqlite3")

    first = journal.append(
        correlation_id="exec-test-1",
        symbol="BTCUSDT",
        event_type="MARKET_SUBMISSION_INTENT",
        details={"side": "BUY", "quantity": "0.01"},
    )
    second = journal.append(
        correlation_id="exec-test-1",
        symbol="BTCUSDT",
        event_type="ENTRY_FILL_CONFIRMED",
        details={"order_id": 123, "executed_quantity": "0.01"},
    )

    events = journal.events("exec-test-1")
    assert [event["event_id"] for event in events] == [first, second]
    assert [event["event_type"] for event in events] == [
        "MARKET_SUBMISSION_INTENT",
        "ENTRY_FILL_CONFIRMED",
    ]
    assert events[1]["details"]["order_id"] == 123


def test_order_audit_rejects_missing_correlation_fields(tmp_path):
    journal = OrderAuditJournal(tmp_path / "audit.sqlite3")
    with pytest.raises(ValueError, match="required"):
        journal.append(
            correlation_id="",
            symbol="BTCUSDT",
            event_type="ENTRY_FILL_CONFIRMED",
        )

def test_order_audit_records_cannot_be_updated_or_deleted(tmp_path):
    import sqlite3

    path = tmp_path / "audit.sqlite3"
    journal = OrderAuditJournal(path)
    journal.append(
        correlation_id="exec-immutable",
        symbol="ETHUSDT",
        event_type="CANDIDATE_RECEIVED",
    )

    db = sqlite3.connect(path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute(
                "UPDATE order_audit SET event_type = 'ALTERED' WHERE correlation_id = ?",
                ("exec-immutable",),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute(
                "DELETE FROM order_audit WHERE correlation_id = ?",
                ("exec-immutable",),
            )
    finally:
        db.close()

    assert journal.events("exec-immutable")[0]["event_type"] == "CANDIDATE_RECEIVED"

