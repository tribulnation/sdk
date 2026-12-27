# ADR 0091: Gate serves its USDT perpetuals only, and trades them on classic one-way accounts

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented, not live-verified
2. Date: 2026-12-27
3. Applies: [ADR 0051](0051-spot-perp-market-types-collateral-ids.md) (market kinds and
   collateral ids) to Gate.

## Context

Gate has perpetuals settled in USDT, BTC and USD1, and futures with a delivery date. Its sizes
are contracts, and `quanto_multiplier` says how much of the base asset one contract is. For the
contracts settled in BTC it is 0: they have no fixed size in the base asset.

A classic account has a futures account apart from its spot balance. A unified account, in one
of three modes, backs everything with every currency and can borrow. A futures account also has
a position mode: one-way, or one that keeps long and short positions apart.

## Decision

1. The `perp` exchange lists the perpetuals settled in USDT. Contracts settled in BTC or USD1
   are not served.
2. Futures with a delivery date are not served. They pay no funding, and the SDK has no kind of
   market for them.
3. Perpetual orders, collateral, leverage and position limits raise `NotImplementedError`,
   naming the mode, unless the account is classic and in one-way mode. Spot balances raise on a
   unified account.
4. `collateral_id()` of a perpetual is `<account>:perp`, the futures account.
5. The package never changes a mode.

## Alternatives considered

1. Dated futures as `perp` markets: `next_funding` and `funding_rates` would have no true
   answer.
2. BTC contracts with sizes in contracts or in USD: an SDK size is always in the base asset.
3. Unified accounts from Gate's documentation: it does not say which figures margin a
   perpetual in each mode, nor whether an order can borrow without being asked to.
4. Hedge mode: an SDK order does not say whether it opens or closes a position.

## Consequences

Users of unified accounts or hedge mode have market data, positions, fills and cancels, but
cannot place perpetual orders. Spot orders are sent without a check of the mode, and never ask
for a loan. Decisions 3 and 4 follow Gate's documentation and were not seen on an account.
