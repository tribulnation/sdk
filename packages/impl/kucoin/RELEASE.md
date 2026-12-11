# tribulnation-kucoin 0.13.0

Requires SDK >=4.6.1 (was >=4.6.0), typed-kucoin >=0.8.0 and typed-core >=0.17.0 (unchanged).

Added:

1. `settings['kucoin']` (`KucoinSettings`) on spot and perpetual markets, Classic and
   Unified Trading Account (#464). `time_in_force='IOC'` sends a `LIMIT` order
   immediate-or-cancel at its price, read back and confirmed as a `MARKET` order is;
   `GTC` (the default) rests. `reduce_only=True` sends `reduceOnly` on perpetuals.
   `place_order`, `place_orders`, `replace_order` and `replace_orders` take them.

Changed:

1. The `kucoin` settings entry is checked before anything is sent: an unknown key or
   value, `reduce_only` on a spot market, or `time_in_force` on a `MARKET` or
   `POST_ONLY` order raises `ValueError`. Until 0.12.0 the entry was ignored. Other
   venues' keys are still ignored, so one settings dict serves every venue.
2. `replace_order` checks the order and its settings before it cancels, so a refused
   replacement leaves the resting order in place.
3. The tribulnation-sdk floor is now 4.6.1, whose `market.Settings` types the `kucoin`
   entry; against 4.6.0 the package does not type-check.

Unchanged: every read, the order paths (REST by default, the trade WebSocket opt-in),
cancels, confirmation and the account modes. LIMIT IOC and reduce-only are unit-tested
against fake responses only; no such order has been placed live.

Release qualification on 2026-12-11 passed the read suites (private account) and market consistency with typed-kucoin 0.8.0 and typed-core 0.17.0. Committed evidence under `release-evidence/kucoin/` matches pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification passes.
