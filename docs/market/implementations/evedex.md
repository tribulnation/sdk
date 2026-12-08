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

# EVEDEX Market

> Perpetuals. `tribulnation-evedex`, venue name `evedex`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is EVEDEX-specific.

## Account

```toml
[accounts.evedex]               # trading: the wallet's private key
venue = "evedex"
private_key = "$EVEDEX_PRIVATE_KEY"

[accounts.evedex-read]          # the same account, read-only
venue = "evedex"
api_key = "$EVEDEX_API_KEY"
```

An API key alone serves every account read. The wallet's private key signs in, signs
every order and opens the private fills stream; it reads the account too. With the
fields omitted, `evedex` reads `EVEDEX_API_KEY` and `EVEDEX_PRIVATE_KEY`, and
`typed-evedex` fills an unset key from the same variables when the other one is given.
`public = true` with neither key serves market data only. The venue is the production
exchange (evedex.com); the demo exchange (evedex.io) is not supported, since its trading
balance cannot be funded through the API.

## IDs

- One exchange, `perp`. Market ids are instrument names (`BTCUSD`, `1000PEPEUSD`).
  `markets()` lists the visible instruments; `rules().api` is false for those not open
  to every account (`marketMakerOnly`, a closed session or a stopped matcher).
- The collateral, fee and funding coin is `usdt`, as the venue writes it. Order ids are
  `DDDDD:<26 hex>` (days since 2025-07-24, then random hex), chosen by the client that
  places the order.

## Settings

`place_order`, `replace_order` and `replace_orders` read `settings['evedex']`, typed by
the `Settings` TypedDict (`market/common.py`); other venues' keys are ignored.

| Key | Type | Applies to | Meaning |
| --- | --- | --- | --- |
| `time_in_force` | `'GTC' \| 'IOC' \| 'FOK' \| 'DAY'` | `LIMIT` orders | Send the order with this time in force instead of good-till-cancelled. |

## Semantics

- `depth` and `depth_stream` serve the whole aggregated book, at most 100 levels a side,
  stamped with the venue's book time. Every stream publication is a full book, not a
  delta; markets share one connection.
- Tickers take the last price and 24h volumes (base and USD) from one instrument read,
  and the best bid and ask from one top-of-book request per market.
- `rules()` carries the tick, step, quantity bounds, the 5 USD minimum notional, the
  instrument's standard fee rates and relative price bounds from its mark-price band
  (`markPriceLimit`: ±30% of the mark on most instruments, ±50% on some). The absolute
  price range the venue accepts now is in `details`. `fees()` is the account's rates.
- Candles serve `1m`, `5m`, `15m`, `1h`, `4h` and `1d`, with volume in the base asset
  and in USD.
- `index` is the base coin's index price times the instrument's lot size (1000 on
  `1000PEPEUSD` and `1000BONKUSD`).
- EVEDEX computes funding every 8 hours and settles it hourly, an eighth of the rate each
  hour. `next_funding` and the funding in `perp_stats` are the next hourly settlement:
  the current rate divided by its 8-hour interval, at the next whole hour, positive when
  longs pay. `funding_rates` and `funding_payments` are not supported: the venue
  publishes no rate history, and its account ledger's funding entries name no market.
- Orders are limit orders, signed with the wallet, at the account's leverage on the
  market. Every order carries a leverage, and a position the order opens takes it, so
  once `set_leverage` has set one on a market, every later order of the client on it
  signs that value: a market that goes flat or flips reopens at the leverage set, not at
  the venue's default of 1. Without one, the leverage comes from the last positions
  read, of any age: only the first order reads it and a refused order drops it, so a
  leverage changed by hand on the venue is read again after the next refusal. `LIMIT` rests until cancelled, and `MARKET` is an immediate-or-cancel limit at
  `price` (the venue's own market order is sized in USD and bounded only by its slippage
  limit); one that cannot fill ends cancelled. `POST_ONLY` is not supported: EVEDEX
  refuses post-only orders, so `place_order` and `replace_order` raise
  `NotImplementedError` before sending anything. Off-grid prices and sizes raise
  `ValueError` before signing. The venue executes orders asynchronously after accepting
  them, so `filled_qty` is `None` unless the reply already shows the order done.
