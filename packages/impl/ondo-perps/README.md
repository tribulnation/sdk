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
  <em>Tribulnation SDK implementation for Ondo Perps perpetuals and spot.</em>
</p>

Market data, account reads and trading on [Ondo Perps](https://ondoperps.xyz/)' perpetuals
and spot markets, built on `typed-ondo-perps`. No Report, Wallet or Earn.
Install with `pip install tribulnation-ondo-perps`.

```python
from tribulnation.ondo_perps import OndoPerpsMarket

async with OndoPerpsMarket.new(public=True) as venue:
  market = await venue.perp.market('XAU-USD.P')
  book = await market.depth(levels=5)
```

Candles, account reads and orders need an API key. The sandbox has its own accounts and keys:

```python
async with OndoPerpsMarket.new(api_key='...', api_secret='...', sandbox=True) as venue:
  market = await venue.perp.market('ETH-USD.P')
  order = await market.place_order({'type': 'LIMIT', 'price': '1400', 'qty': '0.01'})
  position = await market.perp_position()
  await market.cancel_order(order.id)
```

Left out, the key is read from `ONDO_PERPS_API_KEY` and `ONDO_PERPS_API_SECRET`, or on the
sandbox from `ONDO_PERPS_SANDBOX_API_KEY` and `ONDO_PERPS_SANDBOX_API_SECRET`.

1. Two exchanges, `perp` and `spot`. Market ids are Ondo Perps' names: `XAU-USD.P`,
   `SPY-USDC`. Perpetuals are quoted in USD and settle in USDC. Spot stocks and funds
   count shares, not tokens, and one token can be more than one share. The 13 such
   markets are not in the catalogue yet: see the page linked below.
2. Books hold at most 100 levels a side, and every stream message is a whole book.
3. Tickers of an exchange come in one request, without the sizes at the best prices.
4. Candles in the six SDK intervals, with base volume; periods without trades are included.
5. Funding is paid every hour, positive when longs pay.
6. `rules().fees` is the lowest tier of the fee schedule, `None` on the sandbox, and
   `fees()` the account's own rates.
7. `MARKET` orders are immediate-or-cancel limits at `price`. Placing an order answers what
   filled on arrival.
8. Perpetual margin is one cross-margin wallet, apart from the spot wallet.

Candles, account reads and orders were checked on the sandbox only. Not seen yet:
a spot fee other than zero and a maker fill.

See [Ondo Perps Market](../../../docs/market/implementations/ondo-perps.md) for account
configuration through `MarketSDK` and venue-specific semantics.
