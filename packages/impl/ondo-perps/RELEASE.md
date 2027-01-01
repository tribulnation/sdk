# tribulnation-ondo-perps 0.2.0

Requires SDK >=5.0.0,<6 and typed-ondo-perps >=0.1.0 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads the top-of-book channel** (`topOfBooksPerps`): it sends the
   current quote on subscribe and then every change of the best bid or ask, where the book channel
   sends every 250 ms. Every other `levels` is as before, so `levels=2` still reads the book
   channel.
2. **`Book.time` at `levels=1` is the time of the last change.** On a quiet market it is old, even
   in the first book: that means unchanged, not late. The book channel's time moves with every
   message.

With `overflow='fail'`, `levels=1` delivers more books than before. The default keeps only the
newest one.
