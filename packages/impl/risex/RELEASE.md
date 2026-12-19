# tribulnation-risex 0.3.0

Requires SDK >=4.6.0 (was >=4.2.0: `place_order(..., confirm=timedelta)`,
[ADR 0076](../../../dev-docs/adr/0076-confirmed-order-placement.md)) and typed-risex
>=0.1.1, unchanged.

Added:

1. `place_order(order, *, settings, confirm: timedelta | None = None)` on `perp`
   markets (#501). With a `timedelta`, the call waits up to that long for the order to
   be final and returns `filled_qty` as its total unsigned fill; not final in time,
   `filled_qty` is `None`. A `MARKET` order needs no further request: placement is an
   on-chain transaction answered once mined, so its reported fill, `0` when nothing
   matched, is all it will ever fill. A reply without a fill, and every resting order,
   is confirmed by polling `query_order`. `confirms_orders()` is `True`. `confirm=None`,
   the default, behaves as in 0.2.1.

Changed:

1. `query_order` returns `None` for a row the venue reports as `ORDER_STATUS_NONE` (an
   order it does not know yet), as it already did for `NotFound`, so confirming keeps
   waiting instead of treating that row as final.

Why: SDK 4.6.0 lets callers wait for a definitive fill, and
[ADR 0081](../../../dev-docs/adr/0081-market-orders-price-protected.md) makes `MARKET`
immediate and price-protected on every venue that trades.

Unchanged: `MARKET` was already an immediate-or-cancel limit at `price`, so it never
rests and never fills worse than `price`, and it may fill partly or not at all. The
adapter does not round: an off-grid price or size raises `ValueError` before signing,
so round `price` protectively yourself (buys down, sells up). A price too far from the
mark is refused (`OrderPriceOutsideMatchBand`) and raises `OrderRejected` with nothing
resting or filled. Every read, `LIMIT`, `POST_ONLY` and cancels work as in 0.2.1.

Release qualification on 2026-12-19 passed the read suites and market consistency (public
address account `risex`). Committed evidence under `release-evidence/risex/` matches
pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release
verification passes. Confirmation is unit-tested against a fake typed client; no
confirmed order has been placed live.
