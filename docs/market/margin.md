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
  qty = margin.available_qty('sell', price, position)
  hold = margin.hold(-qty, price, position)
```

- `available_qty(side, price, position)`: the most one order can have, in base units, never
  negative.
- `hold(qty, price, position)`: what an order of signed `qty` holds, as an amount of one
  [collateral ID](collateral.md#collateral-ids).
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

- Closing your position needs no margin. What it frees does not fund the other side, so an
  order that turns the position around opens only what the free collateral pays for.
- A unit that opens costs `max(price, mark) / leverage`, plus what it loses at once if it
  fills beyond the mark: `price - mark` for a buy, `mark - price` for a sell. Venues differ
  in how they margin an order. This covers each of them, so `hold` can say more than the
  venue holds.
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
2. **Your resting orders that close the position.** They use up what they close. Leave their
   quantity out of `position`, and take a new snapshot after every fill: the old one cannot
   see what changed behind them.
3. **Limits the venue does not publish.** `limits` is `None` there: unknown, not unlimited.
4. **Closing far beyond the mark.** A closing order that loses more than the margin it frees
   needs free collateral, which `available_qty` does not count.
5. **Losses since the snapshot.** It counts your fills at the mark. After fills at worse
   prices, take a new one.
6. **Everything after `as_of`.** The venue has the last word on every order.

## Coverage

A venue supports `margin()` where its account reads were checked to give a sound answer.
Elsewhere it raises `NotSupported`: it does not guess. A venue package older than its
support raises it too.

No venue supports it yet.

<!-- next -->

---

← [Collateral & Risk](collateral.md) · **Next:** [Streaming](streaming.md) →

<!-- /next -->
