# ADR 0099: A one-level depth stream reads the venue's best bid/offer feed

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; amends [0071](0071-depth-levels-upper-bound.md) (`levels` only trims);
   implemented for Binance, Bybit, Aster, Hyperliquid and Lighter, not release-verified
2. Date: 2026-12-30

## Context

Many venues push the best bid and offer on a feed of its own, on every change, ahead of
their depth feed. `depth_stream` never used it unless the caller knew the venue's
`depth_source`, and Binance and Bybit had no way to ask for it. So `levels=1`, which says that
only the top of the book matters, got the slower feed trimmed to one level.

## Decision

1. With `levels=1` and no `depth_source` in `settings`, `depth_stream` reads the venue's
   fastest suitable best bid/offer feed.
2. An explicit `depth_source` always wins, also when it names the usual default.
3. `levels=None`, 0 and 2 or more read the feed they read before. REST `depth` is unchanged.
4. A feed is suitable when it gives price and size on both sides, in the book's units, for
   that market type, and is not slower, more often crossed or staler than the depth feed.
   Without one, the venue trims its depth feed, with no error and no warning.
5. `Book.time` on these feeds is the time of the change: the matching or transaction time
   where the venue sends several, `None` where it sends none. A feed that repeats the whole
   quote while nothing changes is a snapshot feed: its books have the time of the push.
6. A best bid/offer feed is a subscription of its own beside the depth feed, so consumers of
   both run side by side.
7. Venues without a `depth_source` don't get one for this: `levels=2` reads their depth feed.

## Alternatives considered

- A `depth_source='bbo'` on every venue: each caller would need to know which venues have one.
- A separate `bbo_stream` method: a second way to read the same `Book`, on every venue and
  through the gateway.

## Consequences

- `levels=1` streams push more often. The default `queue_size=1, overflow='latest'` keeps only
  the newest book; `overflow='fail'` needs a larger `queue_size` than before.
- Binance's USD-M `bookTicker` sends hundreds of messages a second on busy markets. On one
  connection with partial depth it showed 148 of 149 new quotes first, by 44 ms at the median.
- **Limit: on a host far from Binance, that `bookTicker` can fall behind.** Over long round
  trips (300 ms and more) BTCUSDT arrived 5 to 15 s late, more so as time went on, also on a
  connection of its own, while partial depth on another was about 0.1 s late. The client was
  idle, so the likely cause is the message rate over such a connection. It also delays
  partial depth when both share a connection. The feed choice doesn't detect this: callers
  compare `Book.time` with the clock, and `levels=2` reads partial depth. Closer hosts are
  not measured yet.
- Binance, Aster and Hyperliquid send no quote on subscribe, so on a quiet market the first
  `levels=1` book can take minutes. Binance's and Aster's depth feeds also wait for a change,
  though of any of their levels; Hyperliquid's `l2Book` sends a book at once and repeats it.
  Streams don't seed a first book from REST: it could be newer or older than the next push.
- A `levels=1` stream need not agree tick-for-tick with a deeper one of the same market.
- Aster's `'bbo'` books are now timed by `T` instead of `E`, also when chosen explicitly.
- Bybit's `orderbook.1` repeats an unchanged quote after 3 to 6 s, so its books are timed by the
  push (`ts`), and a quiet market doesn't look late. Its 50-level feed sends changes, so
  those books are timed by the matching engine (`cts`).
