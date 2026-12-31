# ADR 0101: `levels` chooses among a venue's depth feeds

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; amends [0071](0071-depth-levels-upper-bound.md) (`levels` only trims) and
   [0099](0099-one-level-streams-read-the-bbo-feed.md) (2 levels or more read the feed they
   read before); extends [0100](0100-estimated-depth.md); implemented, not release-verified
2. Date: 2026-12-30

## Context

Bitget, Bybit and Gate push 50 levels every 20 ms, and deeper books every 50 or 100 ms.
`depth_stream` read one of the two whatever `levels` said: Bybit gave 50 levels to a caller
asking for 200, and Gate and Bitget gave the slow feed to one asking for 5. KuCoin was read at 5
levels, though it pushes 50 as often, and Aster's perpetuals every 250 ms, though 100 ms exists.

## Decision

1. `levels` chooses the feed, as `levels=1` already does: the fastest one that holds that many.
   There is no new setting.

   | Venue | 1 | 2 to 50 | above 50 | `None` |
   |---|---|---|---|---|
   | Bitget | `books1` | `books50` | `books` | `books`, 200 levels |
   | Bybit | `orderbook.1` | `orderbook.50` | `orderbook.200` | `orderbook.50` |
   | Gate | `book_ticker` | `obu`, 50 levels | `obu`, 400 levels | `obu`, 400 levels |

2. `levels=None` reads the feed it read before, so callers who chose nothing keep it.
3. Where a deeper or faster feed costs nothing else, it replaces the old one: KuCoin's 50 levels
   and Aster's 100 ms.
4. On Bitget, Bybit and Gate an estimate combines all three feeds. On Aster it no longer reads
   the 5 levels: they come as often as the 20.
5. Bitget's streamed books have the matching engine's time, so its feeds are ordered by it.

## Consequences

1. A Bybit reader asking for more than 50 levels now gets them, but every 100 ms instead of
   20 ms. One who wants the speed asks for 50.
2. A Bitget or Gate reader asking for 2 to 50 levels gets up to five times as many books. The
   default `queue_size=1, overflow='latest'` keeps only the newest.
3. An estimate opens one more subscription per market on Bybit and Gate, and two more on
   Bitget, where `levels=1` had none of its own. On Gate, over a
   long round trip, some connections ran 1 to 5 s late, with two feeds as with three.
4. The estimates of five perpetuals per venue over 45 s, against a REST book of each every 4 s, as
   in ADR 0100, replaying the same messages with the feeds read before and now. Share of the
   cases with a price, and mean absolute error in basis points:

   | Venue | | $100 | $1,000 | $5,000 | $10,000 | $50,000 |
   |---|---|---|---|---|---|---|
   | Bybit | before | 100%, 0.86 | 100%, 0.92 | 100%, 0.61 | 98%, 0.47 | 68%, 0.27 |
   | | now | 100%, 0.86 | 100%, 0.92 | 100%, 0.61 | 100%, 0.54 | 100%, 0.29 |
   | KuCoin | before | 100%, 0.49 | 91%, 0.50 | 46%, 0.19 | 51%, 0.21 | 0% |
   | | now | 100%, 0.49 | 100%, 0.85 | 100%, 1.95 | 100%, 1.53 | 59%, 0.65 |
   | Gate | before | 100%, 1.41 | 100%, 1.07 | 100%, 1.43 | 100%, 1.10 | 100%, 2.51 |
   | | now | 100%, 1.27 | 100%, 1.03 | 100%, 1.35 | 100%, 1.04 | 100%, 2.45 |
   | Bitget | before | 100%, 0.20 | 100%, 0.19 | 100%, 0.16 | 100%, 0.19 | 100%, 0.33 |
   | | now | 100%, 0.17 | 100%, 0.22 | 100%, 0.17 | 100%, 0.20 | 100%, 0.28 |

   The error of the larger sizes includes the cases that had no price before, so compare it only
   where both shares are 100%. KuCoin's "before" is the first 5 of the same 50 levels.

## Alternatives considered

1. **A `depth_source` setting on each venue.** Each caller would need to know which venues have
   one, and what its values mean.
2. **`levels=None` as the deepest feed.** Bybit's default would become five times slower for
   callers who never asked for depth.
