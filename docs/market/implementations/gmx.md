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

# GMX Market

> Perpetuals. `tribulnation-gmx`, venue names `gmx` and `gmx_testnet`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is GMX-specific.

On GMX you trade against a pool of liquidity, at an oracle's price, on Arbitrum. You sign each
order with your wallet's key, and GMX sends it to the chain: you need no ETH and no node of your
own. Everything is paid in USDC, the fee for sending an order included. You can also
[send it yourself](#sending-through-your-own-node), for ETH, also when GMX's API is down.

> [!WARNING]
> **Orders have run on GMX's testnet only. None has been placed on Arbitrum itself.** Market data is
> tested on both. Start with a small order, and see [what was tested](#what-was-tested).

## Account

```toml
[accounts.gmx]                  # trading
venue = "gmx"
private_key = "$GMX_PRIVATE_KEY"

[accounts.gmx-read]             # any wallet, read only
venue = "gmx"
address = "$GMX_ADDRESS"

[accounts.gmx-public]           # market data only
venue = "gmx"
public = true
```

| Field | Default | |
| --- | --- | --- |
| `private_key` | `GMX_PRIVATE_KEY` | The key of the wallet that holds the USDC. It signs here and is never sent. |
| `address` | `GMX_ADDRESS` | The wallet to read. Not needed with a key. |
| `rpc_url` | `GMX_RPC_URL`, else the network's public node | A node, to read positions, orders and their events, and to send orders by the `rpc` route. **It must serve `eth_getLogs` over a day, 345,600 blocks**, or every order with a `client_order_id` is refused, by either route: some free plans do not. Treat it as a secret: it often carries a key. |
| `max_order_fee` | 2 USDC | The most one order may pay to be sent and executed; by the `rpc` route, the worth of its ETH. An order that would pay more is refused, **closes included**. An open is refused too when its close would pay more. |

- `gmx_testnet` is GMX on Arbitrum Sepolia. It reads the same names prefixed `GMX_TESTNET_`.
- An account that names an `address`, or is `public`, never takes the key from the environment.
  A `public` one takes no `rpc_url` from it either, unless it names a key. With `GMX_ADDRESS` set
  it also reads that wallet.

### Before the first order

1. **Send USDC to the wallet, on Arbitrum.** It must be native USDC,
   `0xaf88d065e77c8cC2239327C5EDb3A432268e5831`, not USDC.e.
2. **Approve GMX's router to spend it**: an ERC-20 `approve` from the same wallet. The router is
   `0x7452c558d45f8afC8c83dAe62C3f8A5BE19c71f6`; check it against
   [GMX's list](https://docs.gmx.io/docs/api/contracts/addresses/). The SDK never sends an
   approval. This transaction needs a little ETH; orders by the default route need none.
3. **Keep USDC for fees, on top of the collateral.** Every order pays its fee from the wallet,
   closes too. **With no USDC left in the wallet, or none left of the approved amount, you can
   close a position only by the [`rpc` route](#sending-through-your-own-node).** Keep about
   0.002 ETH in the wallet for that.

Opening is refused unless the wallet can also pay the fee of the later close. After that nothing
is set aside, so do not spend it elsewhere.

## IDs

- One exchange, `arbitrum-usdc`: the chain and the collateral. Market ids repeat it before the
  address of the pool's market token, GMX's own id of the market:
  `arbitrum-usdc:0x70d95587d40A2caf56bd97485aB3Eec10Bee6336` is `ETH/USD [WETH-USDC]`. A full id is
  `gmx:arbitrum-usdc:arbitrum-usdc:0x70d95587d40A2caf56bd97485aB3Eec10Bee6336`.
- **Write the address with its checksum**, the upper and lower case letters GMX gives it. Another
  spelling or GMX's name of the market raises `ValueError`.
- To find a market by name, look it up in [GMX's list](https://arbitrum.gmxapi.io/v1/markets), as
  `marketTokenAddress`. The name of one you have is `rules().details['market']['symbol']`.
- On the testnet the exchange is `arbitrum-sepolia-usdc`, and the collateral a test token,
  `USDC.SG`.
- **One asset can have several markets**, one for each pool: `SOL/USD [SOL-USDC]` and
  `SOL/USD [BTC-USDC]`. They share the price, but each has its own depth, open interest, rates
  and positions.
- Only pools with native USDC as their short token. Pools with USDG or a single token, and GMX on
  Avalanche and MegaETH, are left out.
- `kPEPE`, `kSHIB`, `kBONK` and `kFLOKI` are priced and sized **per 1 token**, not per 1000. The
  `k` is only in the name.

## What an order costs

Three costs, and only the first is in `fees()`:

| Cost | How much | Paid from |
| --- | --- | --- |
| Position fee | 0.04% or 0.06% of the size on most markets, at each open and each close | The collateral |
| Sending and executing | A fixed amount for any size, below | USDC in the wallet |
| Price impact | Depends on size and on the balance of the pool | The price |

Sending and executing one order, from GMX's quotes of 2026-12-27:

| | Arbitrum | Testnet |
| --- | --- | --- |
| Open or add | 0.28 USDC | 1.04 USDC |
| Reduce or close | 0.42 USDC | 1.60 USDC |

- So on Arbitrum a 1,000 USD position costs about 1.50 to 1.90 USDC to open and close: 0.70 to
  send, before what comes back, and 0.80 to 1.20 of position fees. On 100 USD, sending is most
  of the cost.
- The figures follow the network's gas price. They are the quotes of a quiet hour, and nothing was
  paid on Arbitrum.
- A close asks for 1.5 times the quote, because it needs more gas and is not executed otherwise.
- **Part of it comes back, as WETH and ETH.** GMX takes the whole amount, turns it into WETH, and
  returns what it does not use to your wallet. On the testnet one order paid 1.05 USDC and used
  about 0.34. So each order leaves some WETH and ETH in the wallet, and the USDC goes down by more
  than the order cost. The SDK never turns them back into USDC.
- The lower position fee is for orders that make longs and shorts more even. `rules().fees` is
  `None`, since an order can pay either, and `rules().details` has both. `fees()` gives the
  higher one.

## Orders

```python
await market.set_leverage(Decimal(5))
order = {'type': 'MARKET', 'qty': 0.05, 'price': 1610, 'client_order_id': my_id}
response = await market.place_order(order, confirm=timedelta(seconds=30))
```

- `MARKET` only. `LIMIT`, `POST_ONLY` and `replace_order` raise `NotImplementedError`.
- **An order never fills worse than `price`.** One that would now raises `OrderRejected`, with
  nothing sent, closes too. It fills 2 to 5 seconds after it is placed, at the oracle's price of
  then, and GMX cancels it if that is worse. So leave some room.
- **`price` does not cover the swap of a long's profit**: see
  [Closing a long in profit](#closing-a-long-in-profit).
- `place_order` waits until the order is on the chain, about 2 seconds, not until it fills. Pass
  `confirm` to wait for the fill; without it, `filled_qty` is `None`.
- **An order against a position closes it**, and never opens the other side. What exceeds the
  position stays unfilled: order again for the rest. What would be left of it is closed too when
  it is at most 1% of the position and under 1 USD. **GMX itself closes the whole position in two
  more cases**: when less than 1 USD of size would be left, whatever the percentage, and when the
  remaining collateral with its P&L would be under 1 USD. `filled_qty` has what was closed.
- Opening needs `set_leverage` first, else it raises `LeverageNotSet`. The client keeps the value
  in memory: set it again after a restart.
- An open needs at least 1 USD of size and 1 USD of collateral after fees.
- **An open is refused while GMX's prices disagree.** Its size in USD comes from the oracle's price,
  so a wrong one would make the order too large. It raises `ApiError`, with nothing sent, when that
  price is more than 2% from the one in GMX's market list (they were at most 0.44% apart when
  measured), or when the list leaves the market out or marks its data as old. GMX gives no time for
  the listed price, so an old one that it does not mark only shows by the difference. An open is
  refused the same way when GMX's price of USDC is more than 2% from 1 USD, because its collateral
  is worked out from it. A close takes its size from the position, and needs none of them.
- GMX sizes orders in USD, so the quantity filled differs a little from the one asked for, as the
  price moves.
- Reducing a position leaves its collateral in place, so its leverage goes down. Closing it whole
  returns all of it.
- A market with a long and a short open together, or a position with another collateral, is
  refused: close it on GMX's app.
- One order at a time on each market, those of other programs included. While an earlier one is
  unresolved the next waits some seconds, then raises `ApiError`, with nothing sent, **closes
  included**. After an order of the default route that never shows on the chain, that lasts up to 90 seconds. One that is
  on the chain blocks the market until GMX executes or cancels it: normally seconds, but about 6
  minutes when nothing executes it, by GMX's documentation.
- **A cancelled order still costs something.** The collateral comes back in full. The cost of
  sending it, and part of the cost of executing it, do not.
- A market order cannot be cancelled for its first 300 seconds, and normally ends within seconds.
  `cancel_order` raises `BadRequest` for it. Limit and stop orders placed elsewhere show in
  `open_orders` and can be cancelled. That takes seconds, costs a fee in USDC too, and raises
  `NetworkError` when its end was not seen in 30 seconds: it may still execute. In the
  first 8 seconds or so of an order GMX does not know it yet: the cancel raises `ApiError`, and the
  order may still be open, so try again. `cancel_orders` raises the first error while the other
  cancels go on. `cancel_open_orders` leaves market orders alone.

`place_order` reads `settings['gmx']`:

| Key | Type | Meaning |
| --- | --- | --- |
| `reduce_only` | `bool` | Only close: raise `OrderRejected` when there is no opposite position. |
| `route` | `'api'` or `'rpc'` | Who sends it: GMX's API, the default, or [your own node](#sending-through-your-own-node). `cancel_order` and `cancel_open_orders` read it too. |

### Bots: pass your own `client_order_id`

**Give every order an id of your own, closes included, and save it before you place the order.**
Only that id can retry an order whose outcome is unknown.

- `OrderRejected` means that nothing filled: the order was not sent, or GMX refused or cancelled
  it. Use a new id for the next order.
- `NetworkError` means that the outcome is unknown, and names the id. **The order may still
  execute**, unless the error says that it can no longer get there. By the default route a signed order
  is valid for 60 seconds; a transaction of the `rpc` route has no end.
- To retry, place **exactly the same order with the same id**: same size, price and settings. The
  client looks for the first one, and returns it or sends the same signed order again, which
  cannot execute twice.
- This also works after a restart, for about 5 days, because GMX keeps a mark made from the id and
  the order. An order by the `rpc` route is found for about one day. **With another size or price it is a new order after a restart, and both can fill**:
  save those too. The client that placed the first one raises `ValueError` instead.
- After a crash, wait a few seconds before you retry, and look at the position first: GMX may not
  show an order it has just received. A new client looks for it twice, the second time just before
  it sends, but cannot see what GMX does not show yet, and then both would fill.
- `ApiError`, `RateLimited` and `AuthError` mean that nothing was sent: place the order again, with
  the same id.
- An order without an id gets a random one. Placed again without it, it is a new order.

### Sending through your own node

```python
await market.place_order(order, settings={'gmx': {'route': 'rpc'}})
await market.cancel_order(id, settings={'gmx': {'route': 'rpc'}})
```

The wallet sends its own transaction through `rpc_url` and pays in ETH. GMX's keepers still execute
the order. The worst price, `reduce_only`, `max_order_fee` and the checks before sending are
the same.

**An order never changes route by itself**, because the first one may still execute after a lost
answer. You choose the route on each call.

| Each needs | Open | Close | Cancel |
| --- | --- | --- | --- |
| ETH in the wallet | Yes, for its later close too | Yes | Gas only |
| USDC in the wallet, approved | The collateral | No | No |
| Your node and GMX's oracle | Yes | Yes | Yes |
| GMX's API | **Yes**: room in the market, listed price, leverage limits, balances | No | No |

- The oracle, which has the prices, token decimals and sessions, and the indexer, which has the fills,
  are other servers than the API. If only the indexer is down, an order is placed, but how it ended
  is unknown, a cancel cannot be confirmed, and the next order on that market is refused for about
  30 seconds after the earlier one got on the chain.
- With the API down, `venue.perp.market(id)`, `perp_position`, `index`, `open_orders` and
  `query_order` work too. `set_leverage`, `rules`, `tickers`, `perp_stats`, `depth`, fills and
  balances do not.
- **What it costs.** An order pays GMX's execution fee ahead, for more gas than it needs, and gets
  the rest back as ETH or WETH; and its own gas. At the gas price of 2026-12-28 it pays about
  0.0003 ETH ahead on Arbitrum, from GMX's published gas figures: nothing was paid there. On the
  testnet it paid 0.0008 ETH ahead, and an order cost about 0.00036 ETH in the end. A cancel or an
  approval costs gas only.
- An order that could cost more than `max_order_fee`, is refused, **closes included**: the execution fee, plus its own gas at
  twice the current price. In a gas spike, raise it with a new client.
- **Use one client per wallet on this route**, and send nothing else from the wallet at the same time.
  Every transaction of a wallet has a number, and two that take the same one leave only one alive.

**The same id cannot execute twice**, by this:

1. The client keeps the signed transaction in memory. The same order placed again sends the same
   bytes, whatever route the call names, and the chain executes them once.
2. After a restart, a new client looks for the order's mark in the wallet's open orders and in the
   chain's events of the past day, up to a certain block. If it is not there, the new transaction takes
   the number that follows those mined by that block. So if the first one is still on its way, only one
   of the two can be mined.
3. When it cannot look, it raises `NetworkError` and sends nothing. That happens with a node that
   does not serve a day of events (the public nodes do; some free plans allow only a few blocks). It is so
   for orders with an id on **both routes**. It also happens in the first 90 seconds of a new client
   while GMX's API is down, because an order given to it before may still arrive. And for 30
   seconds after a transaction of the wallet that this client did not send, such as an approval. An
   order without an id does not wait.

Where it does not hold, and what to know:

- **More than a day later**, for an order by the `rpc` route, or when GMX's API does not answer within
  5 seconds. Look at the position and your fills first.
- **After a restart, from `rpc` to the default route**, while the first transaction is still on its
  way: the API's order has no number to share. Retry by the route you used, or wait until the
  first is mined or replaced.
- **After a restart, `OrderRejected` by `rpc` is about this attempt.** The client first checks that no
  transaction of the wallet waits in the node, but a node may not show one. If an earlier call ended
  in `NetworkError`, look at the position before you order under a new id.
- **A transaction does not expire.** Until it is mined, or another of the wallet takes its number,
  the same client refuses orders by the default route on that market. One by `rpc` takes its number
  and goes on.
- With another size, price or `reduce_only`, or without an id: that is a new order.

### Closing a long in profit

GMX pays a long's profit in the pool's long token (WETH, BTC and so on), and the close swaps it
to USDC in the same pool, at the oracle's price less a fee of 0.05% or 0.07% and a price impact.
**That swap has no limit, neither from your `price` nor from GMX.**

- **It can cost up to the whole profit**, counted before fees and funding. Those are then paid from
  what is left, and from the collateral if that is not enough.
- **What it costs.** With GMX's figures of 2026-12-27, a profit of 10,000 USD would lose about 0.1%
  of it on `BTC/USD [BTC-USDC]`, 0.2% on `ETH/USD [WETH-USDC]`, 0.4% on the median market and 2% on
  the worst. The closes of the 45 days before paid 0.05% in the median, and 6.1% at most.
- Others can move the pool before your order executes. Small markets that share WETH or BTC with
  the big ones cost the most.
- **If GMX cannot make the swap, the close still goes through and the profit arrives in the long
  token.** The SDK does not sell it, and the Report counts only USDC and WETH.
- Shorts have no such swap: their profit is already in USDC.

The SDK sets no limit because the only one GMX takes is on the whole payout: below it GMX would
cancel the close, and you would keep the position.

### When a close is refused

A close can raise `OrderRejected` with nothing sent, because the pool is too unbalanced. It
happened on the testnet: a long of 80 USD would have paid 137 USD of price impact to close.

**Why.** GMX charges price impact to orders that make longs and shorts less even. In a small or
one-sided pool, closing can do that so much that the impact is larger than the position. GMX
cancels such an order, whatever its price, so the client checks first and does not spend a fee.

**A smaller size does not help, nor does a looser `price`.** What you can do:

1. Try again later. It works once other traders make the pool more even.
2. Meanwhile, keep the position away from liquidation: add collateral on
   [GMX's app](https://app.gmx.io/). The SDK does not do this.
3. To stop the price risk, open the opposite position on another market or exchange.

To avoid it, stay out of markets with little depth or with nearly all the open interest on one
side. `depth` prices opening, so it does not warn you.

## Holding a position

**Longs and shorts pay different rates.** Each side has its own funding rate, which it pays or
receives, and the larger side usually also pays a borrowing fee. Both add up every second and
are taken when the position changes. There are no payment times.

One reading of `ETH/USD [WETH-USDC]`, in % per hour:

| | Funding | Borrowing | Net |
| --- | --- | --- | --- |
| Long | +0.0018 | 0 | +0.0018: receives |
| Short | -0.0017 | 0.0008 | -0.0025: pays |

The two are not each other's mirror: here shorts pay more than longs get, and on some markets the
rates differ many times over. So `perp_stats` leaves funding unset, and `next_funding`,
`funding_rates` and `funding_payments` raise `NotImplementedError`. Read the current rates from
`rules()`, where a negative one is paid:

```python
rules = await market.rules()
ticker = rules.details['ticker']
long_per_hour = Decimal(ticker['netRateLong']).scaleb(-30)
short_per_hour = Decimal(ticker['netRateShort']).scaleb(-30)
```

## Depth

`depth` and `depth_stream` say what a market order that **opens** a position would fill at now,
for each size. `book.market_buy_price(qty=...)` and `market_sell_price` give that price, before
fees. Nobody's orders rest there: GMX publishes its price impact in the form of a book.

- It is indicative. The order fills seconds later, at the oracle's price of then.
- `estimated_depth_stream` raises `NotImplementedError`, since the depth is indicative.
- **A close can fill at another price.**
- A side ends where the room to open does, and is empty when there is none. Part of the room is
  liquidity that GMX adds at the moment of the trade, and may not give every account.
- The stream sends a whole book about once a second. GMX closes the connection every 12 to 18
  minutes, and the stream goes on over a new one by itself. It ends with an error after a minute
  without any.
- GMX allows 64 books at a time on one client.
- The testnet has no book: both raise `NotSupported`.

## Semantics

- `rules()`: the tick and the step are the smallest units of GMX's contracts, so they are very
  fine. `api` is false when the market takes no orders or its session is closed. Leverage limits
  and fees of stocks and commodities change with their session, so the rules are at most a
  minute old.
- `tickers` gives the last fill of the past 24 hours and the USD traded. No bid or ask.
- `perp_stats` has the oracle's price as both index and mark, and open interest as longs plus
  shorts, in base units.
- `remaining_position_limit` is what the pool still takes on each side, in USD, the same for
  every account.
- `perp_position`: the entry price includes price impact, so it matches your fills and not the one
  that GMX's app shows. **There is no liquidation price**: `None` means unknown, not safe. GMX's
  app shows it.
- `collateral_id` names the wallet's spendable USDC: the smaller of its balance and the amount
  approved. **The collateral of open positions is not in it**: it has left the wallet. The margins
  are therefore always 0, so do not read a liquidation risk from them.
- `available_notional` is that USDC, less twice `max_order_fee` (for an order and for its close),
  times the leverage, and less the position fee. It does not look at the room in the pool: see `remaining_position_limit`.
- Fills include liquidations. They carry the position fee, less any discount of your account.
  **They do not add up to your P&L**: funding, borrowing and the cost of sending and executing
  are in no fill.
- `trades_stream` asks GMX for new fills every few seconds, because GMX streams none by account.
  It also has fills made elsewhere. It misses a fill that GMX lists more than 5 minutes late:
  `trades_history` has it.
- `query_order` can show an order as active for some seconds after it ended. A limit or stop order
  that reduces has size 0 once it is cancelled: GMX keeps its size in USD only.

## What was tested

On GMX's testnet, on 2026-12-27, through this package, opening 10 to 20 USD at a time:

- Opening, adding, closing in part, and closing with a larger order, which did not flip; then a
  short, opened and closed. With `confirm` each returned in 5 to 8 seconds. Size, entry price,
  fills, `query_order` and the Report agreed after each.
- The same `client_order_id` again, from the same client and from a new one: the first order's id,
  and no second order. With another size, `ValueError`.
- Refused with nothing sent: `reduce_only` without a position, a price that could not be met, a
  `max_order_fee` that was too low, and a close in an unbalanced pool.
- Cancelled by GMX, with the client's own price check off: an open at a price that could not be met,
  and the close in the unbalanced pool. Both raised `OrderRejected` with the reason after 7 to 8
  seconds, and the position did not change.
- Limit orders placed elsewhere: shown by `open_orders` and `query_order`, and cancelled in 9 to 14
  seconds, once GMX knew them. A second cancel raised `OrderNotFound`.

By the `rpc` route on 2026-12-28, also on the testnet:

- Opening 20 USD, adding 10 twice, and closing it all. The close ran with GMX's API blocked and the
  USDC approval set to 0, and took no USDC. With `confirm` each returned in 6 to 8 seconds.
- Two orders whose every answer from the node was lost. One was placed again by the same client, the
  other by a new client on each route. Each was executed once.
- A cancel of a stop order with the API blocked, in 8 seconds.

On Arbitrum, one book was followed for 20 minutes. GMX closed the connection after 12, and the
next book came 6 seconds later, over a new one.

One read after a fill failed, because the testnet's public node answered an error. It raised
`ApiError`, and says nothing about the order before it.

**Not tested:**

- Any order on Arbitrum itself, and what one really costs there: the figures above are quotes.
- Larger sizes, the swap of a large profit into USDC, and a busy network.
- An order whose outcome stays unknown: only against a copy of GMX's answers.
- A liquidation.

## Not supported

- `LIMIT` and `POST_ONLY` orders. GMX has limit orders, but one can stay unfilled after its
  price is reached. Every fill takes, so there is no post-only.
- `candles`: GMX's are of the oracle's price, not of trades.
- Funding methods: see [Holding a position](#holding-a-position).
- `perp_collateral` of a market: each position holds its own collateral.
- Approvals, adding or removing collateral, and turning WETH back into USDC.

<!-- next -->

---

← [Gate Market](gate.md) · **Next:** [GRVT Market](grvt.md) →

<!-- /next -->
