# tribulnation-bit2me 0.11.0

Requires SDK >=4.6.0 (was >=4.1.0: `place_order(..., confirm=timedelta)`, [ADR 0076](../../../dev-docs/adr/0076-confirmed-order-placement.md)) and typed-bit2me >=0.4.0, unchanged.

Changed:

1. `MARKET` orders are sent as limit orders with `timeInForce: IOC` at the order's
   `price` (#504, [ADR 0081](../../../dev-docs/adr/0081-market-orders-price-protected.md)).
   The price is rounded to the tick in the protective direction: buys down, sells up.
   The order fills what it can at that price or better and never rests. Until 0.10.2,
   `MARKET` was Bit2Me's native market order, which takes no price bound and ignored
   the SDK `price`.

Added:

1. `place_order(order, *, settings, confirm: timedelta | None = None)` on `spot`
   markets (#504). With a `timedelta`, the call waits up to that long for the order to
   be final and returns `filled_qty` as its total unsigned fill; not final in time,
   `filled_qty` is `None`. A placement reply already `filled` or `cancelled` answers at
   once; any other reply is confirmed by polling `query_order`, at most once a second
   after the first quick reads, since Bit2Me's private endpoints rate-limit tightly.
   Without `confirm`, a reply already `filled` or `cancelled` now carries its fill in
   `filled_qty` (0.10.2 always returned `None`).
2. The package ships `py.typed`, so type checkers read its annotations, and its
   `__init__` modules list their public names in `__all__`, so pyright accepts imports
   of them.

Why: a `MARKET` order should never fill worse than the price the caller gave, and
callers that need the fill should not have to poll for it themselves.

Caveat: an IOC that matches nothing is expected to come back `cancelled` and confirm
with `filled_qty` `0`; this has not yet been checked against the live venue. A
`filled` order that omits `filledAmount` now reads as filled in full in `query_order`
and `open_orders` (0.10.2 read it as 0). Other reads and cancels work as in 0.10.2.

Release qualification on 2026-12-19 passed the read suites and market consistency
(account `bit2me`). Committed evidence under `release-evidence/bit2me/` matches pinned
Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification
passes. The protected `MARKET` path and confirmation are unit-tested against fake
responses (`test_protected_market.py`); no order was placed for this release.
