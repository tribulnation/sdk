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

# Aster Market

> Spot and linear perpetuals. `tribulnation-aster`, venue names `aster` and `aster_testnet`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Aster-specific.

## Account

A public `accounts.Aster(public=True)` account is enough for market data. Account
and trading methods need the main wallet's address and the private key of a trading
agent (API wallet) registered for it. The main wallet's own key is never used.

```toml
[accounts.aster]
venue = "aster"            # or "aster_testnet"
user = "$ASTER_USER"
signer = "$ASTER_SIGNER_PRIVATE_KEY"
```

With `user`/`signer` omitted, `aster` reads `ASTER_USER` and `ASTER_SIGNER_PRIVATE_KEY`,
and `aster_testnet` reads `TEST_ASTER_USER` and `TEST_ASTER_SIGNER_PRIVATE_KEY`. Testnet
never falls back to mainnet variables. `validate` toggles response validation.

`rest_url`, `ws_url` and `user_stream_url` (optional, `$ENV_VAR` allowed) override the
futures REST base URL (version prefix included, e.g. `http://127.0.0.1:8080/fapi/v3`), the
combined market stream URL and the user-data stream base URL, e.g. to run against a local
test server. Unset, they follow `venue`; spot always uses the network default.

## Exchange & ID conventions

- Exchanges are `spot` and `perp`, with native symbols: `aster:spot:ASTERUSDT`,
  `aster:perp:BTCUSDT`. Discovery lists symbols currently trading; perpetual discovery
  excludes dated contracts.
- `Rules.fee_asset` is `None`: the fee asset depends on the fill. A spot fill pays in
  the asset it delivers, the base asset on a buy and the quote asset on a sell. A
  perpetual fill pays ASTER when the account's futures fee-burn setting is on and its
  futures wallet holds ASTER, and the margin asset otherwise; rules read no account
  setting, so they claim neither. `Trade.fee.asset` keeps each fill's native fee asset. Standard
  fee rates are unknown (`rules().fees` is `None`); `fees()` reads the account's rates
  and needs `user` and `signer`.

## Settings

`depth` and `depth_stream` accept `settings={'aster': {...}}`, typed by the `Settings`
TypedDict (`market/settings.py`):

| Key | Type | Applies to | Meaning |
| --- | --- | --- | --- |
| `depth_source` | `'depth' \| 'fast' \| 'bbo'` | `depth_stream`, `depth` | Which order-book feed to read. Unset, `depth_stream(levels=1)` reads `'bbo'` and everything else `'depth'`. |

### Depth sources

`depth_source` picks one of three Aster WebSocket feeds for `depth_stream`, on spot and
perpetuals alike:

| `depth_source` | Feed | Levels per side | Cadence |
| --- | --- | --- | --- |
| `'depth'` (default, except at `levels=1`) | `<symbol>@depth20@100ms` | 20 | at most every 100 ms |
| `'fast'` | `<symbol>@depth5@100ms` | 5 | at most every 100 ms |
| `'bbo'` (default at `levels=1`) | `<symbol>@bookTicker` | 1 (best bid/ask with sizes) | on every change |

```python
async with sdk.depth_stream('aster:perp:BTCUSDT', settings={'aster': {'depth_source': 'bbo'}}) as books:
  async for book in books:
    print(book.time, book.best_bid.price, book.best_ask.price)
```

- These are different feeds and won't agree tick-for-tick: `'bbo'` pushes on every
  change of the best level, while partial depth is sampled at its cadence. `'fast'`
  is as often as `'depth'`, only shallower.
- `Book.time` is the event time `E` (else `T`) on partial depth, and the transaction
  time `T` of the change (else `E`) on `'bbo'`. Spot `bookTicker` pushes may omit both,
  leaving `time` `None`. Feeds skip pushes while
  what they cover is unchanged (`'bbo'` always; partial depth observed doing so on
  spot), so on a quiet book `time` stays put, as on a diff feed: old means unchanged,
  not necessarily stale.
- On `'bbo'` a side with a zero price or quantity (an empty side) comes back as an
  empty `bids` or `asks`.
- With no `depth_source`, `levels=1` reads `'bbo'`; set `'depth'` to read partial depth
  there too. Other `levels` only trim what the feed delivers. A `levels` below 1 raises
  `ValueError`, as does an unknown `depth_source`.
- All consumers of one symbol and source share a single upstream subscription, so the
  sources of one market can be open side by side. Every stream of an exchange is
  multiplexed on that exchange's one combined-stream connection, which Aster caps at
  200 streams and 10 inbound (subscribe/unsubscribe) messages per second; each new
  symbol/source pair costs one stream and one subscribe message.
