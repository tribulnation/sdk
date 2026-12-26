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
  <em>Tribulnation SDK implementation for BingX spot markets and USDT-M perpetuals.</em>
</p>


Market data, account reads and trading on [BingX](https://bingx.com/), spot and USDT-M
perpetuals, built on `typed-bingx`. Install with `pip install tribulnation-bingx`, or with
the SDK: `pip install 'tribulnation-sdk[bingx]'`.

```python
from tribulnation.bingx import BingXMarket

async with BingXMarket.new(public=True) as venue:
  spot = await venue.spot_exchange('spot')
  market = await spot.market('BTC-USDT')
  book = await market.depth(levels=5)
  perp = await venue.perp_exchange('perp')
  funding = await (await perp.market('BTC-USDC')).next_funding()
```

`public=True` serves market data without credentials. Account reads and trading need an
API key and its secret:

```python
venue = BingXMarket.new(api_key='...', api_secret='...')
```

`demo=True` is BingX's demo trading: perpetuals only, with virtual money.

1. Two exchanges, `spot` and `perp`, the latter with the contracts settled in USDT and in
   USDC. Market ids are BingX's symbols (`BTC-USDT`).
2. `MARKET` is an immediate-or-cancel limit at your price. A price or size off its step
   raises, because BingX would cut it and accept the order.
3. BingX blocks a call for about 5 minutes after one request too many. Batches are sent in
   groups that stay within its limits; calls you make at the same time are not counted.
4. Fills go back 7 days, funding payments 3 months. Older ones are left out.
5. Perpetual orders need an account in one-way mode; BingX accounts seem to start in hedge
   mode, where orders raise. `settings={'bingx': {'reduce_only': True}}` only reduces.
6. Cross and isolated positions are supported. In multi-assets mode the pool's collateral and
   `available_notional` raise.
7. `trades_stream` is spot only.
8. Report, Wallet and Earn are not implemented.

Market data, account reads and spot orders are checked on the live exchange, and perpetual
orders and margin figures on demo trading. The page below says what is not checked yet.

See [BingX Market](../../../docs/market/implementations/bingx.md) for account
configuration through `MarketSDK` and venue-specific semantics.
