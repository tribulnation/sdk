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

# BingX Market

> Spot markets. `tribulnation-bingx`, venue names `bingx` and `bingx_testnet`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is BingX-specific.

## Account

```toml
[accounts.bingx]                # account reads and trading
venue = "bingx"
api_key = "$BINGX_API_KEY"
api_secret = "$BINGX_API_SECRET"

[accounts.bingx-public]         # market data only
venue = "bingx"
public = true
```

With the fields omitted, `bingx` reads `BINGX_API_KEY` and `BINGX_API_SECRET`, and
`bingx_testnet` the same names prefixed `BINGX_TESTNET_`. Unless the account is `public`, a
key or secret that is unset or blank fails when the account loads. A `public` account
ignores both.

`bingx_testnet` is BingX's demo trading. It has no spot, so it lists no exchange.

## IDs

- One exchange, `spot`. Market ids are BingX's symbols, unchanged (`BTC-USDT`): not the
  names its site shows, which differ on some pairs. Assets are the parts before and after
  the last hyphen.
- `markets()` lists every pair that is online. Some are closed to API trading:
  `rules().api` is false on those.
- Order ids are BingX's integers, as strings.

## Market data

- `depth` and `depth_stream` hold at most 1000 levels a side. Every stream message is a
  whole book, and consumers of one market and depth share one subscription. The first book
  can take about 10 seconds on a quiet pair.
- Tickers of every pair come from one request. A side without orders is `None`.
- `rules().min_value` is the minimum order. BingX's minimum quantities are deprecated and
  stay in `rules().details`. `fee_asset` and `fees` are `None`: BingX charges fees in the
  asset received, base on a buy and quote on a sell, and publishes no fee schedule.
  `fees()` has the account's own rates on the pair.
- Candles serve `1m`, `5m`, `15m`, `1h`, `4h` and `1d`, in UTC, with base and quote volume.
  How far back they go depends on the interval, 7 days for `1m`. A
  page older than that raises `BadRequest`.

## Orders

- Every order is a BingX limit order: `LIMIT` rests until cancelled, `POST_ONLY` is BingX's
  `PostOnly`, and `MARKET` is immediate-or-cancel at `price`, rounded to the step on the
  stricter side. BingX's own market order takes no price.
- BingX cuts a price or size that is off its step and accepts the order. So these raise
  `ValueError` before anything is sent, as does any `bingx` setting: `reduce_only` has no
  meaning on spot.
- `filled_qty` is set when BingX's reply says that the order is done. Otherwise it is `None`,
  or what `confirm` finds.
- After a buy you hold the size less the fee, so an order to sell the whole size can fail.
- `replace_order` cancels, then places. An order it would refuse to send is refused before
  the cancel.
- `cancel_open_orders` also cancels the pair's stop and trigger orders, which `open_orders`
  leaves out.
- `cancel_all_after` takes whole seconds from 10 to 120, and its timer cancels every spot
  order of the account.

### Refused or unknown

- `OrderRejected` means that BingX refused the order with a code of its own: nothing rests.
- **Use a new `client_order_id` for every order.** BingX can answer a used one with the
  first order under it, even if that is done, and place nothing. This was seen on its
  USDT-M demo trading and has not been tried on spot. So an order with an id of yours is
  read back once after placing:
  - `filled_qty` and `details` come from that read. If it fails, `filled_qty` is `None`.
  - If BingX has another side, price or size under the id, `BadRequest` is raised. So it is
    when `replace_order` gets the order it just cancelled.
  - The first order with the same side, price and size cannot be told from a new one, so it
    is returned. That is the answer you want when you send an order again after an unknown
    outcome.
- BingX may also refuse a used id, and documents no code for it on spot. So when you give an
  id, the two codes it uses for most refusals, 100400 and 100421, raise `BadRequest`, because
  the first order may rest. Without an id, the package sends a new one.
- After any other error this order may rest. The package never sends an order twice.
- `query_order` returns `None` for an order BingX does not find. **That does not prove that
  there is no order**: on BingX a cancelled order can be missing for more than 6 seconds.
  After an unknown outcome, look in `open_orders()` and in `trades_history()`. With an id of
  yours you can recognise the order in `open_orders()`, by `details['clientOrderId']`.

### Rate limits

BingX blocks a call for about 5 minutes after one request too many, and also after more
than 10 equal errors on it within 15 minutes.

- `place_orders` sends 10 orders at once and waits a second between groups; `cancel_orders`
  and `replace_orders` do the same with 5. `cancel_orders` tries every order, then raises the
  first error, and `OrderNotFound` only when there is no other. **Calls you make at the same
  time are not counted**, so do not run several batches together.
- `confirm` reads an open order after 0.1, 0.3 and 0.7 seconds, then every second and once at
  the end. After a missing order or a failed read it waits 10 seconds. Do not poll a missing
  order faster with `query_order`.
- `place_orders` confirms the whole batch together, once every order is sent, with at most 10
  reads a second. More than 10 open orders take turns: give `confirm` a second for every 10
  of them and one more. An order not read in time has `filled_qty` `None`.
- Cancelling many orders that are already gone also counts as equal errors.
  `cancel_open_orders` is one request.

## Fills

- `trades_history` covers the last 7 days, and raises `ValueError` when it starts over a minute earlier.
  Its fills carry no client order id; those of `trades_stream` do.
- BingX does not page fills, so a full range is read again in halves.
- `trades_stream` is one subscription for every market of the account. A fill that does not
  say whether it was as maker raises `MissingData`.

Market data is verified on the live exchange (2026-12-23). Account reads and trading follow
BingX's documentation and have not been checked against the exchange yet.

<!-- next -->

---

← [Aster Market](aster.md) · **Next:** [Bit2Me Market](bit2me.md) →

<!-- /next -->
