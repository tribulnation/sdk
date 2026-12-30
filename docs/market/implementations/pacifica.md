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

# Pacifica Market

> Spot and perpetuals. `tribulnation-pacifica`, venue names `pacifica` and `pacifica_testnet`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Pacifica-specific.

## Account

```toml
[accounts.pacifica]             # trading: the account's own key, or an agent key
venue = "pacifica"              # or "pacifica_testnet"
address = "$PACIFICA_ADDRESS"
private_key = "$PACIFICA_PRIVATE_KEY"

[accounts.pacifica-read]        # the same account, read-only
venue = "pacifica"
address = "$PACIFICA_ADDRESS"
public = true
```

Every account read is public, keyed by the account's address, so an `address` alone serves
them, the fills stream included. A `private_key` also places and cancels orders and sets
leverage. It is the account's own key, whose address is then the default `address`, or an
agent key bound to the account. With an agent key always configure the `address`: without
it the client acts on the agent key's own address, and nothing tells the two apart.

An agent key is not trade-only at Pacifica: it can also request withdrawals to the account's
own address and deposit the account's funds into any vault, including somebody else's.

`api_key` is optional and only raises the rate limits. With the fields omitted, `pacifica`
reads `PACIFICA_ADDRESS`, `PACIFICA_PRIVATE_KEY` and `PACIFICA_API_KEY`, and
`pacifica_testnet` the same names prefixed `PACIFICA_TESTNET_`. An account with only an
`address` therefore also trades when the private key variable is set. A configured
`private_key` is never paired with the address in the environment. Unless the account is
`public`, a configured `address` or `private_key` that is blank, or names an unset
variable, fails when the account loads.

`public = true` is read-only: it ignores the private key variable and refuses a
`private_key`. With no address, or one that is unset, it serves market data only.

## IDs

- Two exchanges, `spot` and `perp`, on the one account. Market ids are Pacifica's symbols,
  unchanged and case-sensitive: `SOL-USDC`, the one spot market of mainnet, and `BTC` or
  `kBONK` on `perp`. `SOL` is the perpetual, and the spot asset in balances.
- The quote, collateral and funding asset is `USDC`. It is the fee asset too, except that a
  spot buy pays its fee in the asset bought. Order ids are Pacifica's integers, as strings.

## Spot

- `rules().fee_asset` is `None`, and each fill names its own: a buy of 10 SOL at a 0.04% rate
  credits 9.996 SOL. A sell of the whole amount ordered therefore fails after a buy: sell
  what `balances` says is there, cut to the lot size.
- `trades_history` has the exact fee of a buy. `trades_stream` divides the USD fee Pacifica
  sends by the price, which is within 1e-8 SOL of it.
- Pacifica names no free balance. `balances` takes what resting limit orders hold off the
  total: the value of a buy in USDC, the size of a sell in the asset. Stop orders hold
  nothing. Each call reads the account and its open orders.
- **Pacifica lends USDC by itself.** An account with spot collateral can buy more than its
  USDC, which leaves a negative balance. It pays interest on what its USDC and unrealized
  PnL together fall below zero, and Pacifica can sell the spot assets to repay the debt.
  `free` is at most the USDC held and at most what Pacifica lets the account spend. With an
  unrealized loss on the perpetuals, spending all of it can still borrow, and `place_order`
  stops no buy that does.
- `collateral_ids()` are `<account>:spot:SOL` and `<account>:spot:USDC`. The USDC is the
  perpetuals' margin too, so their `collateral_id()` is the same one.
- A sell of more than the account holds is refused: `OrderRejected`.
- Exchange-wide `trades_history` files the fills of a delisted market under `perp`.
- Rates are the perpetuals'. Orders cannot be reduce-only: the setting raises `ValueError`
  before anything is sent. There is no leverage to set.

## Semantics

- `depth` and `depth_stream` hold at most 10 levels a side. Every stream message is a whole
  book, and consumers of one market share one subscription.
- `depth_stream(levels=1)` reads the `bbo` channel instead, sent on every change of the best
  bid or ask, ahead of the book channel. It sends nothing on subscribe: on a quiet market the
  first book can take tens of seconds or more, where the book channel sends one at once.
- Tickers carry only the 24h quote volume: Pacifica publishes no last price, bid or ask in
  bulk. Use `depth` for the top of the book.
