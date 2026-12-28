# ADR 0085: Pacifica tickers without a top of book, as a visible limitation

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: accepted by the maintainer on 2026-12-23 ("Yes no problem"); implemented, not
   release-verified. The extension to `spot` (decision 3) was accepted on
   2026-12-26
2. Date: 2026-12-23
3. Amends: [ADR 0067](0067-risex-quoteless-ticker-limitation.md) (tickers without a top
   of book, until now RISEx only).

## Context

Pacifica's bulk read (`markets.prices`) carries a mark, mid and oracle price and a 24h
volume per market, but no last price, bid or ask. The adapter's tickers map it one to
one, so their `bid` and `ask` are `None`, and the `ticker_depth` comparison of the
consistency suite fails against every live book, as it did for RISEx.

## Decision

1. Keep Pacifica tickers without a bid or ask, and do not derive them from the book or
   from the mid price, for the reasons in ADR 0067.
2. Extend the `limitation/native_ticker_quotes` eligibility of ADR 0067 to Pacifica
   `perp` quote checks, on the same terms: a ticker that quotes a side is compared, and a
   mismatch blocks.
3. The same for `spot` quote checks: spot tickers come from the same bulk read, with the
   same fields.

## Alternatives considered

1. One `bbo` stream per market: it carries a bid and an ask, but costs a subscription per
   market for a bulk read.

## Consequences

Pacifica release evidence can qualify with its quote samples recorded as limitations,
never passes. The change to shared qualification tooling makes every venue in a release
scope need fresh consistency evidence (ADR 0033). Acceptance is not release readiness.
