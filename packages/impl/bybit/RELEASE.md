# tribulnation-bybit 0.13.0

Requires SDK >=5.0.0,<6 and typed-bybit >=0.4.0 (was >=0.3.5).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)), and books
have a time.

Changed:

1. **`depth_stream(levels=1)` reads `orderbook.1`**, on spot and linear perpetuals, instead of
   the first level of the 50-level feed. Consumers of one symbol share it, beside the 50-level
   one. On a quiet market Bybit repeats the same book after 3 to 6 seconds. `levels` from 2
   to 50, and none given, still read the 50-level feed.
2. **`depth_stream` with `levels` above 50 reads `orderbook.200`**: up to 200 levels every 100 ms,
   where you got 50 every 20 ms. For the faster feed ask for 50. An estimate
   (`estimated_depth_stream`) reads all three.
3. **Books have a time.** `Book.time` was `None`. From REST `depth`, and from `depth_stream` at
   `levels=1`, it is when Bybit made the snapshot (`ts`), so it keeps advancing on a quiet
   market. From `depth_stream` at any other `levels` it is when the matching engine made the
   last change (`cts`), so on a quiet market it can be old.
