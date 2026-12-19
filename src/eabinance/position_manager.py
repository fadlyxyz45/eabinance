"""Persistent runtime management for Binance USD-M Demo protective stops."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from eabinance.client import BinanceAPIError, api_bool
from eabinance.executor import ExecutionError
from eabinance.trailing import trailing_stop_price

LOCK_FRACTION = Decimal("0.75")


class PositionStateStore:
    """Small SQLite store; each write commits atomically."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path or os.getenv("POSITION_STATE_DB", ".runtime/position_state.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize_database()

    def _connect(self) -> sqlite3.Connection:
        # SQLite's native busy handler waits for concurrent writers without
        # replaying a transaction whose commit outcome could be ambiguous.
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def _initialize_database(self) -> None:
        # Set WAL once during store initialization. Reissuing journal_mode=WAL
        # on every connection can itself contend with active readers/writers.
        db = self._connect()
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                """CREATE TABLE IF NOT EXISTS position_state (
                    symbol TEXT PRIMARY KEY,
                    direction TEXT NOT NULL,
                    entry_price TEXT NOT NULL,
                    best_price TEXT NOT NULL,
                    stop_algo_id INTEGER NOT NULL,
                    stop_price TEXT NOT NULL
                )"""
            )
            db.commit()
        finally:
            db.close()

    @contextmanager
    def _db(self):
        db = self._connect()
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def get(self, symbol: str) -> dict[str, Any] | None:
        with self._db() as db:
            row = db.execute(
                "SELECT direction, entry_price, best_price, stop_algo_id, stop_price "
                "FROM position_state WHERE symbol = ?", (symbol,)
            ).fetchone()
        if row is None:
            return None
        return {
            "symbol": symbol, "direction": row[0], "entry_price": Decimal(row[1]),
            "best_price": Decimal(row[2]), "stop_algo_id": int(row[3]),
            "stop_price": Decimal(row[4]),
        }

    def all(self) -> dict[str, dict[str, Any]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT symbol, direction, entry_price, best_price, stop_algo_id, stop_price "
                "FROM position_state"
            ).fetchall()
        return {
            symbol: {
                "symbol": symbol,
                "direction": direction,
                "entry_price": Decimal(entry_price),
                "best_price": Decimal(best_price),
                "stop_algo_id": int(stop_algo_id),
                "stop_price": Decimal(stop_price),
            }
            for symbol, direction, entry_price, best_price, stop_algo_id, stop_price in rows
        }

    def save(
        self, *, symbol: str, direction: str, entry_price: Decimal,
        best_price: Decimal, stop_algo_id: int, stop_price: Decimal,
    ) -> None:
        if direction not in {"LONG", "SHORT"} or stop_algo_id <= 0:
            raise ValueError("invalid persisted position state")
        values = (symbol, direction, str(entry_price), str(best_price), stop_algo_id, str(stop_price))
        with self._db() as db:
            db.execute(
                """INSERT INTO position_state
                   (symbol, direction, entry_price, best_price, stop_algo_id, stop_price)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(symbol) DO UPDATE SET
                     direction=excluded.direction, entry_price=excluded.entry_price,
                     best_price=excluded.best_price, stop_algo_id=excluded.stop_algo_id,
                     stop_price=excluded.stop_price""",
                values,
            )

    def delete(self, symbol: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM position_state WHERE symbol = ?", (symbol,))


def _tick_size(exchange_info: dict[str, Any], symbol: str) -> Decimal:
    for item in exchange_info.get("symbols", []):
        if item.get("symbol") == symbol:
            filters = {f.get("filterType"): f for f in item.get("filters", [])}
            price_filter = filters.get("PRICE_FILTER")
            if not isinstance(price_filter, dict):
                break
            tick = Decimal(str(price_filter.get("tickSize", "0")))
            if tick > 0:
                return tick
            break
    raise ExecutionError(f"{symbol} has no valid PRICE_FILTER tick size.")


def _round_stop(price: Decimal, tick: Decimal, direction: str) -> Decimal:
    rounding = ROUND_FLOOR if direction == "LONG" else ROUND_CEILING
    return (price / tick).to_integral_value(rounding=rounding) * tick


def _order_type(order: dict[str, Any]) -> str:
    # Binance Algo Order query responses use orderType; POST requests use type.
    return str(order.get("orderType", order.get("type", ""))).upper()


def _active_protective_orders(
    orders: list[dict[str, Any]], symbol: str, side: str, order_type: str,
) -> list[dict[str, Any]]:
    """Return active close-all protective orders matching the position side."""
    return [
        order for order in orders
        if order.get("symbol") == symbol
        and _order_type(order) == order_type
        and str(order.get("side", "")).upper() == side
        and order.get("algoStatus", "NEW") == "NEW"
        and api_bool(order.get("closePosition"))
        and order.get("algoId") is not None
    ]


def _query_algo_by_client_id(
    client: Any, *, symbol: str, client_algo_id: str,
) -> dict[str, Any]:
    """Resolve an ambiguous trailing-stop POST without ever resubmitting it."""
    try:
        return client.query_algo_order(symbol, client_algo_id=client_algo_id)
    except BinanceAPIError as exc:
        if "Binance code -2013" not in str(exc):
            raise
        matches = [
            order for order in client.open_algo_orders(symbol)
            if order.get("clientAlgoId") == client_algo_id
        ]
        if len(matches) > 1:
            raise ExecutionError(
                f"{symbol} multiple trailing Algo Orders share clientAlgoId {client_algo_id}."
            ) from exc
        if matches:
            return matches[0]
        raise


class PositionManager:
    """Monitor open positions and ratchet close-all STOP_MARKET orders."""

    def __init__(self, store: PositionStateStore | None = None) -> None:
        self.store = store or PositionStateStore()

    @staticmethod
    def _emergency_close(client: Any, symbol: str, amount: Decimal) -> None:
        """Submit one reduce-only close and verify the exchange reports the symbol flat."""
        if amount == 0:
            return

        submission_error: Exception | None = None
        try:
            client.close_market_position(
                symbol=symbol, side="SELL" if amount > 0 else "BUY",
                quantity=format(abs(amount), "f"),
                client_order_id=f"trailclose-{uuid4().hex[:20]}",
            )
        except (BinanceAPIError, OSError) as exc:
            # A transport/API error can leave the submission outcome uncertain.
            # Never retry; reconcile the live position first.
            submission_error = exc

        try:
            remaining = next(
                (
                    row for row in client.position_risk()
                    if row.get("symbol") == symbol
                    and Decimal(str(row.get("positionAmt", "0"))) != 0
                ),
                None,
            )
        except (BinanceAPIError, OSError, TypeError, ValueError, KeyError, ArithmeticError) as exc:
            raise ExecutionError(
                f"{symbol} emergency-close outcome could not be verified; "
                "manual exchange reconciliation is required."
            ) from exc

        if remaining is not None:
            remaining_amount = Decimal(str(remaining.get("positionAmt", "0")))
            detail = (
                f"; submission_error={type(submission_error).__name__}"
                if submission_error is not None else ""
            )
            raise ExecutionError(
                f"{symbol} emergency close did not flatten the exchange position; "
                f"positionAmt={remaining_amount}{detail}. Manual intervention required."
            )

    @staticmethod
    def _cleanup_flat_protective_orders(client: Any, symbol: str) -> None:
        """Cancel and verify this symbol's close-all protective orders after flattening."""
        try:
            orders = client.open_algo_orders(symbol)
            for order in orders:
                if (
                    order.get("symbol") != symbol
                    or _order_type(order) not in {"STOP_MARKET", "TAKE_PROFIT_MARKET"}
                    or not api_bool(order.get("closePosition"))
                ):
                    continue
                raw_algo_id = order.get("algoId")
                if isinstance(raw_algo_id, bool) or raw_algo_id is None:
                    raise ValueError("protective order has no valid algoId")
                algo_id = int(raw_algo_id)
                if algo_id <= 0:
                    raise ValueError("protective order has no valid algoId")
                client.cancel_algo_order(symbol=symbol, algo_id=algo_id)

            remaining = [
                order for order in client.open_algo_orders(symbol)
                if order.get("symbol") == symbol
                and _order_type(order) in {"STOP_MARKET", "TAKE_PROFIT_MARKET"}
                and api_bool(order.get("closePosition"))
            ]
            if remaining:
                ids = [str(order.get("algoId", "UNKNOWN")) for order in remaining]
                raise RuntimeError(f"protective orders remain active: {ids}")
        except Exception as exc:
            raise ExecutionError(
                f"{symbol} is flat but protective-order cleanup could not be verified; "
                "manual exchange reconciliation is required."
            ) from exc

    def monitor(
        self, client: Any, *, symbols: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Manage all positions, or only the explicitly selected symbols.

        A symbol scope also limits orphan-state cleanup, preventing a one-shot
        entry test from touching positions that existed before that test.
        """
        if symbols is not None and (
            not isinstance(symbols, set)
            or any(not isinstance(symbol, str) or not symbol for symbol in symbols)
        ):
            raise TypeError("symbols must be a set of non-empty symbol strings or None.")
        if symbols == set():
            return []
        mode = client.position_mode()
        if mode.get("dualSidePosition") is not False:
            raise ExecutionError("Trailing manager requires Binance ONE-WAY position mode.")
        risk_rows = client.position_risk()
        open_positions: dict[str, dict[str, Any]] = {}
        for row in risk_rows:
            amount = Decimal(str(row.get("positionAmt", "0")))
            if amount != 0:
                if row.get("positionSide", "BOTH") != "BOTH":
                    raise ExecutionError("Trailing manager only supports ONE-WAY position rows.")
                symbol = str(row["symbol"])
                if symbols is None or symbol in symbols:
                    open_positions[symbol] = row

        stored_states = self.store.all()
        if symbols is not None:
            stored_states = {
                symbol: state for symbol, state in stored_states.items()
                if symbol in symbols
            }
        if not open_positions and not stored_states:
            return []
        results: list[dict[str, Any]] = []

        # Query only symbols with state/positions; the all-symbol endpoint has
        # a substantially higher request weight.
        for symbol in set(stored_states) - set(open_positions):
            for order in client.open_algo_orders(symbol):
                if (
                    order.get("symbol") == symbol
                    and order.get("algoId") is not None
                    and api_bool(order.get("closePosition"))
                ):
                    client.cancel_algo_order(symbol=symbol, algo_id=int(order["algoId"]))
            self.store.delete(symbol)

        for symbol, row in open_positions.items():
            amount = Decimal(str(row["positionAmt"]))
            direction = "LONG" if amount > 0 else "SHORT"
            side = "SELL" if direction == "LONG" else "BUY"
            entry = Decimal(str(row.get("entryPrice", "0")))
            mark = Decimal(str(row.get("markPrice", "0")))
            if entry <= 0 or mark <= 0:
                raise ExecutionError(f"{symbol} position risk lacks valid entryPrice/markPrice.")

            state = self.store.get(symbol)
            symbol_orders = client.open_algo_orders(symbol)
            stops = _active_protective_orders(symbol_orders, symbol, side, "STOP_MARKET")
            if not stops:
                self._emergency_close(client, symbol, amount)
                self._cleanup_flat_protective_orders(client, symbol)
                reason = (
                    "has no confirmed STOP_MARKET"
                    if state is None
                    else "has no active protective STOP_MARKET"
                )
                raise ExecutionError(
                    f"{symbol} {reason}; reduce-only emergency close submitted and exchange-confirmed flat."
                )

            take_profits = _active_protective_orders(symbol_orders, symbol, side, "TAKE_PROFIT_MARKET")
            if not take_profits:
                self._emergency_close(client, symbol, amount)
                self._cleanup_flat_protective_orders(client, symbol)
                raise ExecutionError(
                    f"{symbol} has no active protective TAKE_PROFIT_MARKET; "
                    "reduce-only emergency close submitted, exchange-confirmed flat, "
                    "and protective-order cleanup verified."
                )

            # Validate the TP against the same MARK_PRICE basis used by the
            # Algo Order client. A crossed-but-still-open TP is not accepted
            # as a healthy bracket.
            valid_take_profits = []
            for take_profit in take_profits:
                try:
                    trigger = Decimal(str(take_profit.get("triggerPrice", "0")))
                except (ArithmeticError, TypeError, ValueError):
                    continue
                if not trigger.is_finite() or trigger <= 0:
                    continue
                if (
                    (direction == "LONG" and trigger > mark)
                    or (direction == "SHORT" and trigger < mark)
                ):
                    valid_take_profits.append(take_profit)
            if not valid_take_profits:
                self._emergency_close(client, symbol, amount)
                self._cleanup_flat_protective_orders(client, symbol)
                raise ExecutionError(
                    f"{symbol} active TAKE_PROFIT_MARKET is invalid or crossed MARK_PRICE; "
                    "reduce-only emergency close submitted, exchange-confirmed flat, "
                    "and protective-order cleanup verified."
                )

            # Binance position-risk entryPrice can carry more precision than
            # the MARKET fill response persisted by the executor. Treat tiny
            # relative serialization/aggregation differences as the same entry,
            # while still rejecting a materially different position identity.
            entry_tolerance = max(abs(entry), abs(state["entry_price"])) * Decimal("1e-7") if state else Decimal(0)
            entry_matches = (
                state is not None
                and abs(state["entry_price"] - entry) <= entry_tolerance
            )
            if state is not None and (
                state["direction"] != direction or not entry_matches
            ):
                raise ExecutionError(
                    f"{symbol} position identity changed; refusing stale trailing state."
                )

            # Reconcile SQLite against exchange truth. The tightest confirmed
            # close-all stop is authoritative; this also recovers a stop accepted
            # by Binance just before a process interruption prevented the DB write.
            stops.sort(
                key=lambda item: Decimal(str(item.get("triggerPrice", "0"))),
                reverse=(direction == "LONG"),
            )
            stop = stops[0]
            stop_price = Decimal(str(stop.get("triggerPrice", "0")))
            if not stop_price.is_finite() or stop_price <= 0:
                raise ExecutionError(f"{symbol} exchange STOP_MARKET has an invalid triggerPrice.")
            stop_id = int(stop["algoId"])

            if (
                (direction == "LONG" and stop_price >= mark)
                or (direction == "SHORT" and stop_price <= mark)
            ):
                self._emergency_close(client, symbol, amount)
                self._cleanup_flat_protective_orders(client, symbol)
                raise ExecutionError(
                    f"{symbol} active STOP_MARKET has crossed MARK_PRICE; "
                    "reduce-only emergency close submitted, exchange-confirmed flat, "
                    "and protective-order cleanup verified."
                )

            if state is None:
                best = max(entry, mark) if direction == "LONG" else min(entry, mark)
            else:
                # Stored best_price may have the same harmless serialization
                # precision difference as entry_price. Normalize it to at least
                # break-even without inventing favorable movement.
                best = (
                    max(state["best_price"], entry)
                    if direction == "LONG"
                    else min(state["best_price"], entry)
                )

            # Persist the selected live stop before cleaning up older duplicates.
            # If cancellation fails, the next cycle can safely repeat reconciliation.
            if (
                state is None
                or state["entry_price"] != entry
                or state["best_price"] != best
                or state["stop_algo_id"] != stop_id
                or state["stop_price"] != stop_price
            ):
                self.store.save(
                    symbol=symbol, direction=direction, entry_price=entry, best_price=best,
                    stop_algo_id=stop_id, stop_price=stop_price,
                )
            state = {
                "symbol": symbol, "direction": direction, "entry_price": entry,
                "best_price": best, "stop_algo_id": stop_id, "stop_price": stop_price,
            }

            # Every remaining active stop is no tighter than the selected stop.
            for duplicate in stops[1:]:
                client.cancel_algo_order(
                    symbol=symbol, algo_id=int(duplicate["algoId"])
                )

            best = max(state["best_price"], mark) if direction == "LONG" else min(state["best_price"], mark)
            desired = trailing_stop_price(
                direction=direction, entry_price=entry, best_price=best,
                lock_fraction=LOCK_FRACTION,
            )
            if desired is None:
                if best != state["best_price"]:
                    self.store.save(
                        symbol=symbol, direction=direction, entry_price=entry, best_price=best,
                        stop_algo_id=state["stop_algo_id"], stop_price=state["stop_price"],
                    )
                results.append({"symbol": symbol, "status": "INITIAL_STOP_RETAINED"})
                continue

            tick = _tick_size(client.exchange_info(), symbol)
            desired = _round_stop(desired, tick, direction)
            tighter = desired > state["stop_price"] if direction == "LONG" else desired < state["stop_price"]
            if not tighter:
                if best != state["best_price"]:
                    self.store.save(
                        symbol=symbol, direction=direction, entry_price=entry, best_price=best,
                        stop_algo_id=state["stop_algo_id"], stop_price=state["stop_price"],
                    )
                results.append({"symbol": symbol, "status": "STOP_UNCHANGED"})
                continue

            # Do not submit a stop that is already through the current MARK_PRICE.
            if (direction == "LONG" and desired >= mark) or (direction == "SHORT" and desired <= mark):
                self._emergency_close(client, symbol, amount)
                self._cleanup_flat_protective_orders(client, symbol)
                raise ExecutionError(
                    f"{symbol} trailing level has crossed MARK_PRICE; reduce-only emergency close "
                    "submitted, exchange-confirmed flat, and protective-order cleanup verified."
                )

            client_algo_id = f"trail-{uuid4().hex[:24]}"
            try:
                replacement = client.place_algo_order(
                    symbol=symbol, side=side, order_type="STOP_MARKET",
                    trigger_price=format(desired, "f"),
                    client_algo_id=client_algo_id,
                )
            except BinanceAPIError as submit_error:
                # A lost response is ambiguous. Resolve the stable client ID once;
                # never repeat a protective-order POST blindly.
                try:
                    replacement = _query_algo_by_client_id(
                        client, symbol=symbol, client_algo_id=client_algo_id,
                    )
                except (BinanceAPIError, OSError, AttributeError, TypeError, ValueError) as query_error:
                    raise ExecutionError(
                        f"{symbol} replacement STOP_MARKET outcome is unknown; "
                        "the previous stop remains active and exchange reconciliation is required."
                    ) from query_error
                if replacement.get("clientAlgoId") not in (None, client_algo_id):
                    raise ExecutionError(
                        f"{symbol} trailing-stop reconciliation returned a different clientAlgoId."
                    ) from submit_error

            new_id = replacement.get("algoId")
            if (
                replacement.get("algoStatus") != "NEW"
                or isinstance(new_id, bool)
                or not isinstance(new_id, int)
                or new_id <= 0
                or replacement.get("clientAlgoId") not in (None, client_algo_id)
            ):
                raise ExecutionError(
                    f"{symbol} replacement STOP_MARKET was not confirmed by Binance; old stop retained."
                )

            # Persist the new active stop before canceling the old one. If cancel fails,
            # both close-all stops remain protective and the next cycle can reconcile.
            self.store.save(
                symbol=symbol, direction=direction, entry_price=entry, best_price=best,
                stop_algo_id=new_id, stop_price=desired,
            )
            client.cancel_algo_order(symbol=symbol, algo_id=state["stop_algo_id"])
            still_active = [
                order for order in client.open_algo_orders(symbol)
                if order.get("algoId") == state["stop_algo_id"]
                and str(order.get("algoStatus", "NEW")).upper() == "NEW"
            ]
            if still_active:
                raise ExecutionError(
                    f"{symbol} old STOP_MARKET cancellation was not verified; "
                    "both protective stops remain active for reconciliation."
                )
            results.append({
                "symbol": symbol, "status": "TRAILING_STOP_UPDATED",
                "best_price": str(best), "stop_price": str(desired),
                "replaced_algo_id": state["stop_algo_id"], "algo_id": int(new_id),
            })
        return results
