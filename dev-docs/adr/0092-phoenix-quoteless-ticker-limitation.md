# ADR 0092: Phoenix tickers without a top of book, as a visible limitation

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented, not release-verified
2. Date: 2026-12-27
3. Amends: [ADR 0067](0067-risex-quoteless-ticker-limitation.md) (tickers without a top
   of book, until now RISEx and, by [ADR 0085](0085-pacifica-quoteless-ticker-limitation.md)
   and [ADR 0087](0087-gtrade-quoteless-ticker-limitation.md), Pacifica and gTrade).

## Context

Phoenix's bulk statistics carry each market's 24h volumes and no last price, bid or ask.
The adapter's tickers map them one to one, so the `ticker_depth` comparison of the
consistency suite fails against every book, as it did for RISEx, Pacifica and gTrade.

## Decision

1. Keep Phoenix tickers without a bid or ask, for the reasons in ADR 0067.
2. Extend the `limitation/native_ticker_quotes` eligibility of ADR 0067 to the quote checks
   of Phoenix's `perp`, on the same terms: a ticker that quotes a side is compared, and a
   mismatch blocks.

## Alternatives considered

1. Fill the ticker from `depth`: one request per market for a bulk read, under a tight rate
   limit.

## Consequences

Phoenix release evidence can qualify with its quote samples recorded as limitations, never
passes. The change to shared qualification tooling makes every venue in a release scope need
fresh consistency evidence (ADR 0033).
