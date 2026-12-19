from decimal import Decimal

from eabinance.transaction_flow import analyze_transaction_bars


def make_bars(interval="5m", *, direction="buy", count=12):
    width = 300_000 if interval == "5m" else 900_000
    result = []
    cvd = Decimal(0)
    for index in range(count):
        buy, sell = (Decimal(60), Decimal(40)) if direction == "buy" else (
            Decimal(40), Decimal(60)
        )
        cvd += buy - sell
        result.append({
            "status": "VALID",
            "open_time_ms": 1_000_000 + index * width,
            "cvd_start_time_ms": 1_000_000,
            "taker_buy_base": str(buy),
            "taker_sell_base": str(sell),
            "cvd_base": str(cvd),
        })
    return result


def test_transaction_flow_requires_delta_and_cvd_agreement():
    result = analyze_transaction_bars(make_bars(), "5m")
    assert result is not None
    assert result["direction"] == "LONG"
    assert result["delta_ratio"] == Decimal("0.2")
    assert result["cvd_change"] == Decimal(240)


def test_transaction_flow_detects_short():
    result = analyze_transaction_bars(make_bars(interval="15m", direction="sell"), "15m")
    assert result is not None
    assert result["direction"] == "SHORT"


def test_transaction_flow_fails_closed_on_unreconciled_or_missing_bar():
    bars = make_bars()
    bars[-1]["status"] = "INVALID"
    assert analyze_transaction_bars(bars, "5m") is None
    bars = make_bars()
    bars.pop(4)
    assert analyze_transaction_bars(bars, "5m") is None


def test_transaction_flow_rejects_inconsistent_cvd_progression():
    bars = make_bars()
    bars[5]["cvd_base"] = "-1000"
    assert analyze_transaction_bars(bars, "5m") is None


def test_transaction_flow_cvd_change_includes_first_selected_bar():
    bars = make_bars()
    result = analyze_transaction_bars(bars, "5m")
    assert result is not None
    assert result["cvd_change"] == sum(
        Decimal(bar["taker_buy_base"]) - Decimal(bar["taker_sell_base"])
        for bar in bars
    )