- `settings={'evedex': {'time_in_force': 'IOC'}}` sends a `LIMIT` order
  immediate-or-cancel, although the venue's docs say the API cannot change the time in
  force. On demo (2026-12-01) an IOC limit priced away from the book went `NEW`, then
  `CANCELLED` within 0.4 s with nothing resting; one a tick above the best bid ended
  `CANCELLED` too; a crossing one filled at the best ask, bounded by its limit. Whether
  the part beyond the levels within the limit is cancelled was not observed. `FOK` and
  `DAY` are sent as given, unverified. Set on `MARKET` (already an IOC limit) it raises
  `ValueError` before signing. A reply that shows the order done with nothing filled
  raises `OrderRejected`; one done with a fill reports it in `filled_qty`, unsigned
  (earlier releases reported a sell's fill negative).
- `place_order(..., confirm=...)` returns a reply that already shows the order done;
  the usual `NEW` reply is confirmed by polling `query_order`, first after 200 ms and at
  most once a second, to spare the account's request limit.
- For 0.1 to 0.2 s after accepting an order the venue answers a lookup of it with
  `order_not_found_error` (demo, 2026-12-01). `query_order` of an order this client placed
  less than a second ago asks again every 50 ms until the venue knows it, so a
  just-placed order does not read as unknown. An immediate-or-cancel order then reads
  inactive (`CANCELLED` or `FILLED`), with what it filled in `filled_qty`.
- `client_order_id` is sent as the order's own id, so it must have the venue's form;
  `random_client_order_id()` generates one. Fills report the order id as both
  `order_id` and `client_order_id`.
- A refused placement raises `OrderRejected`; cancelling an unknown id raises
  `OrderNotFound`. `replace_order` amends a `LIMIT`
  replacement in place with the venue's `replace_limit`, with no lookup: one heavy
  request instead of two, and the order keeps its id. The caller must guarantee the
  replacement is on the order's side and the order has filled nothing: the venue keeps
  the side, and whether its quantity counts the filled part is unverified. A `MARKET`
  replacement or a new `client_order_id` cancels, then places, under a new id. An
  order that no longer rests raises `OrderNotFound` and nothing is placed (seen on demo
  for a cancelled and a fully filled order, 2026-12-01); a refused
  amend raises the venue's error without cancelling or placing, the order possibly
  still resting at its old terms. The amend keeps the order's time in force, so a
  replacement with a `time_in_force` other than `GTC` cancels, then places. `replace_orders` amends in one
  `replace_limit_batch` request per 50 orders. `cancel_open_orders` is the venue's mass cancel of the market.
- `trades_history` reads each page's order sides in one request and the fills' fees
  with one request per order. `trades_stream` fills carry no fee, and their `id` is the
  venue's execution id while `trades_history` reports the fill's own id: the same fill
  has two different `Trade.id`s. Match a stream fill to its history row by `order_id`,
  price and time.
- Collateral is the account's one cross bucket, `<account>:perp` for every market:
  equity is the trading balance plus unrealized PnL, free collateral the venue's
  available balance. `perp_position` reports no liquidation price (the venue publishes a
  bankruptcy price only).
- `leverage()` is the position record's setting; without a record, the value
  `set_leverage` set in this client, else 1. `set_leverage` needs no signature and
  takes whole numbers up to the market's maximum. The value it sets is kept in the
  client's memory, not only on the venue: call it again after the client restarts, and
  change it through the client whose orders trade the market, since its orders sign
  the value back over a change made elsewhere. A target above the market's maximum, or
  named by an order refusal mentioning leverage, is dropped with a warning. See
  [ADR 0075](https://github.com/tribulnation/sdk/blob/main/dev-docs/adr/0075-evedex-leverage-target.md).
- `remaining_position_limit` is the market's leverage-tier notional at the account's
  leverage, less the position held, at the mark. Accounts with their own leverage
  limits raise `NotImplementedError`.
- Market data, account reads, orders, cancels, leverage changes, fill history and the
  fills stream are verified on mainnet (2026-11-19, 6.6 XRP round trips).

<!-- next -->

---

← [Deribit Market](deribit.md) · **Next:** [Extended Market](extended.md) →

<!-- /next -->
