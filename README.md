# eabinance

Python bot foundation for Binance USD-M Futures Demo.

## Current scope

- Scans all active USDT perpetual contracts using completed M5 and M15 candles.
- Uses candle-derived taker-buy volume delta and candle direction only; no extra indicators.
- Ranks aligned LONG/SHORT signals and observes a global maximum of 3 open positions.
- Sets leverage to 3x for each flat symbol immediately before a new entry, confirms Binance accepted 3x, and sizes the order from 50 USDT target initial margin (about 150 USDT notional before quantity-step rounding).
- Rounds quantity down to LOT_SIZE and validates quantity and minimum-notional filters.
- When explicitly enabled, submits MARKET entries to the fixed Binance Demo endpoint.
- After a confirmed fill, calculates SL/TP from the actual average fill, current taker commission, exchange tick size, and the selected contract's own completed M5/M15 candle ranges.
- Places STOP_MARKET and TAKE_PROFIT_MARKET close-all orders through Binance's Algo Order endpoint.
- If post-fill bracket preparation or placement fails, submits a reduce-only MARKET emergency close and verifies the exchange position is flat before canceling any accepted protective orders. If the close outcome is uncertain, it reconciles exchange position state without blindly retrying; accepted protection is retained while exposure remains.
- Persists per-position entry, best favorable MARK_PRICE, and active stop Algo ID in SQLite (`.runtime/position_state.sqlite3`, configurable with `POSITION_STATE_DB`).
- Monitors open positions every 30 seconds, independently of the five-minute market scan; tightens STOP_MARKET at 75% of the maximum favorable move and rounds to the exchange tick size.
- Replaces a stop by placing and confirming the new close-all STOP_MARKET first, persisting its Algo ID, and only then canceling the old stop. A failed replacement leaves the previous stop active; a failed cancellation leaves both stops active.
- Recovers state after restart from the exchange's open STOP_MARKET Algo Order. If an open position has no confirmed protective stop, it submits a reduce-only emergency MARKET close and blocks new entries for that cycle.

## Transaction-level Volume Delta telemetry

The separate `eabinance.transaction_delta.TransactionVolumeDelta` store accepts Binance USD-M Futures `aggTrade` payloads and persists them in SQLite with a per-symbol aggregate-trade-ID deduplication key. Binance's `m=false` means buyer-initiated taker volume; `m=true` means seller-initiated taker volume. Quantities are base-asset units. It derives closed M5/M15 buy volume, sell volume, delta, delta ratio, and cumulative delta. Bars remain `INVALID` until a caller has completed REST `/fapi/v1/aggTrades` reconciliation through the bar close. A reconciliation cursor alone cannot clear a gap: the stored aggregate-ID range must be contiguous and end at the supplied ID. Unresolved gaps are tracked against their observed time span so a later gap does not automatically invalidate earlier, non-overlapping bars; legacy gaps without time bounds remain conservatively invalid until reconciliation. CVD is cumulative from the earliest trade retained in the database (`cvd_start_time_ms` identifies that origin). Empty intervals are omitted rather than fabricated as zero-volume bars. The client exposes a bounded `agg_trades()` read method (up to 1,000 rows per request); REST backfill must respect Binance's 48-hour history window and paginate without skipping IDs.

This is telemetry only in this change. It is deliberately not connected to scanner signal confirmation or order execution; the existing Kline-derived Order Flow remains unchanged. A production stream supervisor, reconnect/backfill orchestration, and runtime signal integration must be separately validated before this data can influence trading decisions.

## Execution mode

The runner scans every five minutes. It is read-only by default. MARKET order execution is enabled only when the local .env contains:

~~~dotenv
DEMO_ORDER_EXECUTION_ENABLED=true
~~~

This is an explicit opt-in. The API endpoint is hard-coded to https://demo-fapi.binance.com; there is no production URL setting. Never use production credentials. A Demo MARKET order can still create a simulated position, so review the code and verify account mode before enabling this setting.

Each entry is rechecked against the live account position count immediately before submission. The executor rejects HEDGE mode, duplicate positions, and existing regular/conditional orders for the same symbol. It sets the selected symbol to fixed 3x leverage before sizing and submitting the new MARKET entry. If Binance does not confirm 3x, the entry is blocked. If order submission times out or its outcome is ambiguous, the executor reconciles by client order ID and never blindly retries the MARKET order.

## Position sizing

Leverage is fixed at 3x for every new position. The executor sets 3x on the selected symbol before entry and stops if Binance does not confirm it. Position sizing targets 50 USDT margin (about 150 USDT notional) per position, subject to exchange quantity-step and minimum-notional rules. At three positions, target total margin is 150 USDT.

## SL/TP and trailing stop

