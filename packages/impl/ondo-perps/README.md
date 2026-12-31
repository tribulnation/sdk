<p align="center">
  <a href="https://tribulnation.com/sdk/docs/market/implementations/ondo-perps">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://tribulnation.com/media/lockups/ondo-perps-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://tribulnation.com/media/lockups/ondo-perps-light.svg">
      <img alt="Tribulnation SDK Ondo Perps" src="https://tribulnation.com/media/lockups/ondo-perps-light.svg" width="520">
    </picture>
  </a>
</p>

<p align="center">
  <em>Tribulnation SDK implementation for Ondo Perps perpetuals.</em>
</p>

Market data, account reads and trading on [Ondo Perps](https://ondoperps.xyz/)' perpetuals,
built on `typed-ondo-perps`. No spot markets, Report, Wallet or Earn.
Install with `pip install tribulnation-ondo-perps`, or with the SDK:
`pip install 'tribulnation-sdk[ondo-perps]'`.

```python
from tribulnation.ondo_perps import OndoPerpsMarket

async with OndoPerpsMarket.new(public=True) as venue:
  market = await venue.perp.market('XAU-USD.P')
  book = await market.depth(levels=5)
```

Account reads and orders need an API key. The sandbox has its own accounts and keys:

```python
async with OndoPerpsMarket.new(api_key='...', api_secret='...', sandbox=True) as venue:
  market = await venue.perp.market('ETH-USD.P')
  order = await market.place_order({'type': 'LIMIT', 'price': '1400', 'qty': '0.01'})
  position = await market.perp_position()
  await market.cancel_order(order.id)
```

Left out, the key is read from `ONDO_PERPS_API_KEY` and `ONDO_PERPS_API_SECRET`, or on the
sandbox from `ONDO_PERPS_SANDBOX_API_KEY` and `ONDO_PERPS_SANDBOX_API_SECRET`.

1. One exchange, `perp`. Market ids are Ondo Perps' names, such as `XAU-USD.P`. Perpetuals
   are quoted in USD and settle in USDC.
2. Books hold at most 100 levels a side, and every stream message is a whole book.
   `depth_stream(levels=1)` reads the faster top-of-book channel, timed by the last change.
3. Tickers come in one request, without the sizes at the best prices.
4. Candles in the six SDK intervals, with base volume; periods without trades are included.
5. Funding is paid every hour, positive when longs pay.
6. `rules().fees` is the lowest tier of the fee schedule, `None` on the sandbox, and
   `fees()` the account's own rates.
7. `MARKET` orders are immediate-or-cancel limits at `price`. Placing an order answers what
   filled on arrival.
8. Margin is one cross-margin wallet, whatever the market.

Account reads and orders were checked on the sandbox only. Not seen yet: a maker fill.

See [Ondo Perps Market](../../../docs/market/implementations/ondo-perps.md) for account
configuration through `MarketSDK` and venue-specific semantics.
