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

# Bitget Market

> Spot, spot margin and USDT- and USDC-margined perpetuals. Trading covers all of them on
> a Unified Trading Account; a Classic account is read-only. `tribulnation-bitget`, venue name
> `bitget`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Bitget-specific.

## Account

`accounts.Bitget` takes an `access_key`, `secret_key` and `passphrase`. `uta` says whether
the account is a Unified Trading Account (`True`), a Classic account (`False`), or should
be auto-detected on the first account-scoped call (`None`, the default). `validate`
toggles pydantic validation of API responses. On a public
`accounts.Bitget(public=True)` account every public method works and implemented account-scoped methods raise `AuthError`.
USDC futures need a Unified Trading Account: on a Classic one, orders and every method that
reads the account raise `NotImplementedError`.

## Exchanges & ID conventions

| `exchange_id` | Type | What it is |
| --- | --- | --- |
| `spot` | spot | Every spot pair. |
| `margin` | margin | UTA cross spot-margin pairs (category `MARGIN`), listed by `exchanges()` with `type` `margin`. `markets()` are the marginable pairs of the public instrument catalogue (`/api/v3/market/instruments?category=MARGIN`). |
| `usdt` | perp | USDT-margined perpetuals (`USDT-FUTURES`). |
| `usdc` | perp | USDC-margined perpetuals (`USDC-FUTURES`). |

