# ADR 0102: Margin snapshots size orders locally

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; extends [0058](0058-default-delta-and-hold.md) (what an order holds) and
   [0054](0054-caller-chosen-read-staleness.md) (reads of one snapshot are grouped);
   implemented, not release-verified
2. Date: 2026-12-31

## Context

To size an order, a caller reads the position, the free collateral, the leverage and the
position limits, then combines them. `hold()` does part of it, and reads the position and
the leverage again for every price it is asked about. Combining the reads oneself is easy to
get wrong: a balance older than the position offers the same money twice, a limit in quote
units is not a quantity, and closing a position is possible with nothing free.

## Decision

1. **`await market.margin(ttl=None)` returns an immutable `Margin`**, on every market. Two
   methods size from it, without a request:
   1. `available_qty(side, price, position)`: the most one order can have, in base units.
   2. `hold(qty, price, position)`: the `Hold` of an order of signed `qty`.

   `CashMargin` (spot) has the funds of the two assets. `LeveragedMargin` (margin and
   perpetual markets) has the funding pool, the leverage, the position it counted, its
   limits, the mark price and the maintenance ratio. Existing methods and types are
   unchanged.
2. **A venue opts in.** `margin()` raises `NotSupported` until the venue sets
   `COMPOSES_MARGIN`, after checking that its reads make a sound snapshot on every account it
   accepts. The composition itself is the SDK's; a venue adds only what its reads lack, or
   refuses an account, in `margin_balances`, `margin_orders`, `margin_funding`, `margin_rate`,
   `margin_limits`, `margin_mark` and `margin_maintenance_ratio`. A venue package released before this keeps
   its default, so it says "not supported" instead of guessing.
3. **The position may differ from the snapshot's**, e.g. after a fill. `position` in the
   methods is the caller's exposure. `counted_position` in the snapshot is what the venue had
   counted in its figures. It only adjusts them for the position given, and is not a source
   for the caller's exposure:
   1. For that position the answer is what the venue allows, or a little less.
   2. A position that grew since has used margin, which is taken off. Every change takes its
      quantity off the room under the limits, in both directions.
   3. One that shrank gives nothing back until the next snapshot.

   The snapshot does not know at what price a fill was, so it counts them at the mark. For
   another position the answer is thus a lower bound, with three exceptions: fills that lost
   against the mark; fills between the answer with the position and a later one with the
   pool; and, when orders of the caller rest to close the position, a fill of any kind.
   After a fill, a new snapshot settles all three.
4. **Closing is always offered. What it frees does not fund the other side.** An order that
   turns a position around has the part that closes, plus what the free collateral opens,
   less what the closing part holds.
   `turns_around` is false unless the venue is known to accept such an order and to margin
   only what exceeds the position (`MARGIN_TURNS_AROUND`): then only the closing part is
   offered, whatever the position.
5. **A unit that opens costs `max(price, mark) / leverage`, plus what it loses on filling
   beyond the mark**, in both methods. Venues margin at the order's price or at the mark, some
   reserve that loss, and all take it from the equity. This covers each of them, so `hold`
   may say more than one holds. Limits are measured at the mark, so they are divided by the
   higher price too. A venue that does not read its mark is not supported.
6. **A unit that closes holds the cost of one that opens, less `mark / leverage`**, the margin
   that the position has already. It is nothing at the mark, and otherwise the
   loss beyond it plus `(price - mark) / leverage` above it: both for a buy. Holding nothing let two orders placed together
   overspend: some venues reserve a closing order's loss while it rests, and some margin the
   side it is on at its own price. So the sum of the holds does not depend on which order
   counts as the closing one, or fills first. On a venue that only counts
   fills, it is more than needed.
   `hold` and `available_qty` agree: `available_qty` rounds down, so `hold` prices an order
   that opens something within the free collateral. **One that only closes may hold more than
   is free.** It is offered all the same: a caller must be able to try to close.
7. **Units.** `funding` and `hold` stay in the pool's own units, as everywhere a collateral ID
   is used. What an order costs is in quote units, and `rate` (pool units per quote unit)
   converts it, rounded up. So the holds of a USDT and a USDC market on one USD pool add up,
   and together stay within its free collateral. `rate` is 1 where the units are the same;
   a venue whose pool is in another one reads the rate (`margin_rate`), or is not supported.
   Limits stay in quote units at the mark.
8. **A spot sell is bounded by the free base and by the position given**, which counts as
   none when negative. A spot position is the caller's own count, not the wallet's, so a
   difference between them does not mean that something was filled: after a trade, only a
   new snapshot knows the balances.
