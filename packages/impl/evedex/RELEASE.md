# tribulnation-evedex 0.1.2

Requires SDK >=4.1.0 and typed-evedex >=0.1.0 (unchanged).

Changed:

1. `replace_order` amends a resting `LIMIT` order in place with the venue's
   `replace_limit` (`PUT /api/order/{id}/limit`) (#423): one request per requote
   instead of a cancel and a place, and the order keeps its id. It looks nothing up
   first, so the replacement must be on the order's side and the order must have filled
   nothing. An order that is no longer open (filled or cancelled) raises `OrderNotFound`
   and nothing is placed; a refused amend raises the venue's error with no fallback,
   the order possibly still resting at its old terms. A `MARKET` replacement or a new
   `client_order_id` still cancels, then places.
2. `replace_orders` amends up to 50 orders per `replace_limit_batch` request, with one
   result per entry.

Every other method is unchanged.

Release qualification on 2026-12-01 passed the read suites and market consistency on a
public account only, by policy ([ADR 0072](../../../dev-docs/adr/0072-public-only-release-qualification.md)):
account reads, orders and Report are NOT verified by release evidence. The amend is
unit-tested (`test_replace.py`); on the EVEDEX demo (2026-12-01), amending a cancelled
and a fully filled order raised `OrderNotFound` and placed nothing.
Committed evidence under `release-evidence/evedex/` matches pinned Catalogue
`e3ad9fbd6cd49fb84855c3d3fccbe9f1936a13f1`; offline release verification passes.
