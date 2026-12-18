# eabinance

Independent Python project for developing and validating a Binance USDⓈ-M Futures Demo integration.

## Current scope

This project is **read-only**:
- Checks Demo server time and exchange metadata.
- Signs private account-information GET requests.
- Reports account trade permission, balances, non-zero positions, open-order counts, and position mode.
- Includes mocked unit tests and GitHub Actions CI.
- Provides manually triggered public connectivity and signed account preflight workflows.

**Order placement, cancellation, transfers, leverage changes, and live trading are not implemented.**
The Demo endpoint is fixed in code; there is no production endpoint override.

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

## GitHub Actions account preflight

1. In repository **Settings → Secrets and variables → Actions**, add:
   - `BINANCE_DEMO_API_KEY`
   - `BINANCE_DEMO_API_SECRET`
2. Open **Actions → Binance Demo Read-only Account Preflight**.
3. Select the trusted branch `feat/demo-readonly-preflight` and run the workflow.

The workflow first probes only the public Demo endpoints. If either returns HTTP 451, it marks connectivity as blocked and does not use the credentials. If public connectivity succeeds, it performs signed GET-only account checks.

Because this repository is public, only run this workflow from reviewed, trusted workflow code. Do not expose secrets to fork pull requests or untrusted branches. Use a dedicated Demo key with read-only permissions and no withdrawal permission.

## Safety

- The client is pinned to `https://demo-fapi.binance.com`; production URLs cannot be configured.
- Redirects are blocked so the API-key header is not forwarded to another host.
- Only GET requests are implemented.
- The account preflight reads account information, open orders, and position mode. It never creates, changes, or cancels orders.
- API errors are sanitized; credentials and signed request parameters are not printed.
- Treat incomplete results or API errors as a failed preflight, not as trading readiness.

## References

- [Binance Developer Documentation](https://developers.binance.com/en/docs/introduction)
- [USDⓈ-M Futures API](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/Introduction)
