<p align="center">
  <a href="https://tribulnation.com/sdk/docs/market/implementations/backpack">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://tribulnation.com/media/lockups/backpack-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://tribulnation.com/media/lockups/backpack-light.svg">
      <img alt="Tribulnation SDK Backpack" src="https://tribulnation.com/media/lockups/backpack-light.svg" width="520">
    </picture>
  </a>
</p>

<p align="center">
  <em>Tribulnation SDK implementation for Backpack.</em>
</p>

Tribulnation SDK implementation for [Backpack Exchange](https://backpack.exchange/) spot and
perpetuals: Market and Report support, built on `typed-backpack`. Install with
`pip install tribulnation-backpack`, or with the SDK: `pip install 'tribulnation-sdk[backpack]'`.

```python
from tribulnation.backpack import BackpackMarket

async with BackpackMarket.new() as venue:
  market = await venue.perp.market('SOL_USDC_PERP')
  book = await market.depth(levels=5)
```

Market data needs no credentials. An API secret adds account reads, orders and the fills
stream; the API key derives from it:

```python
venue = BackpackMarket.new(api_secret='...')
venue = BackpackMarket.new(
  api_secret='...', region='eu'
)  # an eu.backpack.exchange account
```

Pass the secret explicitly: no variable is read here.

1. Two exchanges, `spot` and `perp`, on the one account. Market ids are Backpack's symbols:
   `SOL_USDC` and `SOL_USDC_PERP`. Prices, collateral, PnL and funding are in `USDC`.
2. Tickers carry the last price and 24h volumes: Backpack publishes no bid or ask in bulk.
3. `MARKET` is an immediate-or-cancel limit at `price`, `LIMIT` is `GTC` and `POST_ONLY` a
   post-only `GTC`.
4. Only Backpack's documented refusals raise `OrderRejected`. After any other error the
   order may exist: check before sending it again.
5. `cancel_open_orders` also cancels the market's trigger orders.
6. Only cross margin is supported, not isolated positions.
7. Leverage is one setting for the whole account: `leverage()` reads it, and `set_leverage`
   is not supported.

Market data, account reads, orders, the fills stream and the report's snapshot are verified
live. `leverage`, `available_notional` and `funding_payments` have only run offline.

`Report` snapshots one account: every asset it holds, lends or owes, and its open
positions.

```python
from tribulnation.backpack import Report

async with Report.new(api_secret='...') as report:
  record = await report.snapshot()
```

See [Backpack Market](../../../docs/market/implementations/backpack.md) for account
configuration through `MarketSDK` and venue-specific semantics.
