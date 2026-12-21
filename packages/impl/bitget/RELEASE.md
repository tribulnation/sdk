# tribulnation-bitget 0.17.0

Requires SDK >=5.0.0,<6 (was >=4.6.0) and typed-bitget >=0.6.2 (unchanged). A minor
release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)): placing,
cancelling and every read work as in 0.16.1; confirming keeps its finality rule and
now polls on the SDK's shared schedule, and the API around `confirm` shrinks.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0). The whole
   confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   or `None` if it is not final in time, as in 0.16.1. On `perp` and `margin` markets an
   immediate order (`MARKET`, or a `LIMIT` sent `ioc` or `fok`) is read back after
   placement and its `filled_qty` set once done, which is final; any other placement is
   polled with `query_order`. `spot` markets do not trade: `place_order` raises
   `NotImplementedError`, with or without `confirm`.
2. **Confirmation polls on the SDK's shared schedule.** A placement that is not final
   is polled with the SDK's `wait_final`: the first read after 100 ms, the wait
   doubling up to 1 s, and each read is given at least 1 s, so a call can end up to
   about 1 s past `confirm` (0.16.1: first after 50 ms, doubling up to 500 ms, each read
   given at least 500 ms). Every failed confirmation read is now logged (WARNING, with
   traceback) and retried until the deadline; before, only a read failing at the
   deadline was logged. A failed read never raises: a later read that finds the order
   final still returns its fill, and `filled_qty` is `None` only if no read finds the
   order final in time.
3. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`, `placement_final`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[bitget]"`; never upgrade the SDK alone.
No earlier tribulnation-bitget release sets an upper bound on `tribulnation-sdk`, so pip
lets SDK 5.0.0 in next to any of them. In 0.16.0 and 0.16.1, a `perp` or `margin`
market's `place_order` sends the order and only then calls `confirm_order`, which 5.0.0
removed: the call raises `AttributeError` for an order that is live on the venue, and a
retry places it twice. This release requires `<6`, so the next major SDK cannot slip in under it the same way.

Unchanged: the shared fee and settings reads (0.16.1), margin auto-borrow, cancels,
every read and the Classic and UTA account modes.

Release qualification on 2026-12-21 passed the read suites (78 passed, 35 excluded) and
market consistency (2843 pass, 14 deferred, 38 excluded) with tribulnation-sdk 5.0.0
against pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account
`bitget_uta`, `private` mode); only read-only suites ran, and no order was placed. The
package's offline tests pass against SDK 5.0.0.
