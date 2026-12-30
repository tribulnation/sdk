# ADR 0098: Bitget trades USDC-margined futures on a Unified Trading Account

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented, not release-verified; amends
   [ADR 0005](0005-bitget-product-identities.md) and
   [ADR 0064](0064-bitget-uta-perpetual-trading.md)
2. Date: 2026-12-30

## Context

ADR 0005 gave `usdc` public data only, and ADR 0064 limited perpetual trading to `usdt`.
On a Unified Trading Account (UTA), Bitget serves both product lines through the same
endpoints, told apart by the category, and margins both on one pool. Bitget now
documents the ledger types of a funding settlement.

## Decision

1. **Scope.** On a UTA, `usdc` has every account read and order method `usdt` has, through
   the same code: cross margin, one-way position mode. This replaces the `usdc` exclusions
   in decisions 1 and 8 of ADR 0064 and in decision 3 of ADR 0005.
2. **Classic.** `usdc` account reads and orders raise `NotImplementedError` there. Classic
   keeps USDC futures in a wallet of their own, which the adapter does not read.
3. **One pool.** `collateral_id()` is `<account>:usdt` on both lines, so a caller that
   reserves margin on both counts the pool once.
4. **Minimum value.** `rules().min_value` is `minTradeUSDT` on `usdc` too, in USDC. ADR 0005
   left it unknown, so an order under it was sent and refused.
5. **Funding payments.** Both lines read them from the UTA ledger. Bitget documents no sign
   for the amount, so the ledger type gives it. A settlement that names no contract raises
   `MissingData`.

## Consequences

1. Release evidence requires `leverage` on `usdc:BTCPERP`, and that read cannot be waived. A
   cross leverage has to be set there once, on the account that records the evidence;
   until then the read raises `LeverageNotSet`.
2. USDC contracts settle fees, funding and P&L in USDC. An account short of it borrows it
   from Bitget, with interest.
3. Evidence covers reads only. An order on a USDC contract, and the sign and contract name
   of a real funding settlement, are not verified live.
