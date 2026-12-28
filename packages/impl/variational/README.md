<p align="center">
  <a href="https://tribulnation.com/sdk/docs/market/implementations/variational">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://tribulnation.com/media/lockups/variational-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://tribulnation.com/media/lockups/variational-light.svg">
      <img alt="Tribulnation SDK Variational" src="https://tribulnation.com/media/lockups/variational-light.svg" width="520">
    </picture>
  </a>
</p>

<p align="center">
  <em>Tribulnation SDK implementation for Variational perpetuals and swaps.</em>
</p>

Trade [Variational](https://variational.io/)'s USDC perpetuals and swaps, built on
`typed-variational`. What needs an API key has run on testnet only: on mainnet the venue
gives API access to selected accounts for now.

```python
from tribulnation.variational import VariationalMarket

async with VariationalMarket.new(public=True) as venue:
  market = await venue.perp.market('BTC-PERP')
  book = await market.depth()
  funding = await market.next_funding()
```

1. One exchange, `perp`, with the venue's symbols as market ids: `BTC-PERP`, `XAU-SWAP`.
2. Without an API key: the market list, `depth`, `tickers` and `next_funding`.
3. With one (`VariationalMarket.new('your_private_key')`), also `rules`, `index`,
   `perp_stats`, orders, positions, margin and fills.
4. Variational has no order book. `depth` is made from its quotes for orders of 1,000,
   100,000 and sometimes 1,000,000 USDC. It is **indicative, not executable**, and usually
   up to 100 seconds old: check `Book.time`. A market without quotes, or with quotes more
   than 3 minutes old, raises `MissingData`.
5. What works without a key comes from Variational's older public API, which it plans to
   retire.
6. No streams, candles or funding history: the venue has none.
7. The venue allows 10 public requests in 10 seconds per IP address, and each reads every
   market. `depth` shares one for 2 seconds; to read `next_funding` of many markets, pass it a
   `ttl`.
8. An order fills whole or not at all, never worse than its price. `MARKET` is a limit order
   at `price`, cancelled if it has not filled in about two seconds. **Until then it can wait
   on the venue, and it keeps waiting if your process dies.**
9. `settings={'variational': {'reduce_only': True}}` makes an order reduce-only.
10. `cancel_open_orders` also removes the market's take-profit, stop-loss and stop-limit
    orders, which `open_orders` leaves out.
11. After a 429, or when the venue is overloaded or down, calls that need the API key raise
    `RateLimited` without sending anything until the venue's wait is over. A `MARKET` order
    under way waits instead. Public reads are not held back.
