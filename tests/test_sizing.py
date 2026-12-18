from decimal import Decimal

import pytest

from eabinance.sizing import MARGIN_PER_POSITION, calculate_order_size


def test_uses_fixed_fifty_usdt_margin_and_existing_pair_leverage():
    result = calculate_order_size(
        reference_price="100",
        current_leverage="10",
        quantity_step="0.001",
        min_quantity="0.001",
        max_quantity="100000",
    )
    assert result["margin"] == Decimal("50")
    assert result["leverage"] == Decimal("10")
    assert result["target_notional"] == Decimal("500")
    assert result["quantity"] == Decimal("5")
    assert result["estimated_margin_used"] == Decimal("50")


def test_rounds_quantity_down_to_exchange_step_without_exceeding_margin():
    result = calculate_order_size(
        reference_price="333",
        current_leverage="7",
        quantity_step="0.01",
        min_quantity="0.01",
        max_quantity="100000",
    )
    assert result["quantity"] == Decimal("1.05")
    assert result["estimated_margin_used"] <= MARGIN_PER_POSITION


@pytest.mark.parametrize(
    "overrides",
    [
        {"reference_price": "0"},
        {"current_leverage": "0"},
        {"quantity_step": "0"},
        {"min_quantity": "0"},
        {"max_quantity": "0"},
    ],
)
def test_rejects_invalid_sizing_inputs(overrides):
    args = {
        "reference_price": "100",
        "current_leverage": "5",
        "quantity_step": "0.001",
        "min_quantity": "0.001",
        "max_quantity": "100000",
    }
    args.update(overrides)
    with pytest.raises((TypeError, ValueError)):
        calculate_order_size(**args)


def test_rejects_quantity_below_minimum_or_above_maximum():
    with pytest.raises(ValueError, match="below the symbol minimum"):
        calculate_order_size(
            reference_price="1000000",
            current_leverage="1",
            quantity_step="0.001",
            min_quantity="0.001",
            max_quantity="100",
        )
    with pytest.raises(ValueError, match="above the symbol maximum"):
        calculate_order_size(
            reference_price="0.0001",
            current_leverage="100",
            quantity_step="0.001",
            min_quantity="0.001",
            max_quantity="100",
        )


def test_rejects_exchange_minimum_notional():
    with pytest.raises(ValueError, match="below the symbol minimum"):
        calculate_order_size(
            reference_price="1",
            current_leverage="1",
            quantity_step="0.001",
            min_quantity="0.001",
            max_quantity="100000",
            min_notional="100",
        )
