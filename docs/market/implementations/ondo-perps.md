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

# Ondo Perps Market

> Perpetuals and spot. `tribulnation-ondo-perps`, venue names `ondo-perps` and `ondo-perps-testnet`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Ondo Perps-specific.

## Account

```toml
[accounts.ondo-perps]
venue = "ondo-perps"            # or "ondo-perps-testnet", Ondo Perps' sandbox
api_key = "$ONDO_PERPS_API_KEY"
api_secret = "$ONDO_PERPS_API_SECRET"

[accounts.ondo-perps-public]    # no credentials
venue = "ondo-perps"
public = true
```

A `public` account serves market data only, candles included. Everything else raises
`AuthError`. With the fields omitted, `ondo-perps` reads `ONDO_PERPS_API_KEY` and `ONDO_PERPS_API_SECRET`, and
`ondo-perps-testnet` the same names prefixed `ONDO_PERPS_TESTNET_`. The sandbox has its own
accounts and API keys.

## IDs

- Two exchanges, `perp` and `spot`. Market ids are Ondo Perps' names, case-sensitive:
  `ondo-perps:perp:XAU-USD.P`, `ondo-perps:spot:SPY-USDC`.
- Perpetuals are quoted in USD and settle in USDC, on a margin wallet of their own: their
  `collateral_id()` is `<account>:perp`. That wallet also takes some tokenized stocks as
  collateral. Funds move between it and the spot wallet only by a transfer.
- Spot assets are Ondo Perps' own symbols, such as `<account>:spot:SPY` and
  `<account>:spot:USDC`.
- **Spot stocks and funds count shares, not tokens.** `SPY` is held as the token `SPYon`, and
  one token is `sharesMultiplier` shares: 1.0118 for `SPY` and 8 for `SNDK` on 2026-12-27.
  Prices, sizes and balances here are all in shares. The price of a token is the share price
  times the multiplier, and tokens are shares divided by it. The multiplier is in Ondo Perps'
  market list, and grows as dividends are reinvested.
