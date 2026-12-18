# eabinance

Independent Python project for developing and validating a Binance USDⓈ-M Futures Demo integration.

## Current scope

This project currently provides a **read-only Demo account client**, a pure position-management calculation, and a continuous market scanner:
- Checks Demo server time and exchange metadata.
- Signs private account-information GET requests.
- Reports account balances, non-zero positions, open-order counts, and position mode.
- Calculates a volatility-based SL/TP bracket from the actual filled entry price using the larger median high-low range of up to 20 completed M5 and M15 candles; TP accounts for supplied entry and exit fee rates and targets net RR of at least 1:2.\n- Calculates a trailing-stop price locking 75% of the maximum favorable gross price move for LONG and SHORT positions.
- Provides a pure global position-capacity guard: at most 3 non-zero positions across the entire USD-M Futures account; an available slot is returned only when the global count is below 3.
- Scans all active USDT-margined perpetual contracts; fetches completed M5/M15 candles; evaluates taker-buy versus estimated taker-sell base-volume delta and candle direction; ranks only LONG/SHORT signals where both timeframes agree.
- Excludes the currently forming candle, reports the top candidates up to available global position slots, and repeats the read-only scan on a five-minute cadence.
- Calculates order quantity for a fixed 50 USDT margin using the leverage already configured for that symbol; quantity is rounded down to the exchange step size and checked against symbol quantity/notional limits.
- Includes mocked unit tests and GitHub Actions CI.

**Order placement, cancellation, transfers, leverage changes, and live trading are not implemented.** The scanner is read-only: it reports ranked candidates and capacity but does not open positions. Fixed-margin sizing is currently a pure calculation and is not connected to an order executor. The three-position limit is applied to candidate selection, not yet to an order executor. The new bracket planner is calculation-only and does not fetch candles, read account-specific commission rates, or submit protective orders. The Demo endpoint is fixed in code; there is no production endpoint override.

## Position sizing rule

Each new position uses a fixed initial margin allocation of 50 USDT. Target notional is calculated as 50 USDT multiplied by the leverage already configured for that symbol. The bot must read and use that existing leverage; it must not change leverage. Quantity is rounded down to the symbol's LOT_SIZE step and rejected if it violates the symbol's minimum/maximum quantity or minimum notional. Actual margin used can be slightly below 50 USDT after step-size rounding. With the global limit of 3 open positions, the maximum planned margin allocation is 150 USDT. This sizing module is calculation-only; it does not submit orders.

## SL/TP bracket rule\n\nThe calculation-only bracket planner uses the actual average fill price as its entry anchor. It takes 5–20 completed candles for each of M5 and M15, calculates each timeframe's median high-low range, and uses the larger median as the SL distance. The stop is placed that distance from the actual entry. TP is solved for net reward/risk of at least 1:2 using caller-supplied entry and exit fee rates, then rounded outward to the symbol tick size. The caller must supply current exchange-validated candle data, fees, and tick size. No indicator is used.\n\n## Trailing-stop rule

For LONG, the stop is entry + 75% of the maximum favorable move from entry. For SHORT, the stop is entry - 75% of the maximum favorable move from entry. The stop becomes active only after the position moves into profit. The caller must update it as the favorable extreme improves and round it to the symbol tick size before submitting an exchange order.

The pure calculation uses Decimal and does not contact Binance. It locks 75% of **gross price profit**; commissions, funding, slippage, and tick rounding are not included. This calculation alone therefore does not guarantee 75% of net realized profit.

## Termux setup

```bash
pkg update -y
pkg install python git -y
git clone https://github.com/fadlyxyz45/eabinance.git
cd eabinance
git switch feat/demo-readonly-preflight
python -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
cp .env.example .env
```

Edit `.env` locally and add a dedicated Binance Demo API key and secret. Do not paste credentials into chat or commit `.env`.

Run offline tests:

```bash
pytest
ruff check .
```

Run the read-only account preflight:

```bash
eabinance-preflight
```

Run the continuous all-pair M5/M15 scanner (one scan cycle every five minutes):

```bash
eabinance-scan
```

The scanner uses Binance Kline taker-buy base volume to estimate delta (taker-buy volume minus estimated taker-sell volume), a provisional 5% minimum absolute delta ratio on each timeframe, and candle-direction agreement. It ranks aligned signals with 40% M5 / 60% M15 weighting over the latest 12 completed candles per timeframe. This is a candle-derived taker-volume proxy, not a full depth-of-market order book or trade-by-trade footprint feed. Thresholds are initial Demo-observation filters, not validated profitability claims.

## GitHub Actions account preflight

1. In repository **Settings → Secrets and variables → Actions**, add `BINANCE_DEMO_API_KEY` and `BINANCE_DEMO_API_SECRET`.
2. Open **Actions → Binance Demo Read-only Account Preflight**.
3. Select the trusted branch `feat/demo-readonly-preflight` and run the workflow.

The workflow first probes only the public Demo endpoints. If either returns HTTP 451, it marks connectivity as blocked and does not use the credentials. If public connectivity succeeds, it performs signed GET-only account checks.

Because this repository is public, only run this workflow from reviewed, trusted workflow code. Do not expose secrets to fork pull requests or untrusted branches. Use a dedicated Demo key with read-only permissions and no withdrawal permission.

## Safety

- The client is pinned to `https://demo-fapi.binance.com`; production URLs cannot be configured.
- Redirects are blocked so the API-key header is not forwarded to another host.
- The exchange client implements only GET requests.
- The account preflight never creates, changes, or cancels orders.
- The bracket and trailing-stop modules are arithmetic only and cannot submit or modify orders.
- API errors are sanitized; credentials and signed request parameters are not printed.
- Treat incomplete results or API errors as a failed preflight, not as trading readiness.

## References

- [Binance Developer Documentation](https://developers.binance.com/en/docs/introduction)
- [USDⓈ-M Futures API](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/Introduction)