- REST `depth` has no faster endpoint. `'fast'` and `'bbo'` read the smallest snapshot
  (`limit=5`), trimmed to 5 and 1 levels per side (and to `levels` when lower), so its
  shape matches the stream's; `'depth'` keeps REST's reach of up to 1000 levels.

## Venue-specific semantics

- Tickers report an empty book side (native price `0`) as `None`, with no quantity.
- REST depth reads up to 1000 levels. Depth streams carry up to 20 levels, shared per
  symbol and [depth source](#depth-sources) and trimmed per subscriber.
- `Book.time` is the message's event/output time `E` except on `'bbo'`
  ([depth sources](#depth-sources)): REST `depth` and partial-depth
  pushes are full top-N snapshots, each current as of when Aster produced it, which is
  at or after the transaction time `T` of the last change it includes. A message
  without `E` falls back to `T`.
- Candles support all six SDK intervals in half-open 500-candle windows.
- Orders: `MARKET` is a native `LIMIT` immediate-or-cancel at the SDK `price`, so it
  never rests and never fills worse than `price`. Prices are sent as given: round
  them to the tick grid yourself (buys down with `rules.trunc_price`, sells up with
  `rules.ceil_price`). A price outside the `PERCENT_PRICE` band is refused as
  `OrderRejected`. `LIMIT` is GTC and `POST_ONLY` is GTX.
  `settings={'aster': {'time_in_force': 'IOC'}}` sends a `LIMIT` order
  immediate-or-cancel, on spot and perpetuals; set on `MARKET` or `POST_ONLY` it raises
  `ValueError`. Other venues' settings keys are ignored; `aster` settings on a
  cancellation raise `NotImplementedError`. `cancel_orders` sends native batches of ten
  and returns every per-order result, including per-order errors.
- `place_order` raises `OrderRejected` for a `4XX` refusal carrying a business code
  (e.g. `-2019` insufficient margin, `-1111` bad precision), and for a result that ended
  `EXPIRED` or `REJECTED` with nothing filled, such as a `POST_ONLY` that would have
  crossed or an IOC that found nothing to match; a partially filled IOC is a response. Codes `-1000`, `-1001`, `-1006`, `-1007` and `-1008`, a `408`, a code-less
  body and any `5XX` leave the outcome unknown and stay `BadRequest`/`ApiError`;
  throttling stays `RateLimited`.
- `OrderResponse.filled_qty` is the perpetual `RESULT` answer's `executedQty`. It is
  final only when the answer's status is `FILLED`, `CANCELED`, `EXPIRED` or `REJECTED`:
  Aster may answer an IOC (`MARKET` included) `NEW` (`executedQty` 0) or `PARTIALLY_FILLED`
  before it is done, and a GTC reports what filled on arrival. On spot it is `None`: spot
  placement takes no `newOrderRespType` and answers `NEW` with `executedQty` 0 even for
  an order that fills at once.
- `place_order(..., confirm=...)` returns a final perpetual answer as it is; any other
  answer, and every spot order, is confirmed by polling `query_order`.
- Fill streams share one account listen key per exchange, renewed every 25 minutes
  and closed when the last subscriber leaves. Do not run another consumer of the same
  account's listen key concurrently.
- `trades_history` reads inclusive `[start, end]` bounds in native seven-day windows
  and stops at the current time because Aster refuses future bounds. One pair or
  contract is walked by trade ID. Spot also serves every pair at once
  (`trades_history(None, ...)`), splitting any window that fills a page; exchange-wide
  perpetual history raises `NotImplementedError`.
- Spot `position` is the base asset's balance and `collateral` the quote asset's, free
  plus locked; free collateral is the free quote balance. Spot balances and trade
  history are mainnet-only: testnet omits them, so they raise `NotImplementedError`.
- Perpetual position and collateral support one-way (not hedge-mode) positions.
  `perp_collateral` reads the join-margin account. In Multi-Assets mode all margin assets
  back every contract, and the cross bucket is the account totals, in USDT. In Single-Asset
  mode each contract has only its own margin asset (USDT, USD1, USDC or U), and the bucket
  is that asset's row, in that asset. Isolated positions' own margin and requirements are
  taken out; leverage is the cross positions' notional over equity. The mode is read at
  most once a minute, so a change can take that long to show. In Multi-Assets mode a contract
  in another asset than USDT can use a little less than the joint free collateral (1,265 of
  1,290 on testnet): size it with `available_notional`, which uses its own limit. An
  isolated market reports its position's own margin (isolated wallet plus unrealized
  PnL), with any margin above its initial margin as free collateral. The exchange-level
  `perp_collateral()` is the cross bucket, USDT's in Single-Asset mode. Exchange
  `perp.<asset>` (`perp.USD1`) has the same contracts and reads that asset's. Both buckets were verified against a live
  isolated position on testnet (2026-10-08): the isolated equity matches
  `positionRisk`'s `isolatedMargin` and the cross equity matches the account's
  `totalCrossWalletBalance` plus `totalCrossUnPnl`. Aster rejects isolated margin in
  Multi-Assets mode, so isolated positions only exist on single-asset accounts.
- `perp_position().liquidation_price` is the one-way `positionRisk` row's
  `liquidationPrice`, `None` where Aster writes `0` (flat symbols, and wherever it names
  no price) (ADR 0068).
- `perp_stats` joins the bulk premium index with the funding configuration in two
  requests. Open interest (base units) has no bulk source: it is read per contract only
  when at most five contracts are named, and is `None` otherwise. A symbol without a
  published funding interval reports `funding_interval=None`.
- Perpetual funding payments are available per market or exchange-wide, positive when
  received.
- Perpetual `leverage` is the symbol's configured initial leverage, the `leverage` field
  of its `positionRisk` rows (one per side in hedge mode; the lowest is used should they
  differ). Aster lists flat symbols too, so a missing row raises `MissingData` rather than
  falling back. The setting applies to cross and isolated margin. It comes from the
  all-symbol `positionRisk` answer that positions share for a `ttl`.
  `place_order` never changes it, except when Aster refuses an order because the setting
  is above the symbol's current maximum (`-2027`, after Aster lowers a maximum): it then
  lowers the setting to bracket 1's `initialLeverage` and resends the order once (ADR 0055).
- Perpetual `available_notional` is the `availableBalance` of the contract's margin asset
  times `leverage()`, in either margin mode (new margin comes from the available balance).
  In Multi-Assets mode Aster counts the other assets in it, in the contract's own asset. It is
  capped by the room left in the leverage bracket at that leverage (`maxNotional` less
  the position's own notional) and by the symbol's remaining open-interest allowance
  (`remainingOpenableNotionalValue`). It is the same-direction room; reducing or
  reversing a position is not modelled. Testnet does not serve
  `remainingOpenableNotionalValue` (HTTP 404), so perpetual `available_notional` fails
  there.
- Perpetual `remaining_position_limit` is the bracket's room per direction:
  `maxNotionalValue` less the notional the position holds in that direction, bounded by
  `remainingOpenableNotionalValue`; free balance is left out (ADR 0062). Every symbol
  reads the one all-symbol `positionRisk` answer, shared for `ttl` (30 s by default).
  `remainingOpenableNotionalValue` is public, market-wide and answered one symbol per
  request (weight 50), so each symbol's answer is reused for 15 minutes whatever the
  `ttl`, and all symbols of a client together send at most one every 30 s, the oldest
  answer asked for first; a symbol not read yet has no open-interest bound meanwhile. Perpetual `available_notional` reads the
  allowance the same way. Polling 22 symbols costs at most 4 requests a minute
  (ADR 0069). A failed allowance read waits its turn like one answered then. When Aster
  refuses the leverage setting as above the symbol's current maximum (`-4028`, a
  setting kept after Aster lowered it), the allowance is read at that maximum (bracket
  1's `initialLeverage`, reused for 15 minutes) and the refused leverage is not sent
  again while the maximum stays below it; with no maximum to be read, there is no
  open-interest bound. An order refused for the bracket's cap (`-5018`) raises
  `PositionLimitExceeded` and marks the positions and the symbol's allowance for a new
  read. It fails on testnet, which does not serve `remainingOpenableNotionalValue`.
- Spot `balances` total each asset's free plus locked amounts, with the free part as
  `free`; mainnet only, as testnet omits funded balances. Spot and futures wallets are
  separate, so a spot asset's collateral ID is `<account>:spot:<asset>` (`aster:spot:USDT`)
  and a perpetual's `collateral_id()` is the futures wallet, `<account>:perp`
  (ADR 0051). In Single-Asset mode, contracts margined in another asset than USDT have
  their own pool, e.g. `<account>:perp.USD1`, which `sdk.collateral(id)` resolves.
- Perpetual `hold()` can be too low for a sell below the mark price: Aster asks for margin
  at a higher price than the order's.
- Unsupported, raising `NotImplementedError`: hedge-mode positions and exchange-wide
  perpetual trade history.
- Public reads, the account reads, and perpetual order placement and cancellation are
  verified on mainnet. Spot order placement and cancellation are verified on testnet only.

<!-- next -->

---

← [Coinbase Market](coinbase.md) · **Next:** [Backpack Market](backpack.md) →

<!-- /next -->
