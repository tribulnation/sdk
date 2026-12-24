# tribulnation-bingx 0.2.0

First release of this package: 0.1.0 on PyPI is an older one of the same name. Requires SDK
>=5.0.0,<6 and typed-bingx >=0.2.0.

1. Market: BingX spot, exchange `spot`, and USDT-M perpetuals settled in USDT or USDC,
   exchange `perp` (support `partial`: no `trades_stream`, open interest or position limits
   on perpetuals). Market data needs no credentials; an API key and its secret serve account
   reads and trading.
2. `bingx_testnet` is BingX's demo trading: perpetuals only.
3. Orders are limit orders, `MARKET` included. Prices and sizes off their step raise before
   anything is sent. Perpetual orders need one-way mode and take
   `settings['bingx']['reduce_only']`.
4. Cross and isolated positions are supported. USDT and USDC are separate pools,
   `<account>:perp.USDT` and `<account>:perp.USDC`; in multi-assets mode their figures raise.
5. Batches are sent in groups within BingX's limits.
6. `trades_history` covers the last 7 days, the limit of BingX's fills calls, and
   `funding_payments` the last 3 months. An earlier start begins there.
7. `BingXMarket` works with SDK 5.0.0. The `bingx` account of `MarketSDK`, the `bingx` key of
   `Settings` and the `bingx` extra need a later SDK release.
