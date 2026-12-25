# ADR 0088: Bitget trades spot on a Unified Trading Account

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented, not release-verified; amends
   [ADR 0064](0064-bitget-uta-perpetual-trading.md), applies
   [ADR 0051](0051-spot-perp-market-types-collateral-ids.md)
2. Date: 2026-12-25

## Context

ADR 0064 limited Bitget trading to USDT-margined perpetuals; spot margin followed. Spot
stayed read-only. On a Unified Trading Account (UTA), Bitget takes spot orders through
the same endpoints, under the category `SPOT`. Its native market buy reads `qty` as an
amount of quote, unlike every other order.

## Decision

1. **Scope.** `place_order`, `cancel_order`, `cancel_open_orders`, `replace_order` and
   `query_order` work on a UTA's `spot` markets. On a Classic account the order methods still raise
   `NotImplementedError`, and `query_order` finds resting orders only.
2. **Owned coins only.** Orders are sent under `SPOT`, never `MARGIN`: they do not borrow.
   Bitget takes no reduce-only flag there, so `reduce_only` raises.
3. **Base units.** `MARKET` is an `ioc` limit at the order's price, as on perpetuals, so
   `qty` is always in the base coin. The native market order is not used.
4. **Replacing.** An unfilled order of the same side, time in force and client order ID is
   modified in place. Any other is cancelled and placed anew. A modified order keeps its
   client order ID, so honouring a new one needs a new order.
5. **Balances.** `balances()` is what the account holds of each coin, borrowed coins not
   yet sold included, and never what it owes. A borrowed-and-sold short is the margin
   market's position. The collateral IDs are `<account>:spot:<coin>`.

## Consequences

1. On a UTA, `<account>:spot:USDT` and the pool `<account>:usdt` are the same money, so a
   consumer must not add them.
2. `rules().fee_asset` is `None` on spot, since the fee coin depends on the side.
3. The adapter's own spot `position`, `collateral` and `available_notional`, left out of
   the SDK by ADR 0051, are gone.
