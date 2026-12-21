# tribulnation-kraken 0.13.0

Requires SDK >=5.0.0,<6 (was >=4.7.0) and typed-kraken >=0.6.3 (unchanged).

A minor release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)): placing,
cancelling and every read work as in 0.12.0; confirmation polls on the SDK's shared
schedule, with a slower first read and longer waits, logs every failed read, and the
API around `confirm` shrinks.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0). The whole
   confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   or `None` if it is not final in time, as in 0.12.0. On perpetuals an immediate
   (`ioc`) order is final at its `sendorder` reply, which comes after matching with the
   rest cancelled; a resting `lmt` is polled with `query_order` even when it filled in
   part on arrival. Spot orders are polled with `query_order`. A perpetual
   `place_orders` batch confirms each placed order concurrently.
2. **Confirmation polls on the SDK's shared schedule.** Polling goes through
   `tribulnation.sdk.util.wait_final`, the same for every venue: the first read is
   after 100 ms, the wait doubling up to 1 s, and each read is given at least 1 s, so
   a call can end up to about 1 s past `confirm`. 0.12.0 used the SDK 4.x defaults,
   which this package did not override: first read after 50 ms, the wait doubling up
   to 500 ms, each read given at least 500 ms.
3. **Every failed confirmation read is logged and retried until the deadline.** Each
   failure is logged at `WARNING` with its traceback; 0.12.0 retried silently and
   logged only a read that failed at the deadline, without a traceback. Nothing
   raises: the call still returns its placement response, with `filled_qty` `None`
   only if no read finds the order final in time.
4. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`, `placement_final`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[kraken]"`; never upgrade the SDK alone.
Releases before 0.13.0 set no upper bound on `tribulnation-sdk`, so pip lets SDK 5.0.0
in next to them. In 0.10.0 to 0.12.0, `place_order` (and the perpetual `place_orders`)
sends the order and only then calls `confirm_order` (`confirm_orders`), a helper 5.0.0
removed, whether or not `confirm` is given: the call raises `AttributeError` for an
order that is live on the venue, and a retry places it twice. This release requires
`<6`, so the next major SDK cannot slip in under it the same way.

Unchanged: the cancel-and-place `replace_order` for immediate replacements (0.12.0),
`cancel_all_after`, `LIMIT`, `POST_ONLY`, `MARKET`, cancels and every read.

Release qualification on 2026-12-21 passed the read suites (41 passed, 22 excluded) and
market consistency (3083 pass, 86 deferred) with tribulnation-sdk 5.0.0 against pinned
Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account `kraken`, `private` mode);
only read-only suites ran, and no order was placed. The package's offline tests pass
against SDK 5.0.0.
