# tribulnation-backpack 0.2.0

First working release. Requires typed-backpack >=0.2.0.

1. Market: Backpack spot (exchange `spot`) and USDC-margined perpetuals (exchange `perp`).
   Market data needs no credentials; an API secret adds account reads,
   orders and the fills stream.
2. Tickers carry the last price and 24h volumes, without a bid or ask. Books have up to 5,000
   levels per side.
3. Leverage is one setting for the whole account, so `set_leverage` is not supported.
4. Report: `snapshot()` of one account.
5. Only cross margin is supported, not isolated positions.
6. Market data, account reads, orders, the fills stream and the report's snapshot are
   verified live, on a real EU account. `leverage`, `available_notional` and
   `funding_payments` have only run offline.
7. The `backpack` account of `MarketSDK`, the `backpack` key of `Settings` and the `backpack`
   extra need SDK 5.3.0 or later.
