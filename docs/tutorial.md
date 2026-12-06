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

# Tutorial

This tutorial takes you from an empty folder to a live order book stream from two
venues, without an account or an API key. Each step is a complete file you can copy
and run, and each one builds on the last.

## 1. Install

You need Python 3.10 or newer. Make a folder, create a virtual environment and install
the SDK with the Hyperliquid and Kraken extras:

```sh
python -m venv .venv
source .venv/bin/activate
pip install 'tribulnation-sdk[hyperliquid,kraken]'
```

Each venue is a separate package, pulled in by its extra. The
[support matrix](https://tribulnation.com/sdk/docs/support) lists every venue and what it supports.

## 2. Read an order book

Create `main.py`:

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

Line by line:

1. `MarketSDK({...})` takes your accounts, keyed by a name you choose. Here the key is
   `hyperliquid`. The SDK has no built-in accounts: a venue you don't list can't be used.
2. `accounts.Hyperliquid(public=True)` is an account with no credentials. It can read
   public market data but not balances or orders.
3. `async with sdk:` opens connections as they are needed and closes them all when the
   block ends.
4. `sdk.depth('hyperliquid::BTC', levels=3)` fetches the top three levels of the book.
   The string is a market ID, `<account>:<exchange>:<market>`: account `hyperliquid`,
   Hyperliquid's default exchange (the empty segment) and market `BTC`, the BTC perpetual.
5. `book.bids` and `book.asks` are lists of entries with `price`, `qty` (in base units)
   and `notional`. Bids come best first, and so do asks, which is why the loop reverses
   them to print the book top-down. `book.best_bid` and `book.best_ask` are the first of
   each.
6. Prices and quantities are `Decimal`, so `best_ask.price - best_bid.price` is exact.

> [!TIP]
> In a notebook or a short script you can skip `async with`: every method works on an
> SDK you never entered, and the connections then stay open until the process exits.
> See [Async Usage](reference/async-usage.md).

## 3. Add a second venue

Now read Kraken's BTC perpetual next to Hyperliquid's. Create `two.py`; the lines marked
`# new` are the changes from `main.py`:

```python
import asyncio

from tribulnation.sdk import MarketSDK, accounts


async def main():
  sdk = MarketSDK({
    'hyperliquid': accounts.Hyperliquid(public=True),
    'kraken': accounts.Kraken(public=True),  # new
  })
  async with sdk:
    hl, kr = await asyncio.gather(  # new: both requests at once
      sdk.depth('hyperliquid::BTC', levels=3),
      sdk.depth('kraken:perp:PF_XBTUSD', levels=3),
    )

  for name, book in [('Hyperliquid', hl), ('Kraken', kr)]:
    print(f'{name:12} bid {book.best_bid.price}  ask {book.best_ask.price}')
  print('Hyperliquid bid - Kraken ask:', hl.best_bid.price - kr.best_ask.price)


asyncio.run(main())
```

```sh
python two.py
```

```
Hyperliquid  bid 59181.0  ask 59182.0
Kraken       bid 59166.0  ask 59167.0
Hyperliquid bid - Kraken ask: 14.0
```

Both books are the same `Book` type, so the comparison needs no venue-specific code.
The market part of the ID is the venue's own symbol: Kraken calls its BTC perpetual
`PF_XBTUSD` on its `perp` exchange. Each venue's page under
[Implementations](market/implementations/index.md) lists its exchanges and symbols.

## 4. Move the accounts to a config file

Listing accounts in code gets old once you have a few. Create `sdk.toml` next to your
scripts:

```toml
[accounts.hl]
venue = "hyperliquid"
public = true

[accounts.kraken]
venue = "kraken"
public = true
```

Each `[accounts.<key>]` table is one account. The key is yours to pick: this file names
the Hyperliquid account `hl`, so its markets are now `hl::BTC`.

Create `config.py`:

```python
import asyncio

from tribulnation.sdk import MarketSDK


async def main():
  async with MarketSDK.load('sdk.toml') as sdk:
    print('accounts:', await sdk.venues())
    book = await sdk.depth('kraken:perp:PF_XBTUSD', levels=1)
  print('Kraken best bid:', book.best_bid)


asyncio.run(main())
```

```sh
python config.py
```

```
accounts: ['hl', 'kraken']
Kraken best bid: [59215.0] 0.021 ($1243.5150)
```

`MarketSDK.load` reads the file and builds the same SDK you built by hand in step 3.

## 5. Stream the book

A one-off `depth` call is a snapshot. To follow the book as it changes, use
`depth_stream`. Create `stream.py`:

```python
import asyncio

from tribulnation.sdk import MarketSDK


async def main():
  async with MarketSDK.load('sdk.toml') as sdk:
    async with sdk.depth_stream('kraken:perp:PF_XBTUSD', levels=1) as books:
      count = 0
      async for book in books:
        print(f'{book.time:%H:%M:%S.%f}  bid {book.best_bid.price}  ask {book.best_ask.price}')
        count += 1
        if count == 5:
          break


asyncio.run(main())
```

```sh
python stream.py
```

```
10:51:25.206000  bid 59096.0  ask 59098.0
10:51:25.227000  bid 59095.0  ask 59096.0
10:51:25.235000  bid 59095.0  ask 59096.0
10:51:25.237000  bid 59095.0  ask 59096.0
10:51:25.238000  bid 59095.0  ask 59096.0
```

`depth_stream` is an async context manager: the subscription opens on entry and closes
on exit, here after five updates. `book.time` is the venue's timestamp for that book, in
UTC, or `None` on a venue that sends none. By default a slow consumer gets the latest book and skips the ones in between;
[Streaming](market/streaming.md) covers buffering and the other options.

Update rates differ by venue. Hyperliquid's default book feed, for example, pushes every
few seconds; its [implementation page](market/implementations/hyperliquid.md) shows how to
pick a faster feed.

## 6. Add credentials when you need them

Everything so far used public data. Balances, positions and orders need an account with
credentials. In `sdk.toml`, a value that starts with `$` is read from that environment
variable, so the secrets stay out of the file:

```toml
[accounts.hl]
venue = "hyperliquid"
address = "$HYPERLIQUID_ADDRESS"
private_key = "$HYPERLIQUID_PRIVATE_KEY"
```

Set the variables in your shell before you run a script. `MarketSDK.load` checks them as
it reads the file, so a missing one fails at once:

```
ValueError: Environment variable HYPERLIQUID_ADDRESS is not set
```

The fields differ per venue (an API key and secret on most exchanges, a wallet address
and key on Hyperliquid and dYdX). The venue's page under
[Implementations](market/implementations/index.md) lists them.

## Recap

1. `MarketSDK` takes your accounts, in code or from `sdk.toml`. It has none of its own.
2. A market ID is `<account>:<exchange>:<market>`, and the same calls work on any venue.
3. `public=True` accounts read market data without keys.
4. Prices and quantities are `Decimal`.
5. `async with` decides when connections close. Streams are always context managers.

## Where next

Guides, by task:

1. [Market Identifiers](market/identifiers.md) and [Hierarchy & Scoping](market/hierarchy.md):
   the full ID format, and working at the venue, exchange or market level.
2. [Your First Order](market/first-order.md): read the rules, size an order, place it,
   check on it and cancel it.
3. [Collateral & Risk](market/collateral.md): how close a perpetual position is to
   liquidation, and which collateral each market spends.
4. [Streaming](market/streaming.md): follow books and fills live.
   [Client Order IDs](market/client-order-ids.md): tag your orders to recognise their fills.
5. [Earn](earn/index.md), [Wallet](wallet/index.md) and [Report](report/index.md): yield
   products, deposit and withdrawal methods, balances and transaction history.
6. [Error Handling](reference/error-handling.md): the exception hierarchy, and what to do
   when you can't tell whether an order went through.
7. [SDK gateway](gateway.md): host venue connections in a separate process.

Reference:

1. [Market Methods](market/methods.md) and [Types](market/types.md).
2. [Implementations](market/implementations/index.md): what each venue does differently.
3. [Async Usage](reference/async-usage.md) and [Context, Logging & Retries](reference/context.md).
4. The [support matrix](https://tribulnation.com/sdk/docs/support): which venue supports which method.

<!-- next -->

---

← [Tribulnation SDK](index.md) · **Next:** [Market](market/index.md) →

<!-- /next -->
