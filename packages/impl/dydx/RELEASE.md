# tribulnation-dydx 0.25.2

Requires the same as 0.25.1.

Fixed:

1. **`perp_collateral()`, `available_notional()` and `leverage()` no longer wait forever for the
   chain.** They read the subaccount's leverage settings over gRPC without a time limit, so an
   endpoint that stopped answering hung them, and every later read on the same connection. Now
   they raise `NetworkError` after 10 s, and the next read opens a new connection.

# tribulnation-dydx 0.25.1

Requires SDK >=5.0.0,<6, typed-dydx >=3.8.0, typed-core >=0.11.0, google-cloud-bigquery
~=3.41.0, asyncer, sqlalchemy >=2.0 and sqltypes (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

Fixed:

1. **`perp_collateral().free_collateral` and `available_notional()` count the margin the chain
   asks for.** They took the indexer's `freeCollateral`, which margins every position at its
   market's base fraction. The chain uses a larger one where you lowered your own leverage
   (`set_leverage()`) or where open interest is above the market's lower cap. With such a
   position both figures were too high, and an order sized by them could be refused. Without
   one they are as before. `initial_margin` changes with them, and `free_collateral` is 0
   when the equity is below it.
2. **`perp_collateral()` uses current oracle prices and open interest.** It read them from the
   market list cached at the first call, so `maintenance_margin` and `leverage` drifted from
   the real ones in a long-running process.

Changed:

1. **The account reads honour `ttl`** ([ADR 0054](../../../dev-docs/adr/0054-caller-chosen-read-staleness.md)).
   They ignored it. With one, `perp_collateral()`, `available_notional()`, `leverage()` and
   `perp_position()` of every market share one request each for the subaccount, the market list,
   the leverage settings and the positions. Without one, every call asks afresh, as before.
   `set_leverage()` drops the shared leverage settings, but its transaction still has to reach a
   block: a read with a `ttl` before that can keep the old setting for the `ttl`. Read without
   one to see the change.

`perp_collateral()` now also requests the market list and, from the chain, the leverage
settings, so it needs the chain endpoint as `leverage()` does. The three requests run at the same
time. If you poll many markets, pass a `ttl`.

---

# tribulnation-dydx 0.25.0

Requires SDK >=5.0.0,<6 (was >=4.6.0) and typed-dydx >=3.8.0, typed-core >=0.11.0,
google-cloud-bigquery ~=3.41.0, asyncer, sqlalchemy >=2.0 and sqltypes (unchanged).
A minor release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)): placing,
cancelling and every read of a listed market work as in 0.24.0. The API around
`confirm` shrinks, confirmation polls on the SDK's shared schedule and logs every
failed read, and an unknown market raises `ValueError`.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0). The whole
   confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   as in 0.24.0. A short-term order is final once the Indexer reports it `FILLED` or
   has indexed a block past its `good_til_block`; a stateful one once the Indexer
   reports it `FILLED` or `CANCELED`. The reads follow the SDK's one schedule for every
   venue: the first after 100 ms, the wait doubling up to 1 s, and each read given at
   least 1 s, so a call can end up to about 1 s past `confirm` (0.24.0: first read
   after 250 ms, the wait doubling up to 500 ms, each read given at least 500 ms). As
   in 0.24.0, pass a short `short_term_gtb` (e.g. 3) or a longer `confirm` for
   `MARKET`.
2. **Every failed confirmation read is logged and retried until the deadline.** Each
   one is logged at WARNING with its traceback (0.24.0 logged only a read that failed
   at the deadline, without a traceback); nothing raises, so `place_order` still
   returns the placement response. `filled_qty` is `None` only if no read finds the
   order final in time.
3. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`, `placement_final`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.
4. **An unknown market raises `ValueError`** (#494). In 0.24.0 `Exchange.market`, and
   with it the venue's `market`/`perp_market` resolvers and the venue shortcuts that
   resolve a market ID, raised a bare `KeyError` for a market dYdX does not list, while
   `leverage()` and `set_leverage()` raised `ApiError` (from `cached_market()`). Both
   paths now raise `ValueError('Market not found: ...')`. Code that caught `KeyError`
   or `ApiError` for this case catches `ValueError`.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[dydx]"`; never upgrade the SDK alone. No earlier
tribulnation-dydx release sets an upper bound on `tribulnation-sdk` (0.24.0 requires
`>=4.6.0`), so pip lets SDK 5.0.0 in next to them. In 0.23.0 and 0.24.0 `place_order`
sends the order and only then calls `confirm_order`, which 5.0.0 removed: the call
raises `AttributeError` for an order that is live on the venue, and a retry places it
twice. This release requires `<6`, so the next major SDK cannot slip in under it the
same way.

Unchanged: `MARKET` as a short-term IOC with protective rounding (0.24.0), `LIMIT` and
`POST_ONLY` with their `flags`/`tif` settings, cancels, every read of a listed market
and the address and signed account modes.

Release qualification on 2026-12-21 passed the read suites (29 passed, 3 excluded) and
market consistency (210 pass) with tribulnation-sdk 5.0.0 against pinned Catalogue
`ae579e546653a998abe87996be09e12ad06f5cf3` (account `dydx`, `address` mode); only
read-only suites ran, and no order was placed. The package's offline tests pass against
SDK 5.0.0 (248 passed).