- **13 spot markets are not in the catalogue in this first release,** because one token is more
  than one share: `SPY`, `QQQ`, `SNDK`, `NVDA`, `GOOGL`, `MU`, `EFV`, `MRVL`, `BMNR`,
  `AAPL`, `AVGO`, `TSM` and `SKHY`, each against USDC. The SDK still serves them under Ondo
  Perps' own ids, in shares, but the
  [Tribulnation Catalogue](https://catalogue.tribulnation.com) does not say which token they
  stand for.
- Order ids are Ondo Perps' strings.

## Semantics

- `depth` and `depth_stream` hold at most 100 levels a side. Every stream message is a whole
  book, and consumers of one market share one subscription.
- `tickers` come from one request per exchange, with 24h base and quote volume and without
  the sizes at the best prices. A `last`, `bid` or `ask` is `None` when there is none.
- `rules().fees` is the lowest tier of the fee schedule, `None` while Ondo Perps
  does not apply it, as on the sandbox. `fees()` is the account's own rates. A perpetual's fees are in USDC. On
  spot `rules().fee_asset` is `None`: a buy pays in the asset bought, a sell in USDC.
- The smallest order is one `step_size`. The leverage brackets stay in `rules().details`, and
  so does the largest position: `remaining_position_limit` reads no limits and returns
  `None` both ways (the SDK default).
- The market list and the fee schedule are read again after an hour. `rules(refetch=True)`
  reads them at once.
- `rules().api` is false for a market Ondo Perps has disabled or halted. Such a market is
  still listed, its book is empty, and its stream can be refused with `BadRequest`.
- Candles serve `1m`, `5m`, `15m`, `1h`, `4h` and `1d`, with base volume only. Periods
  without trades are included, with a volume of zero, from the market's first trade on.
  `1m`, `5m` and `15m` go back about 90 days, and what is older is left out without an
  error. A market that is disabled or no longer listed has no candles, without an error
  either. Volume is in the unit of the market's order sizes.
- `index` and the index in `perp_stats` are the oracle price.
- Funding is paid every hour, positive when longs pay. `next_funding` and the funding in
  `perp_stats` are the estimate for the current hour. `funding_rates` holds the paid rates.
  They are stamped just after their hour, usually by seconds but at times by many minutes:
  round the time down to find the hour.
  `funding_payments` are positive when received.
- `trades_history` and `funding_payments` also answer for a whole exchange.

## Account reads

- Collateral is the account's one cross-margin wallet, whatever the perpetual. Free collateral
  is the equity minus the initial margin, never below zero. The maintenance margin is that of the open positions,
  the one Ondo Perps liquidates on; resting orders are left out. Its `leverage` is computed from
  the positions at the mark price, because Ondo Perps rounds its own figure to one decimal.
  Tokenized stocks held as collateral count at Ondo Perps' value after its haircut, so
  `equity` is then below what the wallet is worth.
- A position's `liquidation_price` is `None` where Ondo Perps gives none: the margin covers any
  move.
- `leverage()` is the account's setting on the market. `set_leverage` takes whole multiples
  up to the market's maximum and applies to an open position too.
- What resting spot orders hold is in a balance's `total`, not in its `free`.

- `trades_stream` raises `NetworkError` when a gap in Ondo Perps' message numbers shows that a
  fill may be missing: read `trades_history`, then open the stream again.
- A fill's fee is before any rebate, such as a referral discount, which Ondo Perps credits
  apart. The rebate is in `details`.

## Orders

- `LIMIT` rests until cancelled, `POST_ONLY` never takes, and `MARKET` is an
  immediate-or-cancel limit at `price` (Ondo Perps' own market order has no price limit).
- Placement answers what filled on arrival, so `filled_qty` is final for `MARKET` without
  `confirm`.
- `settings={'ondo-perps': {'reduce_only': True}}` makes a perpetual order reduce-only, on the
  sandbox too (the key is always `ondo-perps`). One that is larger than the position is
  refused, not cut. So is one that does not fit next to your other closing orders. While it
  rests, Ondo Perps shrinks or cancels it when the position shrinks, or when a better
  priced closing order takes its room. On spot, and for any other `ondo-perps` setting, `ValueError` is raised
  before anything is sent.
- A refused placement raises `OrderRejected`, nothing resting. One that would take the
  position past the market's largest raises `PositionLimitExceeded`. A reused
  `client_order_id` raises `BadRequest` instead, because the earlier order may still rest; so
  does an order that is invalid and was not sent.
- **After an error that says "the order may exist", look before you send it again.** The text
  names the order's client order id, a random one if you gave none:
  `query_order('client:<id>')` finds the order, open or closed. Not finding it at once proves
  nothing.
- The package sends no order twice. **Do not call `place_order` or
  `replace_order` inside `Context.retried()`:** it repeats the whole call, and without an id
  of yours that is a new order. `place_orders` and `replace_orders` return each order's error
  instead of raising it, so there no order is repeated.
- Ondo Perps never takes a `client_order_id` twice, not even that of a closed order. So with an
  id of yours, a repeat raises `BadRequest` instead of placing a second order. It has at most
  64 letters, digits, dashes and underscores.
- Ondo Perps refuses a buy priced too far above its reference price, or a sell too far below:
  the oracle price on spot, the mark price on perpetuals. A `MARKET` order with a price
  outside that band can be refused whole rather than fill up to the band.
- A new order never matches your own: Ondo Perps cancels your resting orders it would cross,
  those of your other subaccounts included.
- `replace_order` cancels, then places. Give the new order a new `client_order_id` or none:
  with the old one, the cancel goes through, the placement raises `BadRequest` and nothing
  rests. Ondo Perps documents a native amend, but refused it on
  the account it was tried on.
- `open_orders` and `query_order` leave a position's take profit and stop loss out, and
  `cancel_open_orders` does not cancel them, nor a running TWAP (seen on the sandbox).
- An account that Ondo Perps limits to its delayed spot orders cannot place any here: they are
  refused with `OrderRejected`.
- `cancel_all_after` raises `NotSupported`. Ondo Perps has a switch of its own, on the
  WebSocket only: it cancels the account's open orders when the connection that armed it
  sends nothing for a set time. The package does not use it, so resting orders survive a
  disconnect.

## Checked

Market data is checked on live and on the sandbox. Everything that needs an account is checked
on the sandbox only (2026-12-27): orders, cancels, `reduce_only`, `set_leverage`, lookups by
client order id, a placement whose reply was lost, fills and
their stream, a funding payment, positions, margin and balances, with small cycles on `ETH-USD.P` and
`SLV-USDC`. Not seen: a spot fee other than zero, a maker fill and a fee rebate.
The price band, the cancelling of your own crossing orders, the shrinking of reduce-only
orders and the delayed spot orders are from Ondo Perps' documentation, not tested.

<!-- next -->

---

← [OKX Market](okx.md) · **Next:** [Pacifica Market](pacifica.md) →

<!-- /next -->
