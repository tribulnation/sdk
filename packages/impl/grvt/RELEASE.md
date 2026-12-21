# tribulnation-grvt 0.7.0

Requires SDK >=5.0.0,<6 (was >=4.6.0) and typed-grvt >=0.2.0, typed-core >=0.13
(unchanged). A minor release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)): placing,
cancelling and every read work as in 0.6.0; the API around `confirm` shrinks, and
confirmation polls on the SDK's shared schedule and logs every failed read.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0). The whole
   confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   or `None` if it is not final in time, as in 0.6.0. GRVT's reply is always the order
   as accepted (`PENDING`), so `query_order` is polled by client order id until the
   order is `FILLED`, `CANCELLED` or `REJECTED`; an order with no state or status
   `UNSPECIFIED` keeps being polled.
   - **Poll schedule:** confirmation uses the SDK's one schedule for every venue: the
     first read after 100 ms, the wait doubling up to 1 s, and each read given at least
     1 s, so a call can end up to about 1 s past `confirm` (0.6.0: first read after
     50 ms, up to 500 ms, each read given at least 500 ms).
   - **Failed reads:** every failed confirmation read is now logged (`WARNING`, with
     traceback) and retried until the deadline; 0.6.0 logged only a read that failed at
     the deadline. Nothing raises: the call still returns the placement response, and
     `filled_qty` is `None` only if no read finds the order final in time.
2. **The confirm helpers are removed as methods of this package's market classes**, as
   from the SDK's `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`,
   `placement_final`, `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code
   that called them calls `place_order(..., confirm=...)` instead. (One read of an
   order is now the module-level `final_fill(market, id)` in
   `tribulnation.grvt.market.markets`, which `place_order` polls.)

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[grvt]"`; never upgrade the SDK alone. Releases before
this one set no upper bound on tribulnation-sdk (0.6.0 requires `>=4.6.0`, 0.5.1 and
earlier lower floors), so pip lets SDK 5.0.0 in next to them. 0.6.0's `place_order`
sends the order and only then calls a helper 5.0.0 removed: the call raises
`AttributeError` for an order that is live on the venue, and a retry places it twice.
0.5.1 and earlier have no `confirm` parameter, so a call that passes it, as
`place_orders` and the SDK's exchange and venue `place_order` always do, fails with
`TypeError` before anything is sent. This release requires `<6`, so the next major SDK
cannot slip in under it the same way.

Unchanged: the price-protected `MARKET` (0.6.0), `LIMIT`, `POST_ONLY`, the
`time_in_force` setting, `set_leverage`, cancels, every read and the credential modes.

Release qualification on 2026-12-21 passed the read suites (43 passed, 18 excluded) and
market consistency (389 pass) with tribulnation-sdk 5.0.0 against pinned Catalogue
`ae579e546653a998abe87996be09e12ad06f5cf3` (account `grvt`, `private` mode); only
read-only suites ran, and no order was placed. The package's offline tests pass against
SDK 5.0.0.
