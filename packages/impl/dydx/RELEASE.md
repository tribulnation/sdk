# tribulnation-dydx 0.23.0

Requires SDK >=4.6.0 (was >=4.1.0), typed-core >=0.11.0 and typed-dydx >=3.8.0.

Added:

1. `place_order(..., confirm=timedelta)` (#448, [ADR 0076](../../../dev-docs/adr/0076-confirmed-order-placement.md)): with a `confirm`, the call waits up to that long for the order to be final and returns its total unsigned fill in `filled_qty`. Not final in time, `filled_qty` stays `None`. Without `confirm`, placement is unchanged. A short-term order (the default for `MARKET`) is final once the Indexer reports it `FILLED`, or once the Indexer has processed a block past its `good_til_block`: it cannot execute after that, and its fill is then the Indexer row's `totalFilled`, or 0 when the Indexer has no row. `BEST_EFFORT_*` statuses are one node's view and are not treated as final. The default short-term expiry is 20 blocks ahead, so confirm IOCs with a short `short_term_gtb` (e.g. 3) or a longer `confirm`. A stateful order (long-term or conditional) is final once `FILLED` or `CANCELED`. `confirms_orders()` is true. This needs tribulnation-sdk 4.6.0, hence the new floor.
2. The package ships `py.typed` (#441), so type checkers read its annotations, and package `__init__` modules list their public names in `__all__`.

Changed:

1. `query_order(id)` reads the one order from the Indexer (`GET /v4/orders/{id}`) instead of scanning the market's recent order list (#448). It finds any order the Indexer has a row for, however old, and returns `None` for an ID that is not a dYdX order ID, belongs to another address or market, or to a subaccount the market does not cover (a parent subaccount's markets cover its child subaccounts, a child's only itself). The Indexer keeps no row for an unfilled short-term order once it expired or was cancelled, so such an order is not found.

Every other method is unchanged. Type-ignore comments name their rule (#446); no behaviour change.

Release qualification on 2026-12-08 passed the read suites and market consistency.
Committed evidence under `release-evidence/dydx/` matches pinned Catalogue
`ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification passes.
