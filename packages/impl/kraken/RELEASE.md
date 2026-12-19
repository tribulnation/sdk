# tribulnation-kraken 0.12.0

Requires SDK >=4.7.0 (unchanged) and typed-kraken >=0.6.3 (was >=0.6.1: Earn
strategies of lock type `timed`, which Kraken returns live, now pass response
validation, so the Earn instruments read no longer fails on them). A minor release:
an immediate `replace_order` no longer amends the resting order in place (#506).

Changed:

1. **An immediate `replace_order` cancels and places**, on Spot and perpetuals. A
   `MARKET` replacement, or a `LIMIT` sent with `time_in_force` `ioc`, now cancels `id`
   and places a fresh immediate-or-cancel order, so it never rests. It used to be amended
   in place (Spot `AmendOrder`, perpetual `editorder`), and an amend keeps the order's
   time in force, so the replacement was left resting at `price`.
   - The replacement has a new ID; `replace_order` returns it.
   - Perpetuals keep the ownership check on this path too: an ID of another market is
     not cancelled and raises `OrderNotFound`, and an order that no longer rests still
     raises `OrderNotFound` with nothing placed. On Spot, an order already gone is
     placed afresh, as before.

Why: `MARKET` is immediate and never rests
([ADR 0081](../../../dev-docs/adr/0081-market-orders-price-protected.md)); a replacement
must not turn it into a resting order.

Unchanged: every read, `place_order` and its `confirm=` (as in 0.11.0), cancels,
`cancel_all_after`, and a `LIMIT` or `POST_ONLY` replacement on the same side, still
amended in place. The cancel-and-place path is unit-tested against fake Kraken
clients; no replacement has been sent live with this release.

Release qualification on 2026-12-19 passed the read suites and market consistency
(account `kraken`, read-only keys). Committed evidence under `release-evidence/kraken/`
matches pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release
verification passes.
