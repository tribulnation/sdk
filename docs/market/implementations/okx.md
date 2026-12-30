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

# OKX Market

> Spot, linear swaps and X-Perps. `tribulnation-okx`, venue names `okx` and `okx_testnet`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is OKX-specific.

> [!WARNING]
> Perpetuals are barely tested: one X-Perp contract was bought and sold, and orders and
> positions in swaps follow OKX's documentation only. See [What is checked](#what-is-checked).

## Account

```toml
[accounts.okx]                  # account reads and trading
venue = "okx"
site = "eea"
api_key = "$OKX_API_KEY"
api_secret = "$OKX_API_SECRET"
passphrase = "$OKX_PASSPHRASE"

[accounts.okx-public]           # market data only
venue = "okx"
public = true
```

With the credentials omitted, `okx` reads `OKX_API_KEY`, `OKX_API_SECRET` and
`OKX_PASSPHRASE`, and `okx_testnet` the same names prefixed `OKX_TESTNET_`. Unless the
account is `public`, one that is unset or blank fails when the account loads. A `public`
account reads none.

`site` is where the account was registered, and a key works on no other: `global`
(www.okx.com, the default), `eea` (my.okx.com), `us` (app.okx.com, also Australia) or `tr`
(tr.okx.com). `okx_testnet` is OKX's demo trading, with virtual money and its own keys;
`tr` has none.

## IDs

| Exchange | Markets | Example |
| --- | --- | --- |
| `spot` | Every pair | `okx:spot:BTC-EUR` |
| `perp` | Linear swaps, quoted in USDT | `okx:perp:BTC-USDT-SWAP` |
| `perp` | X-Perps, quoted in USD | `okx:perp:BTC-USD_UM_XPERP-310404` |

- Market ids are OKX's instrument ids, and assets its currency codes. X-Perps are OKX's
  perpetuals for EU accounts: futures that expire years later and pay funding. The id ends
  in the expiry date, and demo trading has another date.
- The lists are OKX's public ones, equal on every site. **They do not say what an account may
  trade**: OKX refuses an order on a market that yours does not have.
- They are read again after an hour. `rules(refetch=True)` reads them at once.
- Sizes are always in the base asset, never in contracts.

## Account modes

OKX calls them account mode and position mode. The package reads both and never changes them.

| Account mode | Spot orders | Perpetual orders | Perpetual collateral, limits, `set_leverage` |
| --- | --- | --- | --- |
| Spot | Yes, unless it borrows (below) | No | No |
| Futures | Yes | In net position mode | Swaps; of X-Perps, only `set_leverage` and `remaining_position_limit()` |
| Multi-currency margin, portfolio margin | No | No | No |

- "No" raises `NotImplementedError` with the name of the mode, before anything is sent. A
  replacement leaves the old order in place.
- Everything else works in every mode: public data, `fees`, `balances`, positions,
  open orders, funding payments, the stream of fills and every cancel. Two exceptions: your
  own spot fills in `trades_history` raise in multi-currency and portfolio margin mode, and
  OKX does not give `leverage()` in portfolio margin mode.
- In long/short position mode, perpetual orders raise: an SDK order does not say whether it
  opens or closes. Positions are read, with the long and the short side netted.
- In spot mode with automatic borrowing on, spot orders raise, since one could sell more than
  you have and borrow the rest.
- The modes are read every 5 minutes. **After changing one, or switching borrowing on, wait 5
  minutes** before you trade.

## Orders

- `LIMIT` rests until cancelled. `POST_ONLY` that would take is accepted, then cancelled by
  OKX: you get an id, and `confirm` reports 0 filled.
- `MARKET` is an immediate-or-cancel limit at `price`, moved to the tick on the safe side. OKX
  may move it to its own price band, which is always better than your price.
- A price or size off its step, or a size out of bounds, raises `ValueError` and nothing is
  sent. Nothing else is rounded.
- `settings={'okx': {'reduce_only': True}}` only reduces a perpetual position. Any other `okx`
  setting raises `ValueError`, and so does any on spot. OKX can shrink or cancel a resting
  order of this kind by itself, so read its size with `query_order`.
- OKX also refuses an order worth more than `rules().details['maxLmtAmt']` USD, 20 million on
  X-Perps. That can be far below `max_qty`.
