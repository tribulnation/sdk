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

# Gate Market

> Spot pairs and USDT perpetuals. `tribulnation-gate`, venue names `gate` and `gate_testnet`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Gate-specific.

> [!WARNING]
> Beta: only public market data has run against Gate. Account reads and orders have
> never run on a real or test account, only against a simulated Gate. They follow Gate's
> documentation. See [What is checked](#what-is-checked).
>
> Gate's EU site (gate.com/en-eu) offers no perpetuals. On 2026-12-27, its form for API keys
> had no futures permission and showed no testnet keys.

## Account

```toml
[accounts.gate]                 # account reads and trading
venue = "gate"
api_key = "$GATE_API_KEY"
api_secret = "$GATE_API_SECRET"

[accounts.gate-public]          # market data only
venue = "gate"
public = true
```

With the fields omitted, `gate` reads `GATE_API_KEY` and `GATE_API_SECRET`, and
`gate_testnet` the same names prefixed `GATE_TESTNET_`. Unless the account is `public`, a key
or secret that is unset or blank fails when the account loads. A `public` account reads none.

`gate_testnet` is Gate's testnet. It has fewer perpetuals, and needs its own key.

Give the key the spot and perpetual contract permissions. Spot balances also read the account
mode, and the perpetual `trades_stream` the user id: if they raise `AuthError`, add read access
to unified and account. Gate does not say which permission those two need.

## IDs

| Exchange | Markets | Example |
| --- | --- | --- |
| `spot` | Every pair | `gate:spot:BTC_USDT` |
| `perp` | Perpetuals settled in USDT | `gate:perp:BTC_USDT` |

- Market ids are Gate's names, and assets its currency codes. **A pair and a contract can have
  the same name**: only the exchange tells them apart.
- Sizes are always in the base asset, never in contracts.
- The lists are read again after an hour. `rules(refetch=True)` reads them at once.
- **If Gate changes the size of a contract, orders can go out in the old size until the lists
  are read again**, also from a market opened in between. Then `rules()`, orders and
  `set_leverage` raise `ValueError`: open the market again. Until you do, its position, open
  orders, fills and books are in the old size. Cancels still work.
- `markets()` also lists the few pairs that cannot be traded now: `rules().api` is false on
  those.
- `markets()` leaves out the contracts that are closing or delisted, but `market()` opens them:
  their position, orders and history stay within reach. `rules().api` is false on those. Gate
  documents that a closing contract takes only orders that reduce the position.

## Market data

- `depth` has at most 100 levels a side for a pair, because Gate serves deeper books up to a
  minute late, and 300 for a contract. `depth_stream` has 400 for both, changing every
  100 ms. With `levels` from 2 to 50 it reads the channel of 50 levels, changing every 20 ms.
- `depth_stream(levels=1)` reads `book_ticker` instead, which sends the best bid and ask when
  they change. **It sends nothing on subscribe**, so the first book of a quiet market can take
  minutes: read `depth(levels=1)` first if you need a quote at once.
- The tickers of an exchange come from one request. Those of pairs have no sizes of the best
  bid and ask.
- **The bid and ask of a ticker can be better than any price in the book**, on pairs and on
  contracts. Take the prices to trade at from `depth`.
- `perp_stats` is one request for any number of contracts. Open interest is one side, in the
  base asset.
- Candles serve `1m`, `5m`, `15m`, `1h`, `4h` and `1d`. Gate keeps the last 10,000 of each,
  about 7 days of `1m`. An earlier start raises `BadRequest`.
- `rules().fees` is `None`: Gate does not say which accounts pay the rates it lists. `fees()`
  reads the account's own.
- The fee of a spot fill is in the asset that the fill names, so `rules().fee_asset` is `None`
  for a pair.
- The funding interval is each contract's own. Longs pay when the rate is positive.
  `funding_rates` goes back years.

## Account modes

The package reads the modes and never changes them.

| Account | Spot balances | Perpetual orders, collateral, leverage and limits |
| --- | --- | --- |
| Classic, one-way mode | Yes | Yes |
| Classic, hedge mode or split positions | Yes | No |
| Unified, in any of its modes | No | No |

- "No" raises `NotImplementedError` with the name of the mode, before anything is sent. A
  replacement leaves the old order in place.
- Nothing else depends on the mode: public data, `fees`, `perp_position`, open orders, fills,
  funding payments and every cancel.
- In hedge mode an SDK order does not say whether it opens or closes, so orders raise.
  `perp_position` adds up the long and the short side.
- **Spot orders are sent in every mode**, without a check, and never ask for a loan. Gate does
  not say whether a unified account can borrow anyway. Use a classic account.
- The modes are read again after a minute. **After changing one, wait a minute** before you
  trade.
- Gate opens the futures account with its first deposit. Before that the position is flat and
  the collateral zero, and every other account or trading method of `perp` can raise
  `ApiError`.

## Orders

- `LIMIT` rests until cancelled, and `POST_ONLY` is Gate's `poc`. `MARKET` is an
  immediate-or-cancel limit at `price`, moved to the tick on the safe side. Gate's own market
  order, which takes no price, is never sent.
- A price or size off its step, or out of the market's bounds, raises `ValueError` and nothing
  is sent. Nothing else is rounded.
- **A perpetual's price must be near the mark**: 3% on `BTC_USDT`, up to 30% elsewhere. See
  `rel_min_price` and `rel_max_price` of `rules()`. The package does not check it. Gate
  refuses an order beyond them, `MARKET` ones too, and does not move its price.
- `settings={'gate': {'reduce_only': True}}` only reduces a perpetual position. Any other
  `gate` setting raises `ValueError`, and so does any on spot.
- A client order id is `t-` and 1 to 28 letters, digits, `_`, `-` or `.`. Any other raises
  `ValueError`. Without one the package sends a random one.
- An order that Gate accepts and ends at once is returned with its id and what it filled, not
  raised: an immediate one without a match, a `POST_ONLY` that would take, or one that would
  trade against your own. Gate also documents errors for the first two, which raise
  `OrderRejected`. Handle both.
- **Gate refuses an order that reaches it more than 5 seconds after it was sent.** An accepted
  one rests until it fills or is cancelled. Keep the local clock right: the orders of one that
  is behind by more are refused. With one that is ahead, Gate accepts a late order for that much
  longer.
- **Orders on a pair paid in one of several currencies raise `NotImplementedError`**, before
  anything is sent. `BTC_USD` is one, paid in RLUSD, USD or USDC: `trade_quotes` in
  `rules().details` names them. Gate does not say which it takes without being told. The market
  data and the cancels of these pairs work, and `balances().quote` counts only USD.
- `replace_order` checks the new order, cancels the old one, then places. If the old one has
  just filled, the new one is placed all the same.
- `cancel_all_after` takes whole seconds, 5 or more, and covers one market. `timedelta(0)`
  stops it.
- On a pair, `open_orders` and `cancel_open_orders` include margin orders placed elsewhere.
  `open_orders` leaves trigger orders out.
- With more than 100 open orders on a pair, `open_orders` takes several requests, and one can be
  missing when another ends in between. `query_order` settles a doubt.
- **Cancel a perpetual order on its own market.** Gate finds it by the id alone, so
  `cancel_order` with the id of another contract's order cancels that one.

### Refused or unknown

- `OrderRejected` means that Gate refused the order with a label that says that there is none,
  such as too little balance. `PositionLimitExceeded` is one over Gate's risk limit.
- **An SDK error whose text says that the order may exist leaves it in doubt, whatever its
  class.** That includes an `AuthError` or a `RateLimited` without one of Gate's own labels.
  The text has the client order id, also one that the package made, and says when to look:
  after the 5 seconds, in `open_orders()`, by `details['text']`, and in `trades_history()`, by
  `client_order_id`. Not finding it earlier proves nothing.
- The package sends no order twice. **Do not place orders inside `Context.retried()`** either.
  Look first, then decide.
- **A client order id does not protect against a second order.** Gate does not say that it
  refuses one already used.
- `query_order` returns `None` for an order that Gate does not have, and for one of another
  contract. Gate says that it drops a perpetual order cancelled without a fill 10 minutes after
  the cancel.

### Rate limits

Gate documents 10 placements a second for each pair, and 100 a second for all contracts
together. `place_orders`, `cancel_orders` and `replace_orders` send one request per order, all
at the same time, so keep a batch within that.

## Balances and collateral

- `balances()` is the spot account. What open orders hold is in `total` and not in `free`.
- The futures account is apart from the spot one: `collateral_id()` is `<account>:perp`. Move
  USDT to it on Gate.
- `perp_collateral()` is the pool of the cross positions, or the position's own margin when it
  is isolated. The one of the whole exchange is the cross pool.
- The pool's `initial_margin` is Gate's cross initial margin. Gate does not say whether that
  counts open orders, so it need not be `equity - free_collateral`.
- An isolated position's `equity` is its margin plus its unrealized profit and loss. Gate does
  not say whether the margin already includes it: **do not rely on its `maintenance_ratio`
  until it is checked**.
- `leverage()` raises `LeverageNotSet` while Gate has none for the contract. `set_leverage`
  takes whole numbers and keeps the margin mode, cross on a contract never used.
- `available_notional()` is what is free times the leverage: free in the cross pool, or in the
  account when the contract is isolated. Fees are not taken off.
- `remaining_position_limit()` is the largest risk limit at the contract's leverage, less the
  position and the open orders in each direction. Gate does not say whether orders count, so
  it can be too low.
- `liquidation_price` is Gate's own. In an example of Gate's documentation it is 99999999 for a
  short, which looks like a mark for "none" and is returned as it is.
- `fees()` are the account's rates, reused for an hour. On spot they leave out the discount
  for paying in GT.

## Streams

- All readers of a market and channel (one level, 50 or 400) share one subscription.
- `trades_stream` is one subscription per exchange, shared by its markets. `queue_size` counts
  the fills of all of them.
- **Subscribe again on any SDK `Error`**, not only on `NetworkError`. A stream ends for all its
  readers when the connection drops, a message of the book is lost, or a message cannot be
  read. Right after the last reader leaves, subscribing can raise `NetworkError` while the old
  subscription closes: try again.
- **Gate does not say that it sends the fills made while disconnected.** After subscribing
  again, read `trades_history` from before the last fill you saw, and drop repeats by trade id
  and order id.

## History

- **Spot fills can be missing from `trades_history`.** Gate documents that it selects them by
  when their order ended: a fill of an order that is still open, or that ended after `end`,
  may not be there. Read the window again after the order ends, with a later `end`.
- For the whole exchange, `trades_history(None, ...)` and `funding_payments(None, ...)` have
  delisted markets too. A fill of a contract that Gate does not list raises
  `MissingData`.
- Gate serves about 101,000 spot fills per 30 days, counted back from `end`, and refuses the
  rest, which raises. Ask for shorter windows if you have more.
- **Gate names the contract of a funding payment only since 2023-10-30.** Older ones are
  missing for one contract, and raise `MissingData` for the whole exchange.
- Gate does not say how far back fills and funding payments go.
- A spot fee that was paid in GT or in points has `GT` or `POINT` as `fee.asset`. The fee of a
  perpetual fill is in USDT; points are only in `details['point_fee']`.
- `client_order_id` is `None` on the fills of orders placed without one, on Gate's site for
  example.

## Not built

- Dated futures: the SDK has no such kind of market.
- Contracts settled in BTC or in USD1. The BTC ones have no size in the base asset.
- Unified accounts, apart from what works in every mode, and perpetual orders in hedge mode.
- Orders on pairs paid in one of several currencies, such as `BTC_USD`.
- Margin trading.
- Gate's requests with several orders, its own amend, and orders over WebSocket.
- Earn, Wallet and Report.

## What is checked

- **On the live exchange and the testnet**, through this package on 2026-12-27: public market
  data of both exchanges.
- **Never run on a real or test account**: every account read, `fees`, orders, cancels, `cancel_all_after`,
  `set_leverage`, the stream of fills, fills and funding payments. They follow Gate's
  documentation, and only ran against a simulated Gate. Start on the testnet, or with the
  smallest order.

<!-- next -->

---

← [Extended Market](extended.md) · **Next:** [GMX Market](gmx.md) →

<!-- /next -->
