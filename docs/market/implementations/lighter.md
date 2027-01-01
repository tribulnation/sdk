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

# Lighter Market

> Perpetuals and spot. `tribulnation-lighter`, venue names `lighter` and `lighter_testnet`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Lighter-specific.

## Account

Three credential modes, by what the account configures:

| Method | Public | Read-only token | API key |
| --- | --- | --- | --- |
| Market data | yes | yes | yes |
| `position`, `collateral`, `perp_position`, `perp_collateral`, `leverage`, `available_notional`, `remaining_position_limit`, `collateral_id`, `balances`, `collateral_ids`, `trades_history` | with `account_index` or `address` | yes | yes |
| `fees`, `open_orders`, `query_order`, `funding_payments`, `trades_stream` | no | yes | yes |
| `place_order`, `cancel_order`, `cancel_open_orders` | no | no | yes |

```toml
[accounts.lighter]           # API key: trading and every read
venue = "lighter"            # or "lighter_testnet"
account_index = "$LIGHTER_ACCOUNT_INDEX"
api_key_index = "$LIGHTER_API_KEY_INDEX"
api_private_key = "$LIGHTER_API_PRIVATE_KEY"

[accounts.lighter_readonly]  # read-only token, which names its account
venue = "lighter"
auth_token = "$LIGHTER_AUTH_TOKEN"

[accounts.lighter_public]    # public reads of the address's master account
venue = "lighter"
address = "$LIGHTER_ADDRESS"
public = true
```

Without credentials, account reads use `account_index` when configured, else the master
account (the venue's `account_type` 0) of `address`: sub-accounts need their own
`account_index`. Methods outside the account's mode raise `AuthError` naming what is
missing.

With the fields omitted, `lighter` reads `LIGHTER_ACCOUNT_INDEX`, `LIGHTER_API_KEY_INDEX`,
`LIGHTER_API_PRIVATE_KEY`, `LIGHTER_AUTH_TOKEN` and `LIGHTER_ADDRESS`, and
`lighter_testnet` the same names prefixed `LIGHTER_TESTNET_`. Testnet never falls back to
mainnet variables. A private account needs either the API key or the token; with the
API key variables set, the client signs even when the account configures only a token. `validate`
toggles response validation.

`rest_url` and `ws_url` (optional, `$ENV_VAR` allowed) override the REST API base URL
and the WebSocket stream URL, e.g. to run against a local test server. Unset, they follow
`venue`; the chain id always does.

## Exchange & ID conventions

- Exchanges are `perp` and `spot`. Market ids are the venue's numeric `market_id`, the
  id orders are signed with: `lighter:perp:1` (BTC), `lighter:spot:2048` (ETH/USDC).
  Symbols are API metadata only. Ids differ between mainnet and testnet.
- Asset ids are the venue's numeric `asset_id` (`3` is USDC).
- `Rules.fee_asset` is USDC on perpetuals and `None` on spot, whose fees are charged in
  the asset each fill delivers (the base asset on a buy, the quote asset on a sell).
  `Trade.fee` names it. Rules carry the standard account's rates, which are zero.

## Settings

`depth` and `depth_stream` accept `settings={'lighter': {'depth_source': ...}}`, typed
by the `Settings` TypedDict (`market/common.py`) alongside the order settings
`reduce_only`, `replaces` and `price_protection`:

| Key | Type | Applies to | Meaning |
| --- | --- | --- | --- |
| `reduce_only` | `bool` | `place_order` | Place as reduce-only. |
| `replaces` | `str` | `place_order` | Modify this resting order to the order's price and size with one `L2ModifyOrder` instead of placing a new one. It keeps its id, side, time-in-force and reduce-only flag, so `MARKET`, `time_in_force` and `reduce_only` raise `ValueError` beside it. Unfilled orders only: Lighter doesn't document how a partly filled order's new size counts. A refusal is `BadRequest`, since the order still rests. |
| `price_protection` | `bool` | `place_order` | `False` skips Lighter's fat-finger check on a new perpetual order (`21733`, "order price flagged as an accidental price"): an ask below `max(mark, best bid) x 0.95`, or a bid above `min(mark, best ask) x 1.05`, is otherwise refused even when the book trades there. The mark-price filter (`21734`) still applies. A batched order (`sendTxBatch`) is never checked. Not with `replaces`. |
| `depth_source` | `'order_book' \| 'bbo'` | `depth_stream`, `depth` | Which order-book channel to read. Unset, `depth_stream(levels=1)` reads `'bbo'` and everything else `'order_book'`. |

### Depth sources

| `depth_source` | Channel | Levels per side | Cadence |
| --- | --- | --- | --- |
| `'order_book'` (default, except at `levels=1`) | `order_book/<market_id>` | full book | snapshot, then deltas every 50 ms |
| `'bbo'` (default at `levels=1`) | `ticker/<market_id>` | 1 (best bid/ask with sizes) | on every order book nonce |

```python
async with sdk.depth_stream('lighter:perp:1', settings={'lighter': {'depth_source': 'bbo'}}) as books:
  async for book in books:
    print(book.time, book.best_bid.price, book.best_ask.price)
```

- These are different channels and won't agree tick-for-tick: `'bbo'` pushes on
  every book nonce, while `'order_book'` batches its deltas every 50 ms.
- `Book.time` is the frame's `last_updated_at`, the time of the book change, on both
  sources, so books from either compare on one clock. The frame's send `timestamp` is
  not used. Both push only on change, so on a quiet book `time` stays put: old means
  unchanged, not necessarily stale.
- `'order_book'` verifies the delta chain (each frame's `begin_nonce` is the previous
  `nonce`) and fails the stream on a gap. `'bbo'` frames each carry the whole best
  bid/offer, so there is no chain to verify.
- On `'bbo'` a side with a zero price or size (an empty side) comes back as an empty
  `bids` or `asks`. With no `depth_source`, `levels=1` reads `'bbo'`; set
  `'order_book'` to read the full book there too. Other `levels` only trim what the
  channel delivers. An unknown `depth_source` raises `ValueError`.
- All consumers of one market and source share a single upstream subscription, so the
  sources of one market can be open side by side. Every channel is held on the
  client's one `/stream` connection, which Lighter caps at 500 subscriptions (and
  200 client messages per minute); each new market/source pair costs one
  subscription and one subscribe message.
