# tribulnation-kucoin 0.16.0

Requires SDK >=5.0.0,<6, typed-kucoin >=0.8.0 and typed-core >=0.17.0 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads KuCoin's best bid/offer feeds** instead of the first of five
   levels: `level1` on spot, at most every 10 ms, and `tickerV2` on perpetuals, in real time.
   The deeper feed comes every 100 ms.
2. **`depth_stream` serves up to 50 levels**, it was 5, as often as before. `levels=5` gives five.
3. **Stream books have a time**: `Book.time` is KuCoin's time of the push, on every feed. It was
   `None`. REST `depth` books still have none.
4. **An order without an answer raises a plain `NetworkError`.** When KuCoin's trade
   WebSocket gives no reply to an order and the lookup by client order ID does not find
   it, `place_order` raised `Unacknowledged`, a subclass of `NetworkError`. It now raises
   `NetworkError` itself, with the same message, so `except NetworkError` works as before.
   `Unacknowledged` is now internal and no longer an SDK error: code that caught it catches
   `NetworkError`. Such an order is still looked up once and never sent twice, and it may still
   arrive after the error.

The best bid/offer feeds send nothing on subscribe, so on a quiet market the first `levels=1`
book can take minutes.

With `overflow='fail'`, `levels=1` delivers more books than before. The default keeps only the
newest one.
