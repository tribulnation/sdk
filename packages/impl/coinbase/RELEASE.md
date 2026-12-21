# tribulnation-coinbase 0.8.0

Requires SDK >=5.0.0,<6 (was >=4.6.0) and typed-coinbase >=0.4.0 (unchanged).

A minor release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)):
placing, cancelling and every read work as in 0.7.0; confirming returns the same
result on a slower poll schedule, now logs every failed read, and the API around
`confirm` shrinks.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0). The whole
   confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   or `None` if it is not final in time, as in 0.7.0. Coinbase answers creation with the
   order id only, so the order is read back with `query_order` until it is no longer
   active.
   - **Poll schedule:** the reads follow the SDK's shared schedule: the first after
     100 ms, the wait doubling up to 1 s, each read given at least 1 s, so a call can
     end up to about 1 s past `confirm` (0.7.0: first after 50 ms, doubling up to
     500 ms, each read given at least 500 ms).
   - **Failed reads:** every failed confirmation read is now logged (`WARNING`, with
     traceback) and retried until the deadline; nothing raises, so the call still
     returns the placement response, and `filled_qty` is `None` only if no read finds
     the order final in time. 0.7.0 logged only a read that failed at the deadline,
     without traceback.
2. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`, `placement_final`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[coinbase]"`; never upgrade the SDK alone. Releases
before this one set no upper bound on tribulnation-sdk (0.7.0 requires `>=4.6.0`,
earlier ones lower), so pip lets SDK 5.0.0 in next to them. 0.7.0's `place_order` sends
the order and only then calls `confirm_order`, which 5.0.0 removed: every call raises
`AttributeError` for an order that is live on the venue, and a retry places it twice. In
0.4.0 to 0.6.2 `place_order` takes no `confirm`; SDK 5.0.0 passes `confirm` on every
placement through its exchange, venue and markets shortcuts and `place_orders`, so there
they raise `TypeError` (`place_orders` returns it per order) before anything is sent.
This release requires `<6`, so the next major SDK cannot slip in under it the same way.

Unchanged: the price-protected `MARKET` (`sor_limit_ioc`, 0.7.0), `query_order`,
`LIMIT`, `POST_ONLY`, cancels and every read.

Release qualification on 2026-12-21 passed the read suites (17 passed, 17 excluded) and
market consistency (940 pass, 17 deferred) with tribulnation-sdk 5.0.0 against pinned
Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account `coinbase`, `private`
mode); only read-only suites ran, and no order was placed. The package's offline tests
pass against SDK 5.0.0.
