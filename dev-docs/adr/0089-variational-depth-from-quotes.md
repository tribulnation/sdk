# ADR 0089: Variational depth is made from its indicative quotes

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented, not release-verified
2. Date: 2026-12-26
3. Applies: [ADR 0084](0084-extended-rfq-indicative-depth.md) (an indicative book, served as
   `depth` and documented as not executable).

## Context

Variational has no order book: one liquidity provider quotes a price for each whole order.
Its [public statistics](https://docs.variational.io/technical-documentation/api) have a bid
and an ask for the smallest order and for orders of 1,000, 100,000 and sometimes 1,000,000
USDC, with the time they were made.

Observed on 2026-12-26, over 580 mainnet and 388 testnet perpetuals:

1. All quotes are renewed together, about every 74 seconds, and were up to 100 seconds old
   when read. The docs allow 10 minutes.
2. Every perpetual had quotes for 1,000 and 100,000 USDC, and 5 per environment for
   1,000,000. No swap had any: their markets were closed.
3. No quote was crossed. A bigger size was never quoted at a better price than a smaller one.

## Decision

1. `depth` is made from those quotes, and documented as indicative and not executable.
2. A quote is the average price of a whole order, so each level holds what a size adds to
   the one before it, at the price that makes the average right. `Book.market_buy_price` of
   1,000, 100,000 or 1,000,000 USDC then gives the quote back. On the quotes above it did,
   for all 3,892.
3. A level that would have a better price than the one before it, because a bigger size
   was quoted better, joins the one before, at its price; so does one at the same price.
   The book then never shows a better price than was quoted. Levels are always in order,
   and only get worse with size, so the book can only be crossed if the quote for 1,000
   USDC is; that would be served as quoted.
4. The quote for the smallest order is left out: it comes without its size.
5. `Book.time` is the time the venue gives the quotes, never the time they were read.
6. A market without quotes raises `MissingData`, and so does one whose quotes are more than
   3 minutes old: twice the usual worst age, and well under the 10 minutes the docs allow.
7. Tickers take their bid, ask and sizes from the same book. Without recent quotes they
   have neither, and do not raise.
8. `depth_stream` is not supported: the venue has no streams.

## Alternatives considered

1. No `depth`: callers would have no price by size at all, though the venue publishes one.
2. The four quotes as levels as they are: a buyer of 100,000 USDC would seem to get the
   first 1,000 at its price and the rest at an average that already includes it.
3. An empty book for a closed market: it looks like a market nobody quotes, and hides
   quotes that are only late.

## Consequences

1. Prices between the quoted sizes are estimates, and there is no depth past the biggest.
2. Callers that need a fresh price must check `Book.time`: up to 100 seconds is normal.
3. An order must be bounded by its own price, never by the book.