- Every order **expires 5 seconds after it is sent**. Keep the local clock right: OKX refuses
  every order of one that is more than 5 seconds behind, with 50036 or 50037. One that is
  ahead makes orders live longer by as much: wait that much longer before you look for one whose
  outcome is unknown.
- `replace_order` checks the new order, cancels the old one, then places. OKX accepts a cancel
  before it is done, so both can fill.
- `cancel_order` returns once OKX accepts it. The order can still fill.
- `cancel_all_after` takes 10 to 120 whole seconds and covers the whole account, both
  exchanges, spread orders excepted.
- Your own resting orders: when an order would trade against one of them, OKX follows your
  account's setting, which by default cancels the **resting** order.
- `open_orders` and `cancel_open_orders` miss trigger, stop, trailing, iceberg, TWAP, grid and
  spread orders placed elsewhere, which can hold money too. On a pair, they include margin
  orders placed elsewhere.

### Refused or unknown

- `OrderRejected` means that OKX refused the order with a code that proves that there is none.
  The list is short on purpose. **Too little balance and position limits are not on it**: they
  raise `ApiError`, and the order must be looked for.
- **An SDK error whose text says that the order may exist leaves it in doubt, whatever its
  class.** That includes a `RateLimited` with code 50013 (system busy) or without a code. The
  text has the client order id, also one that the package made, and says when to look: after
  the 5 seconds, in `open_orders()`, by `details['clOrdId']`, and in `trades_history()`, by
  `client_order_id`. Not finding it earlier proves nothing.
- A rate limit or a key error without that text came before OKX read the order: there is none.
- The package sends no order twice. **Do not place orders inside `Context.retried()`** either.
  Look first, then decide.
- A client order id protects against a second order only **while the first is open**. After
  that, OKX takes it again.
- `query_order` returns `None` for an order that OKX does not have. It keeps one that was
  cancelled without a fill for 2 hours.

### Stocks

Many swaps and X-Perps are on stocks. At a split, OKX cancels resting orders, by default
places new ones at the adjusted price and size, and changes positions. Read `open_orders()`
and `position()` again after one: the new orders have other ids. Some of these markets also
want a disclaimer accepted on OKX's site first. Candles keep the prices as they were traded.

### Rate limits

- 60 placements every 2 seconds per market, and 300 orders in batches; OKX also limits the
  orders of a whole account. `place_orders` and `cancel_orders` send 20 per request, one
  request after the other.
- **On the `eea` site, OKX often answers "Too Many Requests" to the one request with the
  funding of every contract**, however rarely it is sent. `perp_stats` then raises
  `RateLimited`: try again. `next_funding`, and `perp_stats` of one market, ask for that
  market only.
- Pass a `ttl` when you poll many markets: positions, balances and position limits come from
  requests for the whole account, which it shares.

## Balances and collateral

- `balances()` is the cash of the trading account. The funding account and Earn are not in it.
- In futures mode one balance per currency backs both spot orders and positions. So
  `collateral_id()` of a swap is the **spot** id of its settlement currency,
  `<account>:spot:USDT`, and there is no `<account>:perp`. The balance behind that id leaves
  out open profit and loss in `equity`; `perp_collateral()` of the market includes it.
- `perp_collateral()` of a swap is OKX's cross margin pool of that currency, isolated positions
  and trading bots left out. The whole exchange has no single pool, so there it raises.
- X-Perps raise in `collateral_id`, `perp_collateral`, `available_notional` and `hold`: OKX
  margins them with a choice of assets, and does not document which figures that gives.
  **Size X-Perp orders yourself.**
- `position()` adds up cross and isolated positions, but orders only change the cross one. **An
  order that should close an isolated position opens a cross one beside it.** Close isolated
  positions on OKX, and close with `reduce_only`, which never opens one.
- `leverage()` is that of cross margin. For an X-Perp, `set_leverage` changes every future of
  the same underlying.
- `remaining_position_limit()` is the smaller of OKX's own remainder and of the leverage tier,
  less what already counts. OKX gives it in USD, taken as USDT for a swap.

## Streams

- `depth` and `depth_stream` hold at most 400 levels a side: OKX's deeper `books-full`, at a
  lower rate limit, is not used. The stream sends changes every 100 ms, and all readers of a
  market share it.
