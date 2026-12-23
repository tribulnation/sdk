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
  <em>Tribulnation SDK implementation for Bitstamp spot and perpetual market data.</em>
</p>

Public market data of [Bitstamp](https://www.bitstamp.net/)'s spot markets and linear
perpetuals, built on `typed-bitstamp`. **For now the package gives public market data
only**: no account reads, no trading, and no Report, Wallet or Earn. Install with
`pip install tribulnation-bitstamp`.

```python
from tribulnation.bitstamp import BitstampMarket

async with BitstampMarket.new() as venue:
  perp = await venue.perp_exchange('perp')
  market = await perp.market('BTC/USD-PERP')
  book = await market.depth(levels=5)
```

It takes no credentials.

1. Two exchanges, `spot` and `perp`. Market ids are Bitstamp's names (`BTC/USD`,
   `BTC/USD-PERP`), not the symbols of its request paths (`btcusd`).
2. Order books: `depth` is the whole book, and `depth_stream` pushes full snapshots of
   at most 100 levels per side.
3. Tickers of every market in one request, and index, mark and open interest of every
   perpetual in `perp_stats`.
4. Candles in the six SDK intervals, and the index price of each perpetual.
5. The next funding and past rates of each perpetual, positive when longs pay. The sign is
   from [Bitstamp's FAQ](https://www.bitstamp.net/faq/pricing-index-and-funding-mechanism/);
   no charge has been observed on an account yet.
6. `rules` raises `NotImplementedError`: Bitstamp's API does not say which asset fees are
   charged in.

See [Bitstamp Market](../../../docs/market/implementations/bitstamp.md) for account
configuration through `MarketSDK` and venue-specific semantics.
