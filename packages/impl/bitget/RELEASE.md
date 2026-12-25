# tribulnation-bitget 0.17.1

Requires typed-bitget >=0.6.4 (was >=0.6.2) and SDK >=5.0.0,<6 (unchanged). A patch
release with three fixes.

Fixed:

1. **One client streams a coin's spot, margin and perpetual markets together** (#560).
   Subscribing to a second market of the same symbol, such as the spot and perpetual books
   of `EVAAUSDT`, failed with `RuntimeError: Already subscribed to channel
   "books:EVAAUSDT"`. typed-bitget 0.6.4 tells the streams apart by market type.
2. **`replace_order` on `usdt` sends its quantity as plain digits** (#561). A quantity the
   SDK's rounding helpers had normalized, such as 200, was sent as `2E+2`.
3. **`rules().fee_asset` is `None` on `spot`**; it was the quote coin. Bitget charges a fill
   in the coin it delivers, or in BGB, so a buy of `BTCUSDT` normally pays its fee in BTC.
   Read the coin from each fill's `fee.asset`.

Unchanged: placing and cancelling orders, every other read, and the Classic and UTA account
modes. `spot` markets still do not trade.

Upgrade: `pip install -U tribulnation-bitget`, then restart running clients.

Release qualification on 2026-12-25 passed the read suites (78 passed, 35 excluded) and
market consistency (2839 pass, 38 excluded, 18 deferred) against pinned Catalogue
`ae579e546653a998abe87996be09e12ad06f5cf3` (account `bitget_uta`). Evidence is in
`release-evidence/bitget/`. The private streams were also checked live on a small Unified
Trading Account: account, order and fill pushes all arrived. Position pushes with an open
position, Classic order pushes and the `replace_order` fix were not checked live.
