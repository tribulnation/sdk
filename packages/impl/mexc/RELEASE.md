# tribulnation-mexc 3.1.0

Requires SDK >=4.6.0 (was >=4.1.0: `place_order(..., confirm=timedelta)`,
[ADR 0076](../../../dev-docs/adr/0076-confirmed-order-placement.md)) and typed-mexc
>=2.2.1, unchanged.

Changed:

1. **Spot `MARKET` orders honour `price`** (#502,
   [ADR 0081](../../../dev-docs/adr/0081-market-orders-price-protected.md)). They are
   sent as `IMMEDIATE_OR_CANCEL` limits at `price`, rounded to the symbol's tick on the
   protective side (buys down, sells up), so they never rest and never fill worse than
   `price`. They used to go out as MEXC `MARKET` orders that ignored `price`.
   - **Fills:** a tight `price` can now fill partly or not at all, where it used to fill
     in full.
   - **Price band:** MEXC's `PERCENT_PRICE_BY_SIDE` band applies to the price, about
     ±0.5% of MEXC's current price on BTCUSDT and ETHUSDT and wider on most other
     symbols; `rules()` gives it as `rel_min_price`/`rel_max_price`. A price outside it
     is expected to be refused, so nothing trades (inferred from `exchangeInfo`, not
     verified live). The SDK does not clamp it; keep a protective price within the band.
   - The tick comes from the market metadata the client already holds: no extra request.
2. **`query_order` returns `None` for an order MEXC does not know** (codes `-2011` and
   `-2013`), including just after placement. It used to raise `ApiError`.

Added:

1. **`place_order(confirm=timedelta)`** on spot markets. MEXC answers a placement before
   matching, so `filled_qty` is `None`; with `confirm`, `query_order` is polled until the
   order is done and its total fill is returned (`None` if not done in time). An IOC
   that matched nothing is expected to read as `CANCELED` with no fill and confirm `0`
   (not yet verified live); if MEXC answers not-found instead, `filled_qty` stays `None`.
2. The package ships `py.typed`, and its `__init__` modules list their public names in
   `__all__`, so pyright accepts imports of them (#441).

Unchanged: perpetuals do not trade on this adapter, and every read and the `LIMIT`
(GTC) and `POST_ONLY` (`LIMIT_MAKER`) order paths work as in 3.0.2.

Release qualification on 2026-12-19 passed the read suites and market consistency
(account `mexc`). Committed evidence under `release-evidence/mexc/` matches pinned
Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification
passes. The protected `MARKET` path and confirmation are unit-tested against a fake
typed client (`test_protected_market.py`); no order was placed for this release.