- Pacifica counts both sides of each trade and position. Candle volume, 24h volume and open
  interest are halved here, so they are half of what its site shows.
- `rules().fees` is the lowest tier's schedule and `fees()` the account's own rates, the
  same in every market. The largest order is in USD, so it stays in `rules().details`.
- Candles serve `1m`, `5m`, `15m`, `1h`, `4h` and `1d`. Periods without trades are missing.
- Funding settles hourly. `next_funding` and the funding in `perp_stats` are Pacifica's
  estimate for the current hour, positive when longs pay. `funding_rates` holds the paid
  rates, stamped a few seconds after the hour. `funding_payments` are positive when
  received; Pacifica filters them neither by market nor by time, so a call pages through
  the whole account's funding back to `start`.
- `trades_history` is read in windows of 30 days, at least one request each.
- `LIMIT` rests until cancelled, `POST_ONLY` is Pacifica's `ALO`, and `MARKET` is an
  immediate-or-cancel limit at `price` (Pacifica's own market order is bounded by a slippage
  percentage, not a price). Placement answers only an order id, so `filled_qty` is `None`
  unless you pass `confirm`, which polls `query_order`. Configure an `api_key` to use it:
  one such read costs about 9 of the 100 credits a minute an IP has without one.
- A `POST_ONLY` order that would take is accepted, then rejected: `place_order` does not
  raise, and `query_order` shows it inactive with nothing filled.
- `settings={'pacifica': {'reduce_only': True}}` makes a perpetual order reduce-only, on testnet
  too (the key is always `pacifica`). Any other `pacifica` setting raises `ValueError`
  before anything is sent.
- `LIMIT` and `MARKET` orders wait about 200 ms at Pacifica, `POST_ONLY` ones do not. An
  order that would trade with your own resting order cancels the resting one. Streams end
  after 24 h: open them again.
- A refused placement raises `OrderRejected`, nothing resting. A reused `client_order_id`
  raises `BadRequest` instead, because the earlier order may still rest; so does an order
  that is invalid and was not sent. After a plain `ApiError`, such as a proxy's timeout,
  or a `NetworkError`, this order may rest. `client_order_id` must be a full UUID.
- `query_order` answers for any account's order: Pacifica does not say whose it is. It
  repeats an unknown answer for up to about 10 s, so `None` right after placing does not
  prove there is no order.
- `open_orders` lists limit orders only, while `cancel_open_orders` also cancels the
  market's stop, take-profit and TWAP orders. `replace_order` cancels, then places.
- Pacifica has no dead man's switch: `cancel_all_after` raises `NotSupported`, and resting
  orders survive a disconnect.
- Collateral is the account's one cross bucket, whatever the perpetual. Its `leverage` is
  computed from the positions at the mark price. Free collateral plus initial margin and
  what resting spot buys hold is the equity. Accounts holding an isolated position raise
  `NotImplementedError` from `perp_collateral()` and `available_notional()`: Pacifica
  counts that margin as used, but not in the cross equity.
- Every perpetual's `collateral_id()` is `<account>:spot:USDC`, whose free amount leaves out
  spot assets and unrealized profit.
- `leverage()` is the market's setting, the market's maximum where it was never set.
  `set_leverage` takes whole multiples up to that maximum, and Pacifica refuses to lower it
  while a position is open.
- `remaining_position_limit` names no cap: Pacifica publishes none. An order refused
  because the market's open interest is at its cap raises `OpenInterestCapped`.
- On perpetuals, market data, account reads, orders, cancels and `reduce_only` are verified
  on mainnet, the orders with one small BTC cycle and an agent key (2026-12-24).
  `replace_order`, `cancel_open_orders`, `trades_stream` and `set_leverage` are verified on
  testnet only.
- On spot, market data, balances, orders, cancels, fills and `trades_stream` are verified on
  mainnet, the orders with one small `SOL-USDC` cycle and an agent key (2026-12-26): a buy, a
  resting sell and its cancel, and a sell. A balance still counts what a resting sell holds.
  `replace_order` and `cancel_open_orders` are verified on testnet only.
- All orders used EVM accounts, none a Solana account.

<!-- next -->

---

← [Ondo Perps Market](ondo-perps.md) · **Next:** [Phoenix Market](phoenix.md) →

<!-- /next -->
