# tribulnation-sdk 5.4.0

Added:

1. **`market.estimated_depth_stream()`** combines a market's order book feeds into a `Depth`:
   what a size would cost now, and how old the levels behind that price are
   ([Streaming](../../docs/market/streaming.md#estimating-what-a-size-costs-now)). Through a
   gateway, upgrade the gateway first: one of SDK 5.3 or earlier ignores the request, and
   the stream stays silent without an error.

Changed:

1. **Python 3.11 or newer is required** (was 3.10), here and in the next release of every
   venue package. On 3.10 the gateway did not work: requests with venue settings, and
   replies such as the one to a placed order, failed with `Unsupported wire type
   typing_extensions.Any`. There, pip keeps installing the last releases that allow 3.10.
2. **SDK errors without subclasses are `@final`**: `NetworkError`, `ValidationError`,
   `LogicError`, `LeverageNotSet`, `NotSupported`, `MissingData`, `BadRequest`,
   `AuthError`, `RateLimited`, `OrderNotFound` and `OpenInterestCapped`. A type checker
   reports a class that extends one; nothing changes at runtime, and every `except` works
   as before.

2. **`depth_stream(levels=1)` means the venue's fastest best bid/offer feed**, if it has a
   suitable one, unless `settings` choose a feed ([ADR 0099](../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).
   Only the documentation changes here. These versions do it: Aster 0.22.0, Binance 0.12.0,
   BingX 0.3.0, Bitget 0.21.0, Bybit 0.13.0, Deribit 0.9.0, Extended 0.9.0, Gate 0.3.0, GRVT 0.8.0,
   Hyperliquid 0.26.0, Kraken 0.14.0, KuCoin 0.16.0, Lighter 0.19.0, MEXC 3.3.0, Nado 0.6.0,
   OKX 0.3.0, Ondo Perps 0.2.0 and Pacifica 0.2.0.

3. **On Bitget, Bybit and Gate, more `levels` read a deeper, slower feed**
   ([ADR 0101](../../dev-docs/adr/0101-levels-choose-the-depth-feed.md)), from the same versions.
   On Bybit, `levels` above 50 now gives up to 200, every 100 ms instead of 20 ms.

This release works with the venue packages you have; upgrade those above to get
item 2 of Changed, and for `estimated_depth_stream` to combine their feeds. Upgrade gTrade to
0.1.1 and Extended to 0.9.0 before using estimates: older ones give them from indicative depth
instead of raising `NotImplementedError`.
