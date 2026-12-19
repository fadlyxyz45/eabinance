# Grok Trading Reference Catalog

Reviewed: 2026-12-19  
Target: `fadlyxyz45/eabinance`  
Scope: public GitHub projects that explicitly use Grok/xAI or are packaged as Grok Bot trading desks. This is a curated, verified set—not a claim that every repository on GitHub has been discovered.

## Selection and reuse policy

- Repository identity, default branch, latest commit SHA, and GitHub-detected license were checked through GitHub's repository API on the review date.
- Commit SHAs below pin the reviewed snapshot; repositories may change afterward.
- A public repository is not automatically safe, profitable, audited, or suitable for Binance Futures.
- No third-party source files are copied into eabinance. Patterns are reimplemented independently and only where compatible.
- If GitHub reports no license, treat the source as **not licensed for code reuse**. MIT sources still require retaining applicable notices when code is copied. AGPL-3.0 has additional copyleft obligations; this project borrows concepts only.
- No repository's claimed performance is treated as evidence of future profitability.

## Verified repositories

| # | Repository / reviewed commit | License reported by GitHub | Relevant patterns | Decision for eabinance |
|---:|---|---|---|---|
| 1 | [roan-maverick/Grok-Bot-Trader](https://github.com/roan-maverick/Grok-Bot-Trader) — `09f091cd28354f2b07b30cc297012f510c844bae` | MIT | Specialist role separation, independent validation, deterministic risk officer, paper broker, out-of-sample replay, cost-stressed strategy validation, decision records. | Adopted compatible engineering patterns: independent pre-submit validation, deterministic execution gate, durable audit. Do not import its RSI/other indicator strategies, portfolio allocator, kill switch, or multi-agent runtime. |
| 2 | [zostaff/grok-trading-desk](https://github.com/zostaff/grok-trading-desk) — `ec900a85a8a0fbb6123ee100b5c10d48e25fdcdb` | No license detected | Strict structured outputs, pessimistic fail-closed behavior, outcome memory, market-specific recall, cost accounting. | Outcome memory and fail-closed principles are implemented independently. No source code copied; no license detected. |
| 3 | [derickkeat/ai-quant-arena](https://github.com/derickkeat/ai-quant-arena) — `8c0db8c70c958a474a5e0a0611017bcb7784dbc7` | No license detected | Paper trading, persistent trade/reasoning logs, exchange/data separation, error recovery. | Persistence and observability patterns already represented by SQLite state and order audit. Technical indicators and LLM-controlled trading are excluded. |
| 4 | [joipdev/GrokBot](https://github.com/joipdev/GrokBot) — `f6577884b190b3acc352c98666241b5a79616ee0` | No license detected | Typed signal contract, Grok analyst separated from deterministic risk engine, dry-run default. | Deterministic risk/execution boundary retained. No Coinbase adapter or model-controlled sizing imported. |
| 5 | [galleonlabs/hypergrok-trading-desk](https://github.com/galleonlabs/hypergrok-trading-desk) — `57d4d7b2f6ccd194a451dc2d70620ffe690cce44` | MIT | Read-only first, role boundaries, ticket lifecycle, explicit approval by ID, trade-only permissions, monitoring and post-trade review. | Read-only diagnostics, permission separation, and audit lifecycle are compatible. Human ticket approval is not inserted into the autonomous demo strategy without a separate product decision. |
| 6 | [Allencake/grok-bot-trading-desk](https://github.com/Allencake/grok-bot-trading-desk) — `bda14813dbc7ca910eea884f8c3586d16a2737f8` | MIT | Paper-only default, no exchange execution path, pessimistic safety limits, explicit provenance of synthetic data, one-step replay. | Paper/simulation separation and honest evidence labeling adopted as principles. Its paper-only execution architecture is not substituted for the existing Binance Demo adapter. |
| 7 | [MORNLONG/OpenLucky](https://github.com/MORNLONG/OpenLucky) — `ca7e6c853c98e233322e6073788ddbf1479fa3a6` | MIT | Grok with an exchange integration (OKX), configuration and execution separation. | Reviewed as adjacent reference only. No OKX adapter or strategy imported. |
| 8 | [nolancacheux/AI-Agent-Grok-Trading-System](https://github.com/nolancacheux/AI-Agent-Grok-Trading-System) — `17ce90502f5bceb0fdff268745b4603655f8e05e` | MIT | Agent reasoning records and paper-trading workflow. | Observability pattern is already covered by the local audit journal. Broker-specific logic excluded. |
| 9 | [tlm159/Grok-Agentic-Trader](https://github.com/tlm159/Grok-Agentic-Trader) — `4f0437544c34aac917aef55f908692914508237b` | No license detected | Grok-assisted swing-trading workflow and explicit stop/target discussion. | Strategy/timeframe differs; no code reused. |
| 10 | [Mendurim/strikegrok-trading-desk](https://github.com/Mendurim/strikegrok-trading-desk) — `c88a86302138a722b74d85ea9e3f9aa5d3274f45` | MIT | Seven-role separation, permissioned execution, policy layer, operator-facing checks and review. | Separation and policy-boundary concepts are compatible; Strike-specific signing/API code excluded. |
| 11 | [swcstudiospace/PumpGrok](https://github.com/swcstudiospace/PumpGrok) — `0026fd9edc9df1de10897ac62153aa17f5cbf0cf` | AGPL-3.0 | Security constitution, read-only helpers, risk veto, ticket identity, single-send discipline. | Security and single-send principles align with current one-shot order handling. No code copied; no Solana or token-launch workflow imported. |
| 12 | [mrbluebirdgit/grokdesk](https://github.com/mrbluebirdgit/grokdesk) — `46f100c9badc4dd3826f3665d379cde5659f8db7` | MIT | Read-only research tools, ticket authority checks, fail-closed policy. | Read-only and fail-closed principles are compatible; separate agent desk not needed in this runtime. |
| 13 | [hoodpumps/Grok-The-Trencher-4.5](https://github.com/hoodpumps/Grok-The-Trencher-4.5) — `31fbb7f014ee285115ed3b765555f4be45b311f8` | MIT | Autonomous Solana memecoin discovery and execution workflow. | Market, exchange and risk model conflict with Binance USD-M Order Flow strategy; no code imported. |
| 14 | [DENTStudios-dev/bull-trade](https://github.com/DENTStudios-dev/bull-trade) — `11feb72876a9572746527521fe05e4cc48f00abd` | MIT | Seven-role desk, approval tickets, single writer, paper sandbox. | Single-writer and explicit execution ownership are compatible principles. Webull adapter and agent orchestration excluded. |
| 15 | [Jams-myth/grok-trader](https://github.com/Jams-myth/grok-trader) — `5f72530203affc7288e01521888e4a619349b148` | No license detected | Small Grok-trader project. | Low public evidence/activity; reference only, no code reuse. |
| 16 | [Solizardking/clawd-grok](https://github.com/Solizardking/clawd-grok) — `42bdea2628e5ddd039d0f44f2286ff60ede4a198` | MIT | Grok/agent integration project. | Adjacent reference only; no verified Binance-specific pattern needed by current implementation. |

## Implementation map in eabinance

The compatible patterns are already represented in the current PR branch. This table prevents duplicate implementation and makes the provenance explicit.

| Reference-derived principle | Existing eabinance implementation | Safety boundary |
|---|---|---|
| Independent signal validation before execution | Executor independently fetches M5/M15 and revalidates directional agreement and candle completeness/freshness immediately before MARKET submission. | A reversed, unaligned, incomplete, stale, or invalid signal is rejected. |
| Market-data freshness | Scanner uses Binance server time; rejects future-dated candles and M5 older than 10 minutes / M15 older than 30 minutes. | If server time cannot be trusted, scanning fails closed. |
| Outcome memory | SQLite Market Behavior Memory records aligned M5/M15 observations and resolves signed forward returns after the defined horizon. | Advisory telemetry only; it does not alter entry signals, ranking, sizing, or execution permission. |
| Deterministic risk/execution boundary | Exchange-side checks remain in code; strategy or model components cannot set sizing or bypass execution checks. | No LLM-controlled size, leverage, SL/TP, or position closure. |
| Single-send / ambiguous response handling | MARKET and Algo mutations are one-shot; ambiguous submissions are reconciled using exact client order identity. | No blind retry of non-idempotent order mutations. |
| Durable decision and execution evidence | Append-only SQLite order lifecycle journal with correlation IDs and immutable event records. | Failure to persist MARKET intent blocks submission. |
| Safe recovery | Bounded retry/backoff is restricted to idempotent GET calls. | POST/DELETE order mutations are not automatically retried. |
| Position protection and sizing verification | Existing SL/TP bracket verification and post-fill initial-margin verification/correction. | Protection is preserved if margin correction fails; no account action in this reference audit. |

## Explicit exclusions

The following are deliberately not introduced from the reference projects:

- RSI, MACD, EMA, Bollinger Bands, ATR, moving-average systems, or any other additional technical indicator.
- Sentiment/news/X scoring as an entry trigger, token-launch/memecoin discovery, or cross-exchange execution.
- AI-generated strategies or model decisions that override Order Flow M5/M15.
- LLM-controlled quantity, leverage, SL, TP, trailing stop, or order submission.
- Portfolio kill switch, daily-loss flattening, grid/DCA, arbitrary trims, or portfolio allocation logic.
- Duplicate schedulers, parallel execution loops, or a second writer for exchange mutations.

These exclusions preserve the project's current rules: Order Flow M5/M15 only; at most three active positions; target margin 50 USDT per position; leverage 3x; net RR at least 1:2; trailing stop locks 75% of favorable movement; Binance USD-M Demo remains ONE-WAY and Multi-Assets OFF. No portfolio kill switch is reintroduced.

## Verification status and remaining work

- The current PR baseline recorded 189 passing tests and Ruff lint passing on commit `8918c52289798dec736280565ec8f3325644143a`.
- The current PR is still open and unmerged. The catalog and offline memory evaluator are committed to the existing PR branch.
- Added `eabinance-memory-evaluate`, a read-only evaluator using a chronological holdout and purging training observations whose forward labels cross the holdout boundary. It reports gross/net outcome statistics with an explicitly supplied round-trip cost assumption and per-symbol/direction breakdown.
- The evaluator is research-only: it does not alter scanning, signals, sizing, or execution. Its warning states that observations can overlap and are not independent trades. A future proposal to use memory as an entry filter requires sufficient independent out-of-sample evidence and separate review.
- No Binance Demo/Live order, position mutation, or protective-order cancellation is part of this work.
