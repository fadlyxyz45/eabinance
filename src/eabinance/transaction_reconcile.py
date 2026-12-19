"""REST reconciliation for Demo aggregate-trade stream continuity."""
from __future__ import annotations

from typing import Any

from eabinance.transaction_delta import TransactionVolumeDelta


class ReconciliationError(RuntimeError):
    """Raised when REST data cannot prove a complete aggregate-ID sequence."""


class AggregateTradeReconciler:
    """Backfill each symbol from its durable cursor and certify contiguous IDs."""

    def __init__(self, client: Any, store: TransactionVolumeDelta, *, page_limit: int = 1000,
                 max_pages: int = 1000) -> None:
        if not 1 <= page_limit <= 1000:
            raise ValueError("page_limit must be between 1 and 1000")
        if max_pages < 1:
            raise ValueError("max_pages must be positive")
        self.client = client
        self.store = store
        self.page_limit = page_limit
        self.max_pages = max_pages

    def reconcile(self, symbol: str, *, through_ms: int) -> dict[str, int | bool]:
        """Backfill unseen/missing IDs; never certify a partial or non-contiguous range."""
        if isinstance(through_ms, bool) or not isinstance(through_ms, int) or through_ms <= 0:
            raise ValueError("through_ms must be a positive integer")
        bounds = self.store.reconciliation_bounds(symbol)
        if bounds is None:
            return {"reconciled": False, "inserted": 0, "pages": 0}

        if bounds["reconciled_through_ms"] and not bounds["unresolved_gaps"]:
            cursor = bounds["last_id"] + 1
        else:
            cursor = bounds["first_id"]

        inserted = 0
        pages = 0
        latest_id = bounds["last_id"]
        while pages < self.max_pages:
            rows = self.client.agg_trades(symbol, from_id=cursor, limit=self.page_limit)
            pages += 1
            if not rows:
                break
            expected = cursor
            for row in rows:
                aggregate_id = row.get("a")
                if isinstance(aggregate_id, bool) or not isinstance(aggregate_id, int):
                    raise ReconciliationError("REST returned an invalid aggregate trade ID")
                if aggregate_id != expected:
                    raise ReconciliationError(
                        f"REST aggregate trade sequence is discontinuous at {expected}"
                    )
                expected += 1
            inserted += sum(
                int(self.store.ingest(symbol, row, source="rest")) for row in rows
            )
            latest_id = expected - 1
            cursor = expected
            if len(rows) < self.page_limit:
                break
        else:
            raise ReconciliationError("REST reconciliation exceeded its page safety limit")

        # An empty REST response is not evidence that the previous cursor is
        # current. Keep the previous certification unchanged and fail closed.
        if pages == 1 and not rows:
            return {"reconciled": False, "inserted": 0, "pages": pages}

        final_bounds = self.store.reconciliation_bounds(symbol)
        if final_bounds is None:
            raise ReconciliationError("stored aggregate-trade range disappeared")
        if final_bounds["count"] != final_bounds["last_id"] - final_bounds["first_id"] + 1:
            raise ReconciliationError("stored aggregate-trade IDs still contain a gap")
        # Do not certify a WebSocket event that arrived after the REST page:
        # it has not been independently confirmed by this reconciliation.
        if final_bounds["last_id"] != latest_id:
            raise ReconciliationError("stored cursor advanced beyond REST-confirmed aggregate IDs")
        if final_bounds["last_trade_time_ms"] > through_ms:
            raise ReconciliationError("REST returned a trade newer than the requested cutoff")
        # A quiet/stale symbol must not advance its validity horizon merely
        # because server time moved forward. Two minutes is the freshness bound.
        if through_ms - final_bounds["last_trade_time_ms"] > 120_000:
            return {"reconciled": False, "inserted": inserted, "pages": pages}
        self.store.mark_reconciled(
            symbol, through_ms=through_ms, last_aggregate_id=latest_id
        )
        return {"reconciled": True, "inserted": inserted, "pages": pages}
