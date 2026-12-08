# tribulnation-bitget 0.16.0

Requires SDK >=4.6.0 (was >=4.3.0: `place_order(..., confirm=timedelta)`, [ADR 0076](../../../dev-docs/adr/0076-confirmed-order-placement.md)) and typed-bitget >=0.6.2, unchanged.

Added:

1. `place_order(order, *, settings, confirm: timedelta | None = None)` on `perp` and `margin` markets (#448). With a `timedelta`, the call waits up to that long for the order to be final and returns `filled_qty` as its total unsigned fill; not final in time, `filled_qty` is `None`. An immediate order (`ioc`, `fok`, `MARKET`) is already read back once after placement: when that read-back finds it done, its fill is returned with no further request, otherwise `query_order` is polled until the order is no longer active. A resting order waits out `confirm`. `confirms_orders()` is `True` on these markets. `confirm=None`, the default, behaves as in 0.15.0, and a refusal still raises `OrderRejected` with nothing to confirm.
2. The package ships `py.typed`, so type checkers read its annotations, and its `__init__` modules list their public names in `__all__`, so pyright accepts imports of them (#441).

Unchanged: `spot` markets do not trade on this adapter, so they cannot confirm (SDK 4.6.0 refuses `confirm` there before placing), and every read, order path and account mode works as in 0.15.0. Type-ignore comments now name the rule they hide (#446); no behaviour change.

Release qualification on 2026-12-08 passed the read suites and market consistency (account `bitget_uta`). Committed evidence under `release-evidence/bitget/` matches pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification passes. Confirmation is unit-tested against a fake typed client; no confirmed order has been placed live. This adapter release follows SDK 4.6.0 publication.
