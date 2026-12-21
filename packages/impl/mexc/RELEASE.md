# tribulnation-mexc 3.2.0

Requires SDK >=5.0.0,<6 (was >=4.6.0) and typed-mexc >=2.2.1 (unchanged).
A minor release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)): placing,
cancelling and every read work as in 3.1.0; confirming polls on the SDK's shared
schedule and logs every failed read, and the API around `confirm` shrinks.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0). The whole
   confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   or `None` if it is not final in time, as in 3.1.0. On spot, MEXC answers a placement
   before matching, so `query_order` is polled until the order is done. Perpetuals do
   not trade: `place_order` raises `NotImplementedError`, with or without `confirm`.
2. **Polling uses the SDK's one schedule** (`wait_final`): the first read is after
   100 ms, the wait doubling up to 1 s, and each read gets at least 1 s, so a call can
   end up to about 1 s past `confirm` (3.1.0: first after 50 ms, doubling up to 500 ms,
   each read at least 500 ms). Every failed confirmation read is now logged as a
   WARNING with its traceback and retried until the deadline; 3.1.0 logged only a read
   that failed at the deadline. Nothing raises: `filled_qty` is `None` only if no read
   finds the order final in time, including when every read fails.
3. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`, `placement_final`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[mexc]"`; never upgrade the SDK alone.
tribulnation-mexc 3.1.0 requires `tribulnation-sdk>=4.6.0` and 3.0.2 and earlier
`>=4.1.0` or lower, all with no upper bound, so pip lets SDK 5.0.0 in next to any of
them. 3.1.0's spot `place_order` sends the order and only then calls `confirm_order`, a
helper 5.0.0 removed, with or without `confirm`: the call raises `AttributeError` for an
order that is live on the venue, and a retry places it twice. 3.0.2 and earlier, and
3.1.0's perpetuals, take no `confirm`; SDK 5.0.0 passes `confirm` on every placement
through its exchange, venue and markets shortcuts and `place_orders`, so there they
raise `TypeError` (`place_orders` returns it per order) before anything is sent. This
release requires `<6`, so the next major SDK cannot slip in under it the same way.

Unchanged: the price-protected spot `MARKET` (3.1.0), `LIMIT` (GTC), `POST_ONLY`
(`LIMIT_MAKER`), `query_order` returning `None` for an unknown order, cancels and every
read.

Release qualification on 2026-12-21 passed the read suites (30 passed, 33 excluded) and
market consistency (4003 pass, 224 deferred) with tribulnation-sdk 5.0.0 against pinned
Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account `mexc`, `private` mode);
only read-only suites ran, and no order was placed. The package's offline tests pass
against SDK 5.0.0.
