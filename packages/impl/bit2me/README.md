<p align="center">
  <a href="https://tribulnation.com/sdk/docs/support#bit2me">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://tribulnation.com/media/lockups/bit2me-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://tribulnation.com/media/lockups/bit2me-light.svg">
      <img alt="Tribulnation SDK Bit2Me" src="https://tribulnation.com/media/lockups/bit2me-light.svg" width="520">
    </picture>
  </a>
</p>

<p align="center">
  <em>Tribulnation SDK implementation for Bit2Me.</em>
</p>

## Installation

```bash
pip install tribulnation-bit2me
```

## Surfaces

| Surface | Class | Credentials |
|---|---|---|
| Earn | `tribulnation.bit2me.Earn` | none — both endpoints are public |
| Market | `tribulnation.bit2me.Bit2MeMarket` | public for market data, keyed for orders and balances |
| Report | `tribulnation.bit2me.Report` | keyed |
| Wallet | `tribulnation.bit2me.Wallet` | keyed |

```python
from tribulnation.bit2me import Earn

async with Earn.new() as earn:
  for instrument in await earn.instruments(assets=['BTC', 'ETH']):
    print(instrument.asset, f'{instrument.apr:.2%}')
```

Bit2Me splits balances across three sub-products with no shared ledger — Trading Spot,
Earn, and Wallet pockets — so `Report.snapshot()` returns one subaccount per compartment
rather than a single merged balance.

## Orders

`MARKET` orders are sent as limit orders with `timeInForce: IOC` at the order's
`price`, so they never rest and never fill worse than that price; Bit2Me's native
market order takes no price bound. `place_order(..., confirm=...)` returns the total
fill once the order is done. See the
[Bit2Me market docs](https://tribulnation.com/sdk/docs/market/implementations/bit2me).

## Native ticker quotes

`tickers()` preserves Bit2Me's native values. Its bid/ask can be stale or zero even
when the order book is live, including when requesting an individual market.
Do not treat those values as a reliable current executable spread; explicitly
request the market's `depth()` when current book quotes are needed. The SDK does
not replace ticker quotes with depth or add book requests to bulk ticker reads.

## Withdrawal quotes

Withdrawal fees are only ever quoted, never published: Bit2Me has no fee schedule, and
`POST /v1/wallet/transaction/proforma` prices one withdrawal to one destination. So
`Wallet` enumerates every asset and network unconditionally, and fills in fees for the
networks you give it an address for:

```python
from tribulnation.bit2me import Wallet

async with Wallet.new(
  quote_addresses={'tron': 'TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t'}
) as wallet:
  print(await wallet.withdrawal_methods(assets=['USDT'], networks=['tron']))
```

The address is never sent anything — a proforma is a quote, not a transfer.
