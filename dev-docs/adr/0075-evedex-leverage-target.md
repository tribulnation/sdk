# ADR 0075: EVEDEX orders sign the leverage `set_leverage` set

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; amends [0066](0066-set-leverage-and-leverage-not-set.md) for EVEDEX; implemented, not release-verified
2. Date: 2026-12-05

## Context

Every EVEDEX order is signed with a leverage, and a position an order opens takes it as
far as seen. The adapter signed the leverage of the last stored positions answer, of any
age, or the venue's default of 1 where the instrument had no record. On mainnet,
positions set to 5x were later seen at 1x after they went flat or flipped. The likely
cause is the adapter's own orders signing a stale or missing record's leverage. Not verified: whether an order's signed leverage changes the leverage of a
position that already exists. Some of the logged 1x legs had never been set at all.

Strategies should set a market's leverage once, at start, and not re-check it before
each entry.

## Decision

1. `set_leverage` also stores the whole value as the instrument's target in `Shared`,
   which every market of the account shares. A refused `set_leverage` stores nothing.
2. Every later order on the instrument signs the target, with no positions read.
   Without a target, orders sign the stored record's leverage as before.
3. `leverage()` reports the position record's leverage; without a record, the target,
   else 1.
4. A target above the instrument's cached `maxLeverage`, or named by an order refusal
   whose reason mentions `leverage`, is dropped with a warning, so orders do not loop on
   refusals. The venue's leverage refusal codes are unverified.
5. A different target replacing one logs a warning.
6. The target lives in memory. Behind the engine's gateway it is the gateway process's;
   the engine launcher stops the manager and the gateway together when either exits,
   so tasks restart and set it again. Other venues keep the setting on the account, so
   nothing changes for them.

## Alternatives considered

1. Read positions before each order: one more heavy request per order against EVEDEX's
   30 requests a minute, and the record is still missing after a market goes flat.
2. Re-apply leverage on drift on every venue: orders on per-market-setting venues never
   change the setting, and re-applying would undo a deliberate change made in a venue's
   UI.

## Consequences

- One `set_leverage` per instrument at task start is enough on EVEDEX.
- A leverage changed from another client (a script, the UI) is signed back to the
  target by this client's orders: change it through the client that owns the market.
- A client restart loses the target until `set_leverage` is called again.
