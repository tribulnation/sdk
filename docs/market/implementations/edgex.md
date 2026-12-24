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

# edgeX Market

> Perpetuals. `tribulnation-edgex`, venue name `edgex`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is edgeX-specific.

## Account

```toml
[accounts.edgex]                # trading: reads, cancels and orders
venue = "edgex"
trading_account_id = "$EDGEX_ACCOUNT_ID"
api_key = "$EDGEX_API_KEY"
api_secret = "$EDGEX_API_SECRET"
passphrase = "$EDGEX_PASSPHRASE"
signer_private_key = "$EDGEX_SIGNER_PRIVATE_KEY"

[accounts.edgex-public]         # market data only
venue = "edgex"
public = true
```

edgeX lets you create an API key only after you stake 1,000 EDGE from your Spot account.
Create it on [edgeX's API page](https://pro.edgex.exchange/en-US/edgex-api).

An API key belongs to one edgeX account, whose id is `trading_account_id`. The key, its
secret and its passphrase read the account, cancel its orders, set its leverage and stream
its fills. Placing orders also needs the signer key, which is optional. With the fields
omitted, `edgex` reads the variables above, `EDGEX_SIGNER_PRIVATE_KEY` only when `api_key`
is omitted too: an account with its own `api_key` and no `signer_private_key` places no
orders.

> **Only partly verified on a live account** (2026-12-24, a few orders of minimum size):
> a `POST_ONLY` order, a `MARKET` buy with `confirm`, `cancel_order`, `query_order`, fills
> and their stream, a long position's size, and collateral, `leverage`, position limits and
> the report while the account held no position. `fees` ran on an account without rates of
> its own. **Not yet:** a resting `LIMIT` order, `reduce_only`, a buy priced above the band,
> `replace_order`, several orders at once, `cancel_open_orders`, `set_leverage`,
> `funding_payments`, `open_orders` with an order resting, a position's entry and
> liquidation price, a short position, and API keys created on edgeX's API page. Start with
> minimum sizes and check the results on edgeX. Public market data is verified live
> (2026-12-23).

## IDs

- One exchange, `perp`. Market ids are contract names (`BTCUSDC`); the numeric
  `contractId` edgeX's own calls take is resolved internally. `markets()` lists the
  contracts edgeX displays. `market()` also opens the others, which edgeX still flags as
  tradable (`rules().details['enable_display']` tells them apart). A hidden contract's index
  may be frozen.
- Contracts are cached: `rules(refetch=True)` picks up new ones and changed rules.
- The collateral, fee and funding asset is `USDC`. Order ids are edgeX's numeric order ids.

## Settings

`place_order`, `place_orders`, `replace_order` and `replace_orders` read
`settings['edgex']`:

| Key | Type | Meaning |
| --- | --- | --- |
| `reduce_only` | `bool` | Only reduce the position. At low liquidity, or at the open-interest cap, edgeX accepts no other order. |

## Semantics

- `rules().rel_max_price` and `rel_min_price` are edgeX's price band around the oracle
  price: a buy may not be priced above it, nor a sell below it. `fees` are the standard
  rates.
- Books hold at most 200 levels per side; `levels` up to 15 reads edgeX's 15-level book.
  They have no timestamp (`Book.time` is `None`). `depth_stream` applies edgeX's updates
  to its snapshot, and fails with `NetworkError` when one is missed or the connection
  drops: subscribe again.
- **Stalled books are invisible.** If edgeX kept its connection alive but stopped updating
  one book, nothing would show it, since books carry no time.
- `tickers()` takes one snapshot of the ticker stream, on the connection the books use,
  because edgeX's REST tickers have no bid or ask. Best-level sizes are not published.
  Volumes cover edgeX's own window: 24 hours plus up to 30 minutes.
- Candles are trade candles with base and USDC volume. edgeX serves closed candles only,
  and a quiet contract's latest minutes can arrive late.
- Funding rates are per `funding_interval`, which is 4 hours on every contract today, and
  positive when longs pay. `next_funding` and `perp_stats` report edgeX's forecast for the
  next settlement; `funding_rates` reports the settled rates.
- edgeX's documents disagree on whether a settled rate is charged at that settlement or at
  the next one. The SDK stamps it with that settlement, which no funding payment has
  confirmed yet. So the forecast in `next_funding` and `perp_stats` may be one period late
  or early.

### Orders

- Every order is a signed limit order at `price`. `LIMIT` rests, `POST_ONLY` only adds
  liquidity, and `MARKET` is immediate-or-cancel, never edgeX's own market order, which may
  fill at any price. A resting order expires after 22 days: edgeX has no order without an
  expiry.
- **A `MARKET` price outside edgeX's price band is refused**, not brought within it: keep
  it within `rules().rel_max_price` and `rel_min_price` of the oracle price. Zero sizes and
  off-grid prices or sizes raise `ValueError` before signing.
- Acceptance is asynchronous: `place_order` returns the order id with `filled_qty=None`. A
  `POST_ONLY` that would cross and a `MARKET` that matches nothing are expected to end
  cancelled, without `OrderRejected`. With `confirm`, `filled_qty` is known once the order
  is final and all it matched has settled; it stays `None` when edgeX does not say.
- **If you retry `place_order` yourself, or use `Context.retried()`, pass a
  `client_order_id`.** Without one each run of the call makes a new id and can place a
  second order. A lost answer is logged as a warning with the client order id; look it up
  with `market.shared.client.order.get_by_client_id([...])`, though an empty answer right after
  the failure proves nothing.
- Once an order was sent with a `client_order_id` you gave, unless edgeX refused it for
  good, a refused repeat of that id raises `BadRequest`, not `OrderRejected`: the first
  order may rest. **Only the client object that sent them remembers the ids, the last
  10,000.** After a restart, look the order up before sending it again.
- `OrderRejected` is raised only for refusals known to be final: `PositionLimitExceeded`
  past the maximum position, `OpenInterestCapped` at the open-interest cap. Any other
  refusal is a `BadRequest`.
- `query_order` and `open_orders` raise `MissingData` when edgeX does not send how much an
  order filled, rather than report 0. `filled_qty` can still grow just after `active` turns
  false, while matched size settles: use `confirm` to wait for it. `open_orders` and `cancel_open_orders` cover the
  contract's `LIMIT` orders and leave stops and take-profits alone.
- A cancel can still be in progress when it returns, so a fill can follow it.
  `replace_order` cancels, then places: for a moment both orders can fill. `cancel_orders`
  sends one request and raises `OrderNotFound` when the orders it did not cancel are gone,
  or `ApiError` when one may still rest.
- **An order edgeX does not know yet looks gone**, so cancelling it straight after placing
  can raise `OrderNotFound` while it goes on to rest, and `replace_order` can leave both
  orders resting.

### Account

- `trades_history` and `funding_payments` also serve the whole exchange. A fill's time is
  when edgeX recorded it, the time edgeX filters by. Fills and funding that failed to
  settle on edgeX are logged as warnings and left out.
- `trades_stream` shares one private stream between markets and returns once it is live. It
  yields each fill once; one that later fails to settle is logged as a warning, since it
  cannot be taken back. Only streamed fills carry the client order id. After a
  `NetworkError`, subscribe again and read `trades_history` from your last fill. A fill can
  appear in both: match them by `Trade.id`.
- Collateral is one cross pool, `<account>:perp`. Isolated margin is not supported:
  `perp_collateral` raises `NotImplementedError` when the market, or any open position, is
  isolated. It and the report's `snapshot` raise `MissingData` when edgeX sends no margin
  modes; a contract missing from those it sends is cross.
- `leverage()` is the contract's setting, else the account's, else the contract's default,
  within the contract's and the account's maximums. `set_leverage` takes whole numbers and
  is refused while orders are open: set it before trading.
- `remaining_position_limit` covers the risk tiers and the contract's maximum position.
  edgeX does not publish its open-interest cap.
- `fees()` is the rate edgeX set for the account, else the contract's standard rates. An
  account without a rate of its own was charged the standard taker rate; its maker rate is
  not verified. `fees()` raises `NotImplementedError` when the account has a fee discount.
- edgeX has no cancel-all timer.

<!-- next -->

---

← [Deribit Market](deribit.md) · **Next:** [EVEDEX Market](evedex.md) →

<!-- /next -->
