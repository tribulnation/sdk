# tribulnation-kucoin 0.15.0

Requires SDK >=5.0.0,<6 (was >=4.6.1) and typed-kucoin >=0.8.0 and typed-core
>=0.17.0 (unchanged). A minor release for tribulnation-sdk 5.0.0: placing, cancelling
and every read work as in 0.14.0; confirming returns the same result, but it now polls
on the SDK's slower schedule and logs every failed read, and the API around `confirm`
shrinks.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0, #521,
   [ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)). The whole
   confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   or `None` if it is not final in time, as in 0.14.0. A Classic spot order is placed
   synchronously, so a reply that comes back `done` (an IOC: `MARKET`, or `LIMIT` with
   the `IOC` setting) carries its total fill; on perpetuals and UTA a fill is set only
   from a read-back that found the IOC done, or from the lookup of an unanswered
   placement that found the order finished. Any other placement is polled with
   `query_order`, and `place_orders` confirms each order of a batch concurrently.
2. **Polling follows the SDK's one schedule** (`wait_final` in
   `tribulnation.sdk.util`): the first read after 100 ms, the wait doubling up to 1 s,
   and each read given at least 1 s, so a call can end up to about 1 s past `confirm`
   (0.14.0 used the SDK 4.x defaults: first after 50 ms, doubling up to 500 ms, each
   read given at least 500 ms). Every failed confirmation read is now logged (WARNING,
   with its traceback) and retried until the deadline; before, only a read that failed
   at the deadline was logged, without a traceback. `filled_qty` is `None` only if no
   read finds the order final in time. Nothing raises: the call still returns the
   placement response.
3. **The SDK confirm helpers are removed** from this package's markets, as from the
   SDK's `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.
4. KuCoin's own `placement_final` now takes only the placement response
   (`placement_final(response)`; it was `placement_final(order, response, *,
   settings)`). It is no longer an SDK hook: only this package's `place_order` and
   `place_orders` consult it.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[kucoin]"`; never upgrade the SDK alone.
tribulnation-kucoin 0.14.0 and earlier set only a lower bound on tribulnation-sdk
(0.14.0: `>=4.6.1`), so pip lets SDK 5.0.0 in next to them. The `place_order` of 0.12.0
to 0.14.0 sends the order and only then calls a helper 5.0.0 removed (`confirm_order`,
with or without `confirm`): the call raises `AttributeError` for an order that is live
on the venue, and a retry places it twice. This release requires `<6`, so the next
major SDK cannot slip in under it the same way.

Unchanged: orders and cancels over the trade WebSocket by default (0.14.0), the REST
fallback and `order_transport`, batch placement, every read and the Classic and UTA
account modes.

Release qualification on 2026-12-21 passed the read suites (45 passed, 18 excluded) and
market consistency (3219 pass, 90 deferred) with tribulnation-sdk 5.0.0 against pinned
Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account `kucoin`, `private` mode);
only read-only suites ran, and no order was placed. The package's offline tests pass
against SDK 5.0.0.
