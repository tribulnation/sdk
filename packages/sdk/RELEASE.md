# tribulnation-sdk 5.4.0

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
   Only the documentation changes here. Binance 0.12.0, Bybit 0.13.0, Aster 0.22.0, Hyperliquid
   0.26.0 and Lighter 0.19.0 do it.

This release works with the venue packages you have; upgrade those five to get item 2.
