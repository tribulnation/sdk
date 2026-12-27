# ADR 0086: OKX X-Perps are perpetuals, and its swaps margin on the spot collateral id

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented, not release-verified
2. Date: 2026-12-24
3. Applies: [ADR 0051](0051-spot-perp-market-types-collateral-ids.md) (market kinds and
   collateral ids) to OKX.

## Context

OKX sells EU accounts perpetual exposure as X-Perps: linear futures with an expiry date years
ahead and a funding payment every few hours. Its API files them as `FUTURES`, next to futures
with a delivery date, which pay no funding. `ruleType` `xperp` tells them apart.

OKX has four account modes. In futures mode, one balance per currency backs spot orders and the
cross margin of swaps settled in it. In multi-currency and portfolio margin mode, all
currencies back everything, with haircuts and automatic loans.

## Decision

1. X-Perps are `perp` markets, in the same exchange as the linear swaps. Futures with a
   delivery date and X-Perps still in pre-market trading are not listed.
2. In futures mode, `collateral_id()` of a swap is the spot id of its settlement currency
   (`<account>:spot:USDT`), so a reservation ledger does not count one balance twice. There is
   no `<account>:perp` id.
3. The collateral of X-Perps raises `NotImplementedError`. OKX describes a pool of assets that
   the user selects, and does not document which figures of its API describe it.
4. Orders and margin figures raise `NotImplementedError` in multi-currency and portfolio
   margin mode, naming the mode, and so do spot orders in spot mode with automatic borrowing.

## Alternatives considered

1. An exchange of their own for X-Perps: they have the same contract as swaps, and the
   Catalogue already uses `perp` for both.
2. The id `<account>:perp` for the margin pool: it would name the same money as
   `<account>:spot:USDT`.
3. The figures of USD for X-Perps: they can overstate what backs a position.

## Consequences

Strategies must size X-Perp orders themselves until an account with one shows its figures. The
id of an X-Perp contains its expiry date, so a new series is a new market. Decisions 2 and 3
follow OKX's documentation and were not seen on a live account.
