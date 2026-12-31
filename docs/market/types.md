<!-- github-only -->
<table><tr>
<td align="center"><a href="../index.md">Docs</a></td>
<td align="center"><b>Market</b></td>
<td align="center"><a href="../earn/index.md">Earn</a></td>
<td align="center"><a href="../wallet/index.md">Wallet</a></td>
<td align="center"><a href="../report/index.md">Report</a></td>
<td align="center"><a href="../reference/index.md">Reference</a></td>
<td align="center"><a href="https://tribulnation.com/sdk/docs/support">Support matrix</a></td>
</tr></table>
<!-- /github-only -->

# Types

Everything the Market surface returns is a dataclass or `TypedDict` under
`tribulnation.sdk.market`, the same on every venue. Prices, sizes and fees are `Decimal`,
timestamps are `datetime`, and quantities are signed base units: positive is a buy or a
long, negative a sell or a short. This page is the catalogue; [Methods](methods.md) says
which call returns what.

## Exchange history records

`ExchangeTrade` extends `Trade`, and `ExchangeFundingPayment` extends
`FundingPayment`. Each adds a required `market_id`: the native market ID within
the exchange, without account or exchange prefixes. Exchange-wide history calls
return these records; selected-market calls retain the existing base types.
See [exchange-wide account history](hierarchy.md#exchange-wide-account-history).

## Orders

An `Order` is what you pass to `place_order`:

```python
{
  'qty': Num,  # signed base units: positive buys, negative sells
  'price': Num,  # limit price; for MARKET, the worst acceptable price
  'type': 'MARKET' | 'LIMIT' | 'POST_ONLY',  # MARKET: immediate, never rests
  'client_order_id': str | None,  # optional: your own ID for the order
}
```

`Num` is anything numeric: `Decimal`, `int`, `float` or `str`, converted on the way in
by `tribulnation.sdk.util.to_decimal`. A `float` keeps the digits it was written with
(its shortest repr), so `0.1` is sent as `0.1`, not as its binary expansion.

- `OrderResponse`: the order `id`, which `cancel_order` and `query_order` take, raw
  `details`, and `filled_qty`: the unsigned base quantity the venue's placement response
  reports filled, which need not be final (an Aster perpetual can reply `NEW` with 0
  filled). It is `None` where the venue answers before matching, since accepting an
  order is not executing it; each venue page says which. For the final fill of an
  immediate order (IOC or `MARKET`), pass `place_order(..., confirm=...)`.
- `OrderState`: `id`, `price`, signed `qty`, signed `filled_qty`, and an `active` flag.

Venue-specific options travel separately, in `settings`: a dict keyed by venue name
(`{'dydx': {...}}`, `{'hyperliquid': {...}}`), documented per venue under
[Implementations](implementations/index.md). Orders, `index`, `depth`, `depth_stream` and
`trades_stream` all take it, and each venue reads only its own key; a testnet reads its mainnet's key
(`'hyperliquid'` for `hyperliquid_testnet`). If a venue can't do what you asked for it
raises, rather than quietly placing a different order.

## Market data

- `Book`: `bids` and `asks` (`Book.Entry(price, qty)`, best-first), plus the arithmetic
  you'd otherwise write yourself: `best_bid`/`best_ask`, `mark_price`,
  `market_buy_price`/`market_sell_price` (by `qty=` or `notional=`),
  `buyable_at`/`sellable_at`, `with_fees`, `limit`, `merge`, `update` (apply an incremental
  diff), and in-place `buy`/`sell`. Quantities are base units, and
  `notional = price × qty`. `scaled(m)` returns the book in units of `m` base units each
  (e.g. `m = 1000` turns a Hyperliquid `kPEPE` book into PEPE): prices divided by `m`,
  quantities multiplied, notionals preserved. The constructor sorts the levels
  best-first, as does decoding a book from the gateway, whatever order the levels
  arrive in. The book's methods rely on that order (`best_bid`/`best_ask` are the
  first levels): if you edit `bids` or `asks` in place, keep it. `time` is the exchange time the book was current as of,
  timezone-aware UTC. For snapshot feeds (each message a complete book or its top
  levels) it is the time the snapshot was current: the venue's push, event or output
  time for it where the message carries one. For incremental (diff) and on-change
  feeds it is the time of the latest exchange event reflected (the matching-engine or
  transaction time where the venue offers several); it only advances when the book
  changes, so an old `time` on a quiet book means "unchanged", not necessarily stale.
  It is `None` when the venue provides no such timestamp, and is never local receive
  time or a transport header such as HTTP `Date`. Availability: Hyperliquid sets the
  block time on REST and WS; Aster the event/output time `E` (falling back to the
  transaction time `T`) on REST and WS, and `T` first on its `'bbo'` feed; Binance USD-M
  the transaction time `T` on WS (REST `depth` and spot are `None`); Lighter the WS `last_updated_at` (REST `depth`
  is `None`); Bybit the snapshot time `ts` on REST and, at `levels=1`, on WS, and the matching time
  `cts` at any other `levels` on WS; Bitget the `ts` of the matching engine on WS and of the snapshot on REST; GRVT the `event_time` on REST and WS; Nado the `timestamp` of a REST
  snapshot and the latest diff's `max_timestamp` on WS; Extended the WS frame `ts` (REST
  `depth` is `None`); OKX the `ts` of the snapshot or message on REST and WS; BingX
  the time of the snapshot or message on REST and WS, and the matching time `T` on the
  best bid/offer feed of perpetuals; Deribit, Kraken spot and KuCoin the `timestamp` of
  the message on WS (REST `depth` is `None`); Gate the time of the response or
  message on REST and WS; Phoenix the time of a WS message, to the second (REST `depth` is
  `None`); Pacifica the snapshot time `t` on
  REST and WS; GMX the time of the oldest price behind the book, in whole seconds, on
  REST and WS; Backpack the snapshot `timestamp` on REST and the engine time `T` on WS;
  Ondo Perps the book time on REST and WS, which at `levels=1` is that of the last
  change; dYdX and edgeX never set it.
  Derived books (`limit`, `with_fees`, `scaled`, `copy`) keep it, `merge` takes the oldest input's, and `update` takes the diff's.
  `update` replaces, adds and removes (zero quantity) levels, then uncrosses the book:
  some venues' diff streams can cross (dYdX's Indexer does by design, see
  [Uncrossing the orderbook](https://docs.dydx.xyz/interaction/data/watch-orderbook))
  and expect clients to drop the older level. While the best ask is at or below the best
  bid, a level the diff sets removes the existing level it crosses; if both come from
  the diff, the larger quantity wins (an equal one keeps the ask). Removals cross
  nothing, and crossings between existing levels are left as they are.
  `copy` returns an independent book (new level lists and entries). `frozen` copies
  only the level lists and shares the entries, so a later `update` leaves it intact;
  it is for venue streams, which hand each subscriber a `copy` of it through
  `detached_books`. Every book a `depth_stream` delivers is the subscriber's own: later
  pushes never change it, and mutating it (`buy`, `sell`, editing entries) affects no
  one else.
- `Depth`: what `estimated_depth_stream` yields, an estimate combining a market's feeds, never
  a `Book`. Immutable: `bids` and `asks`, best first. Each level has a `price` and a `qty` in the
  unit of `Book` quantities, `as_of` (the time of the message it comes from) and
  `observed_price` (the price the venue sent, equal to `price` unless the level was moved).
  `buy_quote(qty=...)` and `sell_quote(qty=...)` walk those levels, and give a `Depth.Quote`:
  the average `price` before fees, `as_of` (the oldest among the levels used) and `age`
  (seconds since). They are `None` if the levels do not hold the whole size. `scaled(m)`
  converts the estimate the same way as `Book.scaled`, both prices included, and keeps the times. See
  [Streaming](streaming.md#estimating-what-a-size-costs-now).
- `Rules`: `fee_asset`, `tick_size`, `step_size`, min and max qty and
  price (fixed and price-relative), optional standard `fees`, and an `api` flag for whether
  the instrument is tradable through the API at all. The helpers round, truncate and
  validate against those constraints (`round_price`, `trunc_qty`, `min_qty`, `notional2qty`,
  and so on): see [Your First Order](first-order.md). Fees are fractions of 1.
  `scaled(m)` converts the rules the same way as `Book.scaled`: `tick_size` and the fixed
  price bounds are divided by `m`; `step_size`, `fixed_min_qty` and `max_qty` multiplied;
  `min_value`, the relative price bounds, fees and `details` (raw, in venue units) unchanged.
  Canonical base/quote identities come from the Catalogue instrument. Spot markets return
  `SpotRules`, which also name the pair's `base` and `quote` in the venue's own asset IDs.
- `Ticker`: `last`, `bid`, `ask`, `bid_qty`, `ask_qty` and `base_volume_24h`, all optional.
- `Trade`: `id`, `price`, signed `qty`, `time`, a `maker` flag, and an optional `fee`
  (`amount` plus `asset`). `order_id` is the filled order's `OrderResponse.id`, and
  `client_order_id` the ID it was placed with; either is `None` where the venue
  doesn't report it. See [Client Order IDs](client-order-ids.md).
  `time` is the venue's execution time (block time on chains), never local receive time.
  It is `None` when the venue doesn't report it on that feed: dYdX full-node fills carry
  the block height in `details['height']` instead (see
  [Fill sources](implementations/dydx.md#fill-sources)). `trades_history` always sets it.

### Trading fees

`Fees` has four combined rates: `maker_buy`, `maker_sell`, `taker_buy`, and
`taker_sell`. Rates include applicable side, tax, special and market adjustments,
but exclude optional fee-payment discounts. Zero is genuinely free and negative
rates are rebates. `Rules.fees` describes the public standard non-VIP API schedule,
or is `None` when unknown. `await market.fees()` returns the configured account's
schedule; missing rates and request failures do not fall back to public fees.
Unsupported fee calculations raise `NotImplementedError`.

`book.with_fees(fees)` applies taker sell rates to bids and taker buy rates to asks;
use `maker=True` for maker rates. A single `Decimal` remains a shorthand for a
symmetric rate. This adjusts quoted notional costs, not actual settlement quantities,
fee-token conversion or rounding.

> [!NOTE]
> `Ticker` carries no 24h open, high, low or change on purpose. You can derive them from a
> sampled series, and storing them would freeze each venue's windowing choices into the
> type.

## Candles

- `Candle`: `time` (the open time, timezone-aware, never the close), `open`, `high`, `low`
  and `close`, plus optional `volume` (base units), `quote_volume` (quote turnover) and
  `trades`. Each optional field is `None` where the venue reports nothing for it: Coinbase,
  for one, publishes no quote volume.
- `CandleInterval`: `'1m' | '5m' | '15m' | '1h' | '4h' | '1d'`. Each implementation
  declares the subset it serves in `Market.CANDLE_INTERVALS`, so you can pick one without a
  failed request; any other interval raises `ValueError` before anything is sent. Venue
  extras (`1s`, `3d`, `1w`) are not exposed.

> [!NOTE]
> There is no `closed` flag: a candle is complete once `time + interval` is in the past.
> Only trade candles are served; mark- and index-price series are a different thing and
> would be a separate method, not a flag.

## Positions, balances and collateral

- `Position`: `size`, in signed base units, on margin markets. `PerpPosition` adds
  `entry_price` and `liquidation_price`: the venue's estimate of the mark price that
  liquidates the position, `None` when flat, when the venue names none, or on venues
  that don't report it.
- `Balance`: one spot asset's `total` and `free`, where `free` excludes what open orders
  hold. `SpotBalances` holds a pair's `base` and `quote`; `SpotCollateralIds` their
  collateral IDs.
- `Collateral`: `equity` and `free_collateral`, the money behind a collateral ID.
  `PerpCollateral` adds `initial_margin`, `maintenance_margin`, `leverage`, `margin_mode`,
  and the `initial_ratio` and `maintenance_ratio` properties. See
  [Collateral & Risk](collateral.md) for what they mean and which pool they describe.
- `Margin`: a snapshot that sizes orders without another request: `CashMargin` on spot,
  `LeveragedMargin` on margin and perpetual markets. See [Margin Snapshots](margin.md).

## Volume quota

`VolumeQuota` is what `Exchange.volume_quota` reads: how many more rate-limited actions
the venue lets the account send, a budget its trading volume earns.

- `remaining`: actions left before the venue throttles the account, an `int` in the
  venue's units: Lighter counts quota (one per order create, modify or cancel-all
  transaction), Hyperliquid counts `/exchange` requests.
- `observed_at`: when it was read, in UTC, from the venue or from the reply to the
  account's last order action that reported it.
- `cap`, `used`: the cap the venue reports and the actions it counts as spent, in the
  same units; `volume`: the cumulative trading volume, in USD, that earned the budget.
  Each is `None` where the venue doesn't report it. `remaining` is the venue's own
  count and need not equal `cap - used`: on Lighter, purchased quota can take it above
  the refill cap; on Hyperliquid it adds carried-over requests (`nRequestsSurplus`).

See [volume quota](hierarchy.md#volume-quota) for the call.

## Perpetuals

- `FundingRate`: `rate`, `time`, and an optional `premium`.
- `NextFunding`: the same plus `interval` and an `.annualized` property.
- `FundingPayment`: `amount` and `time`. The amount is a signed cash flow in quote
  units: positive when received, negative when paid. Funding rates retain their
  separate convention: a positive rate means longs pay shorts.
- `PerpStats`: `index`, always present, plus optional `mark`, `funding` (the predicted rate
  for the next settlement), `next_funding_time`, `funding_interval` and `open_interest`.

Rates are fractions of 1, so `0.01` is 1%. `premium` is the mark-vs-index quantity funding
is computed from, and it's `None` on venues that don't report it, like dYdX.

## Margin

- `InterestPayment`: `time`, `asset` and `amount`. Borrow interest, a margin position's
  carry (ADR 0073): `asset` is the venue-native ID of the borrowed asset and `amount` a
  signed amount in its units, negative when paid. Convert it at the asset's price to
  compare with funding, which is in quote units. A charge is on the borrowed asset, not
  on a market: where several markets borrow one asset from a shared pool, one of them
  reports it, so a sum over markets counts it once. Venues that add interest to the
  debt already include it in `position()`: add charges to fill-based P&L, never on top
  of a mark-to-market of the position.

## Funding payment migration in SDK 2.10

Upgrade the SDK and your funding-capable adapters together: Hyperliquid 0.11.0,
dYdX 0.11.0, Bybit 0.5.0, Aster 0.5.0, and Lighter 0.4.0 (or newer). Older adapter
releases do not cap their SDK dependency and still return paid-positive amounts.

Refetch stored history or negate records from paid-positive versions exactly
once. Earlier Hyperliquid/dYdX data stored before the exchange-wide history sign
change already used received-positive amounts. Funding rates, trading fees and
Report observations are unchanged.

<!-- next -->

---

← [Client Order IDs](client-order-ids.md) · **Next:** [Methods](methods.md) →

<!-- /next -->
