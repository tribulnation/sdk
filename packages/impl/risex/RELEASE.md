# tribulnation-risex 0.4.0

Requires SDK >=5.0.0,<6 (was >=4.6.0) and typed-risex >=0.1.1 (unchanged).

A minor release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)): placing,
cancelling and every read work as in 0.3.0; confirming keeps its finality rule and
polls on the SDK's shared schedule with new timing and logging, and the API around
`confirm` shrinks.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0, #521,
   [ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)). The whole
   confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   or `None` if it is not final in time, as in 0.3.0. Placement is an on-chain
   transaction answered once mined, so a `MARKET` reply with its fill is final and sends
   no further request; any other order is polled with `query_order`.
2. **Polling uses the SDK's one schedule** (`wait_final`): the first read is after
   100 ms, the wait doubling up to 1 s, and each read gets at least 1 s, so a call can
   end up to about 1 s past `confirm` (0.3.0: first after 50 ms, doubling up to 500 ms,
   each read at least 500 ms). Every failed confirmation read is now logged as a WARNING
   with its traceback and retried until the deadline; 0.3.0 logged only a read that
   failed at the deadline, without a traceback. Nothing raises: `filled_qty` is `None`
   only if no read finds the order final in time.
3. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`, `placement_final`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[risex]"`; never upgrade the SDK alone. Releases before
this one set no upper bound on tribulnation-sdk, so pip lets SDK 5.0.0 in next to them.
In 0.3.0, `place_order` sends the order and only then calls a helper 5.0.0 removed:
every call, with or without `confirm`, raises `AttributeError` for an order that is live
on the venue, and a retry places it twice. In 0.2.1 and earlier, `place_order` takes no
`confirm`; SDK 5.0.0 passes `confirm` on every placement through its exchange, venue and
markets shortcuts and `place_orders`, so there they raise `TypeError` (`place_orders`
returns it per order) before anything is sent. This release requires `<6`, so the next
major SDK cannot slip in under it the same way.

Unchanged: `MARKET` as an immediate-or-cancel limit at `price`, `LIMIT`, `POST_ONLY`,
cancels and every read; the adapter still does not round prices.

Release qualification on 2026-12-21 passed the read suites (27 passed, 5 excluded) and
market consistency (121 pass, 1 deferred, 3 limitations) with tribulnation-sdk 5.0.0
against pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account `risex`,
`address` mode); only read-only suites ran, and no order was placed. The package's
offline tests pass against SDK 5.0.0.
