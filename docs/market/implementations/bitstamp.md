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

# Bitstamp Market

> Public data of spot markets and linear perpetuals. `tribulnation-bitstamp`, venue name `bitstamp`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Bitstamp-specific.

For now this venue gives public market data only: account reads and trading raise
`NotImplementedError`.

## Account

```toml
[accounts.bitstamp]
venue = "bitstamp"
```

There are no credentials to set, and `public = true` changes nothing.

## Exchange & ID conventions

- Two exchanges, `spot` and `perp`. Market ids are Bitstamp's names:
  `bitstamp:spot:BTC/USD`, `bitstamp:perp:BTC/USD-PERP`. The lowercase symbols of
  Bitstamp's request paths (`btcusd`) are not accepted.
- `perp` lists the linear perpetuals with contracts of one base unit, so every quantity
  is in base units.
- `markets()` includes the markets that Bitstamp has disabled. The list is read once per
  client: open a new one to see markets listed since.

## Supported methods

| Method | Behavior |
| --- | --- |
| `depth` | The whole book with the total amount at each price, or its best `levels` |
| `depth_stream` | Full snapshots of at most 100 levels per side, one subscription shared per market |
| `tickers` | Last price, best bid and ask, and 24h base volume; no bid or ask sizes and no quote volume |
| `perp_stats` | Index, mark and open interest in base units; the funding fields are `None` |
| `candles` | `1m`, `5m`, `15m`, `1h`, `4h` and `1d` trade candles, with base volume only |
| `index` | The index price of a perpetual |

## Venue-specific semantics

- `depth_stream` serves 100 levels per side for `levels=None` or a larger number, so it
  is not the full book: use `depth` for more.
- The stream may send nothing while a book doesn't change, not even a first snapshot. A
  disabled market stays silent.
- `tickers` and `perp_stats` come from one request for every market, spot and perpetual.
  Calls with a `ttl` share it across both exchanges.
- A ticker's `bid` or `ask` is `None` when that side of the book is empty.
- `index`, and `perp_stats` for named markets, raise `MissingData` when Bitstamp sends no
  index price. `perp_stats` for every market leaves out those without one.
- Bitstamp fills intervals without trades with zero-volume candles, and they are passed
  on. `4h` and `1d` candles open on UTC boundaries.

## Not supported yet

Each of these raises `NotImplementedError`:

- `rules`: Bitstamp's API does not say which asset fees are charged in.
- `next_funding`: the API gives neither the funding interval nor which side pays a
  positive rate.
- `funding_rates`: the API does not say which side pays a positive rate.
- Account reads and trading.

<!-- next -->

---

← [Bit2Me Market](bit2me.md) · **Next:** [Deribit Market](deribit.md) →

<!-- /next -->
