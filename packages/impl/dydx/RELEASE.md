# tribulnation-dydx 0.24.0

Requires SDK >=4.6.0, typed-core >=0.11.0 and typed-dydx >=3.8.0, all unchanged. A
minor release: `MARKET` orders can no longer rest and are rounded to the tick in the
protective direction (#505, [ADR 0081](../../../dev-docs/adr/0081-market-orders-price-protected.md)).

Changed:

1. A `MARKET` order is a short-term immediate-or-cancel limit at the order's price, as
   the defaults already made it. Its price bounds every fill and the protocol cancels any
   remainder, so it never rests. A `tif` other than `IMMEDIATE_OR_CANCEL` or `flags`
   other than `SHORT_TERM` in the `dydx` settings now raises `ValueError` before anything
   is sent; 0.23.0 accepted them, so a `MARKET` order could become a resting long-term
   or good-til-time order. `FILL_OR_KILL` is refused too: the protocol has deprecated it.
2. A `MARKET` order's price is rounded to the market's tick so it never fills worse:
   down for buys, up for sells. 0.23.0 floored every price, so a sell could be sent below
   the price you gave. Book prices sit on the tick, so the rounding never excludes a
   level the given price would have reached. `LIMIT` and `POST_ONLY` prices are still
   floored to the tick.

Why: SDK `MARKET` means an immediate order bounded by its price (ADR 0081), on every
venue. A setting that let it rest, or a rounding that moved a sell's bound below the
given price, broke that.

Unchanged: `LIMIT` and `POST_ONLY` orders and their `flags`/`tif` settings, every read,
and `place_order(..., confirm=timedelta)` as in 0.23.0
([ADR 0076](../../../dev-docs/adr/0076-confirmed-order-placement.md)). With `confirm`, a
`MARKET` order returns its final fill once the Indexer reports it `FILLED` or has
indexed a block past its `good_til_block`; the default is 20 blocks ahead, so pass a
short `short_term_gtb` (e.g. 3) or a longer `confirm`. Not final in time, `filled_qty`
is `None`. Code that set `tif` or `flags` for `MARKET` orders must drop them, or send a
`LIMIT` order instead.

Release qualification on 2026-12-19 passed the read suites and market consistency
(account `dydx`, address mode). Committed evidence under `release-evidence/dydx/` matches
pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release
verification passes. The `MARKET` checks are unit-tested; no order has been placed live
for this release.
