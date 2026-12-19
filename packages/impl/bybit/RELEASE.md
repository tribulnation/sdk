# tribulnation-bybit 0.11.0

Requires SDK >=4.6.0 (was >=4.1.0) and typed-bybit >=0.3.5 (unchanged).

Changed:

1. **`MARKET` orders honour `price`**, on spot and linear perpetuals. They are sent as
   `Limit` orders with `timeInForce=IOC` at `price`, rounded to the symbol's tick on the
   protective side (buys down, sells up), so they never rest and never fill worse than
   `price`. They used to go out as Bybit `Market` orders that ignored `price`.
   - **Fills:** a tight `price` can now fill partly or not at all, where it used to fill
     in full.
   - **Price band:** Bybit refuses a limit price outside its band around the last or
     mark price (`/v5/market/price-limit`). A protective price that far from the touch
     raises the venue's `ApiError` and places nothing; it is never clamped.
   - **Spot buys:** `qty` is now base units. A spot `MARKET` buy used to send no
     `marketUnit`, so Bybit read `qty` as quote value.
   - The first `MARKET` order on a client reads the instrument catalogue once, for the
     tick size.

Added:

1. **`place_order(confirm=timedelta)`** on spot and linear perpetuals. Bybit's reply only
   acknowledges the order, so it is confirmed by polling `query_order` (first after
   100 ms, then at most every second) until the order is final; `filled_qty` is `None`
   on timeout.
2. **`query_order` reads finished orders**: `/v5/order/realtime` by `orderId`, then
   `/v5/order/history`. It used to scan open orders only. An order counts as active
   until Bybit reports a final status (`Filled`, `Cancelled`, `PartiallyFilledCanceled`,
   `Rejected`, `Deactivated`).

Every other method is unchanged.

Release qualification on 2026-12-19 passed the read suites and market consistency
(account `bybit`). Committed evidence under `release-evidence/bybit/` matches pinned
Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification
passes. The protected `MARKET` path and confirmation are unit-tested against a fake
typed client (`test_confirm.py`); no order was placed for this release.
