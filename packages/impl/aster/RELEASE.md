# tribulnation-aster 0.20.0

Requires SDK >=5.0.0,<6 (was >=4.7.0) and typed-aster >=0.8.1 (unchanged).
A minor release for tribulnation-sdk 5.0.0: placing, cancelling and every read work as
in 0.19.0; confirming keeps its finality rule but polls on the SDK's shared schedule and
logs every failed read, and the API around `confirm` shrinks.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0, #521,
   [ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)). The whole
   confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   or `None` if it is not final in time, as in 0.19.0. On perpetuals a `RESULT` reply
   already in a final status (`FILLED`, `CANCELED`, `EXPIRED`, `REJECTED`) is the
   order's fill, with no further request; `NEW` or `PARTIALLY_FILLED`, even for an IOC,
   is polled with `query_order`. Spot placement answers before matching, so a spot order
   is always polled.
2. **Polling uses the SDK's one schedule** (`wait_final`): the first read is after
   100 ms, the wait doubling up to 1 s, and each read gets at least 1 s, so a call can
   end up to about 1 s past `confirm` (0.19.0: first after 50 ms, doubling up to
   500 ms, each read at least 500 ms). Every failed confirmation read is now logged as
   a WARNING with its traceback and retried until the deadline; 0.19.0 logged only a
   read that failed at the deadline. Nothing raises: `filled_qty` is `None` only if no
   read finds the order final in time.
3. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`, `placement_final`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[aster]"`; never upgrade the SDK alone.
Releases before 0.20.0 set no upper bound on tribulnation-sdk (0.19.0 and 0.18.0
require `>=4.7.0`), so pip lets SDK 5.0.0 in next to them. In 0.17.0 to 0.19.0,
`place_order` sends the order and only then calls `confirm_order`, a helper 5.0.0
removed: the call raises `AttributeError` for an order that is live on the venue, and a
retry places it twice. This release requires `<6`, so the next major SDK cannot slip in
under it the same way.

Unchanged: `MARKET` as a price-protected IOC limit (0.19.0), `LIMIT`, `POST_ONLY`,
cancels, `cancel_all_after` and every read.

Release qualification on 2026-12-21 passed the read suites (44 passed, 17 excluded) and
market consistency (1288 pass, 16 deferred, 1 unavailable) with tribulnation-sdk 5.0.0
against pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account `aster`,
`private` mode); only read-only suites ran, and no order was placed. The package's
offline tests pass against SDK 5.0.0.
