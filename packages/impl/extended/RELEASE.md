# tribulnation-extended 0.9.0

Requires tribulnation-sdk >=5.0.0,<6 and typed-extended >=0.2.2 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads the best bid and ask stream** (`orderbooks` with
   `depth=1`), sent up to every 10 ms, instead of the first level of the full book, whose
   deltas come every 100 ms. On RFQ markets it is the same indicative book, not executable.
   Every other `levels` is as before.
2. It opens a connection of its own, shared by the `levels=1` consumers of one market. Beside
   a deeper stream of that market that makes two.
3. Extended sends no quote on subscribe. On a quiet market the first book can wait: read
   `depth(levels=1)` first if you need a quote at once.

With `overflow='fail'`, `levels=1` delivers more books than before. The default keeps only the
newest one.
