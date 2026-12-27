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
Market data is tested on both. Start with a small order.

```python
from tribulnation.gmx import GMXMarket

async with GMXMarket.new() as venue:
  market = await venue.perp.market('arbitrum-usdc:ETH/USD [WETH-USDC]')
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
   the wallet you cannot close.** Part of the fee comes back as WETH and ETH, which stay in the
   wallet.
3. Give every order your own `client_order_id`, so that you can retry it.

What it covers:

1. One exchange, `arbitrum-usdc`, with market ids like `arbitrum-usdc:ETH/USD [WETH-USDC]`: GMX's
   name, with its pool. Only pools with USDC as their short token.
2. Public data: discovery, rules, the last fill as ticker, index and open interest, the room left
   on each side, and GMX's price impact as an order book (`depth`, `depth_stream`). It is
   indicative and for opening: nobody's orders rest there. The testnet has none. No candles or
   funding: longs and shorts pay different rates, which are in `rules().details`.
3. Account: fees, positions, open orders, order queries, fills (history and stream), and the USDC
   the wallet can spend.
4. Trading: `MARKET` orders. An order against a position closes it, and none fills worse than its
   price. That price does not cover the swap of a long's profit into USDC, which has no limit. In
   an unbalanced pool a close can be refused, at any size and price, until other traders
   even it out.

`Report` snapshots one wallet by address:

```python
from tribulnation.gmx import Report

async with Report.new(address='0x…') as report:
  record = await report.snapshot()
```

See [GMX Market](../../../docs/market/implementations/gmx.md) for the setup, what an order costs,
account configuration through `MarketSDK` and venue-specific semantics.
