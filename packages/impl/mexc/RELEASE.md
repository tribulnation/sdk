# tribulnation-mexc 3.3.0

Requires SDK >=5.0.0,<6 and typed-mexc >=2.2.1 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: spot `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **Spot `depth_stream(levels=1)` reads `bookTicker.batch`** instead of the first level of
   the full book. Consumers of one market share it, beside the full book's stream. Every other
   `levels` is as before, so `levels=2` still reads the full book.
2. MEXC sends nothing on subscribe, only when the best bid or ask changes. On a quiet market
   the first book can wait for minutes: read `depth(levels=1)` first if you need a quote at
   once.

MEXC books still have no time (`Book.time` is `None`), and perpetuals still have no streams.
