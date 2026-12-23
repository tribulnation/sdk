<!-- github-only -->
<table><tr>
<td align="center"><a href="../../index.md">Docs</a></td>
<td align="center"><b>Market</b></td>
<td align="center"><a href="../../earn/index.md">Earn</a></td>
<td align="center"><a href="../../wallet/index.md">Wallet</a></td>
<td align="center"><a href="../../report/index.md">Report</a></td>
<td align="center"><a href="../../reference/index.md">Reference</a></td>
<td align="center"><a href="https://tribulnation.com/sdk/docs/support">Support matrix</a></td>
</tr></table>
<!-- /github-only -->

# Bit2Me Market

> Trading Spot only. Package: `tribulnation-bit2me`, venue name `bit2me`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Bit2Me-specific.

## Account

`accounts.Bit2Me()` reads `BIT2ME_API_KEY` and `BIT2ME_SECRET_KEY`. Market data is
public (`accounts.Bit2Me(public=True)`); orders, balances and the private channels need
a key.

## Exchange & ID conventions

- `spot` is the only exchange: Bit2Me has no derivatives product.
- Market IDs are Bit2Me symbols, `<base>/<quote>`: `bit2me:spot:BTC/EUR`.

## Orders

- `MARKET` is sent as a limit order with `timeInForce: IOC` at the order's `price`,
  rounded to the tick in the protective direction (buys down, sells up). It fills what
  it can at that price or better and never rests. Bit2Me's native market order takes no
  price bound, so it is not used.
- `LIMIT` is a plain limit order; `POST_ONLY` sets `postOnly`. There are no
  Bit2Me-specific `settings`.
- `place_order(..., confirm=...)` returns at once when the placement reply already shows
  the order `filled` or `cancelled`; any other reply is confirmed by polling
  `query_order`, which reads the order by ID whatever its status. An IOC that matched
  nothing is expected to come back `cancelled` and confirm with `filled_qty` `0`; this
  has not yet been checked against the live venue. A `filled` order that omits
  `filledAmount` counts as filled in full; a reply or read without a status, or
  `cancelled` without `filledAmount`, is not taken as final and is read again. Reads
  back off to one a second, since Bit2Me's private endpoints rate-limit tightly.

## Example

```python
from datetime import timedelta
from tribulnation.sdk import MarketSDK, accounts

async with MarketSDK({'bit2me': accounts.Bit2Me()}) as sdk:
  response = await sdk.place_order(
    'bit2me:spot:BTC/EUR',
    {'type': 'MARKET', 'qty': 0.001, 'price': 61_000},  # pay at most 61 000 EUR
    confirm=timedelta(seconds=5),
  )
  print(response.filled_qty)  # total fill, or None if not final within 5 s
```

<!-- next -->

---

← [Aster Market](aster.md) · **Next:** [Bitstamp Market](bitstamp.md) →

<!-- /next -->
