"""Evidence-based memory of completed M5/M15 order-flow observations.

This store evaluates the forward market response to an observed flow signal.
It is advisory telemetry only: historical outcomes never change the scanner's
signal, ranking, sizing, or execution permission.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any


class MarketBehaviorMemory:
    """Persist flow observations and resolve their fixed-horizon outcomes."""

    def __init__(self, path: str | Path | None = None, *, horizon_ms: int = 900_000) -> None:
        if isinstance(horizon_ms, bool) or not isinstance(horizon_ms, int) or horizon_ms <= 0:
            raise ValueError("horizon_ms must be a positive integer")
        configured = path if path is not None else os.getenv(
            "MARKET_BEHAVIOR_DB_PATH", ".runtime/market-behavior.sqlite3"
        )
        self.path = Path(configured)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.horizon_ms = horizon_ms
        db = self._connect()
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                """CREATE TABLE IF NOT EXISTS flow_observation (
                    observation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    observed_at_ms INTEGER NOT NULL,
                    direction TEXT NOT NULL CHECK(direction IN ('LONG', 'SHORT')),
                    reference_price TEXT NOT NULL,
                    m5_delta_ratio TEXT NOT NULL,
                    m15_delta_ratio TEXT NOT NULL,
                    resolved_at_ms INTEGER,
                    outcome_price TEXT,
                    signed_return_bps TEXT,
                    UNIQUE(symbol, observed_at_ms)
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_flow_observation_lookup "
                "ON flow_observation(symbol, direction, resolved_at_ms)"
            )
            db.commit()
        finally:
            db.close()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def observe(
        self,
        *,
        symbol: str,
        observed_at_ms: int,
        direction: str,
        reference_price: str | float,
        m5_delta_ratio: str | float,
        m15_delta_ratio: str | float,
    ) -> dict[str, Any]:
        """Resolve matured observations, then append this signal snapshot."""
        if not symbol or direction not in {"LONG", "SHORT"}:
            raise ValueError("symbol and LONG/SHORT direction are required")
        if isinstance(observed_at_ms, bool) or observed_at_ms <= 0:
            raise ValueError("observed_at_ms must be a positive exchange timestamp")
        price = float(reference_price)
        m5 = float(m5_delta_ratio)
        m15 = float(m15_delta_ratio)
        if not all(map(lambda value: value == value and abs(value) != float("inf"), (price, m5, m15))):
            raise ValueError("market observation values must be finite")
        if price <= 0:
            raise ValueError("reference_price must be positive")

        cutoff = observed_at_ms - self.horizon_ms
        db = self._connect()
        try:
            pending = db.execute(
                """SELECT observation_id, direction, reference_price
                   FROM flow_observation
                   WHERE symbol = ? AND resolved_at_ms IS NULL AND observed_at_ms <= ?""",
                (symbol, cutoff),
            ).fetchall()
            for observation_id, old_direction, old_price_text in pending:
                old_price = float(old_price_text)
                sign = 1.0 if old_direction == "LONG" else -1.0
                signed_return = ((price / old_price) - 1.0) * 10_000 * sign
                db.execute(
                    """UPDATE flow_observation
                       SET resolved_at_ms = ?, outcome_price = ?, signed_return_bps = ?
                       WHERE observation_id = ? AND resolved_at_ms IS NULL""",
                    (observed_at_ms, str(price), str(signed_return), observation_id),
                )
            db.execute(
                """INSERT INTO flow_observation
                   (symbol, observed_at_ms, direction, reference_price,
                    m5_delta_ratio, m15_delta_ratio)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(symbol, observed_at_ms) DO NOTHING""",
                (symbol, observed_at_ms, direction, str(price), str(m5), str(m15)),
            )
            db.commit()
        finally:
            db.close()
        return self.summary(symbol=symbol, direction=direction)

    def summary(self, *, symbol: str, direction: str, limit: int = 100) -> dict[str, Any]:
        if direction not in {"LONG", "SHORT"}:
            raise ValueError("direction must be LONG or SHORT")
        if limit < 1:
            raise ValueError("limit must be positive")
        db = self._connect()
        try:
            rows = db.execute(
                """SELECT signed_return_bps FROM flow_observation
                   WHERE symbol = ? AND direction = ? AND resolved_at_ms IS NOT NULL
                   ORDER BY resolved_at_ms DESC LIMIT ?""",
                (symbol, direction, limit),
            ).fetchall()
        finally:
            db.close()
        returns = [float(row[0]) for row in rows]
        wins = sum(value > 0 for value in returns)
        return {
            "resolved_observations": len(returns),
            "win_rate": wins / len(returns) if returns else None,
            "average_signed_return_bps": sum(returns) / len(returns) if returns else None,
            "sample_limit": limit,
            "advisory_only": True,
        }
