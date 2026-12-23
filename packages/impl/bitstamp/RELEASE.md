# tribulnation-bitstamp 0.1.0

First release: public market data only. Account reads, trading, Report, Wallet and Earn
are not supported. Requires SDK >=5.0.0,<6, typed-bitstamp >=0.2.0 and
typed-core >=0.17.0.

1. Market: Bitstamp's spot markets and linear perpetuals (support `partial`), without
   credentials: discovery, `depth`, `depth_stream`, `tickers`, `perp_stats`, `candles`
   and `index`. Market ids are Bitstamp's names (`BTC/USD`, `BTC/USD-PERP`).
2. `depth_stream` serves at most 100 levels per side, also with `levels=None`; `depth`
   serves the whole book.
3. `rules`, `next_funding` and `funding_rates` raise `NotImplementedError`, and the
   funding fields of `perp_stats` are `None`: Bitstamp's API does not say which asset
   fees are charged in, how long the funding interval is, or which side pays a positive
   rate.
4. `BitstampMarket` works with SDK 5.0.0. The `bitstamp` account of `MarketSDK` and the
   `bitstamp` extra need a later SDK release.
