# tribulnation-binance 0.12.0

Requires SDK >=5.0.0,<6 and typed-binance >=1.6.0 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads `bookTicker`**, on spot and USD-M perpetuals. It pushes on
   every change of the best bid or ask, where partial depth pushes every 100 ms (USD-M) or
   every second (spot). Every other `levels` reads partial depth as before, so `levels=2`
   brings it back.
2. **USD-M stream books have a time**: `Book.time` is the exchange's transaction time `T`, on
   both feeds. It was `None`. Spot sends no time on either feed, so it stays `None` there.
3. **Readers of one feed share its subscription**, per symbol, on spot and USD-M. Two
   `depth_stream`s of the same feed, or one beside an `estimated_depth_stream`, failed with
   `RuntimeError: Already subscribed to channel …`, also through a gateway. On SDK 5.0 and 5.1 a reader that arrives
   just as the last one leaves can still get that error; SDK 5.2.0 fixed it.
4. **`queue_size` and `overflow` are honoured.** Any value but the default used to buffer without
   limit. Now `overflow='fail'` ends a reader that falls more than `queue_size` books behind with
   `NetworkError`, and `'latest'` keeps its newest `queue_size` books.

`bookTicker` is a heavy feed on busy markets: hundreds of messages a second on BTCUSDT
perpetuals. On a host far from Binance (round trips of 300 ms and more) it can fall behind, by 5
to 15 seconds on BTCUSDT and more with time, and delay the other streams of the client, which
share the connection. Compare `Book.time` with your clock, and read `levels=2` if it lags:
partial depth sends ten messages a second.

With `overflow='fail'`, `levels=1` delivers many more books than before. The default keeps only
the newest one.
