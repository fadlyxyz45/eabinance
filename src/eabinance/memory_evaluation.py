"""Offline, out-of-sample evaluation for Market Behavior Memory.

This report is research telemetry only. It never changes scan, sizing, or execution.
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
from pathlib import Path
from typing import Any


def _metrics(rows: list[tuple[float, int]], cost_bps: float) -> dict[str, Any]:
    returns = [value for value, _ in rows]
    net = [value - cost_bps for value in returns]
    count = len(returns)
    return {
        "samples": count,
        "win_rate_gross": sum(value > 0 for value in returns) / count if count else None,
        "average_gross_return_bps": sum(returns) / count if count else None,
        "win_rate_net": sum(value > 0 for value in net) / count if count else None,
        "average_net_return_bps": sum(net) / count if count else None,
    }


def evaluate_memory(
    path: str | Path,
    *,
    holdout_fraction: float = 0.30,
    round_trip_cost_bps: float = 0.0,
    min_train_samples: int = 20,
    min_test_samples: int = 20,
) -> dict[str, Any]:
    """Evaluate matured observations with a chronological, label-purged split.

    The split is made on observation time, not resolution time. All observations
    sharing the split timestamp belong to the holdout. Training observations
    whose forward label resolves after the holdout begins are purged entirely;
    they are not reassigned to the holdout set.
    """
    if (
        isinstance(holdout_fraction, bool)
        or not isinstance(holdout_fraction, (int, float))
        or not math.isfinite(holdout_fraction)
        or not 0.1 <= holdout_fraction <= 0.5
    ):
        raise ValueError("holdout_fraction must be between 0.1 and 0.5")
    if (
        isinstance(round_trip_cost_bps, bool)
        or not isinstance(round_trip_cost_bps, (int, float))
        or not math.isfinite(round_trip_cost_bps)
        or round_trip_cost_bps < 0
    ):
        raise ValueError("round_trip_cost_bps must be finite and non-negative")
    if (
        isinstance(min_train_samples, bool) or not isinstance(min_train_samples, int)
        or isinstance(min_test_samples, bool) or not isinstance(min_test_samples, int)
        or min_train_samples < 1 or min_test_samples < 1
    ):
        raise ValueError("minimum sample counts must be positive integers")

    db_path = Path(path)
    if not db_path.is_file():
        raise FileNotFoundError(f"Market Behavior Memory database not found: {db_path}")
    uri = db_path.resolve().as_uri() + "?mode=ro"
    try:
        with sqlite3.connect(uri, uri=True) as db:
            rows = db.execute(
                """SELECT symbol, direction, observed_at_ms, resolved_at_ms,
                          signed_return_bps
                   FROM flow_observation
                   WHERE resolved_at_ms IS NOT NULL
                     AND signed_return_bps IS NOT NULL
                   ORDER BY observed_at_ms ASC, observation_id ASC"""
            ).fetchall()
    except sqlite3.Error as exc:
        raise ValueError(f"Cannot read Market Behavior Memory database: {exc}") from exc

    if len(rows) < 2:
        return {
            "status": "INSUFFICIENT_DATA",
            "reason": "At least two resolved observations are required.",
            "resolved_observations": len(rows),
            "advisory_only": True,
            "changes_trading_decisions": False,
        }

    split_index = max(1, min(len(rows) - 1, int(len(rows) * (1.0 - holdout_fraction))))
    holdout_start_ms = int(rows[split_index][2])

    train_rows: list[tuple[Any, ...]] = []
    test_rows: list[tuple[Any, ...]] = []
    purged_count = 0
    for row in rows:
        observed_at_ms = int(row[2])
        resolved_at_ms = int(row[3])
        if observed_at_ms >= holdout_start_ms:
            test_rows.append(row)
        elif resolved_at_ms <= holdout_start_ms:
            train_rows.append(row)
        else:
            purged_count += 1

    train = [(float(row[4]), int(row[3])) for row in train_rows]
    test = [(float(row[4]), int(row[3])) for row in test_rows]
    train_metrics = _metrics(train, float(round_trip_cost_bps))
    test_metrics = _metrics(test, float(round_trip_cost_bps))
    enough_data = (
        train_metrics["samples"] >= min_train_samples
        and test_metrics["samples"] >= min_test_samples
    )

    groups: dict[str, dict[str, list[tuple[float, int]]]] = {}
    for row in train_rows:
        key = f"{row[0]}:{row[1]}"
        groups.setdefault(key, {"train": [], "test": []})
        groups[key]["train"].append((float(row[4]), int(row[3])))
    for row in test_rows:
        key = f"{row[0]}:{row[1]}"
        groups.setdefault(key, {"train": [], "test": []})
        groups[key]["test"].append((float(row[4]), int(row[3])))

    per_symbol_direction = {
        key: {
            "train": _metrics(value["train"], float(round_trip_cost_bps)),
            "out_of_sample": _metrics(value["test"], float(round_trip_cost_bps)),
        }
        for key, value in sorted(groups.items())
    }
    return {
        "status": "EVALUATED" if enough_data else "INSUFFICIENT_DATA",
        "split": "chronological_with_forward-label_purge",
        "holdout_fraction_requested": float(holdout_fraction),
        "holdout_start_ms": holdout_start_ms,
        "resolved_observations": len(rows),
        "training_observations": len(train),
        "out_of_sample_observations": len(test),
        "purged_observations": purged_count,
        "round_trip_cost_bps": float(round_trip_cost_bps),
        "train": train_metrics,
        "out_of_sample": test_metrics,
        "minimum_train_samples": min_train_samples,
        "minimum_test_samples": min_test_samples,
        "per_symbol_direction": per_symbol_direction,
        "advisory_only": True,
        "changes_trading_decisions": False,
        "warning": (
            "Observations may overlap in time and are not independent trades. "
            "This report is descriptive research, not proof of predictive edge."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate Market Behavior Memory offline.")
    parser.add_argument("--db", default=".runtime/market-behavior.sqlite3")
    parser.add_argument("--holdout-fraction", type=float, default=0.30)
    parser.add_argument("--round-trip-cost-bps", type=float, required=True)
    parser.add_argument("--min-train-samples", type=int, default=20)
    parser.add_argument("--min-test-samples", type=int, default=20)
    args = parser.parse_args()
    try:
        result = evaluate_memory(
            args.db,
            holdout_fraction=args.holdout_fraction,
            round_trip_cost_bps=args.round_trip_cost_bps,
            min_train_samples=args.min_train_samples,
            min_test_samples=args.min_test_samples,
        )
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["status"] == "EVALUATED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
