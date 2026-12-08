# tribulnation-aster 0.17.0

Requires SDK >=4.6.0 (was >=4.2.0) and typed-aster >=0.7.0 (unchanged).

Added:

1. `place_order(..., confirm=timedelta)` on spot and perpetual markets (#448, ADR 0076). With a `timedelta`, the call waits up to that long for the order to be final and returns `filled_qty` as its total unsigned fill; not final in time, `filled_qty` is `None`. A perpetual placement answer whose status is `FILLED`, `CANCELED`, `EXPIRED` or `REJECTED` is returned as it is, with no extra request. Any other answer, and every spot order, is confirmed by polling `query_order`; an order the query does not know yet is polled on. `place_orders` takes the same `confirm`, and `confirms_orders()` is true. Without `confirm`, placement behaves as before.

Fixed:

1. A perpetual `MARKET` or IOC order that Aster answers `NEW` (`executedQty` 0) or `PARTIALLY_FILLED` is not taken as done when confirming: it is polled until final. Without `confirm`, `filled_qty` is still the answer's `executedQty`, final only for the four statuses above; the docs used to call it final for every `MARKET` and IOC order.

Unchanged: every read, cancellation, the order types and the error mapping.

Release qualification on 2026-12-08 passed the read suites (private account) and market consistency with typed-aster 0.8.0. Committed evidence under `release-evidence/aster/` matches pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification passes.
