# tribulnation-deribit 0.9.0

Requires SDK >=5.0.0,<6 and typed-deribit >=0.3.0 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads the `quote` feed**, on spot and linear perpetuals, instead of
   the first level of the 20-level feed. It shows a new best bid or ask first, by about 65 ms on
   `BTC_USDC` and 100 ms on `BTC_USDC-PERPETUAL` (median, 2026-12-30). Both feeds send a book on
   subscribe. Every other `levels` is as before, so `levels=2` still reads the 20-level feed.
2. **Stream books have a time**: `Book.time` is Deribit's time of the last change, on both feeds.
   It was `None`. REST `depth` still has none.
3. `skipped(stream)` counts the books a depth stream dropped for a newer one. It was `None`.

With `overflow='fail'`, `levels=1` delivers more books than before. The default keeps only the
newest one.
