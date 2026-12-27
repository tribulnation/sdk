# tribulnation-ondo-perps 0.1.0

First release: market data, and an account's fees and leverage. Trading, positions,
balances, fills, Report, Wallet and Earn are not supported yet. Requires SDK >=5.0.0,<6 and
typed-ondo-perps >=0.1.0.

1. Market: Ondo Perps' perpetuals settled in USDC (exchange `perp`) and spot markets against
   USDC (exchange `spot`), support `partial`: discovery, `depth`, `depth_stream`,
   `tickers`, `perp_stats`, `rules`, `candles`, `index`, `next_funding`, `funding_rates`,
   `fees`, `leverage` and the collateral ids. Live and on the sandbox.
2. Everything but `candles`, `fees` and `leverage` works without credentials. Those three
   were checked on the sandbox only.
3. Books hold at most 100 levels a side.
4. `OndoPerpsMarket` works with SDK 5.0.0. The `ondo-perps` account of `MarketSDK` and the
   `ondo-perps` extra need a later SDK release.
