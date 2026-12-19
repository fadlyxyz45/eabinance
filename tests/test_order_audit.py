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
