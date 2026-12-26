<p align="center">
  <a href="https://tribulnation.com/sdk/docs/market/implementations/gtrade">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://tribulnation.com/media/lockups/gtrade-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://tribulnation.com/media/lockups/gtrade-light.svg">
      <img alt="Tribulnation SDK gTrade" src="https://tribulnation.com/media/lockups/gtrade-light.svg" width="520">
    </picture>
  </a>
</p>

<p align="center">
  <em>Tribulnation SDK implementation for gTrade perpetual markets.</em>
</p>

USDC-margined perpetual Market support, and Report snapshots, for
[gTrade](https://gains.trade/) on Arbitrum, built on `typed-gtrade`. Install with
`pip install tribulnation-gtrade`, or with the SDK: `pip install 'tribulnation-sdk[gtrade]'`.

```python
from tribulnation.gtrade import GTradeMarket

async with GTradeMarket.new() as venue:
  market = await venue.perp.market('arbitrum-usdc:BTC/USD')
  rules = await market.rules()
```

Market data needs no credentials. The trader's address adds its fills, a read-only API key
the other account reads, and an agent key with a node URL trades:

```python
venue = GTradeMarket.new(address='0x…')  # public fills
venue = GTradeMarket.new(address='0x…', api_key='gk_…')  # account reads
venue = GTradeMarket.new(  # trading
  address='0x…', agent_private_key='0x…', rpc_url='https://…'
)
```

The environment is never read here; `MarketSDK` resolves `GTRADE_ADDRESS`,
`GTRADE_API_KEY`, `GTRADE_AGENT_PRIVATE_KEY` and `GTRADE_RPC_URL`.

Before the first order, delegate to the agent, approve gTrade's contract to spend the
trader's USDC, and send the agent ETH for gas: the wallet must have about 0.0023 ETH per
order at the default `max_fee_per_gas`, although an order costs far less. Run one process
per agent key, and give every order your own `client_order_id`, so that you can retry it.

1. One exchange, `arbitrum-usdc`, with market ids like `arbitrum-usdc:BTC/USD`. Only
   markets quoted in USD, and only USDC as collateral.
2. Public data: discovery, rules, the last fill as ticker, index, mark and open interest,
   and a virtual order book (`depth`, `depth_stream`) with the prices a new trade would get
   at each size. It is indicative: nobody's orders rest there. No candles or funding.
3. Account: fees, positions, open orders, order queries, fills (history and stream), the
   USDC the wallet can spend and what it can open, and what the venue's caps leave.
4. Trading: `MARKET` orders and cancels, sent to gTrade's contract through your node, about
   10 calls each. An order against a position closes it, and none fills worse than its
   price. Tested on Arbitrum and its testnet; cancels on the testnet only.

`Report` snapshots one trader by address:

```python
from tribulnation.gtrade import Report

async with Report.new(address='0x…') as report:
  record = await report.snapshot()
```

See [gTrade Market](../../../docs/market/implementations/gtrade.md) for the setup, account
configuration through `MarketSDK` and venue-specific semantics.
