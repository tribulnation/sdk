# tribulnation-bybit 0.12.0

Requires SDK >=5.0.0,<6 (was >=4.6.0) and typed-bybit >=0.3.5 (unchanged). A minor
release for tribulnation-sdk 5.0.0: placing, cancelling and every read work as in
0.11.0, and confirming keeps 0.11.0's poll timing, except that every failed
confirmation read is now logged; the confirm helpers are removed.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0, #521,
   [ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)). The
   whole confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   or `None` if no read finds the order final in time, as in 0.11.0. Bybit's reply only
   acknowledges the order, so it is polled with `query_order` until final, on the SDK's
   one schedule for every venue: first read after 100 ms, the wait doubling up to 1 s,
   each read given at least 1 s, so a call can end up to about 1 s past `confirm`.
   These are the values 0.11.0 already used (it overrode the SDK 4.x defaults of 50 ms /
   500 ms with 100 ms / 1 s), so the timing does not change.
2. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`, `placement_final`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.
3. **Every failed confirmation read is logged.** A `query_order` read that fails while
   confirming is logged at `WARNING` with its traceback and retried until the deadline;
   0.11.0 logged only a read that failed at the deadline, without a traceback. Nothing
   raises: the call still returns the placement response, with `filled_qty` `None` only
   if no read finds the order final in time.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[bybit]"`; never upgrade the SDK alone. Releases before
this one set no upper bound on `tribulnation-sdk` (0.11.0 requires `>=4.6.0`), so pip
lets SDK 5.0.0 in next to them. 0.11.0's `place_order` sends the order and only then
calls `confirm_order`, a helper 5.0.0 removed: the call raises `AttributeError` for an
order that is live on the venue, and a retry places it twice. This release requires
`<6`, so the next major SDK cannot slip in under it the same way.

Unchanged: the price-protected `MARKET` (0.11.0), `query_order` of finished orders,
`LIMIT`, `POST_ONLY`, cancels and every read, on spot and linear perpetuals.

Release qualification on 2026-12-21 passed the read suites (43 passed, 20 excluded) and
market consistency (2649 pass, 52 deferred) with tribulnation-sdk 5.0.0 against pinned
Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account `bybit`, `private` mode);
only read-only suites ran, and no order was placed. The package's offline tests pass
against SDK 5.0.0.
