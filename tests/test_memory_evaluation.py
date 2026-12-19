import sqlite3

import pytest

from eabinance.market_memory import MarketBehaviorMemory
from eabinance.memory_evaluation import evaluate_memory


def _build_memory(path):
    memory = MarketBehaviorMemory(path, horizon_ms=1)
    for index in range(61):
        memory.observe(
            symbol="BTCUSDT",
            observed_at_ms=1_000 + index * 10,
            direction="LONG" if index % 2 == 0 else "SHORT",
            reference_price=100 + index,
            m5_delta_ratio=0.1,
            m15_delta_ratio=0.08,
        )


def test_memory_evaluation_uses_purged_chronological_holdout_and_costs(tmp_path):
    path = tmp_path / "memory.sqlite3"
    _build_memory(path)
    result = evaluate_memory(
        path,
        holdout_fraction=0.30,
        round_trip_cost_bps=5.0,
        min_train_samples=5,
        min_test_samples=5,
    )

    assert result["status"] == "EVALUATED"
    assert result["split"] == "chronological_with_forward-label_purge"
    assert result["train"]["samples"] >= 5
    assert result["out_of_sample"]["samples"] >= 5
    assert result["out_of_sample"]["average_net_return_bps"] == pytest.approx(
        result["out_of_sample"]["average_gross_return_bps"] - 5.0
    )
    assert result["advisory_only"] is True
    assert result["changes_trading_decisions"] is False
    assert result["per_symbol_direction"]


def test_memory_evaluation_reports_insufficient_sample_without_promoting_edge(tmp_path):
    path = tmp_path / "memory.sqlite3"
    memory = MarketBehaviorMemory(path, horizon_ms=1)
    memory.observe(
        symbol="BTCUSDT", observed_at_ms=100, direction="LONG",
        reference_price=100, m5_delta_ratio=0.1, m15_delta_ratio=0.1,
    )
    memory.observe(
        symbol="BTCUSDT", observed_at_ms=110, direction="LONG",
        reference_price=101, m5_delta_ratio=0.1, m15_delta_ratio=0.1,
    )
    result = evaluate_memory(path, min_train_samples=20, min_test_samples=20)
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["advisory_only"] is True


def test_memory_evaluation_purges_cross_boundary_labels_and_keeps_equal_times_together(tmp_path):
    path = tmp_path / "memory.sqlite3"
    MarketBehaviorMemory(path, horizon_ms=1)
    rows = [
        ("BTCUSDT", "LONG", 100, 110, "10", "100", "0.1", "0.1"),
        ("BTCUSDT", "LONG", 110, 121, "20", "100", "0.1", "0.1"),
        ("BTCUSDT", "LONG", 120, 130, "30", "100", "0.1", "0.1"),
        ("ETHUSDT", "LONG", 120, 130, "40", "100", "0.1", "0.1"),
        ("BTCUSDT", "LONG", 130, 140, "50", "100", "0.1", "0.1"),
        ("BTCUSDT", "LONG", 140, 150, "60", "100", "0.1", "0.1"),
    ]
    with sqlite3.connect(path) as db:
        db.executemany(
            """INSERT INTO flow_observation
               (symbol, direction, observed_at_ms, resolved_at_ms, signed_return_bps,
                reference_price, m5_delta_ratio, m15_delta_ratio)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )

    result = evaluate_memory(
        path,
        holdout_fraction=0.5,
        round_trip_cost_bps=0,
        min_train_samples=1,
        min_test_samples=1,
    )

    assert result["holdout_start_ms"] == 120
    assert result["training_observations"] == 1
    assert result["out_of_sample_observations"] == 4
    assert result["purged_observations"] == 1
    assert result["train"]["average_gross_return_bps"] == pytest.approx(10)
    assert result["out_of_sample"]["average_gross_return_bps"] == pytest.approx(45)
    btc_group = result["per_symbol_direction"]["BTCUSDT:LONG"]
    eth_group = result["per_symbol_direction"]["ETHUSDT:LONG"]
    assert btc_group["train"]["samples"] == 1
    assert btc_group["out_of_sample"]["samples"] == 3
    assert eth_group["train"]["samples"] == 0
    assert eth_group["out_of_sample"]["samples"] == 1


def test_memory_evaluation_rejects_invalid_cost_and_missing_database(tmp_path):
    path = tmp_path / "missing.sqlite3"
    with pytest.raises(FileNotFoundError):
        evaluate_memory(path)
    with pytest.raises(ValueError, match="round_trip_cost_bps"):
        evaluate_memory(path, round_trip_cost_bps=-1)
    with pytest.raises(ValueError, match="minimum sample counts"):
        evaluate_memory(path, min_train_samples=True)
