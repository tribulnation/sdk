# tribulnation-hyperliquid 0.23.0

Requires SDK >=4.6.0 (was >=4.2.0) and typed-hyperliquid >=2.6.0 (unchanged).

Added:

1. Order confirmation (#448, ADR 0076). `place_order(order, *, settings, confirm=timedelta)`
   on spot and perpetual markets waits up to `confirm` for the order to be final and
   returns its total unsigned fill in `filled_qty`; not final in time, `filled_qty` stays
   `None`. `confirms_orders()` is `True`, and `place_orders` and the SDK's ID-addressed
   shortcuts confirm through the same path. Hyperliquid matches before it answers, so an
   IOC or `MARKET` order, or a GTC order that fills whole, answers `filled` (an IOC raises
   `OrderRejected` when nothing matched) and is confirmed from the placement reply, with no
   extra request. A GTC order that
   rests, even after a partial match, answers `resting` and is confirmed by polling
   `orderStatus` until it is no longer active, so a resting order waits out `confirm`.
   `confirm=None`, the default, behaves as before.
2. The package ships `py.typed` (#441), so type checkers read its annotations.

Changed:

1. The tribulnation-sdk floor is now 4.6.0, which adds `confirm` to `Market.place_order`.
2. Package `__init__` modules list their public names in `__all__` (#441), and
   `tribulnation.hyperliquid.market.impl` also exports `placement_final`. Names that were
   importable stay importable.

Unchanged: every read, the placement, cancel and replace requests, fast cancels and the
account modes.

Confirmation is unit-tested against stub endpoints only; no order has been placed live
with `confirm`.

Release qualification on 2026-12-08 passed the read suites and market consistency
with typed-hyperliquid 2.7.0 and typed-core 0.17.0.
Committed evidence under `release-evidence/hyperliquid/` matches pinned Catalogue
`ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification passes.
