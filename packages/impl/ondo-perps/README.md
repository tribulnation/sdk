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
  <em>Tribulnation SDK implementation for Ondo Perps perpetual and spot market data.</em>
</p>

Market data of [Ondo Perps](https://ondoperps.xyz/)' perpetuals and spot markets, built on
`typed-ondo-perps`. **For now the package gives market data only**, with an account's fees
and leverage: no trading, positions, balances or fills, and no Report, Wallet or Earn.
Install with `pip install tribulnation-ondo-perps`.

```python
from tribulnation.ondo_perps import OndoPerpsMarket

async with OndoPerpsMarket.new(public=True) as venue:
  market = await venue.perp.market('XAU-USD.P')
  book = await market.depth(levels=5)
```

Candles, fees and leverage need an API key, also for market data:

```python
venue = OndoPerpsMarket.new(api_key='...', api_secret='...')
sandbox = OndoPerpsMarket.new(api_key='...', api_secret='...', sandbox=True)
```

Left out, the key is read from `ONDO_PERPS_API_KEY` and `ONDO_PERPS_API_SECRET`, or on the
sandbox from `ONDO_PERPS_SANDBOX_API_KEY` and `ONDO_PERPS_SANDBOX_API_SECRET`.

1. Two exchanges, `perp` and `spot`. Market ids are Ondo Perps' names: `XAU-USD.P`,
   `SPY-USDC`. Perpetuals are quoted in USD and settle in USDC. A spot asset such as `SPY` counts
   shares, not tokens: see the page linked below.
2. Books hold at most 100 levels a side, and every stream message is a whole book.
3. Tickers of an exchange come in one request, without the sizes at the best prices.
4. Candles in the six SDK intervals, with base volume; periods without trades are included.
5. Funding is paid every hour, positive when longs pay.
6. `rules().fees` is the lowest tier of the fee schedule, `None` on the sandbox, and
   `fees()` the account's own rates.

See [Ondo Perps Market](../../../docs/market/implementations/ondo-perps.md) for account
configuration through `MarketSDK` and venue-specific semantics.
