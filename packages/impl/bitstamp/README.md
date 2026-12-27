<p align="center">
  <a href="https://tribulnation.com/sdk/docs/market/implementations/bitstamp">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://tribulnation.com/media/lockups/bitstamp-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://tribulnation.com/media/lockups/bitstamp-light.svg">
      <img alt="Tribulnation SDK Bitstamp" src="https://tribulnation.com/media/lockups/bitstamp-light.svg" width="520">
    </picture>
  </a>
</p>

<p align="center">
  <em>Tribulnation SDK implementation for Bitstamp spot markets and perpetual market data.</em>
</p>

Public market data of [Bitstamp](https://www.bitstamp.net/)'s spot markets and linear
perpetuals, and spot balances, fees and orders, built on `typed-bitstamp`. No Report, Wallet
or Earn.

> **Run on a real account, in December 2026:** the requests behind spot `fees`, `balances` and
> `query_order`, a `POST_ONLY` order that rested and was cancelled, and small `MARKET` orders,
> filled and unfilled. `open_orders` was only seen empty. Resting `LIMIT` orders,
> `replace_order`, `cancel_open_orders`, partial fills and refused orders have not been seen.
> Perpetuals are public data only.

Install with `pip install tribulnation-bitstamp`, or with SDK 5.2.0 or later:
`pip install 'tribulnation-sdk[bitstamp]'`.

```python
from tribulnation.bitstamp import BitstampMarket

async with BitstampMarket.new() as venue:
  perp = await venue.perp_exchange('perp')
  market = await perp.market('BTC/USD-PERP')
  book = await market.depth(levels=5)
```

Public data takes no credentials. An API key and its secret add the account:

```python
async with BitstampMarket.new(api_key='…', api_secret='…') as venue:
  spot = await venue.spot_exchange('spot')
  market = await spot.market('BTC/USD')
  balances = await market.balances()
  resting = await market.open_orders()
```

The environment is never read here; `MarketSDK` resolves `BITSTAMP_API_KEY` and
`BITSTAMP_API_SECRET`.

1. Two exchanges, `spot` and `perp`. Market ids are Bitstamp's names (`BTC/USD`,
   `BTC/USD-PERP`), not the symbols of its request paths (`btcusd`).
2. Order books: `depth` is the whole book, and `depth_stream` pushes full snapshots of
   at most 100 levels per side.
3. Tickers of every market in one request, and index, mark and open interest of every
   perpetual in `perp_stats`.
4. Candles in the six SDK intervals, and the index price of each perpetual.
5. The next funding and past rates of each perpetual. A positive rate is expected to mean
   that longs pay shorts: Bitstamp's API does not say who pays, so this is inferred from
   public data and not confirmed on an account.
6. Spot account: balances, fees, and open and closed orders by ID.
7. Spot orders: `LIMIT`, `POST_ONLY` and `MARKET` (an immediate-or-cancel limit at your
   price), cancels and replacements. An order is sent at most once. Never place or replace
   one inside `Context().retried(...)`: that can send a second order.
8. Spot `rules`: steps, minimum order value and assets. `fee_asset` is the counter currency:
   Bitstamp does not document it, but a real account was charged in it on buys and sales, in
   markets quoted in USD. On perpetuals `rules` raises `NotImplementedError`.
9. The account's fills raise `NotImplementedError`: Bitstamp does not say whether a fill was
   maker or taker.

See [Bitstamp Market](../../../docs/market/implementations/bitstamp.md) for account
configuration through `MarketSDK` and venue-specific semantics.
