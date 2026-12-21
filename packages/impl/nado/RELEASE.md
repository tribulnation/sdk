# tribulnation-nado 0.5.0

Requires SDK >=5.0.0,<6 (was >=4.6.0) and typed-nado >=0.1.0, typed-core >=0.14
(unchanged). A minor release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)):
placing, cancelling and every read work as in 0.4.0, and `confirm` keeps 0.4.0's
finality rules; the API around `confirm` shrinks, and confirmation now polls on the
SDK's shared schedule and logs every failed read.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0). The whole
   confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   as in 0.4.0. Nado replies with the order's digest alone, so the order is read until
   the archive proves it final: an `ioc` or `fok` order is final once archived, a
   resting one once archived fully filled, and one cancelled unfilled is never
   archived, so its `confirm` returns `None`.
2. **Confirmation uses the SDK's one poll schedule.** Reads go through
   `tribulnation.sdk.util.wait_final`, as on every venue: the first read is after
   100 ms, the wait doubles up to 1 s, and each read is given at least 1 s, so a call
   can end up to about 1 s past `confirm`. 0.4.0 read first after 200 ms, with the same
   1 s cap on the wait and the same 1 s minimum per read. Every failed confirmation
   read is now logged as a WARNING with its traceback and retried until the deadline;
   0.4.0 logged only a read that failed at the deadline, without a traceback. Nothing
   raises, so the call still returns its placement response; `filled_qty` is `None`
   only if no read finds the order final in time.
3. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`, `placement_final`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[nado]"`; never upgrade the SDK alone. No earlier
release sets an upper bound on `tribulnation-sdk` (0.1.0 requires `>=4.1.0`, 0.2.0 and
0.2.1 `>=4.2.0`, 0.3.0 and 0.4.0 `>=4.6.0`), so pip lets SDK 5.0.0 in next to any of
them. 0.4.0's `place_order` sends the order and only then calls `confirm_order`, which
5.0.0 removed, whatever `confirm` is: the call raises `AttributeError` for an order
that is live on the venue, and a retry places it twice. 0.3.0 does not import under
5.0.0 (`ImportError` on `check_confirm`). 0.1.0 to 0.2.1 have no `confirm` parameter,
so a call that passes one raises `TypeError` before anything is sent. This release
requires `<6`, so the next major SDK cannot slip in under it the same way.

Unchanged: the protective `MARKET` rounding (0.4.0), every read, cancels, the
`time_in_force`, `reduce_only` and `spot_leverage` settings and the public, address and
signed account modes.

Release qualification on 2026-12-21 passed the read suites (43 passed, 18 excluded) and
market consistency (199 pass, 1 excluded) with tribulnation-sdk 5.0.0 against pinned
Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account `nado`, `address` mode);
only read-only suites ran, and no order was placed. The package's offline tests pass
against SDK 5.0.0.
