# tribulnation-ondo-perps 0.1.0

First release: market data, account reads and trading. Report, Wallet and Earn are not
supported. Requires SDK >=5.0.0,<6 and typed-ondo-perps >=0.1.0.

1. Market: Ondo Perps' perpetuals settled in USDC (exchange `perp`), support `full`. Not
   supported: Ondo Perps' spot markets, `cancel_all_after`, and `volume_quota`, which Ondo
   Perps does not publish.
2. Market data, candles included, works without credentials and was checked live.
3. Orders, cancels, `reduce_only`, `set_leverage`, fills and their stream, a funding payment, positions
   and margin were checked on the sandbox only (2026-12-27). Not seen yet: a maker fill.
4. Books hold at most 100 levels a side.
5. `OndoPerpsMarket` works with SDK 5.0.0. The `ondo-perps` account of `MarketSDK`, the typed
   `ondo-perps` settings and the `ondo-perps` extra need an SDK release later than 5.2.0.
