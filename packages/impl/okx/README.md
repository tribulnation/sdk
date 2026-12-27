<p align="center">
  <a href="https://tribulnation.com/sdk/docs/support#okx">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://tribulnation.com/media/lockups/okx-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://tribulnation.com/media/lockups/okx-light.svg">
      <img alt="Tribulnation SDK OKX" src="https://tribulnation.com/media/lockups/okx-light.svg" width="520">
    </picture>
  </a>
</p>

<p align="center">
  <em>Tribulnation SDK implementation for OKX spot and perpetual markets.</em>
</p>

Spot, linear swaps and X-Perps (OKX's perpetuals for EU accounts) on
[OKX](https://www.okx.com/), built on `typed-okx`. Install with
`pip install tribulnation-okx`, or with the SDK: `pip install 'tribulnation-sdk[okx]'`.

```python
from tribulnation.okx import OkxMarket

async with OkxMarket.new(public=True) as venue:
  perp = await venue.perp_exchange('perp')
  market = await perp.market('BTC-USDT-SWAP')
  book = await market.depth(levels=5)
  funding = await market.next_funding()
```

`public=True` serves market data and reads no key. Account reads and trading need an API
key, its secret and its passphrase, passed or in `OKX_API_KEY`, `OKX_API_SECRET` and
`OKX_PASSPHRASE`. A key only works on the site where the account was registered:

```python
venue = OkxMarket.new(site='eea')  # my.okx.com; also 'global', 'us' and 'tr'
```

`demo=True` is OKX's demo trading, with virtual money and its own keys.

**Perpetuals are barely tested**: one X-Perp contract was bought and sold on the live
exchange, and orders and positions in swaps follow OKX's documentation only. Also checked
live are public data, the account reads and one run of spot orders (`POST_ONLY`, `MARKET`, a
batch and cancels). `LIMIT` orders, replacements, `cancel_all_after`, `set_leverage`,
short positions, collateral, funding payments and demo trading are not checked.

1. Two exchanges: `spot`, and `perp` with the linear swaps and the X-Perps. Market ids are
   OKX's instrument ids (`BTC-USDT`, `BTC-USDT-SWAP`, `BTC-USD_UM_XPERP-310404`). Sizes are
   always in the base asset, never in contracts.
2. The lists of markets are OKX's public ones, equal on every site. OKX refuses an order on a
   market that the account does not have.
3. Orders, perpetual collateral and `set_leverage` work in spot mode (spot only) and in
   futures mode. In the other account modes they raise, and so do the account's own spot
   fills. The package never changes an account setting on its own.
4. Perpetual orders need net position mode. The collateral figures of X-Perps raise.
5. Spot orders raise while the account borrows automatically in spot mode.
6. `MARKET` is an immediate-or-cancel limit at your price. A price or size off its step
   raises before anything is sent. `settings={'okx': {'reduce_only': True}}` only reduces a
   perpetual position.
7. Every order expires 5 seconds after it is sent, so keep the local clock right. No order is
   sent twice: when its outcome is unknown, the error names its client order id and says when
   to look for it.
8. Inverse swaps, dated futures, margin pairs and options are not served, nor are Earn and
   Wallet. The [docs page](https://github.com/tribulnation/sdk/blob/main/docs/market/implementations/okx.md)
   lists everything that is not built.

`Report` snapshots the trading, funding and earn balances and the open positions of the key's
account. History is not supported.

```python
from tribulnation.okx import Report

async with Report.new(site='eea') as report:
  record = await report.snapshot()
```
