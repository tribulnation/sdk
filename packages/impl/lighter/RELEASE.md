# tribulnation-lighter 0.18.0

Requires SDK >=5.0.0,<6 (was >=4.7.0) and typed-lighter >=0.4.1 (unchanged).

A minor release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)): the API
around `confirm` shrinks to the `place_order` parameter, and every failed confirmation
read is now logged. Placing, cancelling, every read and the confirmation schedule are as
in 0.17.0.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0). The whole
   confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   as in 0.17.0. The order is read back by client index through `accountOrders` until
   it is no longer active, on the SDK's shared schedule: the first read after 100 ms,
   the wait doubling up to 1 s, each read given at least 1 s, so a call can end up to
   about 1 s past `confirm`. These are the values 0.17.0 already set on its markets
   (over the SDK 4.x defaults of 50 ms and 500 ms), so the timing does not change. A
   finished order can take seconds to be indexed, so confirming can take seconds.
2. **Every failed confirmation read is logged and retried until the deadline.** Each
   failure is logged at WARNING with its traceback; 0.17.0 also retried, but logged
   only a failure of the last read, without the traceback. Nothing raises: the
   placement response comes back, and `filled_qty` is `None` only if no read finds the
   order final in time.
3. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`, `placement_final`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[lighter]"`; never upgrade the SDK alone.
Releases before this one set no upper bound on tribulnation-sdk (0.17.0 requires
`>=4.7.0`, 0.16.0 `>=4.6.0`), so pip lets SDK 5.0.0 in next to them. In 0.16.0 and
0.17.0, `place_order` sends the order and only then calls `confirm_order`, which 5.0.0
removed, whether or not `confirm` is given: the call raises `AttributeError` for an
order that is live on the venue, and a retry places it twice. This release requires
`<6`, so the next major SDK cannot slip in under it the same way.

Unchanged: `cancel_all_after`, `volume_quota`, isolated-only `set_leverage`, `LIMIT`,
`POST_ONLY`, `MARKET`, cancels and every read.

Release qualification on 2026-12-21 passed the read suites (44 passed, 17 excluded) and
market consistency (461 pass) with tribulnation-sdk 5.0.0 against pinned Catalogue
`ae579e546653a998abe87996be09e12ad06f5cf3` (account `lighter`, `token` mode); only
read-only suites ran, and no order was placed. The package's offline tests pass against
SDK 5.0.0.
