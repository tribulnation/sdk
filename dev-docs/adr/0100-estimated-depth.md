# ADR 0100: Estimated depth combines a market's feeds in a type of its own

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented for every venue that streams observed depth
   and in the gateway, not release-verified
2. Date: 2026-12-30

## Context

`depth_stream` gives what one feed showed. For "what would this size cost now", one feed is
often not enough: the fast ones are shallow and the deep ones slow. On 2026-12-30
Hyperliquid pushed its 20 levels every 8 to 18 s, 5 levels every 0.5 s, and the best bid and
ask on change.

An older feed's levels can be kept at their prices, or moved by the difference between its best
price and the fresh one. Both were compared, with the rule chosen here, on one minute of every
feed of eight venues, two busy and three quiet perpetuals each. At each push of the deepest feed,
the price of a size was estimated from the messages before it, and compared with that push. Mean
absolute error in basis points, averaged per market first:

| Venue, size | Always moved | Never moved | Moved if over 1 s behind, or mostly passed |
|---|---|---|---|
| KuCoin, $1,000 | 2.31 | 0.18 | 0.18 |
| Lighter, $1,000 | 0.25 | 0.21 | 0.19 |
| Bybit, $50,000 | 2.12 | 0.32 | 0.32 |
| Aster, $1,000 | 0.62 | 0.60 | 0.60 |
| Gate, $1,000 | 2.75 | 2.78 | 2.80 |
| OKX, $1,000 | 0.58 | 0.68 | 0.69 |
| Binance, $1,000 | 0.33 | 0.18 | 0.34 |
| Binance, $5,000 | 0.25 | 0.36 | 0.26 |
| Hyperliquid, $1,000 | 0.31 | 0.24 | 0.29 |
| Hyperliquid, $10,000 | 0.83 | 1.18 | 0.88 |

Hyperliquid's rows are only 18 cases; the others are over 700. A row covers the markets with
enough cases, 3 to 5 per venue. It is one short sample.

## Decision

1. **Its own type.** `Market.estimated_depth_stream()` yields `Depth`, never a `Book`, so an
   estimate cannot pass for an observed book. `Depth` is immutable: `bids`, `asks`,
   `buy_quote`, `sell_quote` and `scaled` (as `Book.scaled`). It includes no fees.
2. **The freshest feed gives the best levels** of both sides, as observed. An older feed counts
   only if it is deeper than every newer one, for what lies beyond the last level held. Both
   sides start from one message, so combining feeds cannot cross them. A side the freshest
   feed shows empty stays empty.
3. **An older feed is moved to meet the fresh best price only if it is over a second behind, or
   the best price has passed most of its levels.** A recent book's prices still stand. An old
   one's have usually moved along, and a mostly passed one would leave too few levels.
4. **One set of levels.** The two quotes walk `bids` and `asks`, so they always agree with
   them. A size the levels do not hold in full has no quote (`None`).
5. **Each level keeps the venue's price** (`observed_price`), so a reader can recognise its own
   order after the level was moved.
6. **Order.** A message older than the last one of its feed is ignored. Feeds are ordered by
   exchange time, never by arrival: Binance's `bookTicker` can arrive seconds late while its
   depth feed is on time. If any feed sends no time, all are ordered by local arrival, since
   the two clocks do not compare.
7. **Age per size.** Each level has the time of its message, and a quote the oldest among the
   levels it uses. So slow, deep feeds can be included without making small sizes look old.
8. **The feeds open together**, and the first push gives the first estimate. A feed still
   opening holds nothing back.
9. **Ending.** If a feed cannot open, ends or fails, so does the stream, with its error: going
   on without it would hide that a part of the depth is gone. A new stream starts empty.
10. **No parameters.** The venue declares its feeds in `ESTIMATE_FEEDS`, each as the
    `depth_stream` arguments that select it. By default they are `levels=1`, the best bid and
    ask ([ADR 0099](0099-one-level-streams-read-the-bbo-feed.md)), and the depth feed. An
    estimate is built when it is read, so a slow reader gets the newest and queues nothing.
