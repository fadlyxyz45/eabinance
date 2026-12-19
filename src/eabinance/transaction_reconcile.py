"""REST reconciliation and bounded initial bootstrap for Demo aggTrade data."""
from __future__ import annotations

from typing import Any

from eabinance.transaction_delta import TransactionVolumeDelta

MAX_REST_LOOKBACK_MS = 48 * 60 * 60 * 1000
DEFAULT_BOOTSTRAP_LOOKBACK_MS = 4 * 60 * 60 * 1000
MAX_TRADE_AGE_MS = 120_000
RECONCILIATION_BAR_ALIGNMENT_MS = 15 * 60 * 1000


def _aligned_window_start(through_ms: int, lookback_ms: int) -> int:
    """Start at a full M15 boundary so no partially covered candle is certified."""
    requested_start = max(1, through_ms - lookback_ms)
    aligned_start = (
        requested_start // RECONCILIATION_BAR_ALIGNMENT_MS
        * RECONCILIATION_BAR_ALIGNMENT_MS
    )
    # Very early synthetic/test timelines may not contain a full M15 boundary.
    # Start at 1 ms in that case; aggregate() marks the first partial candle invalid.
    return aligned_start if aligned_start > 0 else 1


class ReconciliationError(RuntimeError):
    """Raised when REST data cannot prove a complete aggregate-ID sequence."""


