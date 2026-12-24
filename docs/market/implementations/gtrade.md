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

# gTrade Market

> Perpetuals. `tribulnation-gtrade`, venue name `gtrade`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is gTrade-specific.

gTrade has no order book: a trade opens against a vault at the oracle's price, on Arbitrum,
and each trade holds its own collateral. `depth` and `depth_stream` give a
[virtual order book](#virtual-order-book), computed from the venue's price formula: use it to
price a market order, not to see what others offer or to place limits.

## Account

```toml
[accounts.gtrade]               # trading: an agent key and an Arbitrum node
venue = "gtrade"
address = "$GTRADE_ADDRESS"
agent_private_key = "$GTRADE_AGENT_PRIVATE_KEY"
rpc_url = "$GTRADE_RPC_URL"

[accounts.gtrade-read]          # the same account, read only
venue = "gtrade"
address = "$GTRADE_ADDRESS"
api_key = "$GTRADE_API_KEY"

[accounts.gtrade-public]        # its fills and Report
venue = "gtrade"
address = "$GTRADE_ADDRESS"
public = true
```

`address` is the trader's, not the agent's. The variables shown are the defaults, except
that an account with `public = true`, or that names an `api_key`, trades only if it names an
`agent_private_key` too. Without one, `public = true` does not read `GTRADE_RPC_URL` either.
`public = true` with no address serves market data only. `max_fee_per_gas` caps the gas
price, in wei (1 gwei by default).

Before the first order:

1. Register an agent for the trader and send its delegation from the trader's wallet
   ([typed-gtrade's setup](https://tribulnation.com/typed/gtrade/authenticated-setup)).
2. Approve gTrade's contract to spend the trader's USDC, for at least the collateral you
   will trade.
3. Send the agent ETH on Arbitrum: it pays the gas. The node refuses an order unless the
   wallet has its gas limit times the gas price cap: about 0.0018 ETH per order at the
   default cap of 1 gwei. The real cost is far lower, about 50 times at usual gas prices.
   A lower `max_fee_per_gas` lowers what the wallet must have, but orders are refused while
   the network's gas price is above it.
4. Choose a node of your own or a hosted one. Its URL often carries a key, so treat it as a
   secret.

Run one process per agent key. The client counts the wallet's transactions itself, and a
second program using the key makes the node refuse orders.

## IDs

- One exchange, `arbitrum-usdc`: the chain and the collateral. Market ids repeat it before
  the pair, `arbitrum-usdc:BTC/USD`, as the Catalogue does. A full id is
  `gtrade:arbitrum-usdc:arbitrum-usdc:BTC/USD`.
- Only pairs quoted in USD. The venue sizes the others in USD notional, not in the base
  asset.
- `markets()` lists the pairs open to new trades. The venue shows a pair it disabled for a
  while exactly like a delisted one, so both are left out. `market()` still opens them, to
  close a position.
- The collateral and fee asset is `USDC`. Order ids are the venue's, and one can change once
  the order's transaction lands. `query_order` and `cancel_order` take the id you were
  given, the final one, or the transaction hash (`details['transaction']`), as long as the
  client that placed the order asks. An id can end up naming two orders, when the first
  never landed: both methods then raise `ApiError`, and the hash tells them apart.

## Settings

`place_order` reads `settings['gtrade']`, typed by the `Settings` TypedDict
(`market/common.py`), and raises `ValueError` on a key it does not have; other venues' keys
are ignored.

| Key | Type | Meaning |
| --- | --- | --- |
| `reduce_only` | `bool` | Only close: raise `OrderRejected` when there is no opposite position. A retry of an order that opened one raises `ValueError`. |

## Orders

Small longs have been opened, and one closed whole, on the venue with this package. Shorts
and partial closes are tested against a local server only.

- `MARKET` only. `LIMIT`, `POST_ONLY` and `replace_order` raise `NotImplementedError`: a
  limit can fill worse than its price, and cannot close a position. Limit and stop orders
  placed elsewhere show in `open_orders` and can be cancelled.
- An order against a position closes the largest opposite trade, and never opens a hedge.
  What exceeds that trade stays unfilled: order again for the rest.
- An order fills some seconds after it is placed, or is rejected. Pass `confirm` to wait for
  it; without it, `filled_qty` is `None`. A rejected order still costs gas, and
  the venue may charge a fee for it.
- Opening needs `set_leverage` first, else it raises `LeverageNotSet`. The client keeps the
  value in memory: set it again after a restart.
- Price a close more than 1% away from the mark. The contracts may apply their own slippage,
  1% unless the position stores another, instead of the one sent. A close that could fill
  worse than its price raises `OrderRejected`, with nothing sent.
- The venue gives a close no price of its own: `query_order` reports the one you asked for.
- An order waits up to 10 s for the one before it on the same market to fill and to show in
  positions. If that one stays unresolved, another position can still be closed. An order
  that could open a hedge or close a position twice raises `ApiError`, with nothing sent.
  Orders placed through the Trading API by another program, or before a restart, count
  too: those pending or timed out, and for a minute those just sent or filled.
- A market order the oracle never fills times out, and keeps its collateral until
  `cancel_order(id)` reclaims it. The client logs a warning and never does it by itself.
  `cancel_open_orders` does not do it either: it cancels resting orders, and the venue's
  list of open orders has only those and the pending ones.
- `cancel_open_orders` tries every cancel, even when one fails, and then raises the error.
- `open_orders` and `query_order` raise `ApiError` on a pending close that another program
  placed: the venue does not say whether it buys or sells.

### Unknown outcomes

`OrderRejected` means that nothing was sent, or that the order was rejected or created
nothing. A `NetworkError` that names an order id and a transaction hash means the order may
still execute, unless it says the order was not sent. Look it up with `query_order` and the
hash: the venue can give the id to a later order.

**Bots should always pass their own `client_order_id`**, on closes too, and save it before
they place the order. Only that id retries an order. A close that never reached the node
holds up every later close of its position until it is retried, and if you did not choose
its id, the only place to find it is the text of an error.

- To retry, place the same order with the same `client_order_id`: the client sends the same
  signed transaction, which cannot execute twice. If the first never left the client, and
  the positions or the leverage changed since, it raises `OrderRejected` instead: use a new
  id. An order placed without a `client_order_id` gets a random one, and the `NetworkError`
  names it: placed again without it, the order is a new one.
- An open that may still execute holds up every order the other way on its market, which
  raises `ApiError`. If the node never answered for it, that error names its
  `client_order_id`, size and price: placing it again with them settles it, and it may open
  the position.
- Until the first transaction is found, later orders reuse its transaction number, so only
  one of them can execute.
- The signed transactions are kept in memory. After a restart, an order that would open a
  position is not signed again under a `client_order_id` the venue already has: it raises
  `ApiError`. Look for the hash before placing another.
- That does not cover closes: the venue takes no `clientId` for one. While the first is
  unresolved, any other order that would close the same position raises `ApiError`, with
  nothing sent. If the node never answered for the first, the error names its
  `client_order_id`, size and price: placing it again with them sends it again. Once it has
  filled, the same order under a new id closes more, or opens a position the other way when
  nothing is left. After a restart, look for the hash, the positions and the order history
  before you repeat a close, and set `reduce_only` so that it cannot open.

## Semantics

- `rules()`: `min_value` is the minimum at the lowest leverage; opening also needs the
  market's `minCollateralUsd`, in `details`. `api` is false when the market takes no new
  trades or its session is closed; while a session is closed, positions cannot be closed
  either.
- Fee rates leave out the venue's minimum fee (about 0.10 USD per open and per close) and
  half of the spread, charged on every fill. `fees()` applies the trader's fee tier, except
  on the pairs that skip it.
- `tickers` gives the last USDC fill of the past 24 hours, with no quotes or volumes.
- `perp_stats` has index, mark and open interest: longs plus shorts of the trades in USDC,
  in base units. It leaves out trades in other collaterals, which are most of some markets,
  and USDC trades from before the venue's v10. The venue leaves out some prices for a
  while: reading every market leaves those out, and naming one raises `MissingData`, as
  `index` does.
- `perp_position` adds up the trades on one side. The liquidation price is given only for a
  single trade: with several, `None` means unknown, not safe. It raises
  `NotImplementedError` when longs and shorts are open together, or a trade has another
  collateral.
- `collateral_id` names the wallet's spendable USDC: the smaller of its balance and its
  allowance to gTrade's contract. `sdk.collateral(id)` gives it as both `equity` and
  `free_collateral`. **It is not the collateral of your open trades**, which has left the
  wallet and is not counted anywhere in it. The margins and `leverage` are therefore always
  0: do not read a liquidation risk from them. Use `perp_position` for that, and the Report
  for the account's whole USDC. `margin_mode` is `cross` because every market draws on this
  USDC; the trades themselves are isolated.
- `available_notional` is that USDC times the leverage. An agent's own limits are not
  included.
- `remaining_position_limit` is what the open-interest caps of the pair and its group leave
  on each side. The venue's limit on skew is not published, so it is not included.
- `trades_history` and `trades_stream` read the venue's public history. Fills name no order
  (`order_id` is `None`), and a close reports what was left of its trade. `details` has the
  funding and borrowing the trade has realized.
- Fills do not add up to the trader's P&L. A liquidation takes all the trade's collateral,
  more than its price and fee show; `details['pnl_net']` has the trade's net result. The
  fees of leverage updates are in no fill.
- `trades_history` raises `ApiError` for the whole window when the venue does not give the
  size of a fill in it: some partial closes and increases from before v10, and a close whose
  opening its history lacks. Read around it with narrower windows. `fee` is `None` where the
  venue does not say it, as on fills from before v10.

## Virtual order book

`depth` and `depth_stream` say what a market order that opens a position would fill at now,
for each size. `book.market_buy_price(qty=...)` and `market_sell_price` give that fill price,
before fees. Nobody's orders rest there: the book is indicative. After a trade the prices on
its side get worse for some minutes.

- The prices follow the [venue's formula](https://docs.gains.trade/developer/integrators/guides/building-the-virtual-order-book.md):
  the oracle's price, half of the fixed spread, the impact of volume (the pair's depth and
  what traded on that side in the last 6 minutes), and the impact of skew. At the sizes where
  levels end they are the contract's own; between them, from 100 USD up, the error is about
  3% of the impact at most.
- The order fills at the oracle's price some seconds later, so the price can still move.
- It prices opening a position. A close can get a better or a worse price: some pairs charge
  another impact soon after an increase, or none later.
- A side ends where the pair's published depth does, less what traded recently, and at 10
  million USD at most. That is no limit of the venue: a larger order can still fill, at a
  worse price. What it takes is in `remaining_position_limit`.
- The book is empty while the market is delisted, its session is closed, or the venue takes
  no new positions. `MissingData` means that an open market has no price now.
- The stream gives a book with each new price, about twice a second at most. The volume and
  the open interest behind it are up to 10 seconds old, and whether the session is open, up
  to a minute. When they cannot be read the stream ends with an error: open it again.
- The venue's own book endpoint is not used: it puts levels at the wrong distance from the
  mark on most markets.

## Not supported

- `candles`: the venue's are mark prices without volume.
- Funding: `next_funding`, `funding_rates` and `funding_payments` are not available, and
  `perp_stats` leaves funding unset. Longs and shorts each have their own rate, so the one
  rate these methods return would be wrong for a side. It accrues every second inside the
  trade, with no payment times, and both sides also pay the vault a borrowing fee. Read the
  current rates on [gains.trade](https://gains.trade/), or with `typed-gtrade`
  (`client.trading.markets.funding`).
- `perp_collateral` of a market: each trade is its own bucket, a market can have several,
  and the venue does not say what a trade's maintenance margin is.

<!-- next -->

---

← [GRVT Market](grvt.md) · **Next:** [KuCoin Market](kucoin.md) →

<!-- /next -->
