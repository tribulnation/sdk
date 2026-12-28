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

# Backpack Market

> Spot and perpetuals. `tribulnation-backpack`, venue name `backpack`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Backpack-specific.

## Account

```toml
[accounts.backpack]
venue = "backpack"
api_secret = "$BACKPACK_API_SECRET"
region = "eu"                   # for an account of eu.backpack.exchange; else leave it out

[accounts.backpack-public]      # market data only
venue = "backpack"
public = true
```

The API secret is what Backpack shows once when you create a key; the API key derives from
it. With `api_secret` omitted, the account reads `BACKPACK_API_SECRET`. A secret that is
blank, or names an unset variable, fails when the account loads. `public = true` ignores it
and serves market data only.

## IDs

- Two exchanges, `spot` and `perp`, on the one account. Market ids are Backpack's symbols,
  unchanged: `SOL_USDC` on `spot`, `SOL_USDC_PERP` on `perp`. Stocks carry their exchange:
  `MU.US_USDC`.
- `markets()` leaves out the markets Backpack hides or has closed. They still open by id.
- The quote, collateral and funding asset is `USDC`.

## Semantics

- `depth` is the book, up to 5,000 levels per side, or its best `levels`. `depth_stream` starts from a snapshot
  and applies every change; consumers of one market share one subscription. A missed change
  ends the stream with `NetworkError`: open it again.
- Tickers carry the last price and the 24h volumes: Backpack publishes no bid or ask in
  bulk. Use `depth` for the top of the book.
- `rules()` has the narrower of the price bounds relative to the last price and, on
  perpetuals, to the mean mark price. Backpack also limits how far an order may reach past
  the best price (`maxImpactMultiplier`) and its distance to the index price: both are in
  `rules().details`.
- The list of markets is reused for five minutes; `rules(refetch=True)` reads it again.
- `rules().fees` is `None`: Backpack publishes no fee schedule in its API. `fees()` reads
  the account's rates, one pair for spot and one for perpetuals.
- A spot market's `rules().fee_asset` is `None`; each fill names its own.
- Candles serve `1m`, `5m`, `15m`, `1h`, `4h` and `1d`. Periods without trades are missing.
- `next_funding` and the funding in `perp_stats` are Backpack's estimate for the running
  interval, positive when longs pay. `funding_rates` holds paid rates only.
- `funding_payments` are positive when received. Backpack does not filter them by time, so
  a call pages through the account's funding from the oldest payment up to `end`.
- `trades_history` includes the fills of liquidations.
- `LIMIT` rests until cancelled, `POST_ONLY` never takes, and `MARKET` is an
  immediate-or-cancel limit at `price`: Backpack's own market order is bounded by a
  slippage, not a price. `filled_qty` is what filled at once.
- `settings={'backpack': {'reduce_only': True}}` makes a perpetual order reduce-only.
  Backpack refuses one larger than the position, instead of cutting it down. On spot, and
  for any other `backpack` setting, it raises `ValueError` before anything is sent.
- `client_order_id` must be a whole number below 2^32.
- A documented refusal, such as `INSUFFICIENT_FUNDS`, raises `OrderRejected`, nothing
  resting; so does an order meant to rest that Backpack expires on arrival. After a timeout, a server error or an answer Backpack does not document, the
  order may exist: check `open_orders` before sending it again.
- `query_order` looks in the book, then in the history. `None` right after placing does not
  prove there is no order. An order without a price, which only other clients place, raises
  `MissingData`.
- `cancel_order` may return before the cancel runs. `open_orders` lists the orders in the
  book, while `cancel_open_orders` also cancels the market's trigger orders.
  `replace_order` cancels, then places. When Backpack accepts the cancel without running it
  yet, it raises `ApiError` and places nothing.
- `cancel_all_after` raises `NotSupported`: Backpack has no dead man's switch.
- Only cross margin is supported. When Backpack reports positions of more than one
  subaccount, as with isolated ones, `position()`, `perp_collateral()` and the report raise
  `NotImplementedError`, and `trades_stream` leaves their fills out. A single isolated
  position may look like a cross one, so don't use isolated margin on the account.
- Collateral is the account's one cross bucket, whatever the perpetual, and every
  perpetual's `collateral_id()` is `<account>:spot:USDC`.
- `leverage()` is the account's limit, or the market's highest leverage where lower. The
  limit is one setting for the whole account, so `set_leverage` raises
  `NotImplementedError`.
- Spot `balances` count what orders lock, what is staked and what is lent in `total`, and
  only what is available in `free`. What the account owes is not subtracted; the report
  shows it as a negative balance.
- Market data (2026-12-27) and account reads, orders, cancels, the fills stream and the
  report's snapshot (2026-12-28, small ETH orders) are verified live. `leverage`,
  `available_notional` and `funding_payments` have only run offline.

<!-- next -->

---

← [Aster Market](aster.md) · **Next:** [BingX Market](bingx.md) →

<!-- /next -->
