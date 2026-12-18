# eabinance

Independent Python project for developing and validating a Binance USDⓈ-M Futures Demo integration.

## Current scope

This initial foundation is **read-only**:
- Checks Demo server time and exchange metadata.
- Signs a private account-information `GET` request.
- Reports basic account and open-position information.
- Includes mocked unit tests and GitHub Actions CI.
- Provides a manually triggered live smoke test for the public Demo endpoints.

**Order placement, cancellation, transfers, leverage changes, and live trading are not implemented.**
The Demo endpoint is fixed in code; there is no production endpoint override.

## Termux setup

```bash
pkg update -y
pkg install python git unzip -y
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

## Live Demo smoke test

In GitHub, open **Actions → Binance Demo Read-only Smoke → Run workflow** on branch `feat/demo-readonly-preflight`.

This workflow calls only the public Demo endpoints:
- `GET /fapi/v1/time`
- `GET /fapi/v1/exchangeInfo`

It verifies reachability and response shape without API credentials. It does **not** call the private account endpoint or any order endpoint. The private account preflight must be run from an environment where the user has configured their own Demo credentials locally.

## Safety

- Use a dedicated Binance Demo API key with only the permissions needed for account reading.
- Keep API credentials only in the local `.env` file.
- Never enable withdrawal permissions.
- The current client exposes GET methods only; it cannot submit or cancel orders.
- Treat API errors and incomplete responses as a failed preflight; do not infer readiness to trade.

## References

- [Binance Developer Documentation](https://developers.binance.com/en/docs/introduction)
- [USDⓈ-M Futures API](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/Introduction)
