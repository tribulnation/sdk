# tribulnation-sdk 5.4.0

Requires **Python 3.11 or newer** (was 3.10). The rest of your code keeps working, unless it
catches the gateway's old connection errors (Changed, 2). The venue packages you have work with
this release.

Added:

1. **`market.estimated_depth_stream()`** says what a size would cost now, and how old the levels
   behind that price are. It combines a market's fast, shallow feeds with its slow, deep ones into
   a `Depth`: `depth.buy_quote(qty=...)` and `sell_quote(qty=...)` give an average price without
   fees, with its `age`
   ([Streaming](../../docs/market/streaming.md#estimating-what-a-size-costs-now)). Markets whose
   depth is indicative raise `NotImplementedError`.
2. **Several gateways from one config file**, so that a busy venue does not delay the others: each
   `[gateway.<name>]` table is a process of its own for the accounts it lists. Start it with
   `tn gateway <name>`. The new `ProxySDK.load('sdk.toml')` picks the gateway by the account, and
   never tries another when one is down ([Gateway](../../docs/gateway.md#several-gateways)). A file
   with only `[gateway]` works as before.
3. **Order timings in the gateway's log**, off by default: once a minute, how much of each order
   request was the gateway's and how much the venue's
   ([Order timings](../../docs/gateway.md#order-timings)). `tn gateway -v` now turns them on too.
4. **GMX**: the `gmx` account and the `tribulnation-sdk[gmx]` extra. Perpetuals on Arbitrum. Orders
   have run on its testnet only.
5. **Phoenix**: the `phoenix` account and the `tribulnation-sdk[phoenix]` extra, perpetuals on
   Solana. `tribulnation-phoenix` is not published yet, and the extra does not install until it is.

Changed:

1. **Python 3.11 or newer is required**, here and in the next release of every venue package. On
   3.10 the gateway did not work: requests with venue settings, and replies such as the one to a
   placed order, failed with `Unsupported wire type typing_extensions.Any`. There, pip keeps
   installing the last releases that allow 3.10.
2. **A gateway that is down, or drops the connection, raises `NetworkError`** in `ProxySDK`. It
   was aiohttp's `ClientConnectionError`, or `GatewayError` when the connection closed during a
   request. The message says whether nothing was sent or the outcome is unknown. `GatewayError` is
   left for a gateway of another protocol version.
3. **`ProxySDK` has one timeout, a minute by default**, for connecting and for every request:
   `ProxySDK.at(url, timeout=...)`, or `None` to wait for ever.
   - Most requests, orders included, had none. One without a reply in time now raises
     `NetworkError`, and **an order may then be live**: check before sending another. An order's
     `confirm` is added on top, and an open stream is not timed.
   - `cancel_all_after` can take a minute to fail, not 30 seconds. Set a shorter timeout to know
     sooner.
   - A long history window that needs more than a minute now fails: raise the timeout.
4. **`depth_stream(levels=1)` means the venue's fastest best bid/offer feed**, if it has a suitable
   one, unless `settings` choose a feed
   ([ADR 0099](../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)). It comes with these
   versions, not with this one: Aster 0.22.0, Binance 0.12.0, BingX 0.3.0, Bitget 0.21.0, Bybit
   0.13.0, Deribit 0.9.0, Extended 0.9.0, Gate 0.3.0, GRVT 0.8.0, Hyperliquid 0.26.0, Kraken 0.14.0,
   KuCoin 0.16.0, Lighter 0.19.0, MEXC 3.3.0, Nado 0.6.0, OKX 0.3.0, Ondo Perps 0.2.0 and Pacifica
   0.2.0. **On a quiet market the first book can then take minutes**, where the feed sends nothing
   until the price changes, as on Bitget, Gate, Hyperliquid, KuCoin and MEXC. Read
   `depth(levels=1)` first if you need a quote at once, or use `levels=2`.
5. **On Bitget, Bybit, Gate and KuCoin, more `levels` can read a deeper feed**
   ([ADR 0101](../../dev-docs/adr/0101-levels-choose-the-depth-feed.md)), from the same versions. On
   Bybit, `levels` above 50 gives up to 200, every 100 ms instead of 20 ms.
6. **SDK errors without subclasses are `@final`**: `NetworkError`, `ValidationError`, `LogicError`,
   `LeverageNotSet`, `NotSupported`, `MissingData`, `BadRequest`, `AuthError`, `RateLimited`,
   `OrderNotFound` and `OpenInterestCapped`. A type checker reports a class that extends one;
   nothing changes at runtime, and every `except` works as before.

Fixed:

1. **A request that the gateway cannot read is answered with a `ValueError`.** It got no answer,
   so the client waited for ever.
2. **`MissingData` arrives as itself through a gateway**, with its `market_id` and `field`. It was
   a plain `Exception`.

Upgrading:

1. Upgrade a gateway before its clients. One of SDK 5.3 or earlier ignores a request it does not
   know: `estimated_depth_stream` stays silent, without an error.
2. Before using estimates, upgrade gTrade to 0.1.1 and Extended to 0.9.0: older ones give them from
   indicative depth instead of raising `NotImplementedError`. Elsewhere, the versions in item 4 of
   Changed are what makes estimates combine several feeds.
3. Upgrade Hyperliquid to 0.26.0 and dYdX to 0.25.1 if you act on `perp_collateral()` there. Older
   ones can understate Hyperliquid's liquidation risk, and overstate dYdX's free collateral where
   you lowered your own leverage.
