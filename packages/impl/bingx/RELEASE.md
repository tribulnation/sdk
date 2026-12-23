# tribulnation-bingx 0.1.0

First release. Requires SDK >=5.0.0,<6 and typed-bingx >=0.2.0.

1. Market: BingX spot (support `full`), exchange `spot`. Market data needs no credentials;
   an API key and its secret serve account reads and trading.
2. Orders are limit orders, `MARKET` included. Prices and sizes off their step raise before
   anything is sent.
3. Batches are sent in groups within BingX's limits: 10 placements or 5 cancels a second.
4. `trades_history` raises when it starts more than 7 days ago, further than BingX serves.
5. `BingXMarket` works with SDK 5.0.0. The `bingx` account of `MarketSDK` and the `bingx`
   extra need a later SDK release.
