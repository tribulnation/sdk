# tribulnation-aster 0.19.0

Requires SDK >=4.7.0 and typed-aster >=0.8.1, both unchanged.

Changed:

1. `MARKET` orders on spot and perpetual markets are sent as a native `LIMIT`
   immediate-or-cancel at the SDK `price` (#496). They never rest and never fill worse
   than `price`: the most a buy pays, the least a sell accepts. They may fill partly or
   not at all, and what does not fill is cancelled. Until 0.18.0, `MARKET` was a native
   market order that ignored `price`.
2. Before sending, a `MARKET` price is rounded to the symbol's tick away from the
   market, so the bound never loosens: buys round down, sells round up. The tick comes
   from the cached `rules()`, so the first `MARKET` order of a market reads
   `exchangeInfo` once. A buy priced below one tick raises `ValueError` before anything
   is sent.

Why: the SDK contract now makes `MARKET` immediate and price-protected on every venue
([ADR 0081](../../../dev-docs/adr/0081-market-orders-price-protected.md)). With
`place_order(..., confirm=timedelta)`, as in 0.17.0, one call places a `MARKET` order
and returns its definitive fill, or `None` when it is not final in time.

Caveat: the price is not moved into Aster's `PERCENT_PRICE` band. A `MARKET` price
outside the band is refused before matching and raises `OrderRejected`; nothing rests.
On perpetuals, a `MARKET` that finds nothing to match at its price is answered
`EXPIRED` and raises `OrderRejected`, as a `LIMIT` IOC already did. Spot placement
answers before matching, so there it is placed, and `confirm=` reads its fill of 0.

Unchanged: `LIMIT` (GTC, or IOC with `settings={'aster': {'time_in_force': 'IOC'}}`),
`POST_ONLY` (GTX), cancels, `cancel_all_after` and every read. `time_in_force` on a
`MARKET` order still raises `ValueError`.

Release qualification on 2026-12-19 passed the read suites and market consistency
(account `aster`). Committed evidence under `release-evidence/aster/` matches pinned
Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification
passes. Order placement is unit-tested against a fake typed client
(`test_orders.py`); no `MARKET` order has been placed live.