The initial SL distance uses the larger median range from up to 12 completed M5/M15 BTCUSDT candles, expressed as a percentage of BTCUSDT price and scaled to the selected contract's fill price. The stop and take-profit prices are anchored to the actual average fill. TP is solved for net reward/risk of at least 1:2 using current taker commission rates for entry and exit, then rounded outward to the symbol tick size.

The trailing stop locks 75% of the maximum favorable gross price move: for LONG, entry + 75% of the favorable move; for SHORT, entry - 75%. The runtime manager observes Binance position-risk MARK_PRICE every 30 seconds and manages the exchange STOP_MARKET Algo Order independently of the five-minute scan. SQLite state is durable across restarts. If trailing management fails, that cycle does not scan or open new positions.

## Setup and tests

~~~bash
pkg update -y
pkg install python git -y
git clone https://github.com/fadlyxyz45/eabinance.git
cd eabinance
git switch main
python -m venv .venv
. .venv/bin/activate
# Termux / Android: install runtime and test dependencies without Ruff's native Rust build.
python -m pip install -e .
python -m pip install "pytest>=8,<9"
cp .env.example .env
pytest

# Ruff lint is run by GitHub Actions on its supported Linux runner.
# On a supported desktop/Linux development environment, use:
# python -m pip install -e ".[dev]"
# ruff check .
~~~

Add a dedicated Binance Demo API key and secret to .env locally. Do not paste credentials into chat or commit .env. Keep API-key withdrawal permission disabled. If the credentials file is outside the current project directory, point to it explicitly with `EABINANCE_ENV_FILE="$HOME/eabinance/.env"`; the setting is read before dotenv loading and does not expose the file contents.

Run the account preflight:

~~~bash
eabinance-preflight
~~~

Run the one-shot Demo integration test with explicit execution opt-in. By default it scans the market and submits at most one highest-ranked eligible MARKET order. Existing positions are permitted only when every position has correctly sided close-all STOP_MARKET and TAKE_PROFIT_MARKET Algo Orders; unassociated or malformed conditional orders block execution. Existing positions and their protections are not modified.

For a deterministic symbol/direction test, set both `DEMO_TEST_SYMBOL` and `DEMO_TEST_DIRECTION`. The executor still revalidates fresh completed M5/M15 Order Flow immediately before submission, and skips the MARKET order if the requested direction is no longer confirmed. Use `SHORT` for a SELL entry:

~~~bash
DEMO_ORDER_EXECUTION_ENABLED=true DEMO_TEST_SYMBOL=BTCUSDT DEMO_TEST_DIRECTION=SHORT DEMO_MAX_ORDERS=1 eabinance-demo-test
~~~

For automatic market selection instead:

~~~bash
DEMO_ORDER_EXECUTION_ENABLED=true DEMO_MAX_ORDERS=1 eabinance-demo-test
~~~

Run it from Termux with local Binance Demo credentials only. A successful test leaves the new simulated Demo position open with SL/TP protection; it does not close the test position automatically. The position manager is scoped to positions opened by that test. Never run with production credentials.

Run the continuous scanner/manager. It stays read-only unless DEMO_ORDER_EXECUTION_ENABLED=true:

~~~bash
eabinance-scan
~~~

Run position management without scanning markets or opening new positions. This command requires the same explicit Demo execution opt-in, but it only calls the persistent position manager every 30 seconds:

~~~bash
DEMO_ORDER_EXECUTION_ENABLED=true eabinance-manage
~~~

Use `eabinance-manage` when you want to observe or maintain existing Demo positions without allowing new entries. It can update/cancel protective Algo Orders or submit an emergency reduce-only close if its existing safety checks require it; it never submits an opening MARKET order.

The scanner uses Binance Kline taker-buy base volume to estimate delta, with a provisional 5% minimum absolute delta ratio on each timeframe and candle-direction agreement. This is a candle-derived taker-volume proxy, not a full depth-of-market order book or trade-by-trade footprint feed. Thresholds are initial Demo-observation filters, not validated profitability claims.

## Safety

- The client is pinned to the Binance Demo host; production URLs cannot be configured.
- Redirects are blocked so API-key headers are not forwarded to another host.
- Signed request parameters, credentials, and response bodies are not printed in errors.
- No withdrawal or transfer methods are implemented. Leverage is set to 3x per symbol immediately before each eligible new entry.
- A market order is never blindly retried after an ambiguous network result.
- Treat incomplete scans, API errors, or an emergency-close failure as requiring immediate review.
- This code does not guarantee profitability or eliminate slippage, funding, liquidity, or exchange outage risks.

## References

- [Binance USD-M Futures REST API](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/Introduction)
- [Binance Developer Documentation](https://developers.binance.com/en/docs/introduction)
