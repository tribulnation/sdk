# tribulnation-pacifica 0.1.0

First release. Requires SDK >=5.0.0,<6 and typed-pacifica >=0.1.0.

1. Market: Pacifica spot (exchange `spot`) and USDC-margined perpetuals (exchange `perp`),
   support `full`. Every account read is public, keyed by the account's `address`; a private
   key places and cancels orders and sets leverage. Tickers carry only the 24h quote volume,
   and books at most 10 levels a side.
2. Candle volume, 24h volume and open interest are half of what Pacifica publishes, which
   counts both sides.
3. A spot buy pays its fee in the asset bought. Pacifica can lend it USDC against spot
   collateral by itself.
4. Report: `snapshot()` from the account's address.
