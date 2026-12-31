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

The spot pairs and the USDT perpetuals on [Gate](https://www.gate.com/), built on
`typed-gate`. Install with `pip install tribulnation-gate`, or with the SDK:
`pip install 'tribulnation-sdk[gate]'`.

```python
from tribulnation.gate import GateMarket

async with GateMarket.new(public=True) as venue:
  perp = await venue.perp_exchange('perp')
  market = await perp.market('BTC_USDT')
  book = await market.depth(levels=5)
  funding = await market.next_funding()
```

`public=True` serves market data and reads no key. Account reads and trading need an API key
and its secret, passed or in `GATE_API_KEY` and `GATE_API_SECRET`. `testnet=True` uses Gate's
testnet, which has fewer perpetuals and needs its own key.

**Beta: only public market data has run against Gate.** Account reads and orders have
never run on a real or test account, only against a simulated Gate. They follow Gate's
documentation: start on the testnet, or with the smallest order.

Gate's EU site (gate.com/en-eu) offers no perpetuals. On 2026-12-27, its form for API keys had
no futures permission and showed no testnet keys.

1. Two exchanges: `spot`, and `perp` with the perpetuals settled in USDT. Market ids are
   Gate's own, and a pair and a contract can have the same one (`BTC_USDT`). Sizes are always
   in the base asset, never in contracts.
2. `depth` has at most 100 levels per side for a pair, because Gate serves deeper ones up to a
   minute late, and 300 for a contract. `depth_stream` has 400 for both, every 100 ms, or 50
   every 20 ms when `levels` is 2 to 50; `levels=1` reads the faster `book_ticker`, which sends
   nothing until the best bid or ask changes.
3. Candles go back 10,000 intervals: about 7 days of `1m`. Funding rates go back years.
4. `rules().fees` is `None`: Gate does not publish which accounts pay the rates it lists.
   `fees()` reads the account's own.
5. A perpetual's price must be near the mark: see `rel_min_price` and `rel_max_price` of
   `rules()`.
6. Perpetual orders, collateral and leverage need a classic account in one-way mode. On a
   unified account, or in hedge mode, they raise `NotImplementedError`, and so do the spot
   balances of a unified account. The package never changes a mode.
7. `MARKET` is an immediate-or-cancel limit at your price. A price or size off its step raises
   before anything is sent. `settings={'gate': {'reduce_only': True}}` only reduces a
   perpetual position.
8. A client order id is `t-` and 1 to 28 letters, digits, `_`, `-` or `.`.
9. Gate refuses an order that reaches it more than 5 seconds after it was sent, so keep the
   local clock right. An accepted one rests until it fills or is cancelled. No order is sent
   twice: when its outcome is unknown, the error names its client order id and says when to
   look for it.
10. `cancel_all_after` covers one market, from 5 seconds.

Not served: dated futures, contracts settled in BTC or USD1, unified accounts beyond the
above, orders in hedge mode, orders on pairs paid in one of several currencies (such as
`BTC_USD`), margin trading, requests with several orders (`place_orders` sends
each on its own) and orders over WebSocket.

See [Gate Market](https://github.com/tribulnation/sdk/blob/main/docs/market/implementations/gate.md)
for account configuration through `MarketSDK` and everything else that is Gate-specific.
