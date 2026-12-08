<!-- github-only -->
<table><tr>
<td align="center"><b>Docs</b></td>
<td align="center"><a href="market/index.md">Market</a></td>
<td align="center"><a href="earn/index.md">Earn</a></td>
<td align="center"><a href="wallet/index.md">Wallet</a></td>
<td align="center"><a href="report/index.md">Report</a></td>
<td align="center"><a href="reference/index.md">Reference</a></td>
<td align="center"><a href="https://tribulnation.com/sdk/docs/support">Support matrix</a></td>
</tr></table>
<!-- /github-only -->

# Tribulnation SDK

> One interface, every venue. Async, fully typed, decimal-precision Python for crypto trading and data.

## Why the SDK?

- **🎯 Swap venues by changing a string**: `Market`, `Wallet`, `Earn` and `Report` are abstract interfaces, so code written against them runs unchanged on every implemented venue, and on several accounts per venue side by side.
- **🛡️ Validated at the edge**: every implementation sits on our [Typed](/typed) clients, so venue responses are typed and validated before they reach you.
- **🔢 No raw primitives**: prices, sizes and fees are `Decimal`, timestamps are `datetime`, never `float` or epoch ints.
- **📊 Beyond trading**: `Report` reads balance and position history from exchanges *and* chains, `Earn` covers yield instruments, `Wallet` covers deposits and withdrawals.

## Installation

You need Python 3.10 or newer.

```sh
pip install 'tribulnation-sdk[hyperliquid,kraken]'
```

Each venue is a separate package, pulled in by its extra. See the
[support matrix](https://tribulnation.com/sdk/docs/support) for every venue and what it
supports.

## First call

Read Hyperliquid's BTC order book. Public data needs no keys. Create `main.py`:

```python
import asyncio

from tribulnation.sdk import MarketSDK, accounts


async def main():
  sdk = MarketSDK({'hyperliquid': accounts.Hyperliquid(public=True)})
  async with sdk:
    book = await sdk.depth('hyperliquid::BTC', levels=3)

  print('Hyperliquid BTC perpetual')
  for ask in reversed(book.asks):
    print('  ask', ask)
  for bid in book.bids:
    print('  bid', bid)
  print('spread:', book.best_ask.price - book.best_bid.price)
  print('price type:', type(book.best_bid.price).__name__)


asyncio.run(main())
```

Run it:

```sh
python main.py
```

```
Hyperliquid BTC perpetual
  ask [59161.0] 0.0015 ($88.74150)
  ask [59159.0] 0.00055 ($32.537450)
  ask [59158.0] 25.43577 ($1504729.281660)
  bid [59157.0] 21.22811 ($1255791.303270)
  bid [59156.0] 2.09762 ($124086.808720)
  bid [59155.0] 2.54615 ($150617.503250)
spread: 1.0
price type: Decimal
```

`accounts.Hyperliquid(public=True)` is an account without credentials, and
`'hyperliquid::BTC'` is a market ID: account, exchange (empty for the venue's default)
and market.

The [Tutorial](tutorial.md) explains this file line by line, then adds a second venue,
a config file, a live stream and credentials, one step at a time.

## Surfaces

- [Market](market/index.md): trading and market data
- [Earn](earn/index.md): yield-bearing instruments
- [Wallet](wallet/index.md): deposit/withdrawal methods
- [Report](report/index.md): current balances and historical transactions

## Reference

- [Async Usage](reference/async-usage.md): one-shot calls and `async with`
- [Error Handling](reference/error-handling.md): the `Error` hierarchy, shared across venues
- [Context, Logging & Retries](reference/context.md): opt-in logging and retries

## Support Matrix

Not every venue implements every surface yet. See the [support matrix](https://tribulnation.com/sdk/docs/support) for what's actually wired, per venue and per surface.

<!-- next -->

---

**Next:** [Tutorial](tutorial.md) →

<!-- /next -->
