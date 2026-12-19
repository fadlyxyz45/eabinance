from decimal import Decimal

from eabinance.scanner import eligible_usdm_symbols, scan_market


def test_eligible_symbols_filters_to_active_usdt_perpetuals():
    info = {
        "symbols": [
            {"symbol": "BTCUSDT", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT"},
            {"symbol": "ETHUSDT", "status": "TRADING", "contractType": "CURRENT_QUARTER", "quoteAsset": "USDT"},
            {"symbol": "BTCUSDC", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDC"},
            {"symbol": "OLDUSDT", "status": "BREAK", "contractType": "PERPETUAL", "quoteAsset": "USDT"},
            {"symbol": "BTCUSDT", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT"},
        ]
    }
    assert eligible_usdm_symbols(info) == ["BTCUSDT"]


def make_rows(interval="5m", open_price="100", close_price="101", taker_buy="60"):
    step = 300_000 if interval == "5m" else 900_000
    base = 11_900_000 - (12 * step) - 60_000 + 1
    completed = [
        [base + i * step, open_price, "102", "99", close_price, "100",
         base + (i + 1) * step - 1, "0", 10, taker_buy, "0", "0"]
        for i in range(12)
    ]
    return completed + [[base + 12 * step, "100", "102", "99", "101", "100",
                         base + 13 * step - 1, "0", 10, "60", "0", "0"]]


class FakeClient:
    def __init__(self, positions=None):
        self.positions = positions or []
        self.calls = []

    def server_time(self):
        return {"serverTime": 11_900_000}

    def exchange_info(self):
        return {
            "symbols": [
                {"symbol": symbol, "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT"}
                for symbol in ["BTCUSDT", "ETHUSDT", "XRPUSDT", "SOLUSDT"]
            ]
        }

    def account(self):
        return {"positions": self.positions}

    def klines(self, symbol, interval, limit):
        self.calls.append((symbol, interval, limit))
        return make_rows(interval)


def test_scanner_scans_all_pairs_ranks_candidates_and_respects_three_slots():
    client = FakeClient([{"symbol": "DOGEUSDT", "positionAmt": "1"}])
    result = scan_market(client)
    assert result["symbols_scanned"] == 4
    assert len(client.calls) == 8
    assert result["open_positions"] == 1
    assert result["available_slots"] == 2
    assert len(result["selected_candidates"]) == 2
    assert Decimal(result["selected_candidates"][0]["score"]) == Decimal("0.2")


def test_scanner_does_not_select_candidates_when_three_positions_are_open():
    client = FakeClient([{"positionAmt": "1"}, {"positionAmt": "-1"}, {"positionAmt": "2"}])
    result = scan_market(client)
    assert result["available_slots"] == 0
    assert result["selected_candidates"] == []


def test_scanner_excludes_unfinished_kline_before_analysis():
    client = FakeClient()
    result = scan_market(client)
    assert result["scan_complete"] is True
    assert result["signals_found"] == 4


def test_scanner_skips_symbol_with_zero_volume_candles_and_continues():
    client = FakeClient()
    original_klines = client.klines

    def klines(symbol, interval, limit):
        rows = original_klines(symbol, interval, limit)
        if symbol == "BTCUSDT":
            rows[0][5] = "0"
        return rows

    client.klines = klines
    result = scan_market(client)
    assert result["scan_complete"] is True
    assert result["symbols_scanned"] == 4
    assert result["invalid_candle_symbols"] == ["BTCUSDT"]
    assert result["signals_found"] == 3

def test_scanner_rejects_stale_candles_without_marking_scan_incomplete():
    client = FakeClient()
    original_klines = client.klines

    def stale_klines(symbol, interval, limit):
        rows = original_klines(symbol, interval, limit)
        rows[-2][6] = 1
        return rows

    client.klines = stale_klines
    result = scan_market(client)

    assert result["scan_complete"] is True
    assert result["signals_found"] == 0
    assert result["stale_candle_symbols"] == [
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT"
    ]


def test_scanner_rejects_future_dated_candles():
    client = FakeClient()
    original_klines = client.klines

    def future_klines(symbol, interval, limit):
        rows = original_klines(symbol, interval, limit)
        rows[-2][6] = 11_900_001
        return rows

    client.klines = future_klines
    result = scan_market(client)

    assert result["signals_found"] == 0
    assert len(result["stale_candle_symbols"]) == 4

