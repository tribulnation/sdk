# tribulnation-margin-trade 0.6.0

Requires SDK >=5.0.0,<6 (was >=4.6.0) and typed-margin-trade >=0.1.3, typed-core >=0.11
(unchanged). A minor release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)): placing,
cancelling and every read work as in 0.5.0; the API around `confirm` shrinks, and
confirmation polls on the SDK's one schedule and logs every failed read.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more.** The whole
   confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   or `None` if it is not final in time, as in 0.5.0. A `filled` placement status (an
   `Ioc` filled in whole or in part, the rest cancelled, or another order filled in
   whole) is final at once; a `resting` order is polled with `query_order`, which trails
   the venue by about a second, on the SDK's shared schedule: the first read after
   100 ms, the wait doubling up to 1 s, each read given at least 1 s, so a call can end
   up to about 1 s past `confirm` (0.5.0 used the SDK 4.x defaults: first read after
   50 ms, doubling up to 500 ms, each read given at least 500 ms).
2. **Every failed confirmation read is logged and retried until the deadline.** Each
   failure is logged at WARNING with its traceback; 0.5.0 logged only a read that failed
   at the deadline, without a traceback. Nothing raises: the call still returns the
   placement response, with `filled_qty` `None` only if no read finds the order final in
   time.
3. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`, `placement_final`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[margin-trade]"`; never upgrade the SDK alone. Releases
before 0.6.0 set no upper bound on tribulnation-sdk (0.5.0 requires `>=4.6.0`), so pip
lets SDK 5.0.0 in next to them. 0.5.0's `place_order` sends the order and only then calls
`confirm_order`, a helper 5.0.0 removed, on every call, with or without `confirm`: the
call raises `AttributeError` for an order that is live on the venue, and a retry places
it twice. This release requires `<6`, so the next major SDK cannot slip in under it the
same way.

Unchanged: halted perpetuals reporting `rules().api` false (0.5.0), every read, order
placement without `confirm`, spot rules and the public, address and signed account
modes.

Release qualification on 2026-12-21 passed the read suites (41 passed, 20 excluded) and
market consistency (78 pass, 2 unavailable, 1 limitation) with tribulnation-sdk 5.0.0
against pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account
`margin-trade`, `address` mode); only read-only suites ran, and no order was placed. The
package's offline tests pass against SDK 5.0.0.
