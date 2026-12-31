# tribulnation-bybit 0.13.0

Requires SDK >=5.0.0,<6 and typed-bybit >=0.4.0 (was >=0.3.5).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)), and books
have a time.

Changed:

1. **`depth_stream(levels=1)` reads `orderbook.1`**, on spot and linear perpetuals, instead of
   the first level of the 50-level feed. Consumers of one symbol share it, beside the 50-level
   one. On a quiet market Bybit repeats the same book after 3 to 6 seconds. Every other `levels`
   is as before, so `levels=2` still reads the 50-level feed.
2. **Books have a time.** `Book.time` was `None`. From REST `depth`, and from `depth_stream` at
   `levels=1`, it is when Bybit made the snapshot (`ts`), so it keeps advancing on a quiet
   market. From `depth_stream` at any other `levels` it is when the matching engine made the
   last change (`cts`), so on a quiet market it can be old.