9. **Isolated positions.** The bucket behind the position does not fund new orders. The
   snapshot is refused, unless the venue names the pool that does (`margin_funding`).
10. **The maintenance ratio** is maintenance margin over equity of the bucket that backs the
    position, infinite without equity. It is for information: neither method applies it.
11. **Time.** `as_of` is when the oldest request behind the snapshot was sent, by the local
    clock. Through a gateway, that is the gateway's clock. It leaves out what a venue reuses
    for a time of its own: a listing, or position limits that are slow to read. **So `limits`
    can be older than `as_of`.** The [docs](../../docs/market/margin.md#coverage) list where,
    and for how long.
12. **Reads are grouped.** Within one `margin()`:
    1. An answer that several parts need is asked for once, also with `ttl=None`, where each
       read alone would ask again. It still comes from a request sent after the call.
    2. The position is read first. The other parts come from the same answer, or from
       requests sent after it arrived, so a fill in the position is always in the free
       collateral too. **Only resting orders are read before it** (`margin_orders`), on a
       venue whose free collateral leaves out what they use: Lighter. Everything else is then
       newer than the list. An order that fills in between counts twice, which is too low.
       The other way round it could be missing from both, which is too high.
    3. With a `ttl`, the markets of one account share their account-wide answers. Where the
       venue's position read covers only some markets, as Hyperliquid's covers one dex,
       only those share: another position read is newer than the answers it would reuse.

    A venue's own reuse times stay as they are. The age of an answer that a request was
    itself built from does not count in `as_of` either.
13. **The gateway** answers `margin` with the whole snapshot, composed next to the shared
    reads. The methods run in the client. A gateway that does not know the request refuses it
    with `ValueError`; one from SDK 5.3 or earlier does not answer, and the client's timeout
    raises `NetworkError`.

## Not covered

1. **Fees.** Neither method includes them. Where a venue sets the fee aside with the order,
   leave room for it: at 20x, a fee of 0.05% takes 1% of what could be opened.
2. **Limits a venue does not publish.** `limits` is then `None`, as in
   `remaining_position_limit()`: unknown, not unlimited.
3. **Orders of the caller that already rest to close the position.** They use up what they
   close, and the next order opens. The caller knows its orders, so it leaves their quantity
   out of `position`; reading them would cost each snapshot a request. When they close all of
   it, the position given is 0, as after a fill that closed it. The snapshot cannot tell the
   two apart, so it offers an order that opens, also where `turns_around` is false.
   Lighter's snapshot reads them for their margin, and the caller still leaves them out.
4. **Several orders on one side of the limits.** Holds add up; room under the limits is the
   caller's to share out.
5. **The margin of an order that is being replaced.** The snapshot counts it as used. What a
   venue gives back, and when, is often not documented, so nothing adds it back.
6. **What happens after `as_of`**: prices, other markets' fills, transfers, new orders. The
   venue has the last word on every order.

## Alternatives considered

1. **A default that works for every venue at once.** Rejected: on a pool in another unit, or
   an isolated position, it would answer a number that is wrong, and nothing would tell.
2. **Counting what a smaller position gives back.** Rejected: how much, and when, depends on
   the realized profit, the fees and the venue.
3. **A time per part.** Rejected: callers ask how old the snapshot is, and the answer is its
   oldest part.
4. **`Collateral` in the snapshot.** Rejected: it is mutable, and shared answers would be
   exposed to it. `Funds` has its figures, frozen, with the collateral's ID.
5. **Converting the free collateral into the quote.** Rejected: two markets with other quotes
   would give holds of one collateral ID in different units, and the pool could be spent
   twice.
6. **Asking the gateway for each part.** Rejected: five requests, whose order the client
   would have to keep.

7. **Closing orders that hold only their loss, or only the loss beyond the margin they free.**
   Rejected: in simulations of the venues' published formulas, both let orders placed
   together overspend.
8. **Reading the resting orders after the position, and the account once more after them.** It
   needs no hook, and saves a request while nothing rests. Rejected: an account that quotes
   always has orders, and would send a second account request, the most expensive one, for
   every snapshot.

## Consequences

1. A caller sizes any number of prices from one read, and knows how old it is.
2. A venue without `COMPOSES_MARGIN` is a visible gap, listed in the
   [coverage table](../../docs/market/margin.md#coverage).
3. `SharedReads` knows when each answer arrived. Venues that use it get the grouping without
   code of their own; the others send one request per part.
