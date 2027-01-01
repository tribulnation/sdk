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

# KuCoin Market

> Spot and linear perpetuals, on a Classic account or a Unified Trading Account (UTA).
> `tribulnation-kucoin`, venue name `kucoin`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is KuCoin-specific.

## Account

A public `accounts.Kucoin(public=True)` account is enough for market data. Account
and trading methods need an API key with its secret and passphrase:

```toml
[accounts.kucoin]
venue = "kucoin"
api_key = "$KUCOIN_API_KEY"
api_secret = "$KUCOIN_API_SECRET"
api_passphrase = "$KUCOIN_API_PASSPHRASE"
```

These are the defaults, so `venue = "kucoin"` alone reads the three variables. One key
serves both KuCoin hosts (`api.kucoin.com` for spot, `api-futures.kucoin.com` for
futures) and both private WebSocket connections. A sub-account's own API key reads and
trades that sub-account. `validate` toggles response validation.

`mode` selects the account mode: `"classic"`, `"unified"`, or unset (the default), which
detects it once per client with `GET /api/ua/v2/account/mode` on the first account read
or trade. A public account is Classic without a request. Public market data is the same
in both modes; account reads, orders and fills follow the mode (see
[Unified Trading Account](#unified-trading-account)). Setting `mode` needs
`tribulnation-kucoin>=0.9.0`.

`hosts` replaces the public hostname of individual connections, for the dedicated hosts
KuCoin assigns a colocated account:

```toml
[accounts.kucoin]
venue = "kucoin"
hosts = { rest = "spot.example.com", futures_rest = "futures.example.com", futures_ws = "futures-ws.example.com" }
```

The connections are `rest`, `futures_rest` and `broker_rest` (the REST base URLs),
`spot_ws` and `futures_ws` (the Classic WebSockets, which keep their token and path),
`uta_private_ws` (the UTA private push) and `trade_ws` and `uta_trade_ws` (Classic and UTA
order entry). Values are bare hostnames; unlisted connections keep their public host and
an unknown connection fails when the accounts load. Every surface built from the account
(Market, Earn, Wallet, Report) uses them. Unset, the client reads `KUCOIN_HOSTS`
(`connection=hostname` pairs separated by commas). Needs the tribulnation-kucoin release
that adds `hosts`, over a typed-kucoin release with host overrides.

## Exchange & ID conventions

- Exchanges are `spot` and `perp`, with native symbols: `kucoin:spot:BTC-USDT`,
  `kucoin:perp:XBTUSDTM`. Perpetual discovery lists open linear contracts settled in
  their quote currency (USDT and USDC); inverse and dated contracts are excluded.
- Discovery (`markets()`, `market()`) and `rules()` read one cached instrument list per
  exchange, loaded on first use and downloaded again on the first read after an hour.
  `rules(refetch=True)` re-reads only that market's instrument
  (`GET /api/v1/contracts/{symbol}` or `GET /api/v2/symbols/{symbol}`); one that is no
  longer listed, or no longer an open linear perpetual, raises `KeyError`.
- Spot trades through KuCoin's high-frequency (HF) order API from the spot `trade`
  account; `balances()` reads that account (`total` the balance, `free` what is
  available). Funds in the `main` (funding) account are not tradable and not counted.
- Futures quantities are whole contracts of the contract's `multiplier` base units. The
  SDK side is always base units: rules, books, orders, positions and fills are
  converted, and an order that is not a whole number of contracts raises `ValueError`.

## Depth streams

- `depth_stream` serves up to 50 levels, sent every 100 ms. `levels=1` reads KuCoin's faster
  feed of the best bid and offer instead: `level1` on spot, at most every 10 ms, and
  `tickerV2` on perpetuals, in real time. Each is one subscription, shared by its readers.
- **The feeds of `levels=1` send nothing on subscribe**, so the first book of a quiet market
  can take minutes: read `depth(levels=1)` first if you need a quote at once.
- `Book.time` is KuCoin's time of the push. REST `depth` books have none.

## Orders

- `LIMIT` rests (GTC), `POST_ONLY` sets `postOnly`, and `MARKET` is an IOC limit at the
  order's price, so the price stays a protection bound (the SDK's `MARKET` contract:
  immediate, with `price` as the worst acceptable price). KuCoin's native market orders
  are not used.
- Settings, under `settings['kucoin']` (`KucoinSettings`):
  - `time_in_force`: `'IOC'` sends a `LIMIT` order immediate-or-cancel
    (`timeInForce=IOC`) at its price: it fills what it can at that price or better and
    the rest expires. It is read back and confirmed exactly as a `MARKET` order is.
    `'GTC'` is the default. Set on a `MARKET` or `POST_ONLY` order, it raises
    `ValueError` (in `place_orders`, that order's result).
  - `reduce_only`: `True` sends `reduceOnly: true` on perpetuals, Classic and UTA,
    with any order type; `False` sends nothing (KuCoin's default). On a spot market
    `True` raises `ValueError`.
  - Any other key, or a value outside these, raises `ValueError` before anything is
    sent (from `replace_order` too, before the cancel); other venues' entries are
    ignored. Needs the tribulnation-kucoin release that adds `KucoinSettings`;
    earlier releases ignore `settings` (a `LIMIT` always rests).
- Orders are checked against `rules()` before anything is sent: an off-grid price or
  quantity, a size below the minimum or above the maximum, or a spot order below the
  pair's minimum funds raises `ValueError`. Nothing is rounded.
- Spot orders are placed synchronously (`/api/v1/hf/orders/sync`): a post-only that
  would cross and an IOC (`MARKET`, or `LIMIT` with `time_in_force: 'IOC'`) that matched
  nothing raise `OrderRejected`, and `filled_qty` is what dealt at placement.
- Futures orders are acknowledged before matching. An IOC order (`MARKET`, or `LIMIT`
  with `time_in_force: 'IOC'`) is read back once:
  done with nothing filled raises `OrderRejected`, done with fills reports them. A
  futures `POST_ONLY` that would cross is cancelled by KuCoin after the acknowledgement,
  so it comes back as an order ID and then shows as cancelled with nothing filled.
- `place_order(..., confirm=...)` answers a Classic spot `done` reply, or a futures or
  UTA read-back that found the order done, with no other request; otherwise (a resting
  spot order, an IOC still open at its read-back, futures batch items) it polls
  `query_order`. An IOC that matched nothing still raises `OrderRejected`.
- `client_order_id` is sent as `clientOid`; without one a random 32-hex ID is sent.
  Stream fills report it.
- `place_orders` uses the native batch (20 per request) on both lines; `cancel_orders`
  the native futures batch cancel (10 per request); `cancel_open_orders` the native
  per-symbol cancel-all. `replace_order` cancels, then places.
- Definitive KuCoin refusals raise `OrderRejected` (`PositionLimitExceeded` for
  `126042`); internal errors, gateway timeouts and throttling stay ambiguous
  (`ApiError`, `RateLimited`). A cancel or query of a finished or unknown order raises
  `OrderNotFound` (or answers `None` from `query_order`).
- `RateLimited` carries KuCoin's `gw-ratelimit-reset`: `tribulnation.kucoin.retry_after(exc)`
  returns it as a `timedelta` (with typed-kucoin releases that attach it).

## Order transport (trade WebSocket)

`place_order`, `cancel_order` and `replace_order` go over KuCoin's trade WebSocket
(`wss://wsapi.kucoin.com`) by default, with REST whenever the socket is not logged in.
A few market makers on one account reach KuCoin's REST user-level throttle (`429000`);
over the socket they have not, in live use on a Classic account. For REST only, pass
`KucoinMarket.new(..., order_transport='rest')` (`accounts.Kucoin(order_transport='rest')`)
or set `KUCOIN_ORDER_TRANSPORT=rest`; the argument wins over the variable.

- A UTA sends `uta.order`/`uta.cancel` on `/v2/private`; Classic sends `futures.order`/
  `futures.cancel` and `spot.sync_order`/`spot.sync_cancel` on `/v1/private`. The bodies
  are the REST ones, so every rule above holds; KuCoin documents the socket as sharing the
  REST order quota.
- One connection per account serves every market; concurrent orders share it.
- Answers keep the REST fields and add KuCoin's gateway receive and send times,
  `inTime` and `outTime` (aware datetimes, to the microsecond), to `OrderResponse.details` and the
  cancel acknowledgement. REST answers have neither.
- The socket is used only when it is already logged in. Otherwise the order goes over
  REST and the socket connects in the background (5 s after a drop or failed attempt,
  as KuCoin asks), so the first order of a session always uses REST. A login failure
  as an order is about to go also falls back to REST: nothing was sent.
- Once a frame may have been sent, it is never sent again. A placement left without a
  reply (the connection dropped, or 2 s passed) is looked up once over REST by its
  `clientOid`: found, it is returned (or `OrderRejected` if it already ended unfilled);
  not found, `NetworkError` is raised, as REST does, since it may still arrive. A cancel
  left without a reply (dropped, or 1 s passed) is sent again over REST (a second cancel
  of a gone order raises `OrderNotFound`). The connection is then aborted at once, with
  no close handshake a stalled peer could hold up, and later orders use REST until a
  fresh one is up.
- Batch placement and cancels, `cancel_open_orders`, `query_order`, `open_orders` and the
  `MARKET` read-back stay on REST. There is no native amend: `replace_order` cancels
  then places, both over the socket.

## Positions, collateral and leverage

- Perpetuals are one-way on cross margin. Orders send `marginMode=CROSS` and the
  symbol's cross leverage setting, which `leverage()` reads and `set_leverage()` changes
  (whole multiples).
- `perp_collateral()` is the cross pool of the contract's settlement currency: equity and
  free collateral from the futures account overview, initial margin its position plus
  order margin, maintenance margin the sum of the open cross positions' `posMaint`.
  An isolated position reports its own margin instead. The pool's free collateral is
  KuCoin's `availableBalance`: a net unrealized loss on cross positions lowers it, and a net profit
  does not raise it. KuCoin's other figure, `availableMargin`, counts that profit, so this
  one can be lower.
- While an isolated position is open, `available_notional()` uses that position's spare
  margin, but orders go out on cross margin. KuCoin does not say how it treats such an
  order, so the figure may be too high then.
- `collateral_id()` is the USDT futures pool, `<account>:perp`, separate from spot
  (`<account>:spot:<asset>`). USDC-settled contracts raise `NotImplementedError`: their
  pool is a second futures balance the exchange ID cannot name.
- `fees()` reads the account's actual rates per symbol, VIP tier and market-maker program
  included: a maker rebate is a negative rate. A tax rate KuCoin reports is added.

## Fills and history

- `trades_stream` reads the private order channels (`/spotMarket/tradeOrdersV2`,
  `/contractMarket/tradeOrders`), one per line shared by every market. Fills carry the
  order and client order IDs and the liquidity role of the fee charged, but no fee:
  the pushes do not report one. A dropped connection fails the stream with
  `NetworkError`; subscribing again reconnects with a fresh bullet token.
- `trades_history` walks seven-day windows up to now (spot HF fills; futures trades,
  liquidations and ADL), keeping each fill once. `funding_payments` walks one-day windows.

## Unified Trading Account

A Unified Trading Account (KuCoin's UTA, account mode `UNIFIED`) holds spot, cross margin
and futures in one account and is traded through the UTA REST V2 API
(`/api/ua/v2/...`, one endpoint per action for every product line) and the UTA private
WebSocket (`wss://wsapi-push.kucoin.com`, signature-authenticated). With `mode =
"unified"` (or detected), every account read, order and fill goes there; public data and
`rules()` stay the Classic ones. The account mode is switched on KuCoin's side
(`POST /api/ua/v2/account/mode`); the SDK never switches it.

- Orders: spot sizes are base units (`sizeUnit=BASECCY`), futures sizes whole contracts
  (`UNIT`) on `marginMode=CROSS`; no leverage is sent with an order. `LIMIT`,
  `POST_ONLY`, `MARKET` and the `kucoin` settings map as on Classic (`reduceOnly` on
  futures only). UTA acknowledges every order before matching, on spot too: an IOC
  order (`MARKET`, or `LIMIT` with `time_in_force: 'IOC'`) is read back once (done with
  nothing filled raises `OrderRejected`), and a crossing post-only comes back as an
  order ID, then shows as cancelled with nothing filled. There is no batch placement:
  `place_orders` places one by one. `cancel_orders` uses the native batch cancel (20 per
  request), `cancel_open_orders` the per-symbol cancel-all (100 per request, repeated).
- `query_order` reads the order details, which keep a cancelled order without fills for
  2 hours and one with fills for 168 hours; older or unknown IDs answer `None`.
- Spot `balances()` and `balance(asset)` read the unified per-currency assets: `total` is
  the spot balance, `free` what spot orders can spend, `min(balance, equity) - hold`
  (KuCoin's rule: unrealized futures losses reduce it, profits do not add to it).
- `perp_collateral()` (and the exchange's `perp_collateral()`) is the one unified pool, in
  USD: `equity` is the collateral-adjusted equity (every enabled collateral currency, USDT
  and USDC included, at its collateral ratio, less liabilities), `free_collateral` the
  account's available margin, `initial_margin`/`maintenance_margin` the account's IM and
  MM, `leverage` the cross positions' value over equity. An isolated position reports its
  own margin.
- `collateral_id()` is `<account>:perp` for every linear contract, USDT- and
  USDC-settled alike: both draw on the one pool, so USDC held in the account margins
  USDT contracts (at USDC's collateral ratio, `1` up to 40M USD on 2026-11-27). Spot
  markets keep their per-asset IDs, `<account>:spot:<asset>`.
  The pool is in USD, and KuCoin converts each contract's margin at its currency's USD index
  price. The SDK does not: `hold()`, and `available_notional()` on cross margin, count 1 USDT
  or 1 USDC as 1 USD. While the stablecoin is above 1 USD, `hold()` is too low and
  `available_notional()` too high by that much, so leave some collateral unused.
- `leverage()`/`set_leverage()` read and change the contract's leverage
  (`/api/ua/v2/unified/account/leverage`, `modify-leverage`); a contract with no cross
  setting raises `LeverageNotSet`. `available_notional()` is available margin times it.
- `fees()` reads `/api/ua/v2/user/fee-rate`: the account's actual maker and taker rates,
  a negative maker rate being a rebate. It reports no tax rate.
- `trades_stream` reads the UTA `execution` channel, one connection for every spot and
  perpetual market of the account. Fills carry the fee, the liquidity role, and the
  order and client order IDs; settlement fills are skipped. The channel carries no
  product line, so a spot market also sees cross margin fills of its pair.
- `trades_history` walks seven-day windows of the UTA fills (trades, liquidations,
  ADL); `funding_payments` 90-day windows of the UTA funding history.
- Errors: the UTA codes map like the Classic ones (`116217` and `116239`-`116241` raise
  `PositionLimitExceeded`; `110179`, `116052`, `116101`, `116102` mean a missing order).
  A UTA endpoint answering that the account is not unified (`116104`, `163520`,
  `116500`, ...) is an `ApiError`, never `OrderRejected`: the client's `mode` does not
  match the account.

## Verification

Public reads are verified on mainnet. `packages/impl/kucoin/scripts/live_trading.py`
reads every account method and, with `--place`, rests and cancels one minimum-size
post-only order per market; `--fill` buys and sells back the minimum; `--mode unified`
checks the account is a UTA first.

Classic: the account reads and the private order channels were checked live on a mainnet
account on 2026-11-27, with a key without trading permission. Classic orders and fills are
tested against fake responses only.

UTA: verified live on a mainnet Unified Trading Account on 2026-11-28 with
`live_trading.py --mode unified`:

1. Mode detection answers `unified`; the unified pool (`perp_collateral`), spot balances and
   the perpetual account reads pass on both lines (`--exchange both`).
2. On perpetual `XBTUSDTM`: a post-only order is placed, queried, listed in `open_orders`
   and cancelled; a second cancel raises `OrderNotFound`; a crossing post-only is
   cancelled by the venue, unfilled.
3. On `XBTUSDTM`: a minimum-size market buy and sell fill; `trades_stream` reports the fill
   with its liquidity role and fee, `trades_history` lists both, and the position is flat
   again.

UTA spot orders and fills are tested against fake responses only. `LIMIT` orders with
`time_in_force: 'IOC'` and `reduce_only` are tested against fake responses only, on
every line.

<!-- next -->

---

← [gTrade Market](gtrade.md) · **Next:** [Lighter Market](lighter.md) →

<!-- /next -->
