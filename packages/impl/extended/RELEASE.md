# tribulnation-extended 0.8.0

Requires tribulnation-sdk >=5.0.0,<6 and typed-extended >=0.2.2 (both unchanged). A minor
release that corrects RFQ markets, which are most of Extended's markets, and `rules().api`
(#546). No method or parameter is added or removed, but the first three changes below alter
what existing calls return.

Changed:

1. **`depth()` and `depth_stream()` on RFQ markets return the venue's indicative book**
   ([ADR 0084](../../../dev-docs/adr/0084-extended-rfq-indicative-depth.md)). Up to 0.7.0
   they read the `orderbooks/rfq` stream, which holds users' orders waiting for a maker and
   never the market makers' prices, so it could be several percent away from the market: on
   one market it showed 281.45 / 302.74 while the indicative book was 291.37 / 291.38.
   RFQ books now come from the same REST book and `orderbooks` stream as every other
   market, and match the tickers' bid and ask. Two consequences:
   - The book is **not executable**. A `MARKET` order is offered to makers for about 1.1 s,
     from the indicative best price towards the order's own `price`, and may fill anywhere
     between the two: set `price` to the worst you accept.
   - `depth().time` is now `None` on RFQ markets, as it already was on the others.
2. **RFQ `MARKET` fills have `client_order_id=None`**, in trade history and in the fills
   stream. The venue puts its own order id in that field, and earlier releases passed it on
   as if it were your client id. Match these fills by `order_id`, which
   `place_order` returns. Fills on order-book markets keep their client id.
3. **`rules().api` is false outside a market's trading hours**, when the venue refuses
   orders; it used to be true for every `ACTIVE` market. Rules are cached, so pass
   `refetch=True` to follow a market that closes or reopens.
4. **Allow `confirm` at least 3 s** (the docs said 1.5 s, for RFQ markets). On mainnet,
   confirmed orders took 0.9 to 2.3 s on order-book markets and 1.5 to 2.9 s on RFQ ones,
   sending included. This is guidance: how `confirm` works is unchanged, and a shorter one
   more often returns `filled_qty=None`.

Documentation:

1. On RFQ markets, use `MARKET` rather than a `LIMIT` with `time_in_force` `IOC`: that one
   only meets other users' waiting orders, not makers' quotes. The venue turns a resting
   RFQ `LIMIT` that crosses the indicative book into a `MARKET` order, so what does not fill
   is cancelled.
2. Order placement and cancellation, `MARKET` on order-book and RFQ markets, `confirm`,
   fees, trade history and the fills stream are now verified on mainnet. Not observed on a
   live venue: a resting RFQ `LIMIT` filling, an IOC `LIMIT` on an RFQ market, and an order
   refused outside trading hours.
3. The README now says that `funding_payments` works, positive when received, and that
   `Report` history covers funding payments (#545). Both already worked in 0.7.0.

Release qualification on 2026-12-23 passed the read suites (29 passed, 3 excluded) and
market consistency (644 pass, 4 deferred, no limitations) with tribulnation-sdk 5.0.0 and
typed-extended 0.3.0 against pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`
(account `extended`, `private` mode). The three RFQ markets whose tickers did not match
`depth` in the 0.7.0 evidence now match it. Only read-only suites ran, and no order was
placed during qualification.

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
