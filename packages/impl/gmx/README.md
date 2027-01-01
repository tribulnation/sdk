<p align="center">
  <a href="https://tribulnation.com/sdk/docs/market/implementations/gmx">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://tribulnation.com/media/lockups/gmx-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://tribulnation.com/media/lockups/gmx-light.svg">
      <img alt="Tribulnation SDK GMX" src="https://tribulnation.com/media/lockups/gmx-light.svg" width="520">
    </picture>
  </a>
</p>

<p align="center">
  <em>Tribulnation SDK implementation for GMX perpetual markets.</em>
</p>

USDC-margined perpetual Market support, and Report snapshots, for [GMX](https://gmx.io/) on
Arbitrum, built on `typed-gmx`. Install with `pip install tribulnation-gmx`, or with the SDK:
`pip install 'tribulnation-sdk[gmx]'`.

**Orders have run on GMX's testnet only, with small sizes. None has been placed on Arbitrum itself.**
Market data is tested on both. Start on the testnet, or with a small order.

```python
from tribulnation.gmx import GMXMarket

async with GMXMarket.new() as venue:
  # ETH/USD [WETH-USDC]
  market = await venue.perp.market('arbitrum-usdc:0x70d95587d40A2caf56bd97485aB3Eec10Bee6336')
  rules = await market.rules()
```

Market data needs no credentials. A wallet's address reads its account, and its private key also
trades:

```python
venue = GMXMarket.new(address='0x…')  # account reads
venue = GMXMarket.new(private_key='0x…')  # trading
venue = GMXMarket.new(venue='gmx_testnet', private_key='0x…')  # GMX's testnet
```

The environment is never read here; `MarketSDK` resolves `GMX_ADDRESS`, `GMX_PRIVATE_KEY` and
`GMX_RPC_URL`.

Before the first order:

1. Send native USDC on Arbitrum to the wallet, and approve GMX's router to spend it.
2. Keep USDC for fees besides the collateral. Each order pays one, closes too: about 0.28 USDC to
   open and 0.42 to close, whatever the size, plus 0.04% or 0.06% of the size. **Without USDC in
   the wallet you can only close [through your own node](#through-your-own-node).** Part of the fee
   comes back as WETH and ETH, which stay in the wallet.
3. Keep some ETH, about 0.002, for the approval and for that second way to close.

Opening needs a leverage first. `price` is the worst price you accept:

```python
from datetime import timedelta
from decimal import Decimal

await market.set_leverage(Decimal(5))
order = {'type': 'MARKET', 'qty': 0.05, 'price': 1610, 'client_order_id': my_id}
response = await market.place_order(order, confirm=timedelta(seconds=30))
```

**Give every order a `client_order_id` of your own, and save it with the order.** After a
`NetworkError` the order may still execute: place exactly the same order again with the same id,
and it cannot execute twice. After a crash, wait a few seconds and look at the position first,
because GMX may not show an order it has just received. An
`rpc_url` of your own must serve `eth_getLogs` over a day, or orders with an id are refused. `OrderRejected` means that nothing filled.

### Through your own node

By default GMX's API sends your orders. With `route: 'rpc'` the wallet sends its own transaction
through `rpc_url` instead, and pays in ETH:

```python
await market.place_order(order, settings={'gmx': {'route': 'rpc', 'reduce_only': True}})
await market.cancel_order(id, settings={'gmx': {'route': 'rpc'}})
```

1. **A close works with GMX's API down and without USDC in the wallet.** It still needs your node
   and GMX's price oracle, which is another server. An open still needs the API.
2. It costs ETH: about 0.0003 for an order on Arbitrum at the gas price of 2026-12-28, by GMX's
   published gas figures, part of which comes back. A cancel or an approval costs only gas.
3. **An order never changes route by itself.** After a `NetworkError` place the same order again
   with the same id, by the same route.
4. A new client can refuse a close that has an id for its first 90 seconds, while GMX's API is down:
   try again, or leave the id out.

What it covers:

1. One exchange, `arbitrum-usdc`, with the address of the pool's market token as market id:
   `arbitrum-usdc:0x70d95587d40A2caf56bd97485aB3Eec10Bee6336` is `ETH/USD [WETH-USDC]`. GMX's
   name of a market is in `rules().details['market']['symbol']`. Only pools with USDC as their
   short token. An asset can have several, each with its own position.
2. Public data: discovery, rules, the last fill as ticker, index and open interest, the room left
   on each side, and GMX's price impact as an order book (`depth`, `depth_stream`). It is
   indicative and for opening: nobody's orders rest there. The testnet has none. No candles or
   funding: longs and shorts pay different rates, which are in `rules().details`.
3. Account: fees, positions, open orders, order queries, fills (history and stream), and the USDC
   the wallet can spend.
4. Trading: `MARKET` orders, and cancels of limit and stop orders placed elsewhere. An order
   against a position closes it and never opens the other side. With
   `settings={'gmx': {'reduce_only': True}}` it only closes. An order that would pay more
   than `max_order_fee`, 2 USDC by default, to be sent and executed is refused, closes included.

Two risks to know before you open:

1. **No order fills worse than its price, but that does not cover the swap of a long's profit into
   USDC**, which has no limit.
2. **In an unbalanced pool a close can be refused**, at any size and price, until other traders
   even it out.

Not served: placing limit orders, candles, funding history, approvals, adding or removing
collateral, and GMX on Avalanche and MegaETH.

`Report` snapshots one wallet by address:

```python
from tribulnation.gmx import Report

async with Report.new(address='0x…') as report:
  record = await report.snapshot()
```

See [GMX Market](https://github.com/tribulnation/sdk/blob/main/docs/market/implementations/gmx.md)
for the setup, what an order costs, account configuration through `MarketSDK` and venue-specific semantics.
