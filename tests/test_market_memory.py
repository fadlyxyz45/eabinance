import pytest

from eabinance.market_memory import MarketBehaviorMemory


def test_market_memory_resolves_forward_outcome_for_long_and_short(tmp_path):
    memory = MarketBehaviorMemory(tmp_path / "market.sqlite3", horizon_ms=900_000)

    first = memory.observe(
        symbol="BTCUSDT", observed_at_ms=1_000_000, direction="LONG",
        reference_price="100", m5_delta_ratio="0.12", m15_delta_ratio="0.08",
    )
    assert first["resolved_observations"] == 0

    second = memory.observe(
        symbol="BTCUSDT", observed_at_ms=1_900_000, direction="LONG",
        reference_price="101", m5_delta_ratio="0.10", m15_delta_ratio="0.09",
    )
    assert second["resolved_observations"] == 1
    assert second["win_rate"] == 1.0
    assert second["average_signed_return_bps"] == pytest.approx(100.0)
    assert second["advisory_only"] is True

    memory.observe(
        symbol="ETHUSDT", observed_at_ms=2_000_000, direction="SHORT",
        reference_price="100", m5_delta_ratio="-0.1", m15_delta_ratio="-0.08",
    )
    short = memory.observe(
        symbol="ETHUSDT", observed_at_ms=2_900_000, direction="SHORT",
        reference_price="99", m5_delta_ratio="-0.12", m15_delta_ratio="-0.09",
    )
    assert short["resolved_observations"] == 1
    assert short["win_rate"] == 1.0
    assert short["average_signed_return_bps"] == pytest.approx(100.0)


def test_market_memory_does_not_resolve_before_fixed_horizon(tmp_path):
    memory = MarketBehaviorMemory(tmp_path / "market.sqlite3", horizon_ms=900_000)
    memory.observe(
        symbol="BTCUSDT", observed_at_ms=1_000_000, direction="LONG",
        reference_price="100", m5_delta_ratio="0.1", m15_delta_ratio="0.1",
    )
    result = memory.observe(
        symbol="BTCUSDT", observed_at_ms=1_899_999, direction="LONG",
        reference_price="105", m5_delta_ratio="0.1", m15_delta_ratio="0.1",
    )
    assert result["resolved_observations"] == 0


def test_market_memory_keeps_symbol_and_direction_history_separate(tmp_path):
    memory = MarketBehaviorMemory(tmp_path / "market.sqlite3", horizon_ms=1)
    memory.observe(
        symbol="BTCUSDT", observed_at_ms=100, direction="LONG",
        reference_price="100", m5_delta_ratio="0.1", m15_delta_ratio="0.1",
    )
    memory.observe(
        symbol="BTCUSDT", observed_at_ms=101, direction="SHORT",
        reference_price="101", m5_delta_ratio="-0.1", m15_delta_ratio="-0.1",
    )
    assert memory.summary(symbol="BTCUSDT", direction="LONG")["resolved_observations"] == 1
    assert memory.summary(symbol="BTCUSDT", direction="SHORT")["resolved_observations"] == 0
