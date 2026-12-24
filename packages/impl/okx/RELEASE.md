# tribulnation-okx 0.2.0

First release: 0.1.0 on PyPI is a placeholder of the same name. Requires SDK >=5.0.0,<6 and
typed-okx >=0.2.0.

1. Market: OKX spot, exchange `spot`, and linear swaps and X-Perps, exchange `perp` (support
   `partial`). Market data needs no credentials; an API key, its secret and its passphrase
   serve account reads and trading on one site: `global`, `eea`, `us` or `tr`.
2. `okx_testnet` is OKX's demo trading.
3. Orders need the account in spot or futures mode, and perpetual orders also need net
   position mode. They take `settings['okx']['reduce_only']`.
4. Report: `snapshot()`.
5. Checked on the live exchange: public data, the account reads, one run of spot orders
   (`POST_ONLY`, `MARKET`, a batch and cancels), and one X-Perp contract bought, and sold
   with `reduce_only`. Not checked: `LIMIT` orders, replacements, `cancel_all_after`,
   `set_leverage`, demo trading, orders and positions in swaps, short positions, collateral
   and funding payments.
6. `OkxMarket` works with SDK 5.0.0. The `okx` account of `MarketSDK`, the `okx` key of
   `Settings` and the `okx` extra need a later SDK release.
