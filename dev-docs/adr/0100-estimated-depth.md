# ADR 0100: Estimated depth combines a market's feeds in a type of its own

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented for Hyperliquid, Aster, Lighter, Binance and Bybit and
   in the gateway, not release-verified
2. Date: 2026-12-30

## Context

`depth_stream` gives what one feed showed. For "what would this size cost now", one feed is
often not enough: the fast ones are shallow and the deep ones slow. On 2026-12-30
Hyperliquid pushed its 20 levels every 18 s, 5 levels every 0.5 s, and the best bid and ask
on change.

Two ways to combine them were compared on 12 Hyperliquid perpetuals, liquid and quiet, over
150 s. Each of 148 REST books was estimated from feed messages strictly older than it, by
exchange time:

1. **Splicing** keeps every level at its observed price, and takes from an older feed only
   what lies beyond the last fresh level.
2. **Shifting** first moves the older feed's levels so that its best price meets the fresh
   one.

Mean absolute error of the average fill price, in basis points, both sides together:

| Size | Fresh levels hold it: splice | shift | Needs the 20-level feed: that feed alone | splice | shift |
|---|---|---|---|---|---|
| $1,000 | 0.14 | 0.12 | 4.87 | 0.28 | 0.36 |
| $10,000 | 0.21 | 0.21 | 2.95 | 1.11 | 0.70 |
| $50,000 | 0.19 | 0.15 | 2.56 | 0.84 | 0.60 |
| $200,000 | 0.05 | 0.04 | 2.69 | 1.27 | 0.77 |

The $1,000 cases that need the 20-level feed are only 10; the others are 33 to 285. It is
one short sample of a calm market.

## Decision

1. **Its own type.** `Market.estimated_depth_stream()` yields `Depth`, never a `Book`, so an
   estimate cannot pass for an observed book. `Depth` is immutable: `bids`, `asks`, `as_of`,
   `age`, `buy_price`, `sell_price` and `scaled` (as `Book.scaled`). It includes no fees.
2. **Shifting.** The freshest feed gives the best levels of both sides, as observed. An older
   feed counts only if it is deeper than every newer one: its levels are moved to meet the
   fresh best price, and those beyond the last level held are added. Both sides start from
   one message, so combining feeds cannot cross them. A side the freshest feed shows empty
   stays empty.
3. **One set of levels.** The two prices walk `bids` and `asks`, so they always agree with
   them. A size the levels do not hold in full has no price (`None`).
4. **Order.** A message older than the last one of its feed is ignored. Feeds are ordered by
   exchange time; if any of them sends none, all are ordered by local arrival, since the two
   clocks do not compare.
5. **Age.** `as_of` is the time of the oldest message that gave the estimate a level, and
   `age` the seconds since. A message that is empty, or only overlaps newer levels, does
   not count. A quiet best bid and ask feed does not make it old where a deeper
   feed keeps pushing: its newer book takes the place.
6. **Ending.** If a feed ends or fails, so does the stream. A new stream starts empty.
7. **No parameters.** The venue declares its feeds in `ESTIMATE_FEEDS`, each as the
   `depth_stream` arguments that select it, `levels=1` for the best bid and ask
   ([ADR 0099](0099-one-level-streams-read-the-bbo-feed.md)); one that declares none
   estimates from its default feed. An estimate is built when it is read, so a slow reader
   gets the newest and queues nothing.
8. **Hyperliquid combines its best bid and ask and its 5 levels.** The 20-level feed stays
   available through `depth_stream`, but not here: it would set the age, at 8 s at the median
   and 19 s at most on healthy markets.
9. **At most 100 levels per side** are read from a feed. Lighter's full books have up to
   thousands, and moving 2,000 per side takes 2.5 ms per estimate, on a feed pushing tens
   of times a second. 100 held $2 million per side at the median on the three markets
   measured.
10. **Indicative depth is not estimated.** gTrade, GMX and Extended's RFQ markets raise
    `NotImplementedError`: nobody's orders rest at those prices.
11. **The gateway combines** the feeds and sends each `Depth`, and the client only
    receives estimates.

## Consequences

1. On Hyperliquid the oldest message used was at most 0.6 s old by the exchange's clock. The
   price of that is coverage. On the same 148 books, both sides, the estimate gave a price
   for these shares of the cases, with this absolute error in basis points:

   | Size | With a price | Mean error | 90th percentile | Largest |
   |---|---|---|---|---|
   | $100 | 100% (296 of 296) | 0.07 | 0.00 | 5.66 |
   | $200 | 99% (293 of 296) | 0.08 | 0.00 | 5.66 |
   | $500 | 99% (293 of 296) | 0.10 | 0.05 | 5.66 |
   | $1,000 | 98% (290 of 296) | 0.13 | 0.16 | 5.66 |

   Larger sizes often have no price: $10,000 had one in 62% of the cases, and $50,000 in 42%.
2. Where every feed pushes only on change, a quiet healthy market shows a growing age, and
   nothing tells it from a stalled feed. One minute on 2026-12-30, network delay included,
   on each venue's markets of least volume (on Hyperliquid, of widest spread):

   | Venue | Repeats an unchanged book | Longest age |
   |---|---|---|
   | Hyperliquid, 6 perpetuals and 6 spot markets | yes, the 5 levels about every 0.5 s | 1.2 s |
   | Aster, 6 perpetuals | yes, the 5 and 20 levels | 1.4 s |
   | Aster, 6 spot pairs | no | 44 s; 5 of the 6 pushed nothing at all |
   | Lighter, 6 perpetuals and 6 spot markets | no | 73 s, on a book already old when subscribed |
   | Binance, 5 USD-M contracts | no | 16 s |
   | Binance, 6 spot pairs | no | 28 s, from arrival; 1 of the 6 pushed nothing at all |
   | Bybit, 5 perpetuals and 5 spot pairs | the single level, every 3 s; the 50 levels, no | 59 s, from arrival |

   The age is reported as it is, and a reader sets its limit per venue. Hiding it behind the
   time of the last connection check would also hide a stalled feed.
3. A moved level need not be on the tick size, nor hold any order.
4. Binance's streams are not shared between subscribers, and one connection refuses a second
   subscription to a feed. So an estimate and a `depth_stream` of the same market can fail on
   one SDK object, as two `depth_stream`s already do.
5. Sizes can arrive late. When the 5-level feed pushed, its best price was the one of the
   best bid and ask feed in 95% of the cases, but in 14% of all with another quantity. A
   level's quantity may therefore still include an order that has just been cancelled or
   filled, the reader's own included. The SDK does not track orders here.

## Alternatives considered

1. **Splicing.** Its prices are real, but it was less accurate with a deep feed many seconds
   old, and too expensive on average: after a move, nothing fills the gap between the fresh
   levels and the old ones. With feeds under a second apart the choice hardly matters: equal
   on Aster, and on Lighter splicing was closer by 0.01 to 0.02 basis points from $10,000 up.
2. **Keeping Hyperliquid's 20-level feed**, which priced $10,000 in all the cases and $50,000
   in 96%: every estimate would then rest on levels up to 19 s old.
3. **A `Book` with a flag.** Code written for observed books would take it without noticing.
