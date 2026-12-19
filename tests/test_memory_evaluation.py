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


def test_memory_evaluation_rejects_invalid_cost_and_missing_database(tmp_path):
    path = tmp_path / "missing.sqlite3"
    with pytest.raises(FileNotFoundError):
        evaluate_memory(path)
    with pytest.raises(ValueError, match="round_trip_cost_bps"):
        evaluate_memory(path, round_trip_cost_bps=-1)
