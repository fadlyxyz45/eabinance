from decimal import Decimal

import pytest

from eabinance.trailing import trailing_stop_price


@pytest.mark.parametrize(
    ("direction", "entry", "best", "expected"),
    [("LONG", "100", "120", "115.00"), ("SHORT", "100", "80", "85.00")],
)
def test_trailing_stop_locks_75_percent_of_favorable_gross_move(
    direction, entry, best, expected
):
    assert trailing_stop_price(
        direction=direction, entry_price=entry, best_price=best
    ) == Decimal(expected)


def test_custom_lock_fraction():
    assert trailing_stop_price(
        direction="LONG", entry_price="100", best_price="110", lock_fraction="0.5"
    ) == Decimal("105.0")


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_no_trailing_stop_until_position_is_profitable(direction):
    assert trailing_stop_price(
        direction=direction, entry_price="100", best_price="100"
    ) is None


@pytest.mark.parametrize(
    ("direction", "entry", "best"),
    [("LONG", "100", "99"), ("SHORT", "100", "101")],
)
def test_rejects_adverse_best_price(direction, entry, best):
    with pytest.raises(ValueError):
        trailing_stop_price(direction=direction, entry_price=entry, best_price=best)


@pytest.mark.parametrize(
    ("entry", "best", "fraction"),
    [("0", "1", "0.75"), ("100", "0", "0.75"), ("100", "110", "0"),
     ("100", "110", "1.01"), ("NaN", "110", "0.75")],
)
def test_rejects_invalid_numeric_inputs(entry, best, fraction):
    with pytest.raises(ValueError):
        trailing_stop_price(
            direction="LONG", entry_price=entry, best_price=best,
            lock_fraction=fraction,
        )


def test_rejects_unknown_direction():
    with pytest.raises(ValueError, match="direction"):
        trailing_stop_price(direction="SIDEWAYS", entry_price="100", best_price="110")
