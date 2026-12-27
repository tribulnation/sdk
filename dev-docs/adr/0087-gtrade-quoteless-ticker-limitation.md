# ADR 0087: gTrade tickers without a top of book, as a visible limitation

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented, not release-verified
2. Date: 2026-12-25
3. Amends: [ADR 0067](0067-risex-quoteless-ticker-limitation.md) (tickers without a top
   of book, until now RISEx and, by [ADR 0085](0085-pacifica-quoteless-ticker-limitation.md),
   Pacifica).

## Context

gTrade has no order book: `depth` computes the prices a new market order would fill at.
Its tickers carry no bid or ask, so the `ticker_depth` comparison of the consistency suite
fails against every book, as it did for RISEx and Pacifica.

## Decision

1. Keep gTrade tickers without a bid or ask, for the reasons in ADR 0067.
2. Extend the `limitation/native_ticker_quotes` eligibility of ADR 0067 to the quote checks
   of gTrade's `arbitrum-usdc`, on the same terms: a ticker that quotes a side is compared,
   and a mismatch blocks.

## Alternatives considered

1. Fill the ticker from the computed book: one computation per market for a bulk read, and
   a price nobody quotes.

## Consequences

gTrade release evidence can qualify with its quote samples recorded as limitations, never
passes. The change to shared qualification tooling makes every venue in a release scope need
fresh consistency evidence (ADR 0033).
