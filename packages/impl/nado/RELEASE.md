# tribulnation-nado 0.6.0

Requires SDK >=5.0.0,<6, typed-nado >=0.1.0 and typed-core >=0.14 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads the `best_bid_offer` feed**, on spot and perpetuals: it pushes
   on every change of the best bid or offer, where the depth diffs are batched about every 50 ms.
   Every other `levels` is as before, so `levels=2` still reads the book kept from the diffs.

`best_bid_offer` sends nothing on subscribe. On a quiet market the first `levels=1` book waits for
the next change, which can take minutes, where the deeper stream starts with a snapshot. Read
`depth(levels=1)` first if you need a quote at once.

With `overflow='fail'`, `levels=1` delivers more books than before, and in bursts. The default
keeps only the newest one.
