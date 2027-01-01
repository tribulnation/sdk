# tribulnation-okx 0.3.0

Requires SDK >=5.1.0,<6 and typed-okx >=0.2.0 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads `bbo-tbt`**, on spot, swaps and X-Perps, instead of the first
   level of `books`. It sends the best bid and ask on subscribe, then at most every 10 ms when
   they change, where `books` changes every 100 ms. Its `Book.time` is when the matching engine
   made the book. Every other `levels` is as before, so `levels=2` still reads `books`.

With `overflow='fail'`, `levels=1` delivers more books than before. The default keeps only the
newest one.
