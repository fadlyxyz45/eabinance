"""Durable transaction-level USD-M Futures volume delta telemetry.

This module is intentionally independent of signal generation and execution.
It consumes Binance aggregate trades and exposes only complete, reconciled bars.
"""
from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

BAR_MS = {"5m": 300_000, "15m": 900_000}


class InvalidTrade(ValueError):
    """An aggregate trade payload is malformed."""


def _decimal(value: Any, field: str) -> Decimal:
    if isinstance(value, bool):
        raise InvalidTrade(f"{field} must be numeric")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise InvalidTrade(f"{field} must be numeric") from None
    if not result.is_finite():
        raise InvalidTrade(f"{field} must be finite")
    return result


@dataclass(frozen=True, slots=True)
class Trade:
    aggregate_id: int
    price: Decimal
    quantity: Decimal
    trade_time_ms: int
    buyer_is_maker: bool

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> Trade:
        try:
            aggregate_id = payload["a"]
            trade_time = payload["T"]
            maker = payload["m"]
            if isinstance(aggregate_id, bool) or not isinstance(aggregate_id, int) or aggregate_id < 0:
                raise InvalidTrade("aggregate trade id is invalid")
            if isinstance(trade_time, bool) or not isinstance(trade_time, int) or trade_time <= 0:
                raise InvalidTrade("trade timestamp is invalid")
            if not isinstance(maker, bool):
                raise InvalidTrade("buyer-is-maker flag is invalid")
            price = _decimal(payload["p"], "price")
            quantity = _decimal(payload["q"], "quantity")
            if price <= 0 or quantity <= 0:
                raise InvalidTrade("price and quantity must be positive")
            return cls(aggregate_id, price, quantity, trade_time, maker)
        except KeyError as exc:
            raise InvalidTrade(f"missing aggregate trade field: {exc.args[0]}") from None


