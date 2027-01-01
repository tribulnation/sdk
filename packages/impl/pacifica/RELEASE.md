# tribulnation-pacifica 0.2.0

Requires SDK >=5.1.0,<6 and typed-pacifica >=0.1.0 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads the `bbo` channel**, on spot and perpetuals: it sends every
   change of the best bid or ask, where the book channel sends about every 250 ms. Every other
   `levels` is as before, so `levels=2` still reads the book channel.

`bbo` sends nothing on subscribe. On a quiet market the first `levels=1` book waits for the next
change, tens of seconds or more, where the book channel sends one at once. Read
`depth(levels=1)` first if you need a quote at once.

With `overflow='fail'`, `levels=1` delivers more books than before. The default keeps only the
newest one.
