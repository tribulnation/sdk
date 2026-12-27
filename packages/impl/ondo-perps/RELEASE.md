# tribulnation-ondo-perps 0.1.0

First release: market data, account reads and trading. Report, Wallet and Earn are not
supported. Requires SDK >=5.0.0,<6 and typed-ondo-perps >=0.1.0.

1. Market: Ondo Perps' perpetuals settled in USDC (exchange `perp`) and spot markets against
   USDC (exchange `spot`), support `full`. Not supported: `cancel_all_after`, and
   `volume_quota`, which Ondo Perps does not publish.
2. Market data works without credentials, except `candles`: Ondo Perps serves those to
   accounts only. Market data was checked live, candles on the sandbox only.
3. Orders, cancels, `reduce_only`, `set_leverage`, fills and their stream, positions, margin
   and balances were checked on the sandbox only (2026-12-27). Not seen yet: a funding
   payment, a spot fee other than zero and a maker fill.
4. Books hold at most 100 levels a side.
5. `OndoPerpsMarket` works with SDK 5.0.0. The `ondo-perps` account of `MarketSDK`, the typed
   `ondo-perps` settings and the `ondo-perps` extra need a later SDK release.
