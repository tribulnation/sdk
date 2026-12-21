# tribulnation-bit2me 0.12.0

Requires SDK >=5.0.0,<6 (was >=4.6.0) and typed-bit2me >=0.4.0 (unchanged).

A minor release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)): placing,
cancelling and every read work as in 0.11.0. The API around `confirm` shrinks, and
confirming now uses the SDK's shared poll schedule, with a later first read and a
logged warning for every failed read.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0, #521). The
   whole confirmation API is `place_order(order, *, settings, confirm: timedelta | None
   = None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to
   that long for the order to be final and returns its total unsigned fill in
   `filled_qty`, as in 0.11.0. A reply already `filled` or `cancelled` with its fill
   known answers at once; any other, including an `open` one for an IOC, is polled
   with `query_order` on the SDK's shared schedule: the first read after 100 ms (was
   50 ms), the wait doubling up to 1 s, and each read given at least 1 s, so a call
   can end up to about 1 s past `confirm` (the 1 s cap and 1 s per read are as in
   0.11.0, which overrode the SDK 4.x 500 ms for Bit2Me's tight rate limits).
2. **Every failed confirmation read is logged and retried until the deadline** (#521).
   Each failed `query_order` read while confirming is logged at WARNING with its
   traceback and retried; before, only a failure at the deadline was logged, without
   a traceback. `filled_qty` is `None` only if no read finds the order final in time.
   Confirming still never raises, so `place_order` returns the placement reply either
   way.
3. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market` (#521): `confirms_orders()`, `confirm_order`, `confirm_orders`,
   `placement_final`, `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code
   that called them calls `place_order(..., confirm=...)` instead.
4. **`FINAL_STATUSES` is no longer re-exported** from `tribulnation.bit2me.market.impl`
   (#521): `from tribulnation.bit2me.market.impl import FINAL_STATUSES` now fails.
   Import it from `tribulnation.bit2me.market.impl.orders`, where it still lives.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[bit2me]"`; never upgrade the SDK alone. No earlier
release of tribulnation-bit2me sets an upper bound on tribulnation-sdk, so pip lets SDK
5.0.0 in next to any of them. With 0.11.0 (`tribulnation-sdk>=4.6.0`) that breaks
orders: its `place_order` sends the order and only then calls `confirm_order`, which
5.0.0 removed, so the call raises `AttributeError` for an order that is live on the
venue, and a retry places it twice. This release requires `<6`, so the next major SDK
cannot slip in under it the same way.

Unchanged: the price-protected `MARKET` (0.11.0), `LIMIT`, cancels and every read.

Release qualification on 2026-12-21 passed the read suites (17 passed, 17 excluded) and
market consistency (541 pass, 2 deferred) with tribulnation-sdk 5.0.0 against pinned
Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account `bit2me`, `private` mode);
only read-only suites ran, and no order was placed. The package's offline tests pass
against SDK 5.0.0.
