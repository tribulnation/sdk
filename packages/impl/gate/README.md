<p align="center">
  <a href="https://tribulnation.com/sdk/docs/support#gate">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://tribulnation.com/media/lockups/gate-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://tribulnation.com/media/lockups/gate-light.svg">
      <img alt="Tribulnation SDK Gate" src="https://tribulnation.com/media/lockups/gate-light.svg" width="520">
    </picture>
  </a>
</p>

<p align="center">
  <em>Tribulnation SDK implementation for Gate spot and perpetual markets.</em>
</p>

Market data of the spot pairs and the USDT perpetuals on [Gate](https://www.gate.com/), built
on `typed-gate`. Install with `pip install tribulnation-gate`.

```python
from tribulnation.gate import GateMarket

async with GateMarket.new(public=True) as venue:
  perp = await venue.perp_exchange('perp')
  market = await perp.market('BTC_USDT')
  book = await market.depth(levels=5)
  funding = await market.next_funding()
```

`public=True` serves market data and reads no key. `testnet=True` uses Gate's testnet, which
has fewer markets.

**Only market data is built.** Balances, positions, orders and fills raise
`NotImplementedError`.

1. Two exchanges: `spot`, and `perp` with the perpetuals settled in USDT. Market ids are
   Gate's own, and a pair and a contract can have the same one (`BTC_USDT`). Sizes are always
   in the base asset, never in contracts.
2. `depth` has at most 100 levels per side for a pair, because Gate serves deeper ones up to a
   minute late, and 300 for a contract. `depth_stream` has 400 for both, every 100 ms.
3. Candles go back 10,000 intervals: about 7 days of `1m`. Funding rates go back years.
4. `rules().fees` is `None`: Gate does not publish which accounts pay the rates it lists.
5. A perpetual's price must be near the mark: see `rel_min_price` and `rel_max_price` of
   `rules()`.
