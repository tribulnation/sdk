<!-- github-only -->
<table><tr>
<td align="center"><a href="../index.md">Docs</a></td>
<td align="center"><b>Market</b></td>
<td align="center"><a href="../earn/index.md">Earn</a></td>
<td align="center"><a href="../wallet/index.md">Wallet</a></td>
<td align="center"><a href="../report/index.md">Report</a></td>
<td align="center"><a href="../reference/index.md">Reference</a></td>
<td align="center"><a href="https://tribulnation.com/sdk/docs/support">Support matrix</a></td>
</tr></table>
<!-- /github-only -->

# Margin Snapshots

`market.margin()` reads what sizing an order needs, once. The snapshot then answers for any
price and position without another request:

```python
from datetime import timedelta
from decimal import Decimal

market = await sdk.perp_market('hyperliquid::ETH')
margin = await market.margin(ttl=timedelta(seconds=1))
position = Decimal('1.2')  # yours, from your own fills

for price in (Decimal('3190'), Decimal('3200'), Decimal('3210')):
  qty = margin.available_qty('buy', price, position)
  hold = margin.hold(qty, price, position)
```

- `available_qty(side, price, position)`: the most one order can have, in base units, never
  negative.
- `hold(qty, price, position)`: what an order of signed `qty` can take of the free
  collateral, as an amount of one [collateral ID](collateral.md#collateral-ids).
- `as_of`: when the oldest request behind the snapshot was sent. Through a
  [gateway](../gateway.md), by the gateway's clock. It leaves out what a venue reuses for a
  time of its own, so `limits` can be older: see [Coverage](#coverage).

A snapshot never changes. Take a new one after a fill, or when `as_of` is too old for you.
`ttl` works as in [Read staleness](collateral.md#read-staleness), and the markets of one
account share their account-wide reads.

## On spot

`CashMargin` has the `base` and `quote` funds. A buy is bounded by the free quote. A sell is
bounded by the free base and by your position, so an account that holds more than your
position never sells the rest. After a trade of your own, take a new snapshot: the old one
still has the balances from before it.

## On margin and perpetual markets

`LeveragedMargin` has the `funding` pool, its `rate` (pool units per quote unit), the
`leverage`, the `counted_position`, the `limits`, the `mark` price and the
`maintenance_ratio`.

- `counted_position` is the position the venue had counted in these figures. It only adjusts
  them for the `position` you give. Do not take your exposure from it.
- `hold` is in the pool's units. So the holds of markets with other quotes on one pool add
  up, and together they must stay within its free collateral.

- Closing your position is always offered. What it frees does not fund the other side, so an
  order that turns the position around opens only what the free collateral pays for.
- A unit that opens costs `max(price, mark) / leverage`, plus what it loses at once if it
  fills beyond the mark: `price - mark` for a buy, `mark - price` for a sell. Venues differ
  in how they margin an order. This covers each of them, so `hold` can say more than the
  venue holds.
- A unit that closes holds the same less `mark / leverage`, which the position has already:
  nothing at the mark. A sell holds `mark - price` below it and `(price - mark) / leverage`
  above it; a buy holds nothing below it, and `price - mark` plus `(price - mark) / leverage`
  above it. [`market.hold()`](collateral.md#delta-and-holds) leaves this out.
- If your position differs from the snapshot's, what grew has used margin, and every change
  uses room under the limits. What shrank gives nothing back until the next snapshot.
- Where `turns_around` is false, an order against your position only closes it. The venue
  refuses more, or does not say how it margins it.
- `maintenance_ratio` is that of the bucket behind the position, as in
  [The two ratios](collateral.md#the-two-ratios). It is for information: neither method uses
  it.

## What you must allow for

1. **Fees.** They are not included. Where the venue sets the fee aside with the order, use
   less: at 20x, a fee of 0.05% takes 1% of what could be opened.
2. **Your other orders that close the position**, resting or placed together with this one.
   They use up what they close: for an order against your position, leave that out of
   `position`. Take a new snapshot after every fill. When they close all of it, `position` is 0 and the snapshot cannot tell that
   from having none, so it offers an order that opens. Where `turns_around` is false, send no
   order against your real position then.
3. **Limits the venue does not publish.** `limits` is `None` there: unknown, not unlimited.
4. **A close that holds more than is free.** `available_qty` offers it all the same. Do not
   refuse it because of its `hold`: that is what your other orders must leave. A venue that
   charges closing orders can still refuse it.
5. **Losses since the snapshot.** It counts your fills at the mark. After fills at worse
   prices, take a new one.
6. **The market's rules.** Round down to `rules().step_size`, and keep within its smallest and
   largest order. On spot, also check in `rules()` that the market takes orders.
7. **Everything after `as_of`.** The venue has the last word on every order.

## Several orders from one snapshot

On a margin or perpetual market, with a fresh snapshot, keep the sum of the `hold` of your
orders within the free collateral. They then fit in any order. **Size the orders that close
first:** they are offered in full whatever is left for them. Then take what they hold off
`funding.free_collateral`, with `dataclasses.replace`. For a long position:

```python
from dataclasses import replace

ask = margin.available_qty('sell', Decimal('3210'), position)  # closes
held = margin.hold(-ask, Decimal('3210'), position).amount
free = margin.funding.free_collateral - held
rest = replace(margin, funding=replace(margin.funding, free_collateral=free))
bid = rest.available_qty('buy', Decimal('3190'), position)
```

- Give an order against your position the `position` less what the others close, so that
  together they close it once. One that adds to it takes the whole position.
- Orders that open on the same side also share `limits`: take `max(price, mark)` times what
  the first one opens off that side.
- If your position grew since the snapshot, `available_qty` counts the margin it used and
  `hold` does not. Take a new one before adding up.

## Replacing an order

Where resting orders hold margin, the snapshot still counts that of the order you replace.

- **To replace it at once,** size the new order from the snapshot: it offers too little, not too
  much. Keep what the old order closes in `position`. The old one can fill first, so send a
  new one that must only close as reduce-only.
- **To use its margin,** cancel it, wait until it is gone, count its fills in your position,
  and take a new snapshot with `ttl=None`.

## Coverage

A venue supports `margin()` where its account reads were checked to give a sound answer.
Elsewhere it raises `NotSupported`: it does not guess. A venue package older than its
support raises it too.

Requests are per snapshot: for one market, then for N markets of one account under one `ttl`.
With `ttl=None`, every snapshot sends those of one market. "+1 a minute" is a slower
read of the venue's own. Listings that a venue reuses are extra.

Every supported row was checked against the venue's documentation and with simulated answers,
the perpetual ones also with a simulation of the venue's margin rules where it publishes them.
**None was checked with orders on a live account.** On Lighter, two of its rules for resting
orders were checked on its testnet.

### Spot

| Venue | Account | Refused | Requests: 1, N |
| --- | --- | --- | --- |
| Aster | Spot wallet | Testnet | 1, 1 |
| Backpack | Unified | | 3, 3 |
| BingX | Spot wallet | | 1, 1 |
| Bitget | Unified | Futures positions, margin in use, debts, or a bonus in either coin | 1, 1 |
| Bitget | Classic | Part of a coin restricted for copy trading | 1, 1 |
| Gate | Classic | Pairs paid in several currencies | 1, 1; +1 a minute |
| GRVT | Spot wallet | | 2, 2 |
| Hyperliquid | All but portfolio margin | An open perpetual position backed by either token, unless the two wallets are separate | 1 + D, 1 + D; +2 a minute |
| KuCoin | Classic | | 1, 1 |
| KuCoin | Unified | Debts, margin in use or futures positions | 3, 3 |
| Lighter | Unified | Any open order; coins other than USDC that back perpetuals | 1, 1; +1 a minute |
| margin.trade | Spot wallet | | 1, 1 |
| Nado | Unified | A short perpetual position | 1, 1 |
| OKX | Spot and futures modes | Automatic borrowing, debts, a trading bonus or copy trading in either currency | 1, 1; +1 every 5 minutes |
| Pacifica | Unified | Margin in use or a loan while spot assets count as collateral | 2, 2 |

D is the number of Hyperliquid dexes whose collateral is one of the pair's tokens.

### Perpetuals

All are for cross margin. An isolated position or setting is refused.

| Venue | Refused | Turns around | Requests: 1, N | Limits older than `as_of` |
| --- | --- | --- | --- | --- |
| dYdX | A child subaccount with a position in the parent's market; an isolated market sharing a subaccount; below initial margin; markets not active | yes | 4, 4 | no |
| Extended | A negative available balance; margin ratio above 66%; markets not active; a position larger than one order may be | yes | 5, 5 | no |
| Hyperliquid | Accounts that are not unified | no | 3 + D, 2 + N + D; +2 a minute | Leverage tiers: read once per client |
| Lighter | Open orders that use more margin than is free, in other markets or on the side that closes the position; any for binary options, or read without an API key or auth token; collateral other than USDC; below initial margin; leverage above the market's maximum; markets not active; a position larger than one order may be | yes | 3, 3; +1 a minute | Largest order: up to 1 minute |
| margin.trade | Any open perpetual order; leverage above any tier's maximum | no | 3, 2 + N | None published |
| Nado | Any spot asset but USDT0; markets not live or that only take isolated orders | no | 4, 4; +2 a minute; +1 per position | The cap itself: up to 1 minute |
| OKX (USDT swaps) | Other modes than futures with net positions; copy trading; leverage above the market's maximum; markets with an open-interest cap | yes | 6, 5 + N; +1 every 5 minutes | Leverage tiers: up to 1 hour |
| Ondo Perps | Markets not trading; free margin below what the position takes; markets at their open-interest cap | no | 5 or 6, 5 or 6 | Largest position and brackets: up to 1 hour |
| Phoenix | Accounts that may not add risk or that quote with splines; markets not active or that only take isolated positions | yes | 2, 2; +1 a minute | First leverage tier: up to 1 minute |
| RISEx | Any open order; leverage above the market's maximum; markets not active or reduce-only | no | 5, 4 + N | no |

D is the number of Hyperliquid dexes with the market's collateral token. Its N is for markets
of one dex: those of different dexes do not share their account reads, and send 3 + D each.

Per venue:

1. **Nado:** resting orders hold nothing, on spot and on perpetuals, so what is free still
   counts what they will use: leave room for yours. While you hold a perpetual position, a
   snapshot also fails with `ApiError` until Nado's archive has your last fill.
2. **Ondo Perps:** a position limit set for one account alone is not read. Whether a market
   trades is read at most once an hour.
3. **Phoenix:** nothing opens on a side where an order of yours rests, nor beyond the first
   leverage tier.
4. **OKX:** the value of one order also has a maximum, `maxLmtAmt` in `rules().details`. On
   swaps, nothing opens on a side where a reduce-only order rests.
5. **Lighter:** the value of one order has a maximum, `order_quote_limit` in
   `rules().details`. A spot sell can be worth more, and so can an order more than 5%
   above the mark that closes a perpetual position. Lighter itself refuses such a buy sent
   alone, but not one placed together with others. How resting orders count on its perpetuals
   is [below](#resting-orders-on-lighter).
6. **RISEx:** it charges the largest loss beyond the mark among a side's orders on all of that
   side. For several orders on one side, add `quantity × (largest loss - own loss)` to the
   `hold` of each, and keep that sum within the free collateral.
7. **dYdX:** the maximum leverage comes from the market list read before the snapshot. When
   open interest fell since, the first snapshot can offer less than dYdX allows. As on Nado,
   resting orders hold nothing: leave room for yours.

### Resting orders on Lighter

Lighter checks a new perpetual order against the ones that rest, but its account figures leave
them out. The snapshot reads them, for all markets in one request, and counts them by
[Lighter's formula](https://docs.lighter.xyz/trading/order-types-and-matching#order-margin) or
higher.

- **Bids and asks count apart.** A bid that uses all your margin leaves nothing for another
  bid, and all of it for an ask. `funding.free_collateral` is what the side with more room has.
  `limits` holds the other side back.
- **To quote both sides at full size,** place one, take a new snapshot, then place the other.
  Two quotes sized from one snapshot share its free collateral, as in
  [Several orders](#several-orders-from-one-snapshot).
- **Orders that close your position** use its margin first. Lighter accepts a plain one with
  nothing free.
- **Other markets** take the larger of their two sides off both sides here.
- **Counted higher than Lighter may:** a partly filled order at its full size, and an order
  priced below the mark at the mark. One priced beyond the mark also counts what it would
  lose on filling. A spot bid takes off the USDC that it locks.
- **On a market with an open-interest cap,** what each side's orders use, times the leverage,
  also comes off that side's `limits`, although Lighter counts them only when they fill.
- **Untriggered stops and take-profits count as well,** although the testnet did not count
  them. A stop and a take-profit for one position use about that position's margin on the side
  that closes it. Where less than that is free, the snapshot is refused.
- **Isolated markets** take their larger side in full, also when it closes a position.

That bids and asks count apart, and that a plain closing order needs no margin, were checked on
Lighter's testnet only.

The orders are read before the position, so one that fills in between counts twice until the
next snapshot. **An order placed or modified after the list was read is not counted.** The
snapshot raises `MissingData` only when the account then has more orders than the list: one
that replaced another goes unnoticed, and the snapshot can offer too much. With a `ttl`, that
can last until the stored list is that old, so use `ttl=None` after placing, modifying or
replacing orders.

Under one `ttl`, take the perpetual snapshots before the spot ones. After a spot snapshot, a
perpetual one reads the account again, since the stored answer is older than the orders.

The orders are private. A client with only an account index or an address gets a snapshot while
no order is open. It sends 2 requests instead of 3.

### Not supported

| Venue | Kind | Why |
| --- | --- | --- |
| Aster | Perpetuals | It can hold more margin for a sell than the order's own price needs, and no published figure says when. On its testnet, an ETH sell at 1,600 was held as if at 1,800 |
| Backpack | Perpetuals | Its position read does not say whether a position is isolated |
| BingX | Perpetuals | It does not say in which currency some contracts are priced, nor what its limits count |
| Bitget | Perpetuals, margin | It names safety ratios in its margin formula without publishing them, and its reads leave out a funding reserve |
| Bitstamp | Spot | It does not document whether the available balance falls when a perpetual uses it as collateral |
| Bybit | Spot, perpetuals | The free balance read ignores debts; the pool's collateral ID, risk limits and order fees are not read |
| edgeX | Perpetuals | It does not document how a new order is margined |
| EVEDEX | Perpetuals | The leverage that applies to the next order cannot be told with certainty |
| Gate | Perpetuals | Its documentation is not consistent on what the available figures count |
| GMX, gTrade | Perpetuals | Each position or trade has a collateral of its own |
| GRVT | Perpetuals | Its risk brackets and the account's margin mode are not read |
| Kraken | Spot, perpetuals | A Unified Wallet, where balances also back futures, cannot be detected; margin schedules are not read beyond the first tier |
| KuCoin | Perpetuals | Its largest order follows a risk curve that is not read; a unified pool is in USD, without a rate to the quote |
| OKX | X-Perps | It does not document which balances margin them |
| Pacifica | Perpetuals | It does not say whether an order that closes a position needs free margin |
| Binance, Bit2Me, Coinbase, Deribit, MEXC | All | The SDK does not read the balances or positions it needs there |
| Bitstamp | Perpetuals | Public data only |

Isolated margin is not supported on any venue, nor is portfolio margin.

<!-- next -->

---

← [Collateral & Risk](collateral.md) · **Next:** [Streaming](streaming.md) →

<!-- /next -->
