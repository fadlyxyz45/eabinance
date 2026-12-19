"""Append-only, durable audit journal for order lifecycle events."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class OrderAuditJournal:
    """Persist sanitized lifecycle events without update/delete operations."""

    def __init__(self, path: str | Path | None = None) -> None:
        configured = path if path is not None else os.getenv(
            "ORDER_AUDIT_DB_PATH", ".runtime/order-audit.sqlite3"
        )
        self.path = Path(configured)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute("PRAGMA busy_timeout=30000")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                """CREATE TABLE IF NOT EXISTS order_audit (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    occurred_at TEXT NOT NULL,
                    correlation_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    details_json TEXT NOT NULL
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_order_audit_correlation "
                "ON order_audit(correlation_id, event_id)"
            )
            # Enforce append-only semantics at the database layer as well as
            # through the public API, preventing accidental UPDATE/DELETE.
            db.execute(
                """CREATE TRIGGER IF NOT EXISTS order_audit_no_update
                   BEFORE UPDATE ON order_audit
                   BEGIN SELECT RAISE(ABORT, 'order_audit is append-only'); END"""
            )
            db.execute(
                """CREATE TRIGGER IF NOT EXISTS order_audit_no_delete
                   BEFORE DELETE ON order_audit
                   BEGIN SELECT RAISE(ABORT, 'order_audit is append-only'); END"""
            )
            db.commit()
        finally:
            db.close()

    def append(
        self,
        *,
        correlation_id: str,
        symbol: str,
        event_type: str,
        details: dict[str, Any] | None = None,
    ) -> int:
        if not correlation_id or not symbol or not event_type:
            raise ValueError("audit correlation_id, symbol, and event_type are required")
        payload = json.dumps(details or {}, sort_keys=True, separators=(",", ":"), default=str)
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute("PRAGMA busy_timeout=30000")
            db.execute("PRAGMA synchronous=FULL")
            cursor = db.execute(
                """INSERT INTO order_audit
                   (occurred_at, correlation_id, symbol, event_type, details_json)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    datetime.now(timezone.utc).isoformat(),
                    correlation_id,
                    symbol,
                    event_type,
                    payload,
                ),
            )
            db.commit()
            return int(cursor.lastrowid)
        finally:
            db.close()

    def events(self, correlation_id: str) -> list[dict[str, Any]]:
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute("PRAGMA busy_timeout=30000")
            rows = db.execute(
                """SELECT event_id, occurred_at, correlation_id, symbol,
                          event_type, details_json
                   FROM order_audit WHERE correlation_id = ?
                   ORDER BY event_id""",
                (correlation_id,),
            ).fetchall()
        finally:
            db.close()
        return [
            {
                "event_id": row[0],
                "occurred_at": row[1],
                "correlation_id": row[2],
                "symbol": row[3],
                "event_type": row[4],
                "details": json.loads(row[5]),
            }
            for row in rows
        ]
