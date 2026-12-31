# Architecture Decision Records

[Developer documentation](../README.md)

ADRs preserve the reasoning behind public contracts, architecture, guarantees,
policy, and significant tradeoffs in the SDK and its development tools. They are
not a changelog or a substitute for API documentation and tests.

## Recording a decision

1. Copy [0000-template.md](0000-template.md), use the next four-digit number and a
   descriptive filename, and add a row to the index below.
2. Record the context, decision, alternatives, and consequences. Use `proposed`
   while a decision needs approval, and `accepted` once agreed. Acceptance does
   not assert that implementation, live verification, or release is complete.
3. Preserve accepted decisions and their rationale. A changed decision gets a new
   ADR; update the old record's status and the index with the superseding or
   amending link. Editorial corrections may clarify, but must not change the decision.
4. Link relevant records from implementation PRs and contributor documentation.
   Keep credentials, account records, and private operational details out of ADRs.

## Index

| Number | Decision | Status |
| --- | --- | --- |
| [0001](0001-public-rules-and-account-fees.md) | Separate public market rules from quoted account base fees | Superseded by 0002; Hyperliquid exclusion amended by 0039 |
| [0002](0002-combined-side-specific-fees.md) | Combined maker/taker and buy/sell rates, without optional payment discounts | Accepted; amended by 0039 |
| [0003](0003-local-consistency-release-evidence.md) | Local consistency checks and offline release evidence | Accepted; amended by 0004, 0006, 0009 |
| [0004](0004-empty-book-consistency-coverage.md) | Empty books without invented price coverage | Amended by 0011 |
| [0005](0005-bitget-product-identities.md) | Explicit Bitget futures product identities | Accepted; amended by 0008 and 0098 |
| [0006](0006-release-evidence-scope.md) | Separate exact coverage and add non-market release evidence | Accepted; amended by 0009 |
| [0007](0007-dydx-quote-asset.md) | dYdX quote and fee assets are USDC | Accepted; quote field removed by 0009 |
| [0008](0008-bitget-classic-and-uta-coin.md) | Coexisting Classic and UTA Bitget coin perpetuals | Accepted; UTA support deferred by 0010; Classic retired by 0018 |
| [0009](0009-catalogue-owned-asset-identity.md) | Catalogue-owned instrument asset identity | Accepted; amended by 0051 (proposed) |
| [0010](0010-defer-bitget-uta-coin.md) | Defer Bitget UTA coin support | Accepted; amended by 0018 |
| [0011](0011-liquidity-independent-consistency.md) | Compare available quote sides without guaranteeing liquidity | Accepted |
| [0012](0012-deribit-public-mainnet-private-testnet.md) | Deribit mainnet public metadata and testnet private Report evidence | Accepted |
| [0013](0013-all-read-suites-release-gate.md) | Require all supported read-only suites alongside market consistency | Accepted; amends 0003 and 0006; amended by 0016, 0027, 0042 and 0079 |
| [0014](0014-bit2me-native-ticker-limitation.md) | Preserve Bit2Me native tickers with a visible upstream quote limitation | Accepted; amends 0003 and 0011; amended by 0022 and 0048 |
| [0015](0015-single-venue-doc-examples.md) | Linear per-venue documentation examples without hidden support | Accepted |
| [0016](0016-report-snapshot-release-scope.md) | Qualify Report snapshots; application auditing owns history correctness | Accepted; amends 0013 |
| [0017](0017-venue-resource-policies.md) | Venue-owned resource policies without whole-lifecycle middleware | Accepted |
| [0018](0018-retire-bitget-classic-coin.md) | Retire confirmed Bitget Classic coin markets while preserving historical IDs | Accepted; amends 0008 and 0010 |
| [0019](0019-kucoin-public-market.md) | KuCoin public spot and linear perpetual data with native identities and base units | Accepted; depth sizes amended by 0071 |
| [0020](0020-kraken-public-perpetuals.md) | Kraken public linear perpetual data with native identities and hourly funding settlement conversion | Accepted; amended by 0065 (proposed) |
| [0021](0021-deribit-public-market.md) | Deribit public spot and linear perpetuals with explicit candle and funding limits | Accepted; depth sizes amended by 0071 |
| [0022](0022-bit2me-one-sided-ticker-limitation.md) | Extend the Bit2Me native ticker limitation to stable one-sided books | Accepted; amends 0014; amended by 0048 |
| [0023](0023-ticker-quote-volume.md) | Native 24-hour quote volume in tickers | Accepted |
| [0024](0024-exchange-account-history.md) | Native exchange-wide personal history with market-attributed records | Accepted |
| [0025](0025-missing-market-data.md) | Structured missing market data and a narrow MEXC index exclusion | Accepted; amended by 0030 |
| [0026](0026-pin-qualification-catalogue.md) | Verify releases against the recorded Catalogue snapshot instead of moving main | Accepted; amends 0003 |
| [0027](0027-bitget-withdrawal-suspension.md) | Dated exclusion for Bitget's venue-wide withdrawal suspension | Superseded by 0079; amended 0013 |
| [0028](0028-fill-dependent-fee-asset.md) | Fill-dependent fee asset in market rules | Accepted |
| [0029](0029-client-order-ids.md) | Client order IDs on orders, order and client order IDs on fills | Accepted |
| [0030](0030-mexc-bulk-stats-omit-missing-index.md) | MEXC bulk stats omit markets without an index | Accepted |
| [0031](0031-coinbase-drop-intx.md) | Drop Coinbase INTX perpetuals ahead of their Advanced Trade retirement | Accepted |
| [0032](0032-sdk-gateway.md) | SDK-owned gateway and lazy tn command | Proposed; implemented, not release-verified |
| [0033](0033-change-scoped-release-evidence.md) | Change-scoped venue release evidence | Accepted; amends 0003, 0013 and 0032; amended by 0034 and 0074 |
| [0034](0034-offline-evidence-maintenance.md) | Offline evidence maintenance without repeated live qualification | Accepted; amends 0033 |
| [0035](0035-funding-cash-flow-sign.md) | Funding payments use received-positive account cash flows | Accepted; supersedes the sign decision in 0024 |
| [0036](0036-no-implicit-accounts.md) | SDK roots have no implicit accounts | Accepted |
| [0037](0037-account-scoped-ids.md) | Account-scoped market and exchange IDs | Proposed; implemented, not release-verified |
| [0038](0038-account-market-leverage.md) | Account-scoped perpetual market leverage and the default available notional | Proposed; implemented, not release-verified; amended by 0041 and 0051 (proposed) |
| [0039](0039-hyperliquid-hip3-spot-fees.md) | Hyperliquid HIP-3 and spot fees via the official formula | Accepted; implemented, not release-verified; amended by 0042 |
| [0040](0040-lighter-credential-modes.md) | Lighter credential modes: read-only tokens and public account reads | Proposed; implemented, not release-verified |
| [0041](0041-venue-notional-caps.md) | Venue notional caps in available notional | Proposed; implemented for Aster, not release-verified; amended by 0042 |
| [0042](0042-read-only-account-method-qualification.md) | Read-only account-method qualification | Accepted; implemented, not release-verified; amends 0013, 0039 and 0041; amended by 0060 and 0072 |
| [0043](0043-order-rejected.md) | Definitive order rejections as `OrderRejected` | Accepted; implemented for Hyperliquid, Aster, Lighter, Extended and Bitget, not release-verified |
| [0044](0044-trades-stream-settings-dydx-node-fills.md) | `trades_stream` settings and dYdX full node fills | Proposed; implemented, not release-verified; amended by 0045 and 0050 |
| [0045](0045-dydx-node-feed-refuses-a-node-behind.md) | The dYdX node feed refuses a node behind the chain tip | Proposed; implemented, not release-verified; amends 0044; amended by 0050 |
| [0046](0046-conflated-snapshot-streams.md) | Conflate snapshot streams before decoding, and report skipped books | Proposed; implemented for Binance, Aster and Hyperliquid, not release-verified |
| [0047](0047-grvt-credential-modes.md) | GRVT credential modes and definitive order refusals | Accepted; implemented, not release-verified |
| [0048](0048-extended-rfq-indicative-tickers.md) | Extended RFQ depth from quotes, with indicative tickers as a visible limitation | Accepted; implemented, not release-verified; amends 0014 and 0022; amended by 0067; depth part of decision 1 superseded by 0084 |
| [0049](0049-book-streams-copy-on-read.md) | Book streams share a frozen book and copy it on read | Proposed; implemented, not release-verified; incremental `update` and the gateway's uncopied reads amended by 0070 |
| [0050](0050-dydx-fill-socket.md) | dYdX fills from a local fill socket, and `'fastest'` over every source | Proposed; implemented, not release-verified; amends 0044 and 0045; amended by 0052 |
| [0051](0051-spot-perp-market-types-collateral-ids.md) | Spot and margin market types, and collateral IDs | Proposed; amends 0009 and 0038; amended by 0073 |
| [0052](0052-dydx-indexer-channels-reconnect.md) | dYdX indexer channels reconnect; `'fastest'` rides short drops, `'indexer'` ends | Proposed; implemented, not release-verified; amends 0050 |
| [0053](0053-shared-account-reads-aster-max-leverage.md) | Shared account reads, and Aster orders at the symbol's maximum leverage | Proposed; implemented, not release-verified; decision 2 amended by 0054, decision 3 by 0055 |
| [0054](0054-caller-chosen-read-staleness.md) | Caller-chosen read staleness | Proposed; amends 0053; implemented, not release-verified; `remaining_position_limit`'s default amended by 0069 |
| [0055](0055-aster-lower-leverage-on-refusal.md) | Aster lowers leverage only when an order is refused for it | Proposed; amends 0053; implemented, not release-verified |
| [0056](0056-market-kind-aware-support.md) | Market-kind-aware support declarations | Proposed; builds on 0051; implemented, not release-verified; amended by 0073 |
| [0057](0057-lighter-batched-order-transactions.md) | Lighter sends waiting order transactions as one `sendTxBatch` | Proposed; implemented, not release-verified |
| [0058](0058-market-delta-and-hold.md) | Default `delta()` and `hold()` on spot and margin markets | Proposed; builds on 0051; implemented, not release-verified |
| [0059](0059-replace-orders-and-order-not-found.md) | `replace_order(s)` and `OrderNotFound` | Proposed |
| [0060](0060-bitget-qualifies-uta.md) | Bitget qualifies with its UTA account | Accepted; amends 0042 |
| [0061](0061-risex-unordered-native-candles.md) | RISEx native candles pass through unordered, as an accepted venue limitation | Accepted; implemented, not release-verified |
| [0062](0062-remaining-position-limit-and-limit-refusals.md) | Remaining position limit, and position-limit refusals as typed errors | Proposed; implemented for Aster, Hyperliquid, Extended, GRVT, RISEx, Lighter and Nado, not release-verified; reads and default `ttl` amended by 0069 |
| [0064](0064-bitget-uta-perpetual-trading.md) | Bitget trades USDT-margined perpetuals on a Unified Trading Account | Proposed; amended by 0088 and 0098; builds on 0043 and 0060; implemented, not release-verified |
| [0065](0065-kraken-futures-and-spot-trading.md) | Kraken Futures and Spot trading | Proposed; implemented, not release-verified; amends 0020 |
| [0066](0066-set-leverage-and-leverage-not-set.md) | `set_leverage` and `LeverageNotSet` | Proposed; implemented for ten venues, not release-verified |
| [0067](0067-risex-quoteless-ticker-limitation.md) | RISEx tickers without a top of book, as a visible limitation | Accepted; implemented, not release-verified; amends 0048; amended by 0077 and 0085 |
| [0068](0068-perp-position-liquidation-price.md) | The venue's estimated liquidation price on `PerpPosition` | Proposed; implemented for Hyperliquid, Aster, Lighter and GRVT, not release-verified |
| [0069](0069-position-limits-shared-by-default.md) | Remaining position limits shared by default, from account-wide reads | Proposed; amends 0054 and 0062; implemented, not release-verified |
| [0070](0070-book-order-invariant-hot-paths.md) | Book paths rely on the book-order invariant | Proposed; amends 0049; implemented, not release-verified |
| [0071](0071-depth-levels-upper-bound.md) | Depth `levels` is an upper bound, served at a venue's maximum rather than refused | Proposed; amends 0019 and 0021; implemented, not release-verified; amended by 0099 and 0101 |
| [0072](0072-public-only-release-qualification.md) | Public-only release qualification | Accepted; implemented, not release-verified; amends 0042 |
| [0073](0073-spot-margin-market-kind.md) | Spot margin is a market kind, with borrow interest as its carry | Proposed; amends 0051 and 0056; implemented for Bitget, not release-verified |
| [0074](0074-venue-scoped-sdk-modules.md) | Per-venue SDK account and factory modules count only for their venue | Accepted; amends 0033; implemented, not release-verified |
| [0075](0075-evedex-leverage-target.md) | EVEDEX orders sign the leverage `set_leverage` set | Proposed; amends 0066 for EVEDEX; implemented, not release-verified |
| [0076](0076-confirmed-order-placement.md) | `place_order(confirm=timedelta)`: wait for a final order and its total fill | Superseded by 0083; amended by 0081 |
| [0077](0077-margin-trade-hidden-book-level-limitation.md) | margin.trade ticker sides its order book omits, as a visible limitation | Proposed; amends 0067; implemented, not release-verified |
| [0078](0078-account-volume-quota.md) | `Exchange.volume_quota`: the account's volume-earned action budget, and `None` from gateways predating it | Proposed; amended by 0096; implemented in the SDK, gateway, Lighter and Hyperliquid, not release-verified |
| [0079](0079-wallet-out-of-release-evidence.md) | Wallet reads are not release evidence | Accepted; amends 0013; supersedes 0027 |
| [0080](0080-evedex-delegate-credentials.md) | EVEDEX delegated trading credentials and explicit private-stream refusal | Proposed; implemented, not live-verified |
| [0081](0081-market-orders-price-protected.md) | `MARKET` orders are price-protected and immediate | Proposed; amends the `place_order` contract and 0076; decision 4 amended by 0083 |
| [0082](0082-browser-owned-evedex-session.md) | Gateway-owned persistent EVEDEX browser login and automatic refresh | Proposed; offline tested, live verification pending |
| [0083](0083-confirm-is-a-place-order-parameter.md) | `confirm` is a `place_order` parameter; the public confirm helpers are removed | Proposed; supersedes 0076, amends 0081; implemented in the SDK, gateway and every venue, not release-verified |
| [0084](0084-extended-rfq-indicative-depth.md) | Extended RFQ depth is the indicative book | Proposed; supersedes the depth part of decision 1 of 0048; implemented, not release-verified |
| [0085](0085-pacifica-quoteless-ticker-limitation.md) | Pacifica tickers without a top of book, as a visible limitation | Accepted; amends 0067; implemented, not release-verified |
| [0086](0086-okx-xperps-and-futures-mode-collateral.md) | OKX X-Perps are perpetuals, and its swaps margin on the spot collateral id | Proposed; applies 0051; implemented, not release-verified |
| [0087](0087-gtrade-quoteless-ticker-limitation.md) | gTrade tickers without a top of book, as a visible limitation | Proposed; amends 0067; implemented, not release-verified |
| [0088](0088-bitget-trades-spot.md) | Bitget trades spot on a Unified Trading Account | Proposed; amends 0064; applies 0051; implemented, not release-verified |
| [0091](0091-gate-perpetuals-and-account-modes.md) | Gate serves its USDT perpetuals only, and trades them on classic one-way accounts | Proposed; applies 0051; implemented, not live-verified |
| [0092](0092-phoenix-quoteless-ticker-limitation.md) | Phoenix tickers without a top of book, as a visible limitation | Proposed; amends 0067; implemented, not release-verified |
| [0093](0093-gmx-quoteless-tickers-and-indicative-depth.md) | GMX's price impact is its indicative depth, and its tickers have no top of book | Proposed; amends 0067; implemented, not release-verified |
| [0094](0094-backpack-quoteless-ticker-limitation.md) | Backpack tickers without a top of book, as a visible limitation | Proposed; amends 0067; implemented, not release-verified |
| [0095](0095-gate-tickers-inside-the-book.md) | Gate tickers inside the book's spread, as a visible limitation | Accepted; amends 0067; implemented, not release-verified |
| [0096](0096-gateway-refusals-and-client-timeout.md) | The gateway answers requests it cannot read, and one client timeout covers every request | Accepted; amends 0078; implemented, not release-verified |
| [0097](0097-several-gateways.md) | Several gateways, each serving some accounts, from one config file | Accepted; amends 0032; implemented, not release-verified |
| [0098](0098-bitget-trades-usdc-futures.md) | Bitget trades USDC-margined futures on a Unified Trading Account | Proposed; amends 0005 and 0064; implemented, not release-verified |
| [0099](0099-one-level-streams-read-the-bbo-feed.md) | A one-level depth stream reads the venue's best bid/offer feed | Proposed; amends 0071; amended by 0101; implemented, not release-verified |
| [0100](0100-estimated-depth.md) | Estimated depth combines a market's feeds in a type of its own | Proposed; extended by 0101; implemented, not release-verified |
| [0101](0101-levels-choose-the-depth-feed.md) | `levels` chooses among a venue's depth feeds | Proposed; amends 0071 and 0099; extends 0100; implemented, not release-verified |
| [0102](0102-margin-snapshots.md) | Margin snapshots size orders locally | Proposed; extends 0054 and 0058; implemented, not release-verified |
