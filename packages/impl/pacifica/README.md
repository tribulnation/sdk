<p align="center">
  <a href="https://tribulnation.com/sdk/docs/market/implementations/pacifica">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://tribulnation.com/media/lockups/pacifica-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://tribulnation.com/media/lockups/pacifica-light.svg">
      <img alt="Tribulnation SDK Pacifica" src="https://tribulnation.com/media/lockups/pacifica-light.svg" width="520">
    </picture>
  </a>
</p>

<p align="center">
  <em>Tribulnation SDK implementation for Pacifica.</em>
</p>

Tribulnation SDK implementation for [Pacifica](https://pacifica.fi/) spot and perpetuals:
Market and Report support, built on `typed-pacifica`. Install with
`pip install tribulnation-pacifica`, or with the SDK: `pip install 'tribulnation-sdk[pacifica]'`.

```python
from tribulnation.pacifica import PacificaMarket

async with PacificaMarket.new() as venue:
  market = await venue.perp.market('BTC')
  book = await market.depth(levels=5)
```

Every account read is public, keyed by the account's address. A private key also places
and cancels orders and sets leverage:

```python
venue = PacificaMarket.new(address='...')  # account reads only
venue = PacificaMarket.new(
  address='...', private_key='...', network='testnet'
)  # trading
```

The key is the account's own, or an agent key bound to it. With an agent key the
`address` is required: without it, the client acts on the agent key's own address. An agent
key is not trade-only at Pacifica: it can also request withdrawals to the account's own
address and deposit the account's funds into any vault, including somebody else's.
`api_key` only raises the rate limits. Pass credentials explicitly: the only variable read
here is the client's fallback for `api_key`, `PACIFICA_API_KEY` (`PACIFICA_TESTNET_API_KEY`
on testnet).

1. Two exchanges, `spot` and `perp`, on the one account. Market ids are Pacifica's symbols,
   case-sensitive: `SOL-USDC` on spot, `BTC` or `kBONK` on `perp`. Prices,
   collateral, PnL and funding are in `USDC`, and so are fees, except that a spot buy pays
   its fee in the asset bought.
2. Pacifica counts both sides of each trade and position. Candle volume, 24h volume and
   open interest are halved here, so they are half of what its site shows.
3. Books hold at most 10 levels a side; `depth_stream(levels=1)` reads the faster `bbo`
   channel, whose first book waits for a change. Tickers carry only the 24h quote volume:
   Pacifica publishes no last price, bid or ask in bulk.
4. `MARKET` is an immediate-or-cancel limit at `price`, `LIMIT` is `GTC` and `POST_ONLY` is
   `ALO`. Placement answers only an order id, so `filled_qty` needs `confirm`. A
   `POST_ONLY` order that would take is accepted, then rejected: `place_order` does not
   raise, and `query_order` shows it inactive with nothing filled.
5. `cancel_open_orders` also cancels the market's stop, take-profit and TWAP orders.
6. `query_order` answers for any account's order: Pacifica does not say whose it is.
7. Pacifica lends USDC by itself: a spot buy can spend more than the account's USDC when it
   has spot collateral, and the balance goes negative. The `free` of `balances` is at most
   the USDC held.
8. Accounts holding an isolated position raise `NotImplementedError` from `perp_collateral`,
   `available_notional` and snapshots.

`Report` snapshots one account by address: its USDC balance before unrealized PnL, its spot
balances and its open positions. Deposits Pacifica holds back over its deposit cap are left
out.

```python
from tribulnation.pacifica import Report

async with Report.new(address='...') as report:
  record = await report.snapshot()
```

See [Pacifica Market](../../../docs/market/implementations/pacifica.md) for account
configuration through `MarketSDK` and venue-specific semantics.