Classic `coin-classic` futures retired on September 17, 2026 at 07:00 UTC.
The exchange is absent from discovery and explicit requests raise `NotImplementedError`.
Historical IDs such as `bitget:coin-classic:BTCUSD` remain delisted Catalogue records;
they are never mapped to UTA IDs. See the [Bitget retirement announcement](https://www.bitget.com/support/articles/12560603893788).

UTA `coin` (`BTCUSD_CM`, etc.) is not supported or listed in discovery. Requesting
it raises `NotImplementedError`: native USD-sized quantities do not fit the current
SDK base-unit rules. See [issue #32](https://github.com/tribulnation/sdk/issues/32).
Catalogue entries remain active; this is an SDK capability deferral.

Market IDs are Bitget's Classic API symbols: `BTCUSDT` on `spot` and `usdt`,
`BTCPERP` on `usdc`.
Full SDK IDs include `bitget:usdt:BTCUSDT`, `bitget:margin:LITUSDT` and `bitget:usdc:BTCPERP`; a configured
account key can replace `bitget`.
The former USDT exchange ID `perp` is replaced by `usdt`, without an alias.
`Exchange.markets()` returns the symbols of the public catalogue: every spot pair, and
every perpetual of the product line (delivery contracts, which pay no funding, are
dropped).

## Venue-specific semantics

- **Spot margin (`margin`) is a `MarginMarket` on a UTA account.** It trades the spot
  pair's book in category `MARGIN`; book, tickers and candles are the spot pair's.
  - A sell of more base than the unified pool holds auto-borrows the rest at placement;
    buys repay debt first (`repayMode: auto`). Bitget takes no `reduceOnly` on margin, so
    `settings['bitget']['reduce_only']` raises `NotImplementedError`. `replace_order`
    always cancels and places anew.
  - `position()` (and so `delta()`) is the pool's net holding of the base coin, negative
    when borrowed and sold: `balance + locked` of `account/assets`. Bitget's `balance` is
    net of debt but excludes what orders lock, so a resting borrowed sell reads 0 and a
    filled one minus its size. A spot holding of the same coin is the same exposure and
    counts too. Every margin pair of a coin (`LINKUSDT`, `LINKUSDC`) reads this same
    figure, so count it once per account and coin. Accrued interest is added to the
    debt, so it is in the position before the ledger books it.
  - On a UTA, the `spot` markets' `balances()` is what the pool owns of the coin,
    `balance + locked + debt`, never what it owes: a borrowed-and-sold short reads 0 on
    `spot:LITUSDT` and minus its size on `margin:LITUSDT`, not twice. Coins a resting
    margin sell has borrowed count until it fills or is cancelled: read net exposure from
    the margin market.
  - `collateral()` is the unified pool, as on `usdt`, and `collateral_id()` is
    `<account>:usdt`; resolving `<account>:margin` gives the same pool.
  - `leverage()` is the account's listed cross `MARGIN` setting for the pair, else 1.
  - `interest_payments(start, end)` is the borrow interest on the base coin: the UTA
    ledger's `INTEREST_SETTLEMENT_OUT` rows (`/api/v3/account/financial-records`, every
    category, deduplicated by ID, 30-day windows), signed negative and in the coin's
    units. Debt is pool-wide, so it counts whichever pair borrowed the coin, and one
    pair per coin reports it, the USDT-quoted one (else the first symbol); the coin's
    other pairs answer nothing. Since the interest is already in `position()`, add it
    to fill-based P&L only. The exchange's `interest_payments(None, start, end)` lists
    every coin, USDT included.
    The ledger keeps 90 days. Not yet verified live: on 2026-11-21 hourly interest
    grew the debt without any ledger row, so it may answer empty until Bitget books
    the settlement.
  - `rules()` reads the `MARGIN` rows of `uta.market.instruments` unvalidated: the typed
    client's schema refuses them (`areaSymbol` is `null`).
  - A Classic account with credentials cannot open a `margin` market: `market()`, and
    every call by market ID, raises `NotImplementedError`, public data included. The
    pair's book, candles and tickers are the `spot` market's: read them there. Unless
    `uta` is given, opening the first one asks Bitget for the account's mode.

- **Public data is mode-independent.** `markets`, `depth`, `depth_stream`, `tickers`,
  `rules`, `perp_stats`, `index`, `next_funding` and `funding_rates` read the venue's public
  endpoints, so they answer the same on a Classic account, a UTA account and a
  `public=True` one, except that a Classic account cannot open `margin` markets. Account-scoped reads on `spot` and `usdt` dispatch on the account's mode;
  `usdc` account reads need a UTA.
- **Trading is implemented for UTA `spot`, `usdt`, `usdc` and `margin`**; `usdt` and `usdc` on cross margin in one-way position mode.
  On a Classic account, `place_order` and `cancel_order` raise
  `NotImplementedError`, and so does `leverage` on a perpetual. Bitget itself refuses
  futures orders from an account in hedge mode.
  - `usdc` contracts charge fees and settle funding and P&L in USDC. An account without
    enough of it borrows USDC from Bitget, which charges interest on it.
  - `LIMIT` is sent `gtc`, or with `settings['bitget']['time_in_force']` (`ioc` or `fok`).
    `POST_ONLY` is `post_only`, and `MARKET` is an `ioc` limit at the order's price, which
    bounds it. `settings['bitget']['reduce_only']` sends `reduceOnly` on `usdt` and `usdc`; `spot`
    and `margin` refuse it.
  - A `spot` order spends only coins the pool owns and never borrows. `qty` is in the base
    coin for buys and sells alike, `MARKET` buys included. Unless the account pays its fees
    in BGB, the fee of a fill is charged in the coin it delivers, so a buy of 10 leaves a
    little less than 10: round what `balances()` says is free with
    `rules.trunc_qty` before selling it; a remainder under the minimum cannot be sold.
  - Bitget's placement answers only the order ID. An immediate order (`ioc`, `fok` or
    `MARKET`) is read back once, and `filled_qty` is its final fill if it is already done,
    else `None`.
  - `place_order(..., confirm=...)` returns that read-back's fill when it found the order
    done, with no other request; otherwise it polls `order-info` until the order is done.
    An IOC that matched nothing is cancelled by Bitget, not refused: it confirms `0`.
  - A malformed request (`BadRequest`) and the codes `22002` (no position to reduce),
    `40092` (service unavailable to the account for regulatory or eligibility reasons),
    `40762` (size over the balance), `43012` (insufficient balance) and `45110` (under the
    minimum order value) raise `OrderRejected`. Any other error stays an ambiguous
    `ApiError`.
  - `cancel_order` of an order Bitget does not know (`25204`) raises `OrderNotFound`.
    `cancel_open_orders` cancels the symbol in one request, and with nothing open it
    returns an empty result.
  - On `spot`, `usdt` and `usdc`, `replace_order` modifies an order in place (with `autoCancel`) when nothing of it is
    filled and the side and time in force are unchanged. Otherwise it cancels the order
    and places the new one, because Bitget's modified `qty` includes the filled part. A modified order keeps its
    client order ID, so a `spot` order replaced under a different one is cancelled and
    placed too.
  - `leverage` is the symbol's cross row of the account settings. It raises `ValueError`
    until a cross leverage has been set for the symbol. `collateral_id` is the unified
    pool `<account>:usdt`, on `usdc` too.
