<p align="center">
  <a href="https://tribulnation.com/sdk/docs/market/implementations/bingx">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://tribulnation.com/media/lockups/bingx-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://tribulnation.com/media/lockups/bingx-light.svg">
      <img alt="Tribulnation SDK BingX" src="https://tribulnation.com/media/lockups/bingx-light.svg" width="520">
    </picture>
  </a>
</p>

<p align="center">
  <em>Tribulnation SDK implementation for BingX spot markets.</em>
</p>


Spot market data, account reads and trading on [BingX](https://bingx.com/), built on
`typed-bingx`. Install with `pip install tribulnation-bingx`.

```python
from tribulnation.bingx import BingXMarket

async with BingXMarket.new(public=True) as venue:
  spot = await venue.spot_exchange('spot')
  market = await spot.market('BTC-USDT')
  book = await market.depth(levels=5)
```

`public=True` serves market data without credentials. Account reads and trading need an
API key and its secret:

```python
venue = BingXMarket.new(api_key='...', api_secret='...')
```

1. One exchange, `spot`. Market ids are BingX's symbols (`BTC-USDT`).
2. `MARKET` is an immediate-or-cancel limit at your price. A price or size off its step
   raises, because BingX would cut it and accept the order.
3. BingX blocks a call for about 5 minutes after one request too many. Batches are sent in
   groups that stay within its limits; calls you make at the same time are not counted.
4. Fills go back 7 days.
5. Report, Wallet and Earn are not implemented.

Account reads and trading follow BingX's documentation and have not been checked against
the exchange yet.

See [BingX Market](../../../docs/market/implementations/bingx.md) for account
configuration through `MarketSDK` and venue-specific semantics.
