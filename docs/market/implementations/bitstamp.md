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

> Spot markets, and public data of linear perpetuals. `tribulnation-bitstamp`, venue name `bitstamp`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Bitstamp-specific.

Run on a real account, in December 2026: the requests behind spot `fees`, `balances` and
`query_order`, a `POST_ONLY` order that rested and was cancelled, and small `MARKET` orders,
filled and unfilled, on `BTC/USD` and `USDC/USD`. `open_orders` was only seen empty. Resting
`LIMIT` orders, `replace_order`, `cancel_open_orders`, partial fills and refused orders have not
been seen. Perpetuals are public data only.

The `bitstamp` account and the `tribulnation-sdk[bitstamp]` extra need SDK 5.2.0 or later.

## Account

```toml
[accounts.bitstamp]
venue = "bitstamp"
public = true
```

Without `public = true`, the account needs `api_key` and `api_secret`, by default from
`BITSTAMP_API_KEY` and `BITSTAMP_API_SECRET`. With it, no key is used, even if one is set.

## Exchange & ID conventions

- Two exchanges, `spot` and `perp`. Market ids are Bitstamp's names:
  `bitstamp:spot:BTC/USD`, `bitstamp:perp:BTC/USD-PERP`. The lowercase symbols of
  Bitstamp's request paths (`btcusd`) are not accepted.
- `perp` lists the linear perpetuals with contracts of one base unit, so every quantity
  is in base units.
- `markets()` includes the markets that Bitstamp has disabled. The list is read once per
  client; `rules(refetch=True)` on a spot market reads it again.

## Supported methods

| Method | Behavior |
| --- | --- |
| `depth` | The whole book with the total amount at each price, or its best `levels` |
| `depth_stream` | Full snapshots of at most 100 levels per side, one subscription shared per market |
| `tickers` | Last price, best bid and ask, and 24h base volume; no bid or ask sizes and no quote volume |
| `perp_stats` | Index, mark and open interest in base units; the funding fields are `None`, use `next_funding` |
| `rules` | Spot only: price and size steps, minimum order value and assets |
| `collateral_ids`, `hold` | Spot only: the asset that an order holds, the counter currency for a buy and the base for a sale |
| `candles` | `1m`, `5m`, `15m`, `1h`, `4h` and `1d` trade candles, with base volume only |
| `index` | The index price of a perpetual |
| `next_funding` | The current rate, when it is next charged, and the 8-hour interval |
| `funding_rates` | Charged rates, newest first, up to 100 per page |

These need an API key and work on spot markets only:

| Method | Behavior |
| --- | --- |
| `balances` | The pair's two assets, from one request of every balance; zero when not held |
| `fees` | The account's maker and taker rates in the market |
| `open_orders` | Resting orders; the reply can be 10 seconds old |
| `query_order` | One order, open or closed. Raises `MissingData` while its price is missing: possibly right after it was placed, resting or ended, and, once closed, from 24 hours after it was placed |
| `place_order` | `LIMIT`, `POST_ONLY`, and `MARKET`, an immediate-or-cancel limit at `price` |
| `replace_order` | Cancels, then places; places nothing while the cancel is pending. By ID alone: an ID of another market, a perpetual included, is cancelled too |
| `cancel_order` | Cancels by ID alone: an ID of another market, a perpetual included, is cancelled too |
| `cancel_open_orders` | Cancels every order of the market in one request |

## Venue-specific semantics

- `rules().fee_asset` is the counter currency (`USD` on `BTC/USD`). Bitstamp does not document
  it: a real account was charged in it on a buy and a sale of `BTC/USD` and a sale of
  `USDC/USD`. No market with another counter currency was seen.
- `rules().fees` is `None`: the market list has no rates, and `fees()` gives the account's
  own. `rules().api` is false while Bitstamp halts trading or matching, as of the last read
  of the market list: pass `refetch=True` for the current state.
- `depth_stream` serves 100 levels per side for `levels=None` or a larger number, so it
  is not the full book: use `depth` for more.
- The stream may send nothing while a book doesn't change, not even a first snapshot. A
  disabled market stays silent.
- A lost connection ends the stream within about 40 seconds, but a channel that goes
  silent raises nothing. To check a quiet stream, call `depth()`: if its `time` stays
  newer than the stream's last book, open the stream again.
- Funding is charged every 8 hours from 00:00 UTC. A positive rate is expected to mean
  that longs pay shorts. Bitstamp's API does not say who pays: this is inferred from public
  data, where rates rise with the perpetual's premium over spot, and is not confirmed on an
  account.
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

## Orders

- An order is sent at most once, always with a `client_order_id`: a new one if you give
  none. When its outcome is unclear, it is looked up once by that ID; if it isn't found, the
  original error is raised and the order may still exist.
- Never place or replace an order inside `Context().retried(...)`: a retry around that call
  can send a second order.
- `OrderRejected` is raised only for a refusal with Bitstamp's own code. A
  `client_order_id` that exists already raises `BadRequest`: the first order may be open.
- Right after an order was placed, resting or ended, its price can be missing: the list of
  open orders can be 10 seconds old, and the order events, which have the price of a closed
  order, come late. `query_order` then raises `MissingData`. On a real account the events were
  missing in the second an order was placed, and there a minute later. For the fill of an
  order just placed, pass `confirm` to `place_order`: it needs no price.
- There are no order settings: `place_order` and `replace_order` with `bitstamp` settings
  raise `ValueError` before anything is sent. Cancels ignore settings.
- While Bitstamp halts matching, it still takes orders and matches none, so a `MARKET` order
  may wait. Its market list then says `trading` `Enabled` and `matching` `Disabled`.

## Not supported yet

Each of these raises `NotImplementedError`:

- `trades_history` and `trades_stream`: Bitstamp does not say whether a fill was maker or
  taker. No documented field does, nor did the fills of a real account. Subscribing to the
  private trade stream was accepted, but no message has been seen.
- `rules` on perpetuals: the public data does not say which asset their fees are charged in.
- Every account read and order on perpetuals.

<!-- next -->

---

← [Bit2Me Market](bit2me.md) · **Next:** [Deribit Market](deribit.md) →

<!-- /next -->
