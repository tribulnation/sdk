<!-- github-only -->
<table><tr>
<td align="center"><a href="../../index.md">Docs</a></td>
<td align="center"><b>Market</b></td>
<td align="center"><a href="../../earn/index.md">Earn</a></td>
<td align="center"><a href="../../wallet/index.md">Wallet</a></td>
<td align="center"><a href="../../report/index.md">Report</a></td>
<td align="center"><a href="../../reference/index.md">Reference</a></td>
<td align="center"><a href="https://tribulnation.com/sdk/docs/support">Support matrix</a></td>
</tr></table>
<!-- /github-only -->

# Phoenix Market

> Perpetuals on Solana. `tribulnation-phoenix`, venue name `phoenix`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Phoenix-specific.

Phoenix is a program on Solana. Its API answers reads, and an order is a Solana transaction
that you sign with your key and send through your own node. So an order waits until its
transaction lands, costs a little SOL, and can have an [unknown outcome](#unknown-outcomes)
for a minute or so.

**No order has been sent to Solana with it yet.** Orders were tested only on Phoenix's real
programs, copied to a local virtual machine; the client under it, `typed-phoenix`, has traded
small SOL orders on mainnet. See [what has not been tested](#not-tested).

## Account

Reads need no key. To trade you need:

1. **A Phoenix account.** Open one at [phoenix.trade](https://phoenix.trade/) with a Solana
   wallet, and deposit USDC. An order from a wallet without one raises `ApiError`, with
   nothing sent.
2. **A separate trading key**, which Phoenix calls the position authority. It trades for the
   wallet and cannot withdraw, though it can still lose the money by trading
   ([how to make one](https://tribulnation.com/typed/phoenix/how-to/trade-with-a-separate-key)).
   **Turn off its swaps when you make it.** Phoenix lets the key swap the collateral at any
   price, and so take it, unless the account's preference `DisablePositionAuthoritySwap` is
   set. New accounts have it; many older ones do not. The wallet sets it with typed-phoenix's
   `update_preferences(exchange, position_authority_swap=False)`.
   Always configure the wallet's `address` with it: without one, the client acts for the
   trading key's own wallet. The wallet's own key works too, and then `address` can be left
   out.
3. **A Solana mainnet node** of your own or a hosted one. Its URL often carries a key, so
   treat it as a secret: the package never logs it.
4. **A little SOL** at the trading key's own address. It pays the fee of every transaction,
   a fraction of a cent each, also of one that fails on the chain.

```toml
[accounts.phoenix]              # trading: a key and a Solana node
venue = "phoenix"
address = "$PHOENIX_ADDRESS"    # the wallet that owns the account, not the trading key's
private_key = "$PHOENIX_PRIVATE_KEY"  # in base58
rpc_url = "$PHOENIX_RPC_URL"

[accounts.phoenix-read]         # the same account, read only
venue = "phoenix"
address = "$PHOENIX_ADDRESS"
public = true
```

Every account read is public, so the wallet's `address` alone serves them, the fills stream
included. It defaults to `PHOENIX_ADDRESS`. Without one, a `public` account serves market
data only.

`private_key` and `rpc_url` are for orders. Unless the account is `public`, they default to
`PHOENIX_PRIVATE_KEY` and `PHOENIX_RPC_URL`, and a key without a node fails when the account
loads.

`priority_fee` is the SOL that each transaction pays to land sooner, on top of Solana's own
fee. It defaults to 0.00001.

## Examples

Market data, with no account at all:

```python
import asyncio
from tribulnation.sdk import MarketSDK, accounts

sdk = MarketSDK({'phoenix': accounts.Phoenix(public=True)})

async def main():
  book = await sdk.depth('phoenix:perp:SOL')
  print('best bid:', book.best_bid)
  print('best ask:', book.best_ask)
  print(await sdk.next_funding('phoenix:perp:SOL'))

asyncio.run(main())
```

An order, with the first account above in `sdk.toml`. It rests a bid 10% under the market,
then cancels it:

```python
import asyncio
from decimal import Decimal
from tribulnation.sdk import MarketSDK

sdk = MarketSDK.load('sdk.toml')

async def main():
  async with sdk:
    market = await sdk.market('phoenix:perp:SOL')
    rules = await market.rules()
    book = await market.depth(levels=1)
    placed = await market.place_order({
      'type': 'POST_ONLY',
      'qty': Decimal('0.1'),  # negative to sell
      'price': rules.trunc_price(book.best_bid.price * Decimal('0.9')),
      'client_order_id': market.random_client_order_id(),
    })
    print(placed.id, placed.filled_qty)
    await market.cancel_order(placed.id)

asyncio.run(main())
```

## IDs

- One exchange, `perp`. Market ids are Phoenix's symbols, unchanged and case-sensitive:
  `SOL`, `TSLA`, `kBONK`.
- The quote, funding and fee asset is `USDC`. Collateral can also be other assets, by symbol
  (such as `SOL`, `cbBTC` and `JitoSOL`).
- An order that rests or rested has its price and sequence number as its id, such as
  `100.5:2804`. One that never rested has the signature of its transaction.
- `query_order` and the cancels take both, and find the resting order of a signature, which
  needs the node. An order that never rested is found only by the client that sent it, for a
  day. A signature that the node does not know raises `NetworkError`: it may still land.

## Settings

Placing, cancelling and replacing read `settings['phoenix']`, and raise `ValueError` on a key
it does not have; other venues' keys are ignored. A cancel uses only `priority_fee`.

| Key | Type | Meaning |
| --- | --- | --- |
| `reduce_only` | `bool` | Only reduce the position: what exceeds it is not traded, and an order that would increase it raises `OrderRejected`. |
| `valid_for` | `timedelta` | About how long the order is valid. Defaults to 10 seconds for `MARKET`, and to no limit for `LIMIT` and `POST_ONLY`. |
| `priority_fee` | `Decimal` | SOL that each transaction of the call pays to land sooner. Defaults to the account's. |

```python
from datetime import timedelta
from decimal import Decimal
from tribulnation.sdk.market import Settings

settings: Settings = {
  'phoenix': {'valid_for': timedelta(seconds=30), 'priority_fee': Decimal('0.0001')}
}
```

- **`valid_for` also ends an order that rests.** Past it the order no longer fills, but
  until another order reaches it or you cancel it, `open_orders` can show it and `confirm`
  does not see it end.
- It is approximate: Phoenix counts Solana's slots, taken here as 0.22 seconds each, as
  measured in December 2026. When slots get slower, the order lasts longer.
- An order that lands too late does nothing, pays its fee and raises a `NetworkError` that
  says so.
- The fee is for the whole transaction, whatever the order's size. `replace_order` pays it
  twice, and `cancel_orders` once for every 20 orders.

## Orders

An order is one Solana transaction. The package builds it, signs it and sends it through your
node, and follows it until it lands. It never signs a transaction that Phoenix's API built,
and it has no withdrawals or transfers.

- `place_order` returns once the transaction has landed, and raises after up to two minutes.
- When Solana is busy a transaction can land late, or expire without landing: after about 35
  seconds, or once its `valid_for` has passed.
- `POST_ONLY` never takes: one that would raises `OrderRejected`. `MARKET` is Phoenix's own
  market order with `price` as the worst price: what cannot fill at it is dropped, and
  `filled_qty` can be 0.
- `filled_qty` is what filled on arrival. For an order that does not rest it is final. For
  one that rests, `confirm` waits until it ends and gives the whole fill.
- An order that would trade with your own resting order raises `OrderRejected`.
- Phoenix can drop what is left of an order that is too far from the market to rest. When
  nothing of it filled, it raises `OrderRejected`.
- `place_orders` sends one transaction for each order, at once, so the order in which they
  arrive is not fixed. `cancel_orders` cancels 20 in each. `cancel_open_orders` is one
  transaction, and leaves take profits and stop losses.
- `cancel_orders` waits for every transaction. When some orders are not proven cancelled, the
  error names them, and the others are.
- `replace_order` cancels, then places, in two transactions. It first checks the new order's
  size, price, settings and client order id: a wrong one raises and leaves the old order.
  After the cancel the old order is gone, whatever happens to the new one: an error of the
  new order that says that nothing was sent does not mean that the old one still rests.
- Markets that take isolated positions only raise `NotSupported`.
- Before each order or cancel the package reads the market list again, once for those that
  come within a second. While Phoenix refuses that read or does not answer, the last list
  serves: for a minute to place, and at any age to cancel.
- An order that takes a great many levels of the book, such as $1,000,000 in a thin market,
  can be refused with a Solana error, with nothing sent: it needs more computation than the
  package asks for. Split it.

### Unknown outcomes

| Error | Meaning |
| --- | --- |
| `OrderRejected` | Phoenix refused the order, by its own error: nothing rests or filled |
| `RateLimited` | Phoenix or the node limits calls: nothing was sent of that order |
| `NetworkError`: nothing was done | It ran out of time, landing too late or not at all: nothing was done, and it is safe to place again |
| `NetworkError`: nothing was sent | The node or Phoenix did not answer before the order was sent |
| `NetworkError`: outcome unknown | The order may rest, have filled or still land. The message names the transaction and the client order id |
| `ApiError` | Solana refused the transaction, as without SOL for the fee, or the order landed and placed nothing. The message says that nothing was done, or else that the order may rest |

**Bots should always pass their own `client_order_id`.** Phoenix accepts the same one twice,
so the client remembers those it sent: placing the same order again with the same id returns
the first order, or finds out what became of it, and never sends a second one. Without an id
each call is a new order, also when [`Context`](../../reference/context.md) retries it.

- The id is free again once nothing was placed.
- The client forgets an order a day after its outcome is known, and never one whose outcome is
  unknown. Settle those within a day: later the node may have dropped the block, and the
  outcome stays unknown.
- Another client does not know the ids, nor the same program after a restart. Then
  `open_orders` shows what rests and `trades_history` what filled. Each order's transaction is
  logged before it is sent, at `INFO` level: a cancel of that signature cancels the order it
  left resting.

## Semantics

- Everything is about the wallet's cross-margin account. Phoenix keeps each isolated position
  in another account of the wallet, which only the [Report](../../report/index.md) reads.
- A wallet can open more than one trader account on Phoenix, each with its own cross margin
  and isolated positions. Few do. Only the first one is read and traded: **what the others
  hold is in neither the Market nor the Report**.
- `markets()` lists the markets that take orders. `rules().api` is false for one that takes
  isolated positions only, or post-only orders only. Phoenix has no minimum order.
- `depth` has no `time`. Every `depth_stream` message is a whole book, with its time to the
  second, and consumers of one market share one subscription.
- Tickers carry only the 24h volumes: Phoenix publishes no last price, bid or ask in bulk.
  Use `depth` for the top of the book.
- Candles serve `1m`, `5m`, `15m`, `1h`, `4h` and `1d`. Those without a trade are left out:
  Phoenix sends them at its mark price, or with another exchange's prices for the time before
  it listed the market.
- Funding settles hourly. `next_funding` and the funding in `perp_stats` are Phoenix's
  estimate for the hour under way, positive when longs pay; `funding_rates` holds the settled
  rates. `funding_payments` are positive when received.
- `trades_history` and `funding_payments` page back from now, since Phoenix does not filter
  them by time: an old range of a busy wallet takes many requests. For a range with taker
  fills, `trades_history` also reads the orders that ended since, cancelled ones included, to
  find theirs: for a wallet that cancels thousands an hour that takes minutes.
- A maker fill in `trades_history` has its `order_id`, and its `client_order_id` when this
  client sent the order in the last day, or when its order was read for a taker fill.
  Otherwise that is `None`.
- In `trades_stream` only the taker fills of orders that this client sent in the last day name
  their order. Every other fill has no `order_id`, maker fills included: Phoenix does not say
  it there. `trades_history` does, except for the taker fills of an order that still rests.
- While an order rests, its size and fill leave out what it filled on arrival, unless this
  client sent it in the last day. Once it has ended they are whole. One that was just placed
  or has just ended can be missing from `query_order` for a moment.
- A resting reduce-only order shrinks when the position does. That is no fill: its size is
  then what it filled and what is left. What it filled is read from the account's fills, back
  to the one that opened the position or to when this client sent the order. That can lag for
  a moment, and is slow for a position with thousands of fills.
- `query_order` of an unknown id, or of an old one that this client did not send in the last
  day, reads back through the ended orders until it finds it.
- `open_orders` leaves out take profits and stop losses.
- `fees()` is the market's rates times the account's own multipliers. `rules().fees` is the
  market's.
- Collateral is one cross pool, whatever the market, and `collateral_id()` is
  `<account>:perp`. Its equity discounts collateral that is not USDC, as Phoenix does to
  liquidate, and its `leverage` is the positions' value over that equity.
- Phoenix has no leverage setting. `leverage()` is the most the market gives a position of
  the size held, which falls as it grows, and `set_leverage` raises `NotSupported`.
- `remaining_position_limit` is the room under the market's open-interest cap at the mark
  price. It is the same for everyone, and in both directions.
- Phoenix limits how often it is read. A read over the limit waits as Phoenix asks, for up to
  a minute, then raises `RateLimited`.

## Not tested

Phoenix has no testnet. Every read is checked on mainnet, by address (2026-12-27). Placing,
cancelling and replacing orders ran only on a local copy of its programs, with a made-up
trader. So these are not known:

- Anything about an order on Solana itself: how long it takes to land, how often it expires
  when the network is busy, and how soon it shows in `open_orders` and `query_order`.
- How hosted nodes behave: their limits, and how long they remember a transaction.
- An order refused by the market's open-interest cap, which should raise
  `OpenInterestCapped`.
- In the reads: a maker fill in `trades_stream` and a market that is not active. None was
  seen.

<!-- next -->

---

← [Pacifica Market](pacifica.md) · **Next:** [RISEx Market](risex.md) →

<!-- /next -->