class TransactionVolumeDelta:
    """Persist aggregate trades and derive M5/M15 taker buy/sell delta bars."""

    def __init__(self, path: str | Path = ".runtime/transaction-volume-delta.sqlite3") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS agg_trade (
                symbol TEXT NOT NULL,
                aggregate_id INTEGER NOT NULL,
                trade_time_ms INTEGER NOT NULL,
                price TEXT NOT NULL,
                quantity TEXT NOT NULL,
                buyer_is_maker INTEGER NOT NULL CHECK(buyer_is_maker IN (0,1)),
                PRIMARY KEY(symbol, aggregate_id)
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_agg_trade_time
                ON agg_trade(symbol, trade_time_ms)""")
            db.execute("""CREATE TABLE IF NOT EXISTS stream_state (
                symbol TEXT PRIMARY KEY,
                last_event_time_ms INTEGER NOT NULL,
                last_aggregate_id INTEGER NOT NULL,
                gap_detected INTEGER NOT NULL DEFAULT 0,
                reconciled_through_ms INTEGER NOT NULL DEFAULT 0,
                reconciled_from_ms INTEGER NOT NULL DEFAULT 0
            )""")
            columns = {
                row[1] for row in db.execute("PRAGMA table_info(stream_state)")
            }
            if "reconciled_from_ms" not in columns:
                db.execute(
                    "ALTER TABLE stream_state ADD COLUMN reconciled_from_ms INTEGER NOT NULL DEFAULT 0"
                )
            db.execute("""CREATE TABLE IF NOT EXISTS unresolved_gap (
                symbol TEXT NOT NULL,
                first_missing_id INTEGER NOT NULL,
                last_missing_id INTEGER NOT NULL,
                start_time_ms INTEGER NOT NULL,
                end_time_ms INTEGER NOT NULL,
                PRIMARY KEY(symbol, first_missing_id, last_missing_id)
            )""")
            # Preserve pre-migration gap state conservatively. Existing gaps
            # have no recorded time bounds, so invalidate all bars until a
            # complete ID-range reconciliation proves recovery.
            db.execute(
                """INSERT OR IGNORE INTO unresolved_gap
                   (symbol, first_missing_id, last_missing_id, start_time_ms, end_time_ms)
                   SELECT symbol, 0, 0, 0, 9223372036854775807
                   FROM stream_state WHERE gap_detected=1"""
            )

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def next_reconciliation_batch(
        self, symbols: list[str], *, batch_size: int = 100
    ) -> list[str]:
        """Return the next persistent, non-overlapping reconciliation batch."""
        normalized = sorted(set(symbols))
        if not normalized:
            return []
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
            raise ValueError("batch_size must be a positive integer")
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS reconciliation_batch_state (
                singleton_id INTEGER PRIMARY KEY CHECK(singleton_id=1),
                next_offset INTEGER NOT NULL
            )""")
            db.execute(
                "INSERT OR IGNORE INTO reconciliation_batch_state(singleton_id,next_offset) VALUES(1,0)"
            )
            row = db.execute(
                "SELECT next_offset FROM reconciliation_batch_state WHERE singleton_id=1"
            ).fetchone()
            offset = int(row[0]) % len(normalized)
            end = min(offset + batch_size, len(normalized))
            batch = normalized[offset:end]
            next_offset = 0 if end >= len(normalized) else end
            db.execute(
                "UPDATE reconciliation_batch_state SET next_offset=? WHERE singleton_id=1",
                (next_offset,),
            )
        return batch

    def ingest(self, symbol: str, payload: dict[str, Any], *, source: str = "websocket") -> bool:
        """Insert one aggTrade; return False for an already-seen aggregate id."""
        if not symbol or not symbol.isalnum() or symbol != symbol.upper():
            raise ValueError("symbol must be uppercase alphanumeric")
        if source not in {"websocket", "rest"}:
            raise ValueError("source must be websocket or rest")
        trade = Trade.from_payload(payload)
        conflict = False
        replaced_by_rest = False
        with self._connect() as db:
            existing = db.execute(
                """SELECT trade_time_ms, price, quantity, buyer_is_maker
                   FROM agg_trade WHERE symbol=? AND aggregate_id=?""",
                (symbol, trade.aggregate_id),
            ).fetchone()
            if existing is not None:
                stored = (
                    int(existing[0]), Decimal(existing[1]), Decimal(existing[2]), bool(existing[3])
                )
                incoming = (
                    trade.trade_time_ms, trade.price, trade.quantity, trade.buyer_is_maker
                )
                if stored != incoming:
                    # Keep the conflicting row untouched and force a full
                    # REST ID-range reconciliation before any signal can use it.
                    db.execute(
                        """INSERT OR IGNORE INTO unresolved_gap
                           (symbol, first_missing_id, last_missing_id, start_time_ms, end_time_ms)
                           VALUES (?, ?, ?, ?, ?)""",
                        (
                            symbol, trade.aggregate_id, trade.aggregate_id,
                            min(int(existing[0]), trade.trade_time_ms),
                            max(int(existing[0]), trade.trade_time_ms),
                        ),
                    )
                    db.execute(
                        "UPDATE stream_state SET gap_detected=1 WHERE symbol=?", (symbol,)
                    )
                    if source == "rest":
                        db.execute(
                            """UPDATE agg_trade SET trade_time_ms=?, price=?, quantity=?,
                               buyer_is_maker=? WHERE symbol=? AND aggregate_id=?""",
                            (
                                trade.trade_time_ms, str(trade.price), str(trade.quantity),
                                int(trade.buyer_is_maker), symbol, trade.aggregate_id,
                            ),
                        )
                        replaced_by_rest = True
                    else:
                        conflict = True
                else:
                    return False

            if not conflict and not replaced_by_rest:
                previous = db.execute(
                    "SELECT last_aggregate_id, last_event_time_ms FROM stream_state WHERE symbol=?",
                    (symbol,),
                ).fetchone()
                db.execute(
                    """INSERT INTO agg_trade
                    (symbol, aggregate_id, trade_time_ms, price, quantity, buyer_is_maker)
                    VALUES (?, ?, ?, ?, ?, ?)""",
                    (symbol, trade.aggregate_id, trade.trade_time_ms, str(trade.price),
                     str(trade.quantity), int(trade.buyer_is_maker)),
                )
                if source == "websocket" and previous:
                    last_id, last_time = previous
                    # A delayed lower-ID event can legitimately arrive after a
                    # later event. Persist it, but do not move the stream cursor
                    # backwards or manufacture an inverted missing-ID range.
                    if trade.aggregate_id > last_id:
                        if trade.trade_time_ms < last_time:
                            raise InvalidTrade(
                                "newer aggregate trade ID has an older event timestamp"
                            )
                        gap = int(trade.aggregate_id > last_id + 1)
                        if gap:
                            db.execute(
                                """INSERT OR IGNORE INTO unresolved_gap
                                   (symbol, first_missing_id, last_missing_id, start_time_ms, end_time_ms)
                                   VALUES (?, ?, ?, ?, ?)""",
                                (
                                    symbol, last_id + 1, trade.aggregate_id - 1,
                                    last_time, trade.trade_time_ms,
                                ),
                            )
                        db.execute(
                            """UPDATE stream_state SET last_event_time_ms=?,
                            last_aggregate_id=?, gap_detected=MAX(gap_detected, ?)
                            WHERE symbol=?""",
                            (trade.trade_time_ms, trade.aggregate_id, gap, symbol),
                        )
                elif source == "websocket":
                    db.execute(
                        """INSERT INTO stream_state(symbol,last_event_time_ms,last_aggregate_id)
                        VALUES(?,?,?)""",
                        (symbol, trade.trade_time_ms, trade.aggregate_id),
                    )
        if conflict:
            raise InvalidTrade(
                f"aggregate trade ID {trade.aggregate_id} conflicts with stored payload; "
                "REST reconciliation is required"
            )
        return True

    def mark_reconciled(
        self, symbol: str, *, through_ms: int, last_aggregate_id: int,
        from_ms: int | None = None,
    ) -> None:
        """Clear a detected gap only when stored aggregate IDs prove continuity.

        The caller must first ingest every REST row in the recovery range. A
        cursor by itself is not evidence that the missing trades were fetched.
        """
        if not symbol or not symbol.isalnum() or symbol != symbol.upper():
            raise ValueError("symbol must be uppercase alphanumeric")
        if (
            isinstance(through_ms, bool) or not isinstance(through_ms, int) or through_ms <= 0
            or isinstance(last_aggregate_id, bool)
            or not isinstance(last_aggregate_id, int) or last_aggregate_id < 0
            or (
                from_ms is not None
                and (
                    isinstance(from_ms, bool) or not isinstance(from_ms, int)
                    or from_ms <= 0 or from_ms > through_ms
                )
            )
        ):
            raise ValueError("reconciliation cursor or coverage start is invalid")
        with self._connect() as db:
            bounds = db.execute(
                """SELECT MIN(aggregate_id), MAX(aggregate_id), COUNT(*), MAX(trade_time_ms),
                          MIN(trade_time_ms)
                   FROM agg_trade WHERE symbol=?""",
                (symbol,),
            ).fetchone()
            first_id, max_id, row_count, max_trade_time, _first_trade_time = bounds
            if first_id is None or max_id != last_aggregate_id:
                raise ValueError("reconciliation does not cover the stored aggregate-ID range")
            if row_count != last_aggregate_id - first_id + 1:
                raise ValueError("reconciliation contains missing aggregate trade IDs")
            timestamp_regression = db.execute(
                """SELECT current.aggregate_id
                   FROM agg_trade AS current
                   JOIN agg_trade AS previous
                     ON previous.symbol=current.symbol
                    AND previous.aggregate_id=current.aggregate_id-1
                   WHERE current.symbol=? AND current.aggregate_id>?
                     AND current.aggregate_id<=?
                     AND current.trade_time_ms<previous.trade_time_ms
                   LIMIT 1""",
                (symbol, first_id, last_aggregate_id),
            ).fetchone()
            if timestamp_regression is not None:
                raise ValueError("reconciliation contains regressing aggregate-trade timestamps")
            if max_trade_time > through_ms:
                raise ValueError("reconciliation timestamp precedes stored trades")
            db.execute("DELETE FROM unresolved_gap WHERE symbol=?", (symbol,))
            # Without an explicit REST window start, the earliest stored trade is
            # the only defensible lower coverage bound; its partial candle is invalid.
            coverage_start = from_ms if from_ms is not None else int(_first_trade_time)
            db.execute(
                """INSERT INTO stream_state(symbol,last_event_time_ms,last_aggregate_id,
                    gap_detected,reconciled_through_ms,reconciled_from_ms)
                VALUES(?,?,?,0,?,?)
                ON CONFLICT(symbol) DO UPDATE SET
                    last_event_time_ms=MAX(last_event_time_ms,excluded.last_event_time_ms),
                    last_aggregate_id=MAX(last_aggregate_id,excluded.last_aggregate_id),
                    reconciled_through_ms=MAX(reconciled_through_ms,excluded.reconciled_through_ms),
                    reconciled_from_ms=CASE
                        WHEN reconciled_from_ms=0 THEN excluded.reconciled_from_ms
                        ELSE MIN(reconciled_from_ms,excluded.reconciled_from_ms)
                    END,
                    gap_detected=0,
                    last_aggregate_id=MAX(last_aggregate_id,excluded.last_aggregate_id)""",
                (symbol, max_trade_time, last_aggregate_id, through_ms, coverage_start),
            )

    def mark_reconciled_window(
        self, symbol: str, *, from_ms: int, through_ms: int,
        first_aggregate_id: int, last_aggregate_id: int,
    ) -> None:
        """Certify a bounded REST snapshot without assuming older rows are complete.

        Fully covered bounded gaps are removed. A legacy unbounded gap is
        narrowed to the period before this window and remains unresolved.
        """
        values = (from_ms, through_ms, first_aggregate_id, last_aggregate_id)
        if (
            any(isinstance(value, bool) or not isinstance(value, int) for value in values)
            or from_ms <= 0 or through_ms < from_ms
            or first_aggregate_id < 0 or last_aggregate_id < first_aggregate_id
        ):
            raise ValueError("bounded reconciliation range is invalid")
        with self._connect() as db:
            bounds = db.execute(
                """SELECT MIN(aggregate_id), MAX(aggregate_id), COUNT(*),
                          MIN(trade_time_ms), MAX(trade_time_ms)
                   FROM agg_trade WHERE symbol=? AND trade_time_ms BETWEEN ? AND ?""",
                (symbol, from_ms, through_ms),
            ).fetchone()
            first_id, last_id, row_count, min_time, max_time = bounds
            expected_count = last_aggregate_id - first_aggregate_id + 1
            if (
                first_id != first_aggregate_id or last_id != last_aggregate_id
                or row_count != expected_count
                or min_time is None or min_time < from_ms or max_time > through_ms
            ):
                raise ValueError("bounded reconciliation does not prove a contiguous stored ID range")
            timestamp_regression = db.execute(
                """SELECT current.aggregate_id
                   FROM agg_trade AS current
                   JOIN agg_trade AS previous
                     ON previous.symbol=current.symbol
                    AND previous.aggregate_id=current.aggregate_id-1
                   WHERE current.symbol=? AND current.aggregate_id>?
                     AND current.aggregate_id<=?
                     AND current.trade_time_ms<previous.trade_time_ms
                   LIMIT 1""",
                (symbol, first_aggregate_id, last_aggregate_id),
            ).fetchone()
            if timestamp_regression is not None:
                raise ValueError("bounded reconciliation contains regressing aggregate-trade timestamps")
            # A bounded REST snapshot can narrow a legacy gap to the
            # period before the certified window, but cannot erase it: its
            # original missing-ID range has no trustworthy time boundaries.
            db.execute(
                """UPDATE unresolved_gap
                   SET end_time_ms=?
                   WHERE symbol=? AND start_time_ms=0
                     AND end_time_ms=9223372036854775807
                     AND ? > 0""",
                (from_ms - 1, symbol, from_ms),
            )
            # Remove only bounded gaps fully contained in the verified window.
            db.execute(
                """DELETE FROM unresolved_gap
                   WHERE symbol=? AND start_time_ms>0
                     AND start_time_ms>=? AND end_time_ms<=?""",
                (symbol, from_ms, through_ms),
            )
            remaining_gaps = db.execute(
                "SELECT COUNT(*) FROM unresolved_gap WHERE symbol=?", (symbol,)
            ).fetchone()[0]
            db.execute(
                """INSERT INTO stream_state(
                       symbol,last_event_time_ms,last_aggregate_id,gap_detected,
                       reconciled_through_ms,reconciled_from_ms
                   ) VALUES(?,?,?, ?,?,?)
                   ON CONFLICT(symbol) DO UPDATE SET
                       last_event_time_ms=MAX(last_event_time_ms,excluded.last_event_time_ms),
                       last_aggregate_id=MAX(last_aggregate_id,excluded.last_aggregate_id),
                       reconciled_through_ms=MAX(reconciled_through_ms,excluded.reconciled_through_ms),
                       reconciled_from_ms=CASE
                           WHEN reconciled_from_ms=0 THEN excluded.reconciled_from_ms
                           ELSE MIN(reconciled_from_ms,excluded.reconciled_from_ms)
                       END,
                       gap_detected=?
                """,
                (
                    symbol, max_time, last_aggregate_id, int(bool(remaining_gaps)),
                    through_ms, from_ms, int(bool(remaining_gaps)),
                ),
            )

    def reconciliation_bounds(self, symbol: str) -> dict[str, int] | None:
        """Return stored ID bounds and reconciliation progress for one symbol."""
        with self._connect() as db:
            bounds = db.execute(
                """SELECT MIN(aggregate_id), MAX(aggregate_id), COUNT(*), MAX(trade_time_ms)
                   FROM agg_trade WHERE symbol=?""", (symbol,)
            ).fetchone()
            progress = db.execute(
                """SELECT reconciled_through_ms, reconciled_from_ms
                   FROM stream_state WHERE symbol=?""",
                (symbol,),
            ).fetchone()
            gaps = db.execute(
                "SELECT COUNT(*) FROM unresolved_gap WHERE symbol=?", (symbol,)
            ).fetchone()[0]
        first_id, last_id, count, last_trade_time_ms = bounds
        if first_id is None:
            return None
        return {
            "first_id": int(first_id),
            "last_id": int(last_id),
            "count": int(count),
            "last_trade_time_ms": int(last_trade_time_ms),
            "reconciled_through_ms": int(progress[0]) if progress else 0,
            "reconciled_from_ms": int(progress[1]) if progress else 0,
            "unresolved_gaps": int(gaps),
        }

    def aggregate(
        self, symbol: str, interval: str, *, now_ms: int | None = None,
        grace_ms: int = 2_000, max_bars: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return closed bars; only reconciled, gap-free bars are VALID.

        max_bars bounds the time range read from SQLite. Signal generation
        needs only its latest 12-bar window, so callers should request that
        window rather than repeatedly loading the symbol's full lifetime.
        CVD is relative to the first returned bar when a bounded window is used.
        """
        if interval not in BAR_MS:
            raise ValueError("interval must be 5m or 15m")
        if isinstance(grace_ms, bool) or not isinstance(grace_ms, int) or grace_ms < 0:
            raise ValueError("grace_ms must be a non-negative integer")
        if max_bars is not None and (
            isinstance(max_bars, bool) or not isinstance(max_bars, int) or max_bars < 1
        ):
            raise ValueError("max_bars must be a positive integer")
        now = int(time.time() * 1000) if now_ms is None else now_ms
        if isinstance(now, bool) or not isinstance(now, int) or now <= 0:
            raise ValueError("now_ms must be a positive integer")
        width = BAR_MS[interval]
        with self._connect() as db:
            state = db.execute(
                """SELECT last_event_time_ms, reconciled_through_ms, reconciled_from_ms
                   FROM stream_state WHERE symbol=?""", (symbol,)
            ).fetchone()
            if state is None:
                return []
            _, reconciled, reconciled_from = state
            first_trade_time_ms, latest_trade_time_ms = db.execute(
                """SELECT MIN(trade_time_ms), MAX(trade_time_ms)
                   FROM agg_trade WHERE symbol=?""", (symbol,)
            ).fetchone()
            if first_trade_time_ms is None:
                return []

            certified_cutoff = min(now - grace_ms, reconciled)
            certified_last_start = (certified_cutoff // width) * width - width
            observed_last_start = (latest_trade_time_ms // width) * width
            wall_clock_last_start = ((now - grace_ms) // width) * width - width
            last_closed_start = min(
                max(certified_last_start, observed_last_start), wall_clock_last_start
            )
            coverage_start = (
                reconciled_from - (reconciled_from % width)
                if reconciled_from else first_trade_time_ms - (first_trade_time_ms % width)
            )
            first_start = coverage_start
            if max_bars is not None:
                first_start = max(coverage_start, last_closed_start - (max_bars - 1) * width)

            if last_closed_start < first_start:
                return []
            window_end = last_closed_start + width
            gaps = db.execute(
                """SELECT start_time_ms, end_time_ms FROM unresolved_gap
                   WHERE symbol=? AND start_time_ms < ? AND end_time_ms >= ?""",
                (symbol, window_end, first_start),
            ).fetchall()
            if max_bars is None:
                rows = db.execute(
                    """SELECT trade_time_ms, quantity, buyer_is_maker FROM agg_trade
                       WHERE symbol=? ORDER BY trade_time_ms, aggregate_id""", (symbol,)
                ).fetchall()
            else:
                rows = db.execute(
                    """SELECT trade_time_ms, quantity, buyer_is_maker FROM agg_trade
                       WHERE symbol=? AND trade_time_ms>=? AND trade_time_ms<?
                       ORDER BY trade_time_ms, aggregate_id""",
                    (symbol, first_start, window_end),
                ).fetchall()

        buckets: dict[int, dict[str, Decimal]] = {}
        for timestamp, quantity_text, maker in rows:
            start = timestamp - (timestamp % width)
            bucket = buckets.setdefault(start, {"buy": Decimal(0), "sell": Decimal(0)})
            # Binance m=true: buyer is maker, therefore seller was taker.
            bucket["sell" if maker else "buy"] += Decimal(quantity_text)

        # In bounded mode CVD is intentionally rebased to the first returned
        # candle. Its relative change is sufficient for the 12-bar signal and
        # avoids scanning or retaining lifetime transaction history.
        cvd_start_time_ms = first_start if max_bars is not None else coverage_start
        cumulative_delta = Decimal(0)
        result = []
        for start in range(first_start, last_closed_start + 1, width):
            end = start + width
            values = buckets.get(start, {"buy": Decimal(0), "sell": Decimal(0)})
            buy, sell = values["buy"], values["sell"]
            total = buy + sell
            overlaps_gap = any(
                gap_start < end and gap_end >= start for gap_start, gap_end in gaps
            )
            coverage_complete = not reconciled_from or start >= reconciled_from
            valid = end <= reconciled and not overlaps_gap and coverage_complete
            cumulative_delta += buy - sell
            result.append({
                "symbol": symbol, "interval": interval,
                "open_time_ms": start, "close_time_ms": end,
                "taker_buy_base": str(buy), "taker_sell_base": str(sell),
                "delta_base": str(buy - sell),
                "delta_ratio": str((buy - sell) / total) if total else "0",
                "cvd_base": str(cumulative_delta),
                "cvd_start_time_ms": cvd_start_time_ms,
                "status": "VALID" if valid else "INVALID",
                "reason": (
                    None if valid else "gap_overlap" if overlaps_gap
                    else "partial_coverage" if not coverage_complete else "unreconciled"
                ),
            })
        return result

    def ingest_rest_rows(self, symbol: str, rows: list[dict[str, Any]], *,
                         through_ms: int, last_aggregate_id: int) -> int:
        """Backfill REST aggTrades rows using the same dedupe key."""
        inserted = 0
        for row in rows:
            inserted += int(self.ingest(symbol, row, source="rest"))
        self.mark_reconciled(symbol, through_ms=through_ms, last_aggregate_id=last_aggregate_id)
        return inserted