- **`rules`** come from the public symbol and contract catalogues, cached after the first
  call. `refetch=True` reads only that market's row again. `markets()` reads the whole
  catalogue again once it is 15 minutes old, which also refreshes every market's rules.
  Bitget publishes decimal-place counts rather than tick sizes, so `tick_size` and
  `step_size` are derived from them (`priceEndStep * 10 ** -pricePlace` on perps). The fee
  rates are the venue's default tier, not the account's; nonzero `feeRateUpRatio`
  leaves public contract fees unknown until its composition is verified. Active futures
  products use the quote coin as `fee_asset`; on `spot` it is `None`, since a fill is
  charged in the coin it delivers, or in BGB. `min_value` is
  Bitget's `minTradeUSDT` (`minOrderAmount` on `margin`), in the quote coin. On `spot` pairs not quoted
  in USDT it is `None`, and an order under it is refused by Bitget.
- **`depth`** and **`depth_stream`** read Bitget's v3 API on every market and account mode;
  a `margin` pair's book is its `spot` pair's. `depth` takes any `levels` up to 1000 and
  defaults to 150 a side. `depth_stream` picks the channel by `levels`: `books1` at 1,
  sent on change; `books50` from 2 to 50, every 20 ms; and `books`, every 50 ms, above 50 and
  by default, when it gives 200 a side. Asking for more, up to 1000, costs much more CPU on
  busy markets. The last two send a full snapshot, then deltas, and fail with `NetworkError`
  on a broken `seq`/`pseq` chain, so be ready to subscribe again. `Book.time` is the matching
  engine's on `depth_stream`, and the snapshot's on `depth`.
  - **`books1` can send nothing on subscribe**, so the first `levels=1` book of a quiet market
    can take minutes: read `depth(levels=1)` first if you need a quote at once.
  - Neither includes Bitget's RPI (retail price improvement) orders.
  - Bitget holds at most about 50 levels a side for most stock tokens (e.g. `RMSTRUSDT`).
    Many of their books are empty while US markets are closed: `depth` then answers an
    empty book. `depth_stream` can deliver nothing for a quiet stock token, even while
    `depth` shows orders, until Bitget pushes a book. Do not wait for a first book
    without a timeout.
- **`candles`** serves every `CandleInterval` (`CANDLE_INTERVALS` is the full set) on all three
  exchanges, with required timezone-aware `start` and `end` bounds. `1d` candles open at
  00:00 UTC. Opening timestamps
  are filtered to `[start, end)`; responses retain their native order with no ordering
  guarantee across windows. Each futures product reads the futures history endpoint in windows of
  198 opens (leaving two slots under the 200-row cap for boundary handling), or of 88 for
  `1d` (Bitget refuses a request of 91 days), back to
  the contract's listing. `spot` reads the recent endpoint in windows of 999 opens (299 for
  `1d`: Bitget answers at most 300 days), which only
  keeps about 30 days up to `15m`, 60 days of `1h`, 240 of `4h` and 1440 of
  `1d`: the spot history
  endpoint has no paged walk in the typed client yet, so a `start` past that horizon yields
  fewer candles than the window holds.
- **`perp_stats`** joins the futures ticker listing (index, mark, current rate, open
  interest) with the funding-rate listing (next settlement time and interval) -- two calls
  for the whole universe. Funding intervals vary per contract (1, 4 or 8 hours).
- **`funding_rates`** walks the venue's page-numbered history newest-first and stops once a
  page reaches back past `start`; a call with no `start` walks the whole history.
