# ADR 0093: GMX's price impact is its indicative depth, and its tickers have no top of book

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented, not release-verified
2. Date: 2026-12-27
3. Amends: [ADR 0067](0067-risex-quoteless-ticker-limitation.md) (tickers without a top
   of book, until now RISEx and, by [ADR 0085](0085-pacifica-quoteless-ticker-limitation.md)
   and [ADR 0087](0087-gtrade-quoteless-ticker-limitation.md), Pacifica and gTrade).

## Context

GMX has no resting orders: a trade fills against a pool, at the oracle's price plus an impact
that depends on its size. GMX publishes that impact as a book, whose levels are the prices an
order that opens a position would fill at. On 145 markets no book was crossed or out of order,
and where a level ends its price was usually within 0.01 bps of GMX's quote for the same size.

[ADR 0084](0084-extended-rfq-indicative-depth.md) serves an indicative book as `depth`, but only
on Extended's RFQ markets, where it comes from market makers' quotes.

GMX suggests the oracle's bid and ask as the top of book. Nothing fills there: the first level
was up to 67 bps worse and 50 bps better than the oracle's price.

## Decision

1. `depth` and `depth_stream` are GMX's own book, documented as indicative, before fees, and for
   opening only. The testnet has none, so both raise `NotSupported` there.
2. GMX closes every stream connection after 12 to 18 minutes. `depth_stream` reopens by itself,
   as dYdX's books do ([ADR 0052](0052-dydx-indexer-channels-reconnect.md)): every message is a
   whole book, so only the gap is lost.
3. Tickers have the last fill and the volume, without a bid or ask, for the reasons in ADR 0067.
4. Extend the `limitation/native_ticker_quotes` eligibility of ADR 0067 to the quote checks of
   GMX's `arbitrum-usdc`, on the same terms: a ticker that quotes a side is compared, and a
   mismatch blocks.

## Alternatives considered

1. No `depth`: callers could not price an order by its size.
2. A book computed from GMX's formula, as for gTrade: GMX already publishes the result.
3. The oracle's bid and ask in the ticker: prices at which nobody trades.
4. The top of the book in the ticker: one request per market for a bulk read.

## Consequences

1. A close can fill at another price than `depth` shows, and in an unbalanced pool may not fill at
   all.
2. GMX release evidence can qualify with its quote samples recorded as limitations, never passes.
   The change to shared qualification tooling makes every venue in a release scope need fresh
   consistency evidence (ADR 0033).