- REST `depth` has no top-of-book endpoint: `'bbo'` reads the same resting-order
  snapshot, trimmed to 1 level per side, so its shape matches the stream's.

## Venue-specific semantics

- `fees()` reads the account's fee ticks, in parts per million, the same for buys and
  sells, perpetuals and spot. Testnet maker and taker fills on both kinds were charged
  exactly that tick, in the asset `Trade.fee` names. Trade fees are the tick of the account's role times the
  amount it pays on.
- REST depth sums the top 250 resting orders per side (about 200 levels on busy books);
  a side at the limit drops its possibly partial last level. Depth streams maintain the
  full book, shared per market, and fail on a sequence gap; `levels=1` or
  `depth_source='bbo'` streams the best bid/offer instead (see [Depth sources](#depth-sources)).
- Tickers carry no best-level sizes.
- Tickers, perpetual stats and `next_funding` read the `market_stats` snapshot of a
  WebSocket subscription. The connection refuses a second subscription to an open channel,
  so concurrent readers of one snapshot always share one subscription, `ttl=None`
  included; `None` only skips a stored snapshot.
- Stream subscriptions (`depth_stream`, `trades_stream` and the `market_stats` snapshots)
  are released when their last consumer leaves, even when that consumer is cancelled
  mid-release. A subscription the connection still holds without a local reader (a
  subscribe cancelled or timed out after it was sent, an unsubscribe lost) would make
  Lighter refuse every later subscribe to the channel with `30003` ("Already
  Subscribed") until the connection drops; a subscribe refused that way unsubscribes
  the orphan and subscribes again, starting from a fresh snapshot.
- `place_order` raises `OrderRejected` when the API refuses the transaction with a
  business code before the sequencer sees it. Code `21104` (invalid nonce), a code-less
  HTTP status and any `5XX` stay `BadRequest`/`ApiError`. An accepted transaction can
  still be refused by the sequencer later; that shows as a `canceled-*` order status,
  not as an error.
- `OrderResponse.filled_qty` is `None`: the API acknowledges the signed transaction
  before the sequencer matches it, so the response carries no execution.
- Candles support all six SDK intervals, walked in 500-candle windows.
- Orders: `LIMIT` rests good-till-time (28 days), `POST_ONLY` is rejected rather than
  taking liquidity, `MARKET` is the venue's market order bounded by `price`. Prices and
  sizes off the market's grid raise before signing. `settings={'lighter': {'reduce_only':
  True}}` places reduce-only orders, and `settings={'lighter': {'time_in_force':
  'immediate-or-cancel'}}` sends a `LIMIT` order immediate-or-cancel with no expiry
  (set on `MARKET` or `POST_ONLY`, it raises `ValueError`). An IOC that fills nothing is
  still accepted; it ends with a `canceled-*` status. `settings={'lighter': {'replaces':
  id}}` moves the resting order `id` to the order's price and size with one modify
  transaction instead of a cancel and a placement; the response keeps `id`.
- Creates, modifies and single-order cancels sent while another order transaction is in
  flight, or together in one event-loop turn, wait for it and go as one `sendTxBatch` of up
  to 15. A lone one goes alone, as before. A batch Lighter refuses raises `ApiError` for
  each of its transactions, never `OrderRejected`: the refusal names no transaction
  ([ADR 0057](https://github.com/tribulnation/sdk/blob/main/dev-docs/adr/0057-lighter-batched-order-transactions.md)).
- Each order transaction's reply carries a Premium account's remaining volume quota, which
  the `tribulnation.lighter` loggers log as `Lighter volume quota remaining: <n> (<account>)`:
  at INFO the first time, then every 10 minutes or once it moved by 500; below 2,000, at
  WARNING (`..., below 2000)`) as soon as it drops there, then at most once a minute.
  `tribulnation.lighter.quota` holds these defaults; `Shared.batcher.quota` holds a client's
  quota and its throttles.
- `volume_quota(ttl=...)` on either exchange answers that quota: the last order reply's
  while it is younger than `ttl` and `accountLimits` confirmed the tier and cap in the
  last 10 minutes, else `accountLimits` (`volume_quota_remaining`, with
  `volume_quota_cap` as `cap`). It needs an API key or a read-only auth token. A
  Standard account answers `None`. A Plus or Premium `accountLimits` answer without the
  quota answers the last order reply's, or raises `ApiError` before any.
- Order ids are client order indexes. `query_order` finds inactive orders for 24 hours,
  and misses a just-cancelled order for a few seconds while the venue indexes it.
- `place_order(..., confirm=...)` polls `query_order` (`accountOrders`), since the
  acceptance carries no execution: after 100 ms, then backing off to once a second. An
  IOC that filled nothing confirms with `filled_qty` `0`. A finished order reads as
  unknown until it is indexed, which can take seconds, so allow `confirm` several
  seconds for immediate orders. Each confirm makes about 8 reads in 5 s, and
  `place_orders` confirms its orders concurrently: on a Standard account (60 requests a
  minute) confirm few orders at once, or the reads starve cancels.
- Spot `cancel_open_orders` cancels order by order: the venue's market-scoped cancel-all
  rejects spot markets.
- Trade times are the trade's block timestamp, a few seconds before execution.
- Perpetual collateral: the exchange bucket is cross margin; a market held in isolated
  margin reports its own bucket.
- When a coin such as ETH backs the account, free collateral and `available_notional` count
  it at its loan-to-value (80% for ETH), as Lighter does for new orders. Equity counts it at
  its liquidation threshold (90%), as Lighter's own figures do. With several coins, all
  count at the lowest ratio between the two, so the free figure can be too low. The ratios are
  read once an hour, and only for an account that holds such a coin.
- `perp_position().liquidation_price` is the account position's `liquidation_price`,
  `None` where Lighter writes `0` (flat entries, and cross longs the collateral covers).
  Small cross shorts in large accounts read prices far above the mark (ADR 0068).
- Perpetual `leverage` is `1 / initial margin fraction`: the account's configured fraction
  for the market (the account's position entry, `initial_margin_fraction`, in percent), or
  the market's `default_initial_margin_fraction` for a market the account never
  configured. The fraction applies to cross and isolated positions alike. It is read
  from the same `/account` answer as positions and collateral, which reads with a `ttl`
  share. Perpetual `available_notional` is the free
  cross collateral times it, kept over the SDK default because isolated positions are
  funded from cross collateral rather than their own bucket.
- Perpetual `remaining_position_limit` (ADR 0062) is the room left under the market's
  open-interest cap, for both directions, from the all-market `market_stats` snapshot
  every market shares for `ttl` (30 s by default, ADR 0069):
  `open_interest_limit` (a raw 6-decimal USDC amount, `2^56` when uncapped, then `None`
  both ways) less `open_interest` (one side's notional in USDC). Lighter publishes no
  per-account cap. Near the cap the figure is racy: other accounts take the same room.
- Spot `balances` support unified accounts only; classic accounts raise
  `NotImplementedError`. Spot rules and collateral IDs name assets by numeric id
  (`<account>:spot:3` is USDC).
  - USDC totals its `margin_balance`, shared with perpetuals. `free` is what it and the
    unrealized PnL of cross positions leave above the cross initial margin, less
    `locked_balance`, and never more than what is held or available. Other assets that back
    your perpetuals are not counted, so it can be less than Lighter lets you spend.
  - Another asset you enabled as margin, such as ETH, totals its `balance` and
    `margin_balance`. Lighter does not publish how much of it your perpetuals need, so `free`
    is the unlocked quantity only when they need none of it: no order of any kind rests, and
    your USDC and unrealized PnL cover the cross initial margin. Otherwise `free` is 0, which
    can be less than Lighter lets you sell.
  - Any other asset is its spot `balance`, less `locked_balance`.
- A perpetual's `collateral_id()` follows the account's trading mode, read once and
  cached: spot USDC (`<account>:spot:3`) on a unified account, whose perpetual margin is
  that balance, and `<account>:perp` on a classic one. Isolated positions return the same
  ID: they are funded from cross collateral (ADR 0051).
- Funding settles hourly. Funding-rate history is signed by the paying side (positive
  when longs pay); funding payments are positive when received.
- Public reads, including public account reads, token reads and perpetual trading are
  verified on mainnet. Spot trading is verified on testnet only.

<!-- next -->

---

← [KuCoin Market](kucoin.md) · **Next:** [margin.trade Market](margin-trade.md) →

<!-- /next -->
