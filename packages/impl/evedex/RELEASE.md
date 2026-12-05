# Unreleased

Changed:

1. Every EVEDEX rate-limit refusal is `RateLimited`: an HTTP `429` (as before, now
   also from a client that raises it as a plain `ApiError`) and a WebSocket command
   refused with Centrifugo code `111` (too many requests), which was a plain
   `ApiError`. Placements, amends, cancels, lookups, reads and stream subscriptions all
   go through the same translation (`core.translate`). A rate-limited placement is
   never `OrderRejected` and a rate-limited cancel never `OrderNotFound`; the order
   methods' docstrings now list `RateLimited`. Unit-tested (`test_rate_limits.py`);
   not observed against the venue.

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