- `depth_stream(levels=1)` reads `bbo-tbt` instead: the best bid and ask on subscribe, then at
  most every 10 ms when they change. Its `time` is the matching engine's. It is a subscription
  of its own, shared by its readers.
- `trades_stream` is one subscription for the whole account, shared by every market.
- **Subscribe again on any SDK `Error`**, not only on `NetworkError`. A stream ends for all its
  readers when the connection drops, a message is lost, OKX closes the channel (`ApiError`),
  or a message cannot be read (`ValidationError`). For fills, that can be a message about any
  instrument of the account.
- **Fills made while disconnected are not sent later.** After subscribing again, read
  `trades_history` from a minute before the last fill you saw, drop repeats by trade id, and
  read it once more a little later.
- A connection that is up but sends no books is not noticed. If in doubt, compare with
  `depth()`: a `time` there that stays newer means a stale stream.
- OKX advises fewer than 30 books per connection, and one account's client has one connection
  for public data.

## History

| Read | How far back |
| --- | --- |
| `candles` | Years |
| `trades_history` | 3 months |
| `funding_payments` | 3 months |
| `funding_rates` | 92 days |

Beyond that, OKX answers with nothing and no error. The spot `trades_history` leaves out
margin orders placed elsewhere on the pair. Funding is positive when longs pay, and a
payment's amount is in the settlement currency.

On X-Perps, fees and funding are in the settlement currency that your account has chosen: USD,
USDC or USDG. So `rules().fee_asset` is `None` there, and `fee.asset` of a fill names it.

For the whole exchange, `trades_history(None, ...)` of `perp` has only the contracts that
`markets()` lists. **Fills of delisted contracts, and of inverse, dated and pre-market ones, are
left out.** The spot one and `funding_payments(None, ...)` have the delisted markets too.

## Report

`Report.snapshot` has three subaccounts of the key's own account: `trading` (cash, and open
positions at their entry price), `funding` and `earn` (Simple Earn and on-chain earn, on the
live `global` and `eea` sites). On the `tr` site positions are not read: OKX documents none
there. Unrealized profit and loss is in none. OKX sub-accounts, **money in trading bots**, dual
investment, loan collateral and staking redemptions in progress are not included, and a debt may be
missing on an account that borrows. Isolated, inverse, option and spot margin positions raise
`NotImplementedError`.

## Not built

- Earn, Wallet and `Report.history`.
- In multi-currency and portfolio margin mode: orders, perpetual collateral and limits,
  `set_leverage` and your own spot fills.
- Perpetual orders in long/short position mode.
- Collateral figures of X-Perps.
- Inverse swaps, futures with a delivery date, pre-market X-Perps, margin pairs and options.
- Orders over WebSocket, and OKX's own amend.

## What is checked

- **On the live exchange**, through this package on 2026-12-24: public data on the `global` and
  `eea` sites, and the account reads of an `eea` account in spot mode, `Report.snapshot`
  included. The account had no positions.
- **With real spot orders**, one run of seven on `BTC-USDC` on 2026-12-24: `POST_ONLY` and
  `MARKET`, a batch, `confirm`, `cancel_order`, `cancel_open_orders` and the stream of fills.
  - A new order was in `query_order` and `open_orders` at once, and a fill in
    `trades_history` after a second. One run is no guarantee of that.
  - A second cancel raised `OrderNotFound` (51400). A client order id of an open order raised
    `ApiError` (51016).
  - OKX took a resting order of the minimum size at a price so low that it was worth almost
    nothing.
- **With one real X-Perp contract**, bought and sold on 2026-12-24: `POST_ONLY` with a cancel,
  `MARKET`, `reduce_only`, `perp_position`, `leverage`, `remaining_position_limit`, the stream
  of fills and `trades_history`, whose fees matched `fees`.
- **Not checked**: `LIMIT` orders, partial fills, `cancel_orders`, `replace_order`,
  `replace_orders`, `cancel_all_after` and demo trading; and keys of the other
  sites.
- **From OKX's documentation only**: orders and positions in swaps, short positions, funding
  payments, collateral and `set_leverage`.

<!-- next -->

---

← [Nado Market](nado.md) · **Next:** [Ondo Perps Market](ondo-perps.md) →

<!-- /next -->