11. **At most 100 levels per side** are read from a feed. Lighter's full books have up to
    thousands, and moving 2,000 per side takes 2.5 ms per estimate, on a feed pushing tens
    of times a second. 100 held $2 million per side at the median on the three markets
    measured.
12. **Indicative depth is not estimated.** gTrade, GMX and Extended's RFQ markets raise
    `NotImplementedError`: nobody's orders rest at those prices.
13. **The gateway combines** the feeds and sends each `Depth`, and the client only
    receives estimates.

## Consequences

1. The same recordings, against a REST book of each market every 4 s. A case counts only where
   the REST book holds the size. Share of the cases with a price, and mean absolute error in
   basis points, market moves during the REST request included:

   | Venue | $100 | $1,000 | $5,000 | $10,000 | $50,000 |
   |---|---|---|---|---|---|
   | Hyperliquid | 100%, 0.07 | 100%, 0.13 | 100%, 0.35 | 100%, 1.03 | 81%, 0.99 |
   | Aster | 100%, 0.43 | 100%, 1.12 | 77%, 2.62 | 75%, 0.25 | 100%, 0.38 |
   | Lighter | 100%, 0.16 | 100%, 0.19 | 100%, 0.18 | 100%, 0.18 | 100%, 0.19 |
   | Binance USD-M | 89%, 0.20 | 89%, 0.20 | 75%, 0.27 | 70%, 0.30 | 40%, 0.64 |
   | Bybit | 100%, 5.95 | 100%, 5.78 | 100%, 5.96 | 90%, 6.62 | 47%, 0.05 |
   | OKX | 100%, 0.42 | 100%, 0.53 | 100%, 0.61 | 100%, 0.66 | 100%, 0.85 |
   | KuCoin | 100%, 0.54 | 53%, 0.27 | 43%, 0.06 | 35%, 0.01 | 0% |
   | Gate | 100%, 0.61 | 100%, 0.96 | 100%, 1.94 | 100%, 1.31 | 100%, 0.63 |

   What is missing is beyond the feeds: Binance serves 20 levels and KuCoin 5. On Binance, two
   quiet contracts also pushed nothing for a while. One of Bybit's markets moved over 100 basis
   points in 5 s.
2. Where every feed pushes only on change, a quiet healthy market shows a growing age, and
   nothing tells it from a stalled feed. Longest age in one minute on each venue's quietest
   markets: 73 s on Lighter, 59 s on Bybit, 44 s on Aster spot, 28 s on Binance spot and 16 s
   on USD-M; 1.4 s on Aster perpetuals, whose books repeat. The age is reported as it is, and
   a reader sets its limit per venue. Hiding it behind the time of the last connection check
   would also hide a stalled feed.
3. A moved level need not be on the tick size, nor hold any order.
4. Binance's streams are not shared between subscribers, and one connection refuses a second
   subscription to a feed. So an estimate and a `depth_stream` of the same market can fail on
   one SDK object, as two `depth_stream`s already do.
5. Two feeds of one venue may share a connection, and a burst on one then delays both. The age
   shows it; choosing by exchange time cannot repair it.
6. Sizes can arrive late. When Hyperliquid's 5-level feed pushed, its best price was the one of
   the best bid and ask feed in 95% of the cases, but in 14% of all with another quantity. A
   level's quantity may therefore still include an order that has just been cancelled or
   filled, the reader's own included. The SDK does not track orders here.

## Alternatives considered

1. **Always moving, or never moving, the older levels.** See the comparison above: the first is
   many times worse where the feeds are close together (KuCoin), the second where the deep one
   is slow (Hyperliquid from $5,000 up).
2. **One age for the whole estimate.** It forced a choice between a slow deep feed and a low age:
   without Hyperliquid's 20 levels, 38% of the $5,000 cases and 51% of the $10,000 ones had no price.
3. **A `Book` with a flag.** Code written for observed books would take it without noticing.
