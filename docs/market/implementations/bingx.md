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

> Spot markets and USDT-M perpetuals. `tribulnation-bingx`, venue names `bingx` and `bingx_testnet`.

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

`bingx_testnet` is BingX's demo trading. It has the perpetuals settled in USDT, and no spot.
It takes an API key of the live site, and its money is virtual: balances and fees are in
`VST`.

## IDs

- Two exchanges: `spot`, and `perp` with every USDT-M perpetual, settled in USDT or in USDC
  (`bingx:perp:BTC-USDT`, `bingx:perp:BTC-USDC`). Coin-M contracts are not covered.
- Market ids are BingX's symbols, unchanged (`BTC-USDT`): not the
  names its site shows, which differ on some pairs. Assets are the parts before and after
  the last hyphen.
- `markets()` lists every pair that is online. Some are closed to API trading:
  `rules().api` is false on those.
- Order ids are BingX's integers, as strings.

## Spot market data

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

## Perpetual market data

- Sizes, volumes and positions are in the base coin.
- `depth` holds at most 1000 levels a side and `depth_stream` 100. Every stream message is a
  whole book, sent every 200 ms for `BTC-USDT` and `ETH-USDT` and every 500 ms for the rest.
- `depth_stream(levels=1)` reads BingX's `bookTicker` channel instead, the best bid and offer
  as they change, usually ahead of the depth. `Book.time` is then when the matching engine
  made the change; at other `levels` it is when BingX made the message. No quote is sent on
  subscribe: the first book waits for the next one, usually a second or two.
- `BTC-USDT`, `ETH-USDT` and demo trading read the depth at `levels=1` too: on those two the
  depth comes about twice as often as `bookTicker`, and demo trading never sends on it.
- Contracts on stocks, forex, commodities and indices close at times. They stay in
  `markets()` with `rules().api` false, and are missing from `tickers` and `perp_stats`. Their
  `index`, `next_funding` and `depth` raise `BadRequest` meanwhile. Rules are cached for
  an hour, so `rules(refetch=True)` tells whether a market is open now.
- A ticker's side without orders is `None`, and so is `last` on a contract that never traded.
- `perp_stats` has no open interest: BingX gives its value in USDT or USDC, and not the
  price it used.
- The funding interval is each contract's own: 1, 2, 4 or 8 hours.
- BingX was once seen to answer an empty funding history for a range that has rates, so
  `funding_rates` asks for an empty page twice.
- Candles have no quote volume. An old page is empty, without an error.
- About 47 contracts are priced in yen, won and other currencies, and no field tells which.
  On those, price × size, `hold()` and a size computed from `available_notional()` are not
  amounts of USDT.

## Perpetual account

| Account setting | What works |
| --- | --- |
| One-way mode | Everything |
| Hedge mode | Reads and cancels. Orders, replaces and `set_leverage` raise `NotImplementedError` before anything is sent. So do `perp_position`, and the collateral of isolated positions, on a contract with both a long and a short |
| Single-asset mode | Everything |
| Multi-assets mode | `collateral_id()`, the collateral of isolated positions by market, positions and public data. The pool's figures and `available_notional` raise `NotImplementedError`: BingX publishes none for this mode |
| Cross or isolated margin | Both |

- The package never changes these settings. BingX accounts seem to start in hedge mode, so
  switch yours to one-way mode to trade.
- Stop trading before you switch. The modes are read once a minute, so wait a minute after
  changing the position mode. After changing the asset mode, restart your strategies and the
  gateway, which may keep the old collateral ids.
- `leverage()` is the lower of the two sides in hedge mode. `set_leverage` takes whole
  numbers and leaves the margin mode alone. Above the contract's maximum it raises
  `ValueError`: BingX itself would set the maximum without saying so.

### Collateral

- An isolated position is its own bucket. A cross position and a flat contract, whatever its
  margin mode, have the pool of their settlement coin, without the money inside isolated
  positions.
