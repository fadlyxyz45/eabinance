from decimal import Decimal

import pytest

from eabinance.flow import analyze_timeframe_flow, combine_order_flow


def candle(open_price, close_price, volume="100", taker_buy="60"):
    return [0, str(open_price), "0", "0", str(close_price), volume, 0, "0", 0, taker_buy, "0", "0"]


def test_positive_taker_delta_and_bullish_candles_create_long_flow():
    result = analyze_timeframe_flow([candle(100, 101)] * 12)
    assert result["direction"] == "LONG"
    assert result["delta_ratio"] == Decimal("0.2")


def test_negative_taker_delta_and_bearish_candles_create_short_flow():
    result = analyze_timeframe_flow([candle(101, 100, taker_buy="40")] * 12)
    assert result["direction"] == "SHORT"
    assert result["delta_ratio"] == Decimal("-0.2")


def test_flow_requires_both_delta_and_price_direction_confirmation():
    assert analyze_timeframe_flow([candle(100, 101, taker_buy="50")] * 12)["direction"] == "NEUTRAL"
    assert analyze_timeframe_flow([candle(101, 100, taker_buy="60")] * 12)["direction"] == "NEUTRAL"


def test_m5_and_m15_must_agree_and_m15_has_higher_weight():
    m5 = {"direction": "LONG", "delta_ratio": Decimal("0.1")}
    m15 = {"direction": "LONG", "delta_ratio": Decimal("0.2")}
    result = combine_order_flow(m5, m15)
    assert result["direction"] == "LONG"
    assert result["score"] == Decimal("0.16")
    assert combine_order_flow(m5, {"direction": "SHORT", "delta_ratio": Decimal("-0.2")}) is None


@pytest.mark.parametrize("bad", [[], [candle(100, 101)] * 2])
def test_rejects_insufficient_history(bad):
    with pytest.raises(ValueError):
        analyze_timeframe_flow(bad)


def test_rejects_invalid_taker_volume():
    with pytest.raises(ValueError, match="taker-buy"):
        analyze_timeframe_flow([candle(100, 101, taker_buy="101")] * 12)
