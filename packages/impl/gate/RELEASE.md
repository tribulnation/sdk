# tribulnation-gate 0.3.0

Requires SDK >=5.0.0,<6 and typed-gate >=0.2.0 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads `book_ticker`**, on pairs and perpetuals, instead of the
   first level of the 400-level book. It sends every change of the best bid or ask, where the
   book changes every 100 ms.
2. **`depth_stream` with `levels` from 2 to 50 reads the 50-level channel**, which changes every
   20 ms, instead of the first of 400 levels, every 100 ms. More levels, and none given, read the
   400 as before. An estimate (`estimated_depth_stream`) reads all three channels.

`book_ticker` sends nothing on subscribe, so on a quiet market the first `levels=1` book can take
minutes. The other two channels still send a book at once.

With `overflow='fail'`, `levels` up to 50 delivers more books than before. The default keeps only the
newest one.
