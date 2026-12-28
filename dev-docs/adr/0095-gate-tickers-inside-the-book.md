# ADR 0095: Gate tickers inside the book's spread, as a visible limitation

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: accepted; implemented, not release-verified
2. Date: 2026-12-28
3. Amends: [ADR 0067](0067-risex-quoteless-ticker-limitation.md) (the native ticker
   limitation).

## Context

Gate's tickers can quote a better bid and ask than the best levels of its order book, read
at the same moment. On 2026-12-28 `10SET_USDT` had a ticker of `0.001602`/`0.001606` and a
book of `0.001594`/`0.001632`, and neither changed between reads. The adapter maps both
one to one. The `ticker_depth` comparison failed on it in all three attempts.

The same day, 100 USDT pairs and 100 USDT perpetuals, spread over all volumes, were read as
book, ticker, book, ticker, book. Only the markets where neither changed count:

| | Unchanged | Ticker inside the spread | Equal | Outside | Off by over 0.5% |
|---|---|---|---|---|---|
| Spot | 56 | 36 | 20 | 0 | 16 |
| Perpetuals | 82 | 57 | 22 | 3 | 14 |

The three outside were under 0.06% off. The largest difference on perpetuals was 1.7%.
The cause is unknown.

## Decision

1. Keep the adapter faithful to both reads. Users take the prices to trade at from `depth`,
   and the venue's page says so.
2. Extend the `limitation/native_ticker_quotes` eligibility of ADR 0067 to Gate's `spot` and
   `perp` quote checks of the same observation shape, further requiring in every bracket that
   ticker and book quote both sides, that the ticker's bid is below its ask, and that neither ticker
   side is worse than the book's by more than the usual 0.5% tolerance.
3. A side worse than that, a missing side and every other failure still block. Tolerances,
   samples and the payload version are unchanged.

## Alternatives considered

1. Sample other pairs, or record again until it passes: both hide a common difference.
2. Fill the ticker from the book: one request per market for a bulk read.

## Consequences

Gate release evidence can qualify with such samples recorded as limitations, never passes; the
summary counts them. The change to shared qualification tooling makes every venue in a release
scope need fresh evidence (ADR 0033).
