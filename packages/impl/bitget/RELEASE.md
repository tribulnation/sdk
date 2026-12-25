# tribulnation-bitget 0.18.0

Requires typed-bitget >=0.6.4 and SDK >=5.0.0,<6, both unchanged. A minor release:
`spot` markets trade on a Unified Trading Account (UTA) (#564,
[ADR 0088](../../../dev-docs/adr/0088-bitget-trades-spot.md)).

Added:

1. **Spot orders.** `place_order`, `cancel_order`, `cancel_open_orders` and
   `replace_order` work on a UTA's `spot` markets, and `query_order` there answers for
   filled and cancelled orders too. Orders spend owned coins only and never borrow. `qty`
   is in the base coin, market buys included: `MARKET` is an `ioc` limit at the price you
   give. `reduce_only` raises `NotImplementedError`. A Classic account stays read-only.
2. **Spot balances.** `balances()` and `collateral_ids()` work on `spot`, on UTA and
   Classic. On a UTA, `<account>:spot:USDT` and the pool `<account>:usdt` are the same
   money: do not add them.

Changed:

1. **`rules().min_value` is `None` on `spot` pairs not quoted in USDT.** Bitget publishes
   that minimum in USDT, and it was reported as if in the quote coin. `rules()` there
   returns `SpotRules`, which names the pair's `base` and `quote`.

Removed:

1. The adapter's own `position`, `collateral` and `available_notional` on `SpotMarket`, and
   `collateral` on `SpotExchange`, which the SDK dropped in 3.0. Use `balances()`.

Selling what you bought: Bitget charges a buy in the coin bought (or in BGB), so round
`balances().base.free` with `rules.trunc_qty` before selling it.

Unchanged: `usdt` and `margin` markets, and the Report, Wallet and Earn surfaces.

Upgrade: `pip install -U tribulnation-bitget`.

Release qualification on 2026-12-25 passed the read suites (80 passed, 33 excluded,
spot balances and collateral IDs included) and market consistency (2839 pass, 38 excluded, 18 deferred) against pinned
Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account `bitget_uta`). Evidence is in
`release-evidence/bitget/`. Spot orders were also run live on BTCUSDT, about 5 USDT each:
post-only, replace in place, replace under a new client order ID, cancel, cancel all, market
buy and sell. Pairs not quoted in USDT, partly filled orders and fees in BGB were not checked
live.
