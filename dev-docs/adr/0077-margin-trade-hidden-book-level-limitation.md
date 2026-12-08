# ADR 0077: margin.trade ticker sides its order book omits, as a visible limitation

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented, not release-verified
2. Date: 2026-12-08
3. Amends: [ADR 0067](0067-risex-quoteless-ticker-limitation.md) (the native ticker
   limitation, until now Bit2Me spot, Extended RFQ markets and RISEx).

## Context

margin.trade publishes two views of a perpetual's top of book. The matching engine's
view reaches the `bbo` WebSocket channel, `allMids`, the asset contexts' `midPx` and
`impactPxs`, and the CoinGecko feed, which the adapter's tickers read. The `l2Book`
snapshot and channel, which `depth` reads, can omit a resting level that view shows.
On 2026-12-08 the `BTC` perpetual had a `0.1` bid at `1` (a `0.10` USD order) in
`bbo`, `allMids` (`50000.5`), `impactPxs` (`0.9`) and CoinGecko (`bid: "1"`), while
`l2Book` returned no bids at any `nSigFigs`. The `100000` ask (`1` USD) was in both.
Every visible `l2Book` level across the venue was at least `1` USD of notional. The
`ticker_depth` comparison failed for `BTC` in every run, although both reads map the
venue one to one. The docs do not describe the omission; both levels lie outside the
market's ±2.5% oracle price band, so neither can fill. At the time every margin.trade perpetual, `BTC` included, reported
`tradingState: "halted"` (`venueHalted`).

## Decision

1. Keep the adapter faithful to both venue reads. Do not drop ticker sides by a
   guessed rule (a band or notional filter that would also have to change `depth`),
   and do not derive tickers from one `l2Book` read per market.
2. Extend the `limitation/native_ticker_quotes` eligibility of ADRs 0014, 0022, 0048
   and 0067 to margin.trade `perp` quote checks of the same observation shape (three
   timely, exact-ID brackets whose comparisons all disagree, the same nonempty book-side
   inventory in all six depth snapshots, finite positive and uncrossed book prices),
   further requiring, in every bracket, that each side absent from the book is quoted
   by the ticker, the ticker is uncrossed, and each side the book shows matches the
   ticker within the usual tolerance. A hidden side has no reference price, so any
   uncrossed value is accepted there. A ticker side that disagrees with a level the
   book shows, or a ticker missing a side the book has, still blocks.
3. margin.trade spot and every other failure shape remain blocking. Tolerances, samples
   and the payload version are unchanged.

## Alternatives considered

1. Drop ticker sides outside the oracle price band: the `100000` ask is outside it too
   but in `l2Book`, so `depth` would need the same filter and would hide resting levels
   the venue publishes.
2. Drop the `BTC` reference from the samples: it is listed and its candle case stays
   useful; the venue-wide halt is temporary and would not justify a new reference.
3. Merge `bbo` into `depth`: a WebSocket read per snapshot for one side the venue's own
   book view leaves out.

## Consequences

margin.trade release evidence can qualify with such samples recorded as limitations,
never passes; the summary lists them. The change to shared qualification tooling makes
every venue in a release scope need fresh consistency evidence (ADRs 0033 and 0034).
Acceptance is not release readiness.
