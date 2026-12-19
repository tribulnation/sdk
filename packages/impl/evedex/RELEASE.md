# tribulnation-evedex 0.2.1

Requires typed-evedex >=0.3.1 (was >=0.1.0) and SDK >=4.6.0 (unchanged). A patch
release with no code change: it raises the typed-evedex floor past a bug that stopped
every EVEDEX market before it could quote.

Fixed:

1. **`rules()` no longer raises `KeyError: 'quantityIncrement'`.** typed-evedex 0.3.0
   and earlier validated the instrument list against every record shape at once, so
   when a single instrument (one with `trading: closeOrMarketMaker`) did not match the
   full shape, every row came back trimmed to the 12-key summary. The adapter's cached
   instruments then had no `quantityIncrement`, `minQuantity`, `minVolume` or
   `markPriceLimit`, and `rules()`, `place_order` and anything else that reads the
   instrument's tick, step or bounds failed. typed-evedex 0.3.1 validates the instrument
   list against the shape the request selects, so full records stay full.

Upgrade with `pip install -U tribulnation-evedex`; an environment that already has
typed-evedex 0.3.1 or later is not affected. Every method is unchanged.

# tribulnation-evedex 0.2.0

Requires SDK >=4.6.0 (was >=4.1.0) and typed-evedex >=0.1.0 (unchanged). A minor
release: `place_order` can confirm an order's final fill, and a sell's `filled_qty` is
now unsigned.

Added:

1. `place_order(..., confirm=timedelta)` (#448, ADR 0076): EVEDEX now confirms orders.
   With a `timedelta`, `place_order` (and `place_orders`, each order concurrently) waits up
   to that long for the order to be final and returns its total unsigned fill in
   `filled_qty`; still active at the timeout, `filled_qty` is `None`. A placement reply
   that already shows the order done (`FILLED`, `CANCELLED`, `EXPIRED`) answers at once,
   with no lookup. Any other reply (usually `NEW`) is confirmed by polling `query_order`,
   first after 200 ms (the venue knows an order only 0.1 to 0.2 s after accepting it),
   backing off to one lookup a second to spare the account's rate limit. A lookup answered
   `order_not_found_error` right after placement is waited out, not read as an answer.
   Meant for `IOC` limits and `MARKET` orders: a resting `GTC` order waits out the whole
   `confirm`. `confirm=None`, the default, behaves as in 0.1.4.
   `confirms_orders()` is true for EVEDEX markets.

Changed:

1. `filled_qty` is unsigned on every placement (#448), as on every other venue and as
   `OrderResponse.filled_qty` is documented: a sell whose placement reply already shows
   it done reported its fill negative (`-3.5`), now `3.5`. Code that read the sign of an
   EVEDEX `filled_qty` to tell a sell must use the order's side instead.

Every other method is unchanged.

Confirmation is unit-tested against a fake client only; no confirmed order has been
placed on the venue. The polling timings come from the EVEDEX demo observations of
2026-12-01 (see 0.1.3).

# tribulnation-evedex 0.1.4

Requires SDK >=4.1.0 and typed-evedex >=0.1.0 (unchanged). A patch release that changes
behaviour in two places.

Changed:

1. Every EVEDEX rate-limit refusal is `RateLimited` (#434): an HTTP `429` (as before, now
   also from a client that raises it as a plain `ApiError`) and a WebSocket command
   refused with Centrifugo code `111` (too many requests), which was a plain `ApiError`.
   Placements, amends, cancels, lookups, reads and stream subscriptions all go through
   the same translation (`core.translate`). A rate-limited placement is never
   `OrderRejected` and a rate-limited cancel never `OrderNotFound`, so its outcome is
   unknown to the caller. The order methods' docstrings list `RateLimited`.
   Unit-tested; not observed against the venue.
2. `set_leverage` also stores the value as the instrument's leverage target, shared by
   every market object of the account (#435, ADR 0075). Every later order on that
   instrument signs the target, with no positions read and never the 1x default; before,
   orders signed the last stored positions answer's leverage, or 1 without a record, so a
   position set to 5x came back at 1x after going flat or flipping. `leverage()` and
   `remaining_position_limit` report the position record's leverage, else the target,
   else 1. A target above the instrument's `maxLeverage`, or after an order refusal that
   names leverage, is dropped with a warning. The target lives in memory (in the gateway
   behind one), so set it again after a restart.

# tribulnation-evedex 0.1.3

Requires SDK >=4.1.0 and typed-evedex >=0.1.0 (unchanged).

Changed:

1. `place_order` takes `settings={'evedex': {'time_in_force': ...}}` (`'GTC'`, `'IOC'`,
   `'FOK'` or `'DAY'`) for a `LIMIT` order (#426). `IOC` makes EVEDEX usable by takers
   and hedgers that send price-bounded immediate-or-cancel limits. Set on `MARKET`
   (already an IOC limit) it raises `ValueError` before signing.
2. A placement reply that already shows the order done reports its fill in
   `filled_qty`; done with nothing filled raises `OrderRejected`.
3. `query_order` of an order this client placed less than a second ago asks again until
   the venue knows it: the venue answers `order_not_found_error` for 0.1 to 0.2 s after
   accepting an order, which read as "unknown" before.
4. `replace_order` and `replace_orders` with a time in force other than `GTC` cancel,
   then place: the in-place amend keeps the order's time in force.

The SDK `Settings` TypedDict names the `evedex` key from the next tribulnation-sdk
release; at runtime any SDK >=4.1.0 passes the setting through.

Every other method is unchanged.

The time in force is verified on the EVEDEX demo only (2026-12-01): an `IOC` limit
3% under the bid went `NEW`, then `CANCELLED` within 0.4 s, nothing resting; one a tick
above the best bid ended `CANCELLED`; a crossing one filled at the best ask, bounded by
its limit. Not verified: the cancel of a remainder beyond the levels inside the limit,
`FOK`, `DAY`, and any order on mainnet. The placement and lookup paths are unit-tested
(`test_time_in_force.py`).

Release qualification passed the read suites and market consistency on a public
account only, by policy ([ADR 0072](../../../dev-docs/adr/0072-public-only-release-qualification.md)):
account reads, orders and Report are NOT verified by release evidence.
