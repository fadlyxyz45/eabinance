# External Trading-Bot Reference Audit

Reviewed on 2026-12-19. This document records architecture patterns reviewed for
possible adaptation. No external source files are copied into this repository.

## Sources reviewed

- [Grok-Bot-Trader](https://github.com/roan-maverick/Grok-Bot-Trader) — multi-agent separation, deterministic risk gate, independent validation, stale-data handling, paper-broker reconciliation, and strategy research workflow. The repository declares MIT licensing.
- [grok-trading-desk](https://github.com/zostaff/grok-trading-desk) — outcome memory, market-specific recall, strict structured-agent outputs, pessimistic failure behavior, risk controls, and exit-management patterns.
- [ai-quant-arena](https://github.com/derickkeat/ai-quant-arena) — paper-trading architecture, persistence, market-data separation, and analysis/reasoning logs.
- [GrokBot](https://github.com/joipdev/GrokBot) — deterministic risk gate between model-generated signal and exchange execution; dry-run-first configuration.
- [Grok Trading Bot for Binance Spot/Futures](https://www.iainsane.com/en/proyectos/grok-trading-bot-binance-ia/) — Binance sandbox defaults, explicit execution enablement, protective orders, state/log persistence, and operator controls.
- Previously supplied `grok-bot-0.18-reconstructed-main.zip` — reviewed as an unofficial reconstructed Electron/TypeScript application, not treated as an authoritative upstream trading-bot implementation.

## Adapted and implemented

1. **Evidence-based market behavior memory**
   - SQLite records aligned M5/M15 order-flow observations and their fixed 15-minute forward signed return.
   - Statistics are separated by symbol and direction and only include resolved observations.
   - Memory is advisory telemetry only. It does not alter order-flow signals, ranking, sizing, or execution permission.
   - A storage failure does not block scanning or position protection.

2. **Independent final signal validation and stale/future market-data rejection**
   - Executor independently fetches and revalidates M5/M15 directional agreement immediately before MARKET submission; a reversed, unaligned, incomplete, or stale signal is refused.
   - Scanner reads Binance server time and validates the latest completed M5 and M15 candle close times.
   - M5 data older than 10 minutes, M15 data older than 30 minutes, or future-dated candles are rejected per symbol.
   - Exchange server-time failure blocks the scan rather than trusting the local device clock.

3. **Independent deterministic execution/risk boundary**
   - Retain hard-coded exchange-side checks, leverage confirmation, position capacity, net-RR bracket validation, protective-order verification, post-fill margin verification, and one-shot ambiguous-order reconciliation.
   - Model/strategy components do not set account size or bypass execution guards.

4. **Durable execution observability**
   - Retain the append-only order lifecycle journal and SQLite durability controls.
   - Retain bounded retry/backoff only for idempotent GET requests; never blindly retry MARKET or Algo order mutations.

## Deliberately not imported

- Extra technical indicators (RSI, MACD, EMA, Bollinger Bands, ATR), grid/DCA, token-launch scoring, sentiment-driven entries, multi-exchange adapters, and AI-generated strategies. These conflict with the project's Order Flow M5/M15-only strategy or current Binance USD-M scope.
- Portfolio kill switches, daily-loss flattening, arbitrary position trims, and dynamic allocation. These conflict with the explicit position-management scope and the user's instruction not to reintroduce a portfolio kill switch.
- LLM-controlled order sizing, leverage, SL/TP, or position closure. Execution and risk constraints remain deterministic.
- New schedulers or parallel workers that duplicate the existing position-manager-first runtime cadence.

## Verification requirements

- Unit tests cover memory horizon, direction-adjusted outcomes, symbol/direction isolation, stale/future candle rejection, and failure isolation.
- GitHub Actions must pass lint and the full test suite on the latest branch commit.
- No external account order, position mutation, or protective-order cancellation is part of this reference adaptation.
- Market Behavior Memory is not yet a trading filter; it requires a sufficiently large, out-of-sample sample before any future proposal to affect decisions.
