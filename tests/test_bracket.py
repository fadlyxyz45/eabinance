from decimal import Decimal

import pytest

from eabinance.bracket import build_bracket


M5 = [(101, 100), (102, 100), (101, 100), (103, 100), (101, 100)]
M15 = [(103, 100), (102, 100), (104, 100), (103, 100), (102, 100)]


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_bracket_uses_actual_fill_and_meets_net_two_to_one(direction):
    result = build_bracket(
        direction=direction,
        actual_entry_price="1000",
        m5_candles=M5,
        m15_candles=M15,
        tick_size="0.1",
        entry_fee_rate="0.0004",
        exit_fee_rate="0.0004",
    )
    assert result["entry_price"] == Decimal("1000")
    assert result["stop_distance"] == Decimal("4")
    assert result["net_reward_risk"] >= Decimal("2")
    if direction == "LONG":
        assert result["stop_loss"] < result["entry_price"] < result["take_profit"]
    else:
        assert result["take_profit"] < result["entry_price"] < result["stop_loss"]


def test_larger_m15_median_range_sets_sl_distance():
    result = build_bracket(
        direction="SHORT",
        actual_entry_price="1000",
        m5_candles=M5,
        m15_candles=M15,
        tick_size="0.1",
        entry_fee_rate="0",
        exit_fee_rate="0",
    )
    assert result["m5_median_range"] == Decimal("1")
    assert result["m15_median_range"] == Decimal("3")
    assert result["stop_distance"] == Decimal("3")


@pytest.mark.parametrize("bad", [[], [(1, 1)] * 4, [(1, 1)] * 21])
def test_rejects_insufficient_or_excessive_candle_history(bad):
    with pytest.raises(ValueError):
        build_bracket(
            direction="LONG",
            actual_entry_price="1000",
            m5_candles=bad,
            m15_candles=M15,
            tick_size="0.1",
            entry_fee_rate="0",
            exit_fee_rate="0",
        )


def test_rejects_invalid_candle_and_fee_inputs():
    with pytest.raises(ValueError):
        build_bracket(
            direction="LONG",
            actual_entry_price="1000",
            m5_candles=[(99, 100)] * 5,
            m15_candles=M15,
            tick_size="0.1",
            entry_fee_rate="0",
            exit_fee_rate="0",
        )
    with pytest.raises(ValueError):
        build_bracket(
            direction="LONG",
            actual_entry_price="1000",
            m5_candles=M5,
            m15_candles=M15,
            tick_size="0.1",
            entry_fee_rate="1",
            exit_fee_rate="0",
        )


def test_tp_is_not_calculated_when_short_fee_cost_exceeds_available_reward():
    with pytest.raises(ValueError):
        build_bracket(
            direction="SHORT",
            actual_entry_price="10",
            m5_candles=[(11, 10)] * 5,
            m15_candles=[(11, 10)] * 5,
            tick_size="0.1",
            entry_fee_rate="0.4",
            exit_fee_rate="0.4",
        )
