# tribulnation-hyperliquid 0.26.0

Requires SDK >=5.0.0,<6, typed-hyperliquid >=2.6.0, sqlalchemy >=2.0 and sqltypes >=0.1.11 (unchanged).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads the `'bbo'` source** when `settings` name no `depth_source`:
   it pushes on change, where `'l2'` pushes about every 18 seconds.
   `{'hyperliquid': {'depth_source': 'l2'}}` brings `'l2'` back. Every other `levels` is as
   before.

`'bbo'` sends nothing on subscribe. On a quiet market the first `levels=1` book waits for the next
change of the best bid or ask, where `'l2'` sent one at once.

With `overflow='fail'`, `levels=1` delivers more books than before. The default keeps only the
newest one.
