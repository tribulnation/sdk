# tribulnation-hyperliquid 0.25.0

Requires SDK >=5.0.0,<6 (was >=4.7.0) and typed-hyperliquid >=2.6.0, sqlalchemy >=2.0
and sqltypes >=0.1.11 (unchanged).
A minor release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)): placing,
cancelling and every read work as in 0.24.0; the API around `confirm` shrinks, and
confirmation polls on the SDK's shared schedule, with new timing and logging.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0). The whole
   confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   or `None` if it is not final in time, as in 0.24.0. Hyperliquid matches before it
   answers, so a `filled` reply (an IOC or `MARKET`, or a GTC filled whole) is final
   with no further request; a `resting` one is polled with `query_order`.
2. **Confirmation polls on the SDK's one schedule.** A `resting` order is read first
   after 100 ms, the wait doubling up to 1 s, and each read is given at least 1 s, so a
   call can end up to about 1 s past `confirm` (0.24.0: first after 50 ms, doubling up
   to 500 ms, each read given at least 500 ms). Every failed confirmation read is now
   logged (WARNING, with traceback) and retried until the deadline; 0.24.0 logged only a
   read that failed at the deadline, without traceback. A failed read still never
   raises: `filled_qty` is `None` only if no read finds the order final in time.
3. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`, `placement_final`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[hyperliquid]"`; never upgrade the SDK alone.
Releases before 0.25.0 set no upper bound on tribulnation-sdk (0.24.0 requires
`>=4.7.0`, 0.23.0 `>=4.6.0`, 0.22.x `>=4.2.0`), so pip lets SDK 5.0.0 in next to them.
The `place_order` of 0.23.0 and 0.24.0 sends the order and only then calls a helper
5.0.0 removed (`confirm_order`): the call raises `AttributeError` for an order that is
live on the venue, and a retry places it twice. This release requires
`<6`, so the next major SDK cannot slip in under it the same way.

Unchanged: `cancel_all_after`, `volume_quota`, `LIMIT`, `POST_ONLY`, `MARKET`, cancels
and every other read, on spot and perpetual markets.

Release qualification on 2026-12-21 passed the read suites (67 passed, 23 excluded) and
market consistency (906 pass, 3 unavailable, 17 excluded) with tribulnation-sdk 5.0.0
against pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account
`hyperliquid`, `address` mode); only read-only suites ran, and no order was placed. The
package's offline tests pass against SDK 5.0.0.
