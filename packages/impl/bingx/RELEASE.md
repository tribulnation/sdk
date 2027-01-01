# tribulnation-bingx 0.3.0

Requires SDK >=5.1.0,<6 and typed-bingx >=0.2.0 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` of perpetuals reads the best
bid/offer feed ([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` of a perpetual reads `bookTicker`** instead of the first level of
   the depth, which BingX sends every 500 ms. Consumers of one contract share it, beside the
   deeper streams. Its first book waits for the next quote, usually a second or two.
2. `Book.time` of those books is when the matching engine made the change. At other `levels`
   it is still when BingX made the message.

Unchanged: `BTC-USDT` and `ETH-USDT`, whose depth comes every 200 ms and more often than
`bookTicker`; demo trading, which never sends on that channel; spot, where both feeds arrive
together; and every other `levels`.