- `collateral_id()` is `<account>:perp.USDT` or `<account>:perp.USDC`: the pool that pays
  every new margin, also of isolated positions. In multi-assets mode and on demo trading it is
  `<account>:perp`. The first two are pools and no exchanges to trade on: market ids are
  always `<account>:perp:<symbol>`.
- `perp_collateral()` of the whole exchange is the pool of the coin in use. With money or
  positions in both coins it raises, since they are never added up: ask per market.
- That USDT and USDC are separate pools in single-asset mode is **inferred** from BingX's
  documentation and its balances. It has not been seen on an account with both.
- `maintenance_margin` is BingX's own risk rate times the equity, closing fee included. With
  open orders the pool's can be too high.
- BingX gives that rate in steps of 0.01%, so the pool's `maintenance_margin` can be off by
  up to 0.01% of its equity. **Next to a large balance, small positions show 0.**
- `available_notional()` is the pool's free margin times the leverage. Fees are not taken off.
- `remaining_position_limit()` has no figures. BingX still refuses an order over the limit, as
  `PositionLimitExceeded`.

## Orders

- Every order is a BingX limit order: `LIMIT` rests until cancelled, `POST_ONLY` is BingX's
  `PostOnly`, and `MARKET` is immediate-or-cancel at `price`, rounded to the step on the
  stricter side. BingX's own market order takes no price.
- BingX cuts a price or size that is off its step and accepts the order. So these raise
  `ValueError` before anything is sent. So does any `bingx` setting on spot, and any but
  `reduce_only` on perpetuals.
- `settings={'bingx': {'reduce_only': True}}` sends a perpetual order that only reduces the
  position.
- `filled_qty` is set when BingX's reply says that the order is done. Otherwise it is `None`,
  or what `confirm` finds.
- After a spot buy you hold the size less the fee, so an order to sell the whole size can fail.
- `replace_order` cancels, then places. An order it would refuse to send is refused before
  the cancel.
- `open_orders` leaves stop, trigger and trailing orders out. On spot, `cancel_open_orders`
  cancels them too; on perpetuals it leaves them.
- `cancel_all_after` takes whole seconds from 10 to 120. The timer of a spot market cancels
  every spot order of the account, that of a perpetual every USDT-M order. Demo trading has
  none and raises `NotSupported`.

### Refused or unknown

- `OrderRejected` means that BingX refused the order with a code of its own: nothing rests
  from this call. It says nothing about an earlier call with the same `client_order_id`.