- **`funding_payments`** on a UTA are the ledger's funding settlements
  (`/api/v3/account/financial-records`, types `CONTRACT_MAIN_SETTLE_FEE_USER_IN`/`_OUT` on
  cross and `MARGIN_SETTLE_FEE_USER_IN`/`_OUT` on isolated margin), in the contract's quote
  coin. Bitget documents no sign for the amount, so `_IN` is taken as received and `_OUT`
  as paid; not yet checked against a live settlement. Cash dividends of stock contracts
  (`RWA_*`) are left out. The ledger keeps 90 days. Classic raises `NotImplementedError`.
- **`trades_history`** is served in 90-day windows, the widest the venue accepts. Classic
  spot and UTA fills reach back roughly 90 days and the venue rejects a window older than
  that (`43111` / `25200`); Classic futures fills reach further back. UTA's fill history has
  no symbol filter, so it is narrowed client-side.
- **`trades_stream`** subscribes to the private `fill` channel: per product line and symbol
  on Classic, one account-wide channel narrowed to the market on UTA.
  Private channels need a login on their own connection. When Bitget announces a reset
  (`30033`, "Service upgrade in progress") or answers a private subscribe with `30004`
  ("User not logged in"), typed-bitget 0.6.1+ closes the private connection, so running
  private streams raise `NetworkError`, and the next subscribe opens a fresh connection
  and logs in there (a `30004` subscribe is retried that way, with backoff).
- **`balances`** on `spot` are the pair's two coins, `total` (what is owned, locked in
  orders included) and `free` (what can be spent): the spot wallet's on Classic, the
  unified pool's on UTA. `collateral_ids()` are `<account>:spot:<coin>`. On a UTA,
  `<account>:spot:USDT` and the pool `<account>:usdt` are the same money: do not add them.
- **`perp_position`** nets a hedge-mode account's long and short rows into one signed size.
- **`perp_collateral`** on UTA is the unified margin pool (`accountEquity`, `effEquity`,
  `imr`, `mmr`, `leverage`), with `margin_mode` read from the account's per-symbol
  settings (`cross` unless the symbol has only `isolated` rows, and always for the
  exchange-level pool). `free_collateral` is `effEquity - imr`, never negative: `effEquity`
  alone counts margin already in use as free.
  On Classic it is unsupported: the futures wallet reports no initial or maintenance
  margin. **`available_notional`** is the free margin times the contract's
  maximum leverage (`available` of the futures wallet on Classic, the pool's
  `free_collateral` on UTA).
  **`remaining_position_limit`** reads no limits and returns `None` both ways (the SDK default, ADR 0062); Bitget's position tiers are not read.
  - Bitget says it also [reserves the next funding fee](https://www.bitget.com/support/articles/12560603895767)
    of a long while the funding rate is positive. No field reports it, so `free_collateral` can
    be too high by the longs' value times their funding rate, and `available_notional` by
    that times the leverage. With longs worth 5 times the equity at a rate of 0.01%, it is
    0.05% of the equity. Leave room for it when you order near the limit.
- **Fees** on trades are reported the SDK's way, positive when charged: Classic signs a
  fee charged negative and is flipped, UTA already agrees. A fill charged in several
  coins reports the first coin only.
- **`query_order`** on a UTA reads `order-info`, so it answers for filled and cancelled
  orders too, and returns `None` for an order Bitget does not know. On Classic it scans
  `open_orders()`.

## Example

```python
from tribulnation.sdk import MarketSDK, accounts

sdk = MarketSDK({'bg': accounts.Bitget()})

# public, works on an `accounts.Bitget(public=True)` account too
book = await sdk.depth('bg:spot:BTCUSDT', levels=5)
tickers = await sdk.tickers('bg:spot')
stats = await sdk.perp_stats('bg:usdt', markets=['BTCUSDT', 'ETHUSDT'])

# account-scoped, dispatched on the account's Classic/UTA mode
position = await sdk.perp_position('bg:usdt:BTCUSDT')
balances = await sdk.balances('bg:spot:BTCUSDT')
```

<!-- next -->

---

← [MEXC Market](mexc.md) · **Next:** [Kraken Market](kraken.md) →

<!-- /next -->
