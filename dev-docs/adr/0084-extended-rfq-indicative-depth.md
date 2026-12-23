# ADR 0084: Extended RFQ depth is the indicative book

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented, not release-verified
2. Date: 2026-12-23
3. Supersedes: the depth part of decision 1 of
   [ADR 0048](0048-extended-rfq-indicative-tickers.md)

## Context

ADR 0048 mapped `depth` on RFQ markets to the `orderbooks/rfq` stream, taking it for the
market makers' quotes and so for executable prices. The
[venue's documentation](https://api.docs.extended.exchange/#rfq-markets) says otherwise:

1. The RFQ stream holds the orders waiting for a maker: users' resting orders and the
   child quotes of market orders. Makers' quotes never appear in it.
2. The indicative book (REST, the `orderbooks` stream and the tickers) is derived from
   makers' quotes. A `MARKET` order starts at its best price and moves towards the
   order's own `price`.

On 11 RFQ markets on 2026-12-23, the indicative best prices were within 1% of the mark
on every market, and the RFQ stream's 2 to 5% away on each side. A small `MARKET` buy
filled 0.8% above the indicative ask, where the RFQ stream's ask was 3.9% above it.

## Decision

`depth` and `depth_stream` on RFQ markets are the indicative book, read as on any other
market, and documented as indicative and not executable. The RFQ stream is not exposed.

## Consequences

1. RFQ `depth` has no timestamp, like every Extended REST book, and matches the tickers.
2. No Extended book is executable on RFQ markets: callers bound a `MARKET` order with its
   `price`.
3. The RFQ ticker limitation of ADR 0048 (decisions 2 to 5) should no longer be needed.
   Removing it changes the shared qualification tooling, so it is left to a separate
   change (ADR 0033).
