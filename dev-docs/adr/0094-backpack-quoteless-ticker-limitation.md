# ADR 0094: Backpack tickers without a top of book, as a visible limitation

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented, not release-verified
2. Date: 2026-12-27
3. Amends: [ADR 0067](0067-risex-quoteless-ticker-limitation.md) (tickers without a top
   of book).

## Context

Backpack's bulk tickers carry the last price and 24h volumes, and no bid or ask. The
`ticker_depth` comparison of the consistency suite therefore fails against every book, as
it did for RISEx, Pacifica and gTrade.

## Decision

1. Keep Backpack tickers without a bid or ask, for the reasons in ADR 0067.
2. Extend the `limitation/native_ticker_quotes` eligibility of ADR 0067 to the quote checks
   of Backpack's `spot` and `perp`, on the same terms: a ticker that quotes a side is
   compared, and a mismatch blocks.

## Alternatives considered

1. Fill the ticker from the book: one request per market for a bulk read.

## Consequences

Backpack release evidence can qualify with its quote samples recorded as limitations, never
passes. The change to shared qualification tooling makes every venue in a release scope need
fresh consistency evidence (ADR 0033).
