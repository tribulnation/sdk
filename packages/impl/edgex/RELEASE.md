# tribulnation-edgex 0.1.0

First release. Requires SDK >=5.1.0,<6 and typed-edgex >=0.1.0.

1. Market: edgeX's USDC-margined perpetuals, exchange `perp` (support `partial`). Market data
   needs no credentials. An API key, its secret and its passphrase serve account reads,
   cancels and `set_leverage`; the signer key also places orders.
2. edgeX lets you create an API key only after you stake 1,000 EDGE from your Spot account.
3. Orders are `LIMIT`, `POST_ONLY` and `MARKET`, an immediate-or-cancel limit at your price.
   They take `settings['edgex']['reduce_only']`.
4. Report: `snapshot()`.
5. Checked on the live exchange: public data, and a few orders of minimum size on one
   account: a `POST_ONLY` order, a `MARKET` buy with `confirm`, a cancel, order queries, and
   fills and their stream. Not checked: a resting `LIMIT` order, `open_orders` with an order
   resting, `reduce_only`, a buy priced above the band, replacements, several orders at once,
   `cancel_open_orders`, `set_leverage`, funding payments, short positions, a position's
   entry and liquidation price, a report with open positions, and API keys created on
   edgeX's API page.
6. The `edgex` account of `MarketSDK`, the `edgex` key of `Settings` and the `edgex` extra
   come with SDK 5.1.0.
