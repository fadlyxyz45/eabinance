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




def test_scanner_uses_only_reconciled_transaction_bars_when_store_is_enabled():
    class TransactionStore:
        def aggregate(self, symbol, interval, *, now_ms, max_bars=None):
            width = 300_000 if interval == "5m" else 900_000
            bars = []
            cvd = Decimal(0)
            first_start = (11_900_000 // width) * width - 12 * width
            for index in range(12):
                cvd += Decimal(20)
                open_time = first_start + index * width
                bars.append({
                    "status": "VALID",
                    "open_time_ms": open_time,
                    "close_time_ms": open_time + width,
                    "cvd_start_time_ms": first_start,
                    "taker_buy_base": "60",
                    "taker_sell_base": "40",
                    "cvd_base": str(cvd),
                })
            return bars

    client = FakeClient()
    result = scan_market(client, transaction_delta=TransactionStore())

    assert result["signals_found"] == 4
    assert result["signal_source"] == "RECONCILED_AGGTRADES"
    assert result["selected_candidates"][0]["signal_source"] == "RECONCILED_AGGTRADES"
    assert client.calls == []


def test_scanner_rejects_transaction_bars_that_are_not_reconciled():
    class IncompleteStore:
        def aggregate(self, symbol, interval, *, now_ms, max_bars=None):
            return [{
                "status": "INVALID",
                "open_time_ms": index * (300_000 if interval == "5m" else 900_000),
                "cvd_start_time_ms": 0,
                "taker_buy_base": "60",
                "taker_sell_base": "40",
                "cvd_base": "20",
            } for index in range(12)]

    result = scan_market(FakeClient(), transaction_delta=IncompleteStore())

    assert result["signals_found"] == 0
    assert result["transaction_data_rejected"] == [
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT"
    ]
    assert result["transaction_data_rejection_reasons"] == {
        "5m:invalid_bars:invalid_status": 4,
        "15m:invalid_bars:invalid_status": 4,
    }


def test_scanner_rejects_stale_reconciled_transaction_bars():
    class StaleTransactionStore:
        def aggregate(self, symbol, interval, *, now_ms, max_bars=None):
            width = 300_000 if interval == "5m" else 900_000
            max_age = 600_000 if interval == "5m" else 1_800_000
            latest_close = now_ms - max_age - 1
            first_start = latest_close - 12 * width
            return [{
                "status": "VALID",
                "open_time_ms": first_start + index * width,
                "close_time_ms": first_start + (index + 1) * width,
                "cvd_start_time_ms": first_start,
                "taker_buy_base": "60",
                "taker_sell_base": "40",
                "cvd_base": str((index + 1) * 20),
            } for index in range(12)]

    result = scan_market(FakeClient(), transaction_delta=StaleTransactionStore())

    assert result["signals_found"] == 0
    assert result["transaction_data_rejection_reasons"] == {
        "5m:stale_bars": 4,
        "15m:stale_bars": 4,
    }


def test_scanner_rejects_future_dated_reconciled_transaction_bars():
    class FutureTransactionStore:
        def aggregate(self, symbol, interval, *, now_ms, max_bars=None):
            width = 300_000 if interval == "5m" else 900_000
            latest_close = now_ms + 1
            first_start = latest_close - 12 * width
            return [{
                "status": "VALID",
                "open_time_ms": first_start + index * width,
                "close_time_ms": first_start + (index + 1) * width,
                "cvd_start_time_ms": first_start,
                "taker_buy_base": "60",
                "taker_sell_base": "40",
                "cvd_base": str((index + 1) * 20),
            } for index in range(12)]

    result = scan_market(FakeClient(), transaction_delta=FutureTransactionStore())

    assert result["signals_found"] == 0
    assert result["transaction_data_rejection_reasons"] == {
        "5m:future_bars": 4,
        "15m:future_bars": 4,
    }
