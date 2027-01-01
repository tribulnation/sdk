# tribulnation-grvt 0.8.0

Requires SDK >=5.0.0,<6, typed-grvt >=0.2.0 and typed-core >=0.13 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads the raw mini ticker** (`v1.mini.d` at rate 0), on
   perpetuals and spot, instead of the first level of the book's 50 ms deltas. GRVT sends the
   current quote on subscribe, then every change. Consumers of one market share it, beside the
   full book's stream. Every other `levels` is as before.
2. `Book.time` of those books is the `event_time` of the change itself, not of a 50 ms batch.
   The first book's is that of the last ticker event of any kind, which can be later than the
   last quote change.

Known limit: GRVT's docs allow an empty string for a side without orders. It was not seen live
(an empty side came as zeros, which is an empty list), but typed-grvt 0.2.1 rejects it, so the
`levels=1` stream would then fail.

With `overflow='fail'`, `levels=1` delivers more books than before. The default keeps only the
newest one.