- **Use a new `client_order_id` for every order.** BingX can answer a used one with the
  first order under it, even if that is done, and place nothing. This was seen on demo
  perpetuals and has not been tried on spot. So an order with an id of yours is
  read back once after placing:
  - `filled_qty` and `details` come from that read. If it fails, both are `None` and the
    order was not checked. On perpetuals none is sent while too many orders are missing (see
    [Rate limits](#rate-limits)).
  - If BingX has another side, price or size under the id, `BadRequest` is raised. So it is
    when `replace_order` gets the order it just cancelled.
  - The first order with the same side, price and size cannot be told from a new one, so it
    is returned, even if it was post-only or `reduce_only` and yours is not. That is the answer you want when you send an order again after an unknown
    outcome.
- Perpetuals take no capitals in an id: BingX would write it in lower case, so it raises
  `ValueError`.
- BingX may also refuse a used id, whose first order may rest. Code 101400 can mean that, so
  it raises `BadRequest`, with or without an id of yours. On spot, where BingX documents no
  code for a used id, the two codes it uses for most refusals, 100400 and 100421, raise
  `BadRequest` too when you give an id.
- After any other error this order may rest. The package never sends an order twice by
  itself.
- **Do not place orders inside `Context.retried()`** with errors that leave the outcome
  unknown, such as `NetworkError`. It calls `place_order` again, and without an id of yours
  that is a new order: two can rest. Look for the first order, then decide.
- `query_order` returns `None` for an order BingX does not find. **That does not prove that
  there is no order**: on BingX a cancelled order can be missing for more than 6 seconds.
  After an unknown outcome, look in `open_orders()` and in `trades_history()`. With an id of
  yours you can recognise the order in `open_orders()`, by `details['clientOrderId']`.

### Rate limits

BingX blocks a call for about 5 minutes after one request too many, and also after more
than 10 equal errors on it within 15 minutes. On perpetuals, more than 20 lookups of missing
orders in 8 minutes block `query_order` and `confirm` for the whole account. So once 10 were
missing within 8 minutes, placement calls look no perpetual order up: `confirm` leaves
`filled_qty` `None`, and an order with an id of yours is not checked. A `MARKET` order without a
fill can be missing just after it is placed. Your own `query_order` is always sent, and its
missing orders count too.

- `place_orders` sends 10 orders at once and waits a second between groups; `cancel_orders`
  and `replace_orders` do the same with 5 on spot. On perpetuals `replace_orders` does it with
  10, and `cancel_orders` with 5 requests of 10 orders each. `cancel_orders` tries every order,
  then raises the first error, and `OrderNotFound` only when there is no other. **Calls you make at the same
  time are not counted**, so do not run several batches together.
- `confirm` reads an open order after 0.1, 0.3 and 0.7 seconds, then every second and once at
  the end. After a missing order or a failed read it waits 10 seconds. Do not poll a missing
  order faster with `query_order`.
- `place_orders` confirms the whole batch together, once every order is sent, with at most 10
  reads a second. More than 10 open orders take turns: give `confirm` a second for every 10
  of them and one more. An order not read in time has `filled_qty` `None`.
- Pass a `ttl` when you poll many perpetuals: `position`, `collateral` and `available_notional`
  of every market come from the same two requests, which `ttl` shares. `leverage()` takes one
  request per market, and those go out at most 5 a second.
- Cancelling many orders that are already gone also counts as equal errors.
  `cancel_open_orders` is one request.

## Fills and funding payments

- `trades_history` covers the last 7 days, the limit of BingX's fills calls, and
  `funding_payments` the last 3 months. **An earlier `start` begins there, without an error.**
- For the whole exchange, `perp` answers the USDT contracts first and then the USDC ones.
- BingX does not page them, so a full range is read again in halves.
- `trades_stream` is spot only: one subscription for every pair of the account. A fill that
  does not say whether it was as maker raises `MissingData`. BingX never says so in the
  stream of perpetuals, where `trades_stream` raises `NotImplementedError`: use `confirm` and
  `trades_history`.
- When the connection drops, `trades_stream` hands over what already arrived and raises
  `NetworkError`. Subscribe again, which opens a new connection, and read the fills in
  between from `trades_history`.
- Fills of the spot history carry no client order id; those of its stream and of perpetuals
  do.

Checked through this package on 2026-12-23 and 2026-12-24:

- On the live exchange: market data, account reads, and spot: `POST_ONLY` and `MARKET` orders,
  their lookups, a cancel, fills and `trades_stream`. Of perpetuals, only reads of an account
  without positions or orders.
- On demo trading, in hedge mode: isolated positions and their collateral, `leverage`,
  `fees`, `open_orders`, `query_order`, `trades_history`, and every way to cancel except the
  timer.
- On demo trading, in one-way mode: every order type, `reduce_only`, `replace_order`,
  `cancel_open_orders`, `set_leverage`, `trades_history`, and the figures of cross margin.

Not checked yet: perpetual orders on the live exchange, a resting spot `LIMIT`, spot
`replace_order` and `cancel_open_orders`, batches of placements, the timers, and the rows of
funding payments. They follow BingX's documentation.

<!-- next -->

---

← [Backpack Market](backpack.md) · **Next:** [Bit2Me Market](bit2me.md) →

<!-- /next -->
