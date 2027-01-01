# tribulnation-aster 0.22.0

Requires SDK >=5.0.0,<6 and typed-aster >=0.8.1 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads the `'bbo'` source** (`bookTicker`) when `settings` name no
   `depth_source`. `{'aster': {'depth_source': 'depth'}}` brings partial depth back. Every other
   `levels` still reads partial depth.
2. **Perpetuals' partial depth comes every 100 ms**, it was 250 ms: `depth_stream` by default and
   with `depth_source: 'depth'`.
3. **`'bbo'` books are timed by the transaction time `T`**, the time of the change, instead of
   the later event time `E`. Partial depth and REST keep `E`.

With `overflow='fail'`, `levels=1` delivers more books than before. The default keeps only the
newest one.
