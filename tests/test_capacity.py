from decimal import Decimal

import pytest

from eabinance.capacity import MAX_OPEN_POSITIONS, available_position_slots, count_open_positions


def test_global_limit_is_three():
    assert MAX_OPEN_POSITIONS == 3


@pytest.mark.parametrize(
    ("amounts", "expected"),
    [
        ([], 0),
        (["0", "0.0", "-0"], 0),
        (["0.01"], 1),
        (["0.01", "-2", "0"], 2),
        (["1", "2", "3", "4"], 4),
    ],
)
def test_count_open_positions_counts_only_nonzero_positions(amounts, expected):
    positions = [{"symbol": f"PAIR{i}USDT", "positionAmt": amount} for i, amount in enumerate(amounts)]
    assert count_open_positions(positions) == expected


@pytest.mark.parametrize(
    ("amounts", "expected_slots"),
    [
        ([], 3),
        (["1"], 2),
        (["1", "-1"], 1),
        (["1", "1", "1"], 0),
        (["1", "1", "1", "1"], 0),
    ],
)
def test_available_slots_enforces_global_three_position_cap(amounts, expected_slots):
    positions = [{"positionAmt": amount} for amount in amounts]
    assert available_position_slots(positions) == expected_slots


def test_custom_capacity_and_invalid_values():
    assert available_position_slots([{"positionAmt": "1"}], max_positions=2) == 1
    with pytest.raises(ValueError):
        available_position_slots([], max_positions=0)
    with pytest.raises(ValueError):
        count_open_positions([{"positionAmt": "NaN"}])
