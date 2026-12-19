# tribulnation-coinbase 0.7.0

Requires SDK >=4.6.0 (was >=4.1.0: `place_order(..., confirm=timedelta)`,
[ADR 0076](../../../dev-docs/adr/0076-confirmed-order-placement.md)) and
typed-coinbase >=0.4.0, unchanged.

Changed:

1. **`MARKET` orders honour `price`** on `spot`. They are sent as a smart-order-routed
   limit IOC (`sor_limit_ioc`) at `price`, rounded to the product's price increment on
   the protective side (buys down, sells up), so they never rest and never fill worse
   than `price` ([ADR 0081](../../../dev-docs/adr/0081-market-orders-price-protected.md)).
   They used to go out as `market_market_ioc` orders that ignored `price`.
   - **Fills:** a tight `price` can now fill partly or not at all, where it used to fill
     in full. The unfilled rest is cancelled.
   - **Refusals:** an order Coinbase refuses at creation raises `ApiError` and places
     nothing; the price is never moved to make it acceptable.
   - Coinbase reads no order `settings`, so none can make a `MARKET` order rest.
   - The first order on a product reads its catalogue entry once, for the price
     increment.
2. Orders Coinbase reports as `CANCEL_QUEUED`, `EDIT_QUEUED` or `UNKNOWN_ORDER_STATUS`
   now count as active: a queued cancel or edit has not taken effect yet.

Added:

1. **`place_order(confirm=timedelta)`** on `spot`. Coinbase answers creation with the
   order id only, so the order is read back with `query_order` until it is no longer
   active; `filled_qty` is its total unsigned fill, or `None` on timeout. An IOC that
   Coinbase accepts but cannot match confirms `0`. `confirm=None`, the default,
   behaves as in 0.6.2.
2. **`query_order(id)`** on `spot` reads one order by id, finished ones too. It returns
   `None` when Coinbase has no such order or it belongs to another product.

Every other method is unchanged. The package now ships `py.typed` and lists its public
names in `__all__`, so type checkers read its annotations.

Release qualification on 2026-12-19 passed the read suites and market consistency
(account `coinbase`). Committed evidence under `release-evidence/coinbase/` matches
pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release
verification passes. The protected `MARKET` path and confirmation are unit-tested
against a fake typed client (`test_orders.py`); no order was placed for this release.
