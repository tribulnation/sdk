# tribulnation-lighter 0.19.0

Requires SDK >=5.0.0,<6 and typed-lighter >=0.4.1 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads the `'bbo'` source** (the `ticker` channel) when `settings`
   name no `depth_source`. `{'lighter': {'depth_source': 'order_book'}}` brings the full book's
   channel back. Every other `levels` is as before.

With `overflow='fail'`, `levels=1` delivers more books than before. The default keeps only the
newest one.
