# tribulnation-kraken 0.10.0

Requires SDK >=4.6.0 (was >=4.1.0) and typed-kraken >=0.6.1, unchanged.

Added:

1. `place_order(..., confirm=timedelta)` on spot and perpetual markets (#448), the SDK 4.6.0 parameter. With a `timedelta`, the call waits up to that long for the order to be final and returns the response with `filled_qty` its total unsigned fill; not final in time, `filled_qty` is `None`. `confirms_orders()` is true for both. Without `confirm` nothing changes.
   1. Perpetuals: `sendorder` answers after matching, so an IOC or `MARKET` order (`ioc`) is confirmed from its placement response with no extra request. A resting `lmt` or `post` order is polled with `orders/status` until it is no longer active, so it waits out `confirm` unless it fills or is cancelled first. Perpetual `place_orders` (one `batchorder`) takes `confirm` too and confirms each placed order.
   2. Spot: `AddOrder` reports no execution, so `confirm` polls `QueryOrders` until the order is closed or cancelled. Spot `place_orders` takes `confirm` through the SDK default, which places the orders in parallel.
2. The package ships `py.typed` (#441), so type checkers read its annotations, and its public names are listed in `__all__` (`tribulnation.kraken`, `.core`, `.market`, `.market.impl`, `.report`), so pyright accepts them as exports.

Every other method is unchanged.

Confirmation is unit-tested against fake typed clients; no confirmed order has been placed live.

Release qualification on 2026-12-08 passed the read suites (private account) and market consistency. Committed evidence under `release-evidence/kraken/` matches pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification passes.
