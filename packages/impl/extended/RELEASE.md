# tribulnation-extended 0.7.0

Requires SDK >=5.0.0,<6 (was >=4.6.0) and typed-extended >=0.2.2 (unchanged). A minor
release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)): placing,
cancelling and every read work as in 0.6.0, and `confirm` returns the same result; the
API around `confirm` shrinks, and confirmation polls on the SDK's shared schedule, with
different timing and logging.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0, #521, ADR
   0083). The whole confirmation API is `place_order(order, *, settings, confirm:
   timedelta | None = None)` and `confirm` on `place_orders`: with a `timedelta` the
   call waits up to that long for the order to be final and returns its total unsigned
   fill in `filled_qty`, or `None` if it is not final in time, as in 0.6.0. Extended
   accepts orders asynchronously, so `query_order` is polled until the order is
   `FILLED`, `CANCELLED`, `REJECTED` or `EXPIRED`; on RFQ markets allow `confirm` at
   least 1.5 s.
2. **Confirmation polls on the SDK's shared schedule** (`tribulnation.sdk.util.wait_final`):
   first read after 100 ms, the wait doubling up to 1 s, and each read given at least
   1 s, so a call can end up to about 1 s past `confirm` (0.6.0: first read after 50 ms,
   doubling up to 500 ms, each read given at least 500 ms). Every failed confirmation
   read is now logged (WARNING, with traceback) and retried until the deadline; 0.6.0
   logged only a read that failed at the deadline, without traceback. A failed read
   never raises: the call still returns the placement response, and `filled_qty` is
   `None` only if no read finds the order final in time.
3. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`, `placement_final`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[extended]"`; never upgrade the SDK alone. Releases
before 0.7.0 set no upper bound on tribulnation-sdk (0.6.0 requires `>=4.6.0`, 0.5.x
`>=4.2.0`), so pip lets SDK 5.0.0 in next to them. 0.6.0's `place_order` sends the order
and only then calls `confirm_order`, which 5.0.0 removed, with or without `confirm`:
every call raises `AttributeError` for an order that is live on the venue, and a retry
places it twice. 0.5.2 and earlier have no `confirm`; under SDK 5.0.0 their `place_order` still
works, but SDK 5.0.0's `place_orders` passes `confirm` to it, so every order of a
`place_orders` call fails with `TypeError` before anything is sent. This release
requires `<6`, so the next major SDK cannot slip in under it the same way.

Unchanged: `MARKET` as the venue's IOC market order bounded by `price`, `LIMIT`,
`POST_ONLY`, cancels and every read.

Release qualification on 2026-12-21 passed the read suites (29 passed, 3 excluded) and
market consistency (641 pass, 4 deferred, 3 limitations) with tribulnation-sdk 5.0.0
against pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account `extended`,
`private` mode); only read-only suites ran, and no order was placed. The package's
offline tests pass against SDK 5.0.0.

# tribulnation-extended 0.5.2

Requires SDK >=4.2.0 (unchanged) and typed-extended >=0.2.2 (was >=0.2.0).

Fixed:

1. Market reads no longer fail on the market status `REDUCE_ONLY_OI`. Extended reports it for a market whose open interest is above its `openInterestLimit`, where only reduce-only orders are accepted (SKHY-USD on 2026-11-28). typed-extended 0.2.2 accepts the status.
2. `markets()` lists `REDUCE_ONLY_OI` markets, like `REDUCE_ONLY`; `rules().api` is false for them (#415).

Release qualification on 2026-11-28 with typed-extended 0.2.2 (read-only, mainnet, account mode `private`): surfaces 29 passed, 0 failed, 3 declared exclusions; market consistency 582 pass, 1 deferred, 3 recorded limitations (ADR 0048 RFQ indicative tickers). Committed evidence under `release-evidence/extended/` matches pinned Catalogue `e3ad9fbd6cd49fb84855c3d3fccbe9f1936a13f1`; `sdk-dev results release extended` is `verified`.