class AggregateTradeReconciler:
    """Backfill each symbol and certify only contiguous, recent aggregate IDs."""

    def __init__(
        self,
        client: Any,
        store: TransactionVolumeDelta,
        *,
        page_limit: int = 1000,
        max_pages: int = 1000,
        bootstrap_lookback_ms: int = DEFAULT_BOOTSTRAP_LOOKBACK_MS,
    ) -> None:
        if not 1 <= page_limit <= 1000:
            raise ValueError("page_limit must be between 1 and 1000")
        if max_pages < 1:
            raise ValueError("max_pages must be positive")
        if not 1 <= bootstrap_lookback_ms <= MAX_REST_LOOKBACK_MS:
            raise ValueError("bootstrap lookback must be between 1 ms and 48 hours")
        self.client = client
        self.store = store
        self.page_limit = page_limit
        self.max_pages = max_pages
        self.bootstrap_lookback_ms = bootstrap_lookback_ms

    @staticmethod
    def _validate_page(
        rows: list[dict[str, Any]], expected_id: int | None,
        start_ms: int, through_ms: int,
    ) -> tuple[int, int, bool]:
        """Validate rows through the cutoff and stop at the first newer trade.

        Binance's fromId pagination cannot be combined with the initial time
        bounds. A later page can therefore contain trades newer than the fixed
        reconciliation cutoff. Those rows must not invalidate an otherwise
        contiguous snapshot, and must never be ingested into that snapshot.
        """
        next_id = expected_id
        accepted = 0
        for row in rows:
            if not isinstance(row, dict):
                raise ReconciliationError("REST returned a malformed aggregate trade")
            aggregate_id = row.get("a")
            trade_time = row.get("T")
            if isinstance(aggregate_id, bool) or not isinstance(aggregate_id, int):
                raise ReconciliationError("REST returned an invalid aggregate trade ID")
            if isinstance(trade_time, bool) or not isinstance(trade_time, int):
                raise ReconciliationError("REST returned an invalid aggregate trade timestamp")
            if trade_time < start_ms:
                raise ReconciliationError("REST returned a trade before the bootstrap window")
            if trade_time > through_ms:
                return next_id if next_id is not None else -1, accepted, True
            if next_id is not None and aggregate_id != next_id:
                raise ReconciliationError(
                    f"REST aggregate trade sequence is discontinuous at {next_id}"
                )
            next_id = aggregate_id + 1
            accepted += 1
        return next_id if next_id is not None else -1, accepted, False

    def _bootstrap(self, symbol: str, *, through_ms: int) -> dict[str, int | bool]:
        """Seed an empty store from a bounded REST window, then verify continuity."""
        start_ms = _aligned_window_start(through_ms, self.bootstrap_lookback_ms)
        inserted = 0
        pages = 0
        expected_id: int | None = None
        cursor: int | None = None

        while pages < self.max_pages:
            if cursor is None:
                rows = self.client.agg_trades(
                    symbol, start_time=start_ms, end_time=through_ms,
                    limit=self.page_limit,
                )
            else:
                rows = self.client.agg_trades(
                    symbol, from_id=cursor, limit=self.page_limit
                )
            pages += 1
            if not rows:
                break

            next_id, accepted_count, cutoff_reached = self._validate_page(
                rows, expected_id, start_ms, through_ms
            )
            for row in rows[:accepted_count]:
                inserted += int(self.store.ingest(symbol, row, source="rest"))
            if accepted_count:
                expected_id = next_id
                cursor = next_id
            if cutoff_reached or len(rows) < self.page_limit:
                break
        else:
            raise ReconciliationError("REST bootstrap exceeded its page safety limit")

        if pages == 1 and not rows:
            return {"reconciled": False, "inserted": 0, "pages": pages}

        bounds = self.store.reconciliation_bounds(symbol)
        if bounds is None:
            return {"reconciled": False, "inserted": inserted, "pages": pages}
        if bounds["count"] != bounds["last_id"] - bounds["first_id"] + 1:
            raise ReconciliationError("bootstrap aggregate-trade IDs contain a gap")
        if bounds["last_id"] != expected_id - 1:
            raise ReconciliationError("stored cursor differs from REST bootstrap cursor")
        if bounds["last_trade_time_ms"] > through_ms:
            raise ReconciliationError("REST returned a trade newer than the requested cutoff")
        if through_ms - bounds["last_trade_time_ms"] > MAX_TRADE_AGE_MS:
            return {"reconciled": False, "inserted": inserted, "pages": pages}

        self.store.mark_reconciled(
            symbol, through_ms=through_ms, last_aggregate_id=bounds["last_id"],
            from_ms=start_ms,
        )
        return {"reconciled": True, "inserted": inserted, "pages": pages}

    def _bootstrap_existing_window(
        self, symbol: str, *, through_ms: int
    ) -> dict[str, int | bool]:
        """Re-certify recent history in a legacy store using a bounded REST window.

        Older database rows and gaps are retained. Only the window fetched and
        proven contiguous by aggregate trade ID is eligible for certification.
        """
        start_ms = _aligned_window_start(through_ms, self.bootstrap_lookback_ms)
        inserted = 0
        pages = 0
        expected_id: int | None = None
        first_id: int | None = None
        cursor: int | None = None

        while pages < self.max_pages:
            if cursor is None:
                rows = self.client.agg_trades(
                    symbol, start_time=start_ms, end_time=through_ms,
                    limit=self.page_limit,
                )
            else:
                rows = self.client.agg_trades(
                    symbol, from_id=cursor, limit=self.page_limit
                )
            pages += 1
            if not rows:
                break
            next_id, accepted_count, cutoff_reached = self._validate_page(
                rows, expected_id, start_ms, through_ms
            )
            accepted_rows = rows[:accepted_count]
            if accepted_rows and first_id is None:
                first_id = accepted_rows[0]["a"]
            for row in accepted_rows:
                inserted += int(self.store.ingest(symbol, row, source="rest"))
            if accepted_count:
                expected_id = next_id
                cursor = next_id
            if cutoff_reached or len(rows) < self.page_limit:
                break
        else:
            raise ReconciliationError("REST bootstrap exceeded its page safety limit")

        if first_id is None or expected_id is None:
            return {"reconciled": False, "inserted": inserted, "pages": pages}
        last_id = expected_id - 1
        bounds = self.store.reconciliation_bounds(symbol)
        if bounds is None or through_ms - bounds["last_trade_time_ms"] > MAX_TRADE_AGE_MS:
            return {"reconciled": False, "inserted": inserted, "pages": pages}
        try:
            self.store.mark_reconciled_window(
                symbol, from_ms=start_ms, through_ms=through_ms,
                first_aggregate_id=first_id, last_aggregate_id=last_id,
            )
        except ValueError as exc:
            raise ReconciliationError(str(exc)) from None
        return {"reconciled": True, "inserted": inserted, "pages": pages}

    def reconcile(self, symbol: str, *, through_ms: int) -> dict[str, int | bool]:
        """Backfill unseen/missing IDs; never certify a partial or non-contiguous range."""
        if isinstance(through_ms, bool) or not isinstance(through_ms, int) or through_ms <= 0:
            raise ValueError("through_ms must be a positive integer")
        bounds = self.store.reconciliation_bounds(symbol)
        if bounds is None:
            return self._bootstrap(symbol, through_ms=through_ms)
        if not bounds["reconciled_from_ms"]:
            return self._bootstrap_existing_window(symbol, through_ms=through_ms)

        if bounds["reconciled_through_ms"] and not bounds["unresolved_gaps"]:
            cursor = bounds["last_id"] + 1
        else:
            cursor = bounds["first_id"]

        inserted = 0
        pages = 0
        latest_id = bounds["last_id"]
        cutoff_reached = False
        while pages < self.max_pages:
            rows = self.client.agg_trades(symbol, from_id=cursor, limit=self.page_limit)
            pages += 1
            if not rows:
                break
            expected = cursor
            accepted_count = 0
            for row in rows:
                if not isinstance(row, dict):
                    raise ReconciliationError("REST returned a malformed aggregate trade")
                aggregate_id = row.get("a")
                trade_time = row.get("T")
                if isinstance(aggregate_id, bool) or not isinstance(aggregate_id, int):
                    raise ReconciliationError("REST returned an invalid aggregate trade ID")
                if isinstance(trade_time, bool) or not isinstance(trade_time, int):
                    raise ReconciliationError("REST returned an invalid aggregate trade timestamp")
                if trade_time > through_ms:
                    cutoff_reached = True
                    break
                if aggregate_id != expected:
                    raise ReconciliationError(
                        f"REST aggregate trade sequence is discontinuous at {expected}"
                    )
                expected += 1
                accepted_count += 1
            inserted += sum(
                int(self.store.ingest(symbol, row, source="rest"))
                for row in rows[:accepted_count]
            )
            if accepted_count:
                latest_id = expected - 1
                cursor = expected
            if cutoff_reached or len(rows) < self.page_limit:
                break
        else:
            raise ReconciliationError("REST reconciliation exceeded its page safety limit")

        # An empty REST response is not evidence that the previous cursor is current.
        if pages == 1 and not rows:
            return {"reconciled": False, "inserted": 0, "pages": pages}

        final_bounds = self.store.reconciliation_bounds(symbol)
        if final_bounds is None:
            raise ReconciliationError("stored aggregate-trade range disappeared")
        if final_bounds["count"] != final_bounds["last_id"] - final_bounds["first_id"] + 1:
            raise ReconciliationError("stored aggregate-trade IDs still contain a gap")
        # The websocket may concurrently persist trades newer than this fixed
        # REST snapshot. Do not certify that snapshot against a moving cursor;
        # the next cycle will reconcile again with a newer cutoff.
        if final_bounds["last_trade_time_ms"] > through_ms:
            return {"reconciled": False, "inserted": inserted, "pages": pages}
        if final_bounds["last_id"] != latest_id:
            raise ReconciliationError("stored cursor advanced beyond REST-confirmed aggregate IDs")
        if through_ms - final_bounds["last_trade_time_ms"] > MAX_TRADE_AGE_MS:
            return {"reconciled": False, "inserted": inserted, "pages": pages}
        self.store.mark_reconciled(
            symbol, through_ms=through_ms, last_aggregate_id=latest_id
        )
        return {"reconciled": True, "inserted": inserted, "pages": pages}
