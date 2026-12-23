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
| `perp_stats` | Index, mark and open interest in base units; the funding fields are `None`, use `next_funding` |
| `candles` | `1m`, `5m`, `15m`, `1h`, `4h` and `1d` trade candles, with base volume only |
| `index` | The index price of a perpetual |
| `next_funding` | The current rate, when it is next charged, and the 8-hour interval |
| `funding_rates` | Charged rates, newest first, up to 100 per page |

## Venue-specific semantics

- `depth_stream` serves 100 levels per side for `levels=None` or a larger number, so it
  is not the full book: use `depth` for more.
- The stream may send nothing while a book doesn't change, not even a first snapshot. A
  disabled market stays silent.
- A lost connection ends the stream within about 40 seconds, but a channel that goes
  silent raises nothing. To check a quiet stream, call `depth()`: if its `time` stays
  newer than the stream's last book, open the stream again.
- Funding is charged every 8 hours from 00:00 UTC, and longs pay shorts when the rate is
  positive, as
  [Bitstamp's FAQ](https://www.bitstamp.net/faq/pricing-index-and-funding-mechanism/)
  says. No charge has been observed on an account yet.
- Perpetuals with market hours (`GOLD`, `SILVER`, `EUR`, `WTI`, `BRENT`, `QQQ` and `EWY`)
  skip charges while they are closed. `next_funding().time` is then the first charge after
  that, `funding_rates` usually has a rate of 0 for each one skipped, and `annualized`
  overstates the rate.
- `funding_rates` reaches further back than the 30 days in Bitstamp's documentation: rates
  from months before were served in December 2026.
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
- Account reads and trading.

<!-- next -->

---

← [Bit2Me Market](bit2me.md) · **Next:** [Deribit Market](deribit.md) →

<!-- /next -->
