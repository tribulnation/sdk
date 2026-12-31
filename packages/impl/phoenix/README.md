<p align="center">
  <a href="https://tribulnation.com/sdk/docs/market/implementations/phoenix">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://tribulnation.com/media/lockups/phoenix-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://tribulnation.com/media/lockups/phoenix-light.svg">
      <img alt="Tribulnation SDK Phoenix" src="https://tribulnation.com/media/lockups/phoenix-light.svg" width="520">
    </picture>
  </a>
</p>

<p align="center">
  <em>Tribulnation SDK implementation for Phoenix perpetual markets.</em>
</p>

USDC-margined perpetual Market support, and Report snapshots, for
[Phoenix](https://phoenix.trade/) on Solana, built on `typed-phoenix`. Install with
`pip install tribulnation-phoenix`, or with an SDK later than 5.3.0:
`pip install 'tribulnation-sdk[phoenix]'`.

**No order has been sent to Solana with it yet.** Reads run against the live venue. Orders
were tested only on Phoenix's real programs, copied to a local virtual machine. The client
under it, `typed-phoenix`, has placed, cancelled and filled small SOL orders on mainnet. Start
with small ones.

## Read a market

Market data needs no credentials:

```python
import asyncio
from tribulnation.phoenix import PhoenixMarket


async def main():
  async with PhoenixMarket.new() as venue:
    market = await venue.perp.market('SOL')
    book = await market.depth(levels=5)
    print('best bid:', book.best_bid)
    print('best ask:', book.best_ask)
    print(await market.next_funding())


asyncio.run(main())
```

Every account read is public too. With `PhoenixMarket.new(address='...')`, any wallet's
address, `perp_position`, `open_orders`, `trades_history` and the other account reads work,
and so does `trades_stream`.

## Place an order

An order is a Solana transaction, signed here and sent through your own Solana node. You need:

1. **A Phoenix account.** Open one at [phoenix.trade](https://phoenix.trade/) with a Solana
   wallet, and deposit USDC. The wallet's address is `address`.
2. **A separate trading key**, which Phoenix calls the position authority: it trades for the
   wallet and cannot withdraw
   ([how to make one](https://tribulnation.com/typed/phoenix/how-to/trade-with-a-separate-key)).
   Turn off its swaps when you make it: on many older accounts they are on, and with them the
   key can take the collateral.
   It is `private_key`, in base58. The wallet's own key works too, but it can withdraw.
3. **A Solana mainnet node.** Its URL is `rpc_url`, and often carries a key: keep it secret.
4. **A little SOL** at the trading key's own address. It pays a fee for each transaction, a
   fraction of a cent.

This rests a bid 10% under the market, then cancels it:

```python
import asyncio
import os
from decimal import Decimal
from tribulnation.phoenix import PhoenixMarket


async def main():
  async with PhoenixMarket.new(
    address=os.environ['PHOENIX_ADDRESS'],
    private_key=os.environ['PHOENIX_PRIVATE_KEY'],
    rpc_url=os.environ['PHOENIX_RPC_URL'],
  ) as venue:
    market = await venue.perp.market('SOL')
    rules = await market.rules()
    book = await market.depth(levels=1)
    placed = await market.place_order(
      {
        'type': 'POST_ONLY',
        'qty': Decimal('0.1'),  # negative to sell
        'price': rules.trunc_price(book.best_bid.price * Decimal('0.9')),
        'client_order_id': market.random_client_order_id(),
      }
    )
    print(placed.id, placed.filled_qty)
    await market.cancel_order(placed.id)


asyncio.run(main())
```

The package never reads the environment by itself. It has no withdrawals or transfers, and
signs only transactions it built.

## What is different here

1. `place_order` returns once its transaction lands, and gives up after two minutes. It can
   land late or not at all when Solana is busy; how long it takes there has not been measured.
   Two keys of `settings['phoenix']` help:
   - `valid_for`, a `timedelta`: about how long the order is valid, resting or not. It
     defaults to 10 seconds for `MARKET` and to no limit for the others. An order that lands
     later does nothing and raises a `NetworkError` that says that nothing was done.
   - `priority_fee`, a `Decimal`: SOL that each transaction pays to land sooner, cancels
     included. It defaults to the `priority_fee` of `PhoenixMarket.new`, 0.00001.
2. `OrderRejected` is always Phoenix's own refusal. A `NetworkError` leaves the outcome
   unknown, unless it says that nothing was sent or done. Place the same order again with the
   same `client_order_id` to find out: it never sends a second one. The client forgets the id
   when the program ends, and a day after the outcome is known.
3. The id of an order that rests is its price and sequence number, such as `100.5:2804`, and
   that of one that never rested is the signature of its transaction.
4. In `trades_stream`, only the taker fills of this client's own orders name their order:
   maker fills have no order id. `trades_history` has it.
5. An order that would trade with your own resting order is refused.
6. One exchange, `perp`. Market ids are Phoenix's symbols, case-sensitive: `SOL`, `TSLA`,
   `kBONK`. Prices, PnL, funding and fees are in `USDC`.
7. Everything is about the wallet's cross-margin account. Phoenix keeps each isolated
   position in another account, which only the Report reads. A wallet can open more trader
   accounts on Phoenix: only its first one is read and traded, by the Report too.
8. Tickers carry only the 24h volumes: Phoenix publishes no last price, bid or ask in bulk.
9. Phoenix has no leverage setting. `leverage` is the most the market gives a position of
   the size held.
10. Phoenix limits how often it is read. A read over the limit waits as Phoenix asks, for up
    to a minute, then raises `RateLimited`.

## Report

`Report` snapshots the wallet's first trader account, cross margin and every isolated position
that holds something: the USDC before unrealized PnL and unsettled funding, other collateral,
and the open positions. What a wallet holds in further trader accounts is not reported.

```python
from tribulnation.phoenix import Report

async with Report.new(address='...') as report:
  record = await report.snapshot()
```

See [Phoenix Market](../../../docs/market/implementations/phoenix.md) for account
configuration through `MarketSDK`, every error an order can raise, and what has not been
tested.
