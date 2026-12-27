# tribulnation-aster 0.21.0

Requires SDK >=5.0.0,<6 and typed-aster >=0.8.1 (both unchanged).
A minor release with one behaviour change: `MARKET` orders send their price as given.

Changed:

1. **`MARKET` prices are no longer rounded to the tick grid** (#553). Since 0.19.0
   `place_order` rounded a `MARKET` price (buys down, sells up) after reading the cached
   `rules()`, which waited whenever a `rules(refetch=True)` was downloading. It now sends
   the price like `LIMIT` and `POST_ONLY` do, and placing an order reads no rules.
   Callers round, as
   [ADR 0081](../../../dev-docs/adr/0081-market-orders-price-protected.md) asks: buys
   down with `rules.trunc_price`, sells up with `rules.ceil_price`.

Upgrade: if you pass `MARKET` prices off the tick grid, round them first; Aster may
refuse an order priced off it. A buy priced below one tick no longer raises `ValueError`
before sending.

Unchanged: `MARKET` as a price-protected IOC limit that never rests and never fills worse
than `price`, `LIMIT`, `POST_ONLY`, `confirm`, cancels, `cancel_all_after` and every read.

Release qualification on 2026-12-24 passed the read suites (44 passed, 17 excluded) and
market consistency (1282 pass, 22 deferred, 1 unavailable) with tribulnation-sdk 5.0.0
against pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account `aster`,
`private` mode); only read-only suites ran, and no order was placed. The package's
offline tests pass against SDK 5.0.0.
