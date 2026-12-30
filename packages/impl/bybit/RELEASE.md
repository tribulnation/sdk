# tribulnation-bybit 0.13.0

Requires SDK >=5.0.0,<6 and typed-bybit >=0.3.5 (unchanged).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads `orderbook.1`**, on spot and linear perpetuals, instead of
   the first level of the 50-level feed. Consumers of one symbol share it, beside the 50-level
   one. On a quiet market Bybit repeats the same book every 3 seconds. Every other `levels` is
   as before, so `levels=2` still reads the 50-level feed.

Bybit books still have no time (`Book.time` is `None`): the typed client doesn't pass it on.
