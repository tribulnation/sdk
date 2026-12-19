# tribulnation-extended 0.6.0

Requires SDK >=4.6.0 (was >=4.2.0) and typed-extended >=0.2.2 (unchanged). A minor
release: `place_order` can wait for the order's outcome. Orders placed without
`confirm` behave as in 0.5.2.

Added:

1. **`place_order(..., confirm=timedelta)`** (#500, ADR 0076). Extended accepts orders
   asynchronously and the acceptance carries no execution, so with `confirm` the order
   is polled with `query_order` (open or closed, by id) until it is `FILLED`,
   `CANCELLED`, `REJECTED` or `EXPIRED`, and `OrderResponse.filled_qty` is its total
   fill. An order the matching engine refuses after acceptance, or an IOC that matched
   nothing, confirms with `filled_qty` `0` rather than raising `OrderRejected`; coded
   refusals still raise `OrderRejected`. At the timeout `filled_qty` is `None`.
2. On RFQ markets a `MARKET` order walks the quotes (11 steps of 100 ms) and is final
   only about 1.1 s after acceptance: allow `confirm` at least 1.5 s there.

Unchanged: `MARKET` is still the venue's IOC market order bounded by `price`, so it
never rests (ADR 0081). The SDK floor rises to 4.6.0 for `Market.confirm_order` (#501).

Confirmation is tested offline only; no order was placed for this release. Release
qualification on 2026-12-19 (read-only, mainnet, account mode `private`): surfaces 29
passed, 0 failed, 3 declared exclusions; market consistency 641 pass, 4 deferred, 3
recorded limitations (ADR 0048 RFQ indicative tickers). Committed evidence under
`release-evidence/extended/` matches pinned Catalogue
`ae579e546653a998abe87996be09e12ad06f5cf3`; `sdk-dev results release extended` is
`verified`.

# tribulnation-extended 0.5.2

Requires SDK >=4.2.0 (unchanged) and typed-extended >=0.2.2 (was >=0.2.0).

Fixed:

1. Market reads no longer fail on the market status `REDUCE_ONLY_OI`. Extended reports it for a market whose open interest is above its `openInterestLimit`, where only reduce-only orders are accepted (SKHY-USD on 2026-11-28). typed-extended 0.2.2 accepts the status.
2. `markets()` lists `REDUCE_ONLY_OI` markets, like `REDUCE_ONLY`; `rules().api` is false for them (#415).

Release qualification on 2026-11-28 with typed-extended 0.2.2 (read-only, mainnet, account mode `private`): surfaces 29 passed, 0 failed, 3 declared exclusions; market consistency 582 pass, 1 deferred, 3 recorded limitations (ADR 0048 RFQ indicative tickers). Committed evidence under `release-evidence/extended/` matches pinned Catalogue `e3ad9fbd6cd49fb84855c3d3fccbe9f1936a13f1`; `sdk-dev results release extended` is `verified`.
