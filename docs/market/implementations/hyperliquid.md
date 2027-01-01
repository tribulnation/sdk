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

# Hyperliquid Market

> Spot **and** perpetuals. `tribulnation-hyperliquid`, venue name `hyperliquid`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Hyperliquid-specific.

## Account

`venue` selects the network: `hyperliquid` is mainnet, `hyperliquid_testnet` is testnet. An
`address` without a `private_key` is read-only, and so is
`accounts.Hyperliquid(public=True)`.

`rest_url` and `ws_url` (optional, `$ENV_VAR` allowed) override the HTTP API root
serving `/info` and `/exchange` and the WebSocket URL, e.g. to run against a local test
server. Unset, they follow `venue`.

## Exchanges & ID conventions

Hyperliquid exposes several exchanges under one venue. `exchanges()` reports:

| `exchange_id` | Type | What it is |
| --- | --- | --- |
| `spot` | spot | The spot exchange. |
| `''` (empty) | perp | The default perpetuals DEX. |
| `<dex-name>` | perp | A named builder-deployed perp DEX. |

For perps, **`exchange_id` is the DEX name**; the empty string means the default/no-DEX
universe. Under the hood `perp_exchange(dex)` treats `''` and `None` equivalently.

Market IDs by exchange:

- **Perp** — the asset name, e.g. `BTC`. Full ID: `hyperliquid::BTC` (empty exchange
  segment = default DEX). On another DEX the asset name carries the DEX
  prefix: `hyperliquid:<dex>:<dex>:<coin>`, e.g. `hyperliquid:xyz:xyz:CL`.
- **Spot** — canonical form `BASE/QUOTE:ASSET_IDX`, e.g. `UBTC/USDC:142`. Full ID:
  `hyperliquid:spot:UBTC/USDC:142`. The `ASSET_IDX` is Hyperliquid's `spotMeta.universe[].index`;
  `market()` cross-checks that the `BASE/QUOTE` names match that index and raises on
  mismatch. `Exchange.markets()` returns fully-formed `BASE/QUOTE:IDX` strings you can pass
  straight back in.

## Settings

`place_order`, the cancels, `replace_order(s)`, `index`, `depth` and `depth_stream` accept
`settings={'hyperliquid': {...}}`, typed by the `Settings` TypedDict (`core/settings.py`).
All keys are optional:

| Key | Type | Applies to | Meaning |
| --- | --- | --- | --- |
| `reduce_only` | `bool` | `place_order` | Place as reduce-only. |
| `limit_tif` | `TimeInForce` | `place_order` | Time-in-force for limit orders. |
| `index_price` | `'oracle' \| 'mark'` | `index` (perp) | Which price `index()` returns; defaults to `'oracle'`. |
| `depth_source` | `'l2' \| 'fast' \| 'bbo'` | `depth_stream`, `depth` | Which order-book feed to read. Unset, `depth_stream(levels=1)` reads `'bbo'` and everything else `'l2'`. |
| `fast_cancel` | `bool` | `cancel_order(s)`, `cancel_open_orders`, `replace_order(s)` | Send cancels with Hyperliquid's fast-cancel flag (`f: true`); defaults to `False`, which omits the flag. Do not use it on trigger orders: Hyperliquid refuses a fast cancel naming one, and the refusal is raised as `ApiError` (the order still rests), never resent without the flag; `cancel_open_orders` fast-cancels every open order, trigger orders included. `POST_ONLY` replacements go through `batchModify`, which has no cancel. |

`index_price='mark'` returns the market's mark price, falling back to the oracle price when
mark is unavailable; the default `'oracle'` always returns the oracle price.

### Depth sources

`depth_source` picks one of three Hyperliquid WebSocket feeds for `depth_stream`, on spot,
default-DEX and builder-DEX perp markets alike:

| `depth_source` | Feed | Levels per side | Typical cadence |
| --- | --- | --- | --- |
| `'l2'` (default, except at `levels=1`) | `l2Book` | 20 | on subscribe, then ~18 s |
| `'fast'` | `l2Book` with `fast=True` | 5 | ~0.5 s |
| `'bbo'` (default at `levels=1`) | `bbo` | 1 (best bid/ask with sizes) | on change: ~100–150 ms on liquid markets |

```python
async with sdk.depth_stream('hl::ETH', settings={'hyperliquid': {'depth_source': 'bbo'}}) as books:
  async for book in books:
    print(book.time, book.best_bid.price, book.best_ask.price)
```

- These are different feeds, not one feed at different speeds, and they won't agree
  tick-for-tick: `'bbo'` usually leads the best level of `'l2'` by up to seconds. Every
  book carries the feed's own exchange time in `Book.time`.
- With no `depth_source`, `levels=1` reads `'bbo'`; set `'l2'` to read `l2Book` there
  too. Other `levels` only trim what the feed delivers (`levels=3` on `'fast'` gives 3
  levels; on `'bbo'` it still gives 1).
- `'bbo'` sends nothing on subscribe: the first book arrives with the next change of the
  best bid or ask, which on a quiet market can take minutes, and `time` stays at the last
  change. `'l2'` sends a book at once and repeats it.
- On `'bbo'` a side Hyperliquid reports as empty comes back as an empty `bids` or `asks`.
- All consumers of one coin and source share a single upstream subscription. Hyperliquid
  tags `'l2'` and `'fast'` pushes identically, so `'fast'` subscriptions are held on a
  second WebSocket connection, opened on first use and closed with the SDK.
- REST `depth` has no faster endpoint. Every source reads the same `l2Book` snapshot
  (20 levels), trimmed to 5 levels for `'fast'` and 1 for `'bbo'`, and to `levels` when
  lower. The setting changes the shape, not the freshness.

## Venue-specific semantics

- Spot and perp markets are separate objects (`SpotMarket` / `PerpMarket`) with their own
  rules and account reads. Only `PerpMarket` exposes funding, `index()` and margin reads;
  only `SpotMarket` exposes `balances()`.
- `candles` raises `NotImplementedError` on both, and `CANDLE_INTERVALS` is empty:
  `info.candle_snapshot` answers at most 5000 candles per call and the typed client
  declares no paged walk for it yet, so the series cannot be swept through the client.
- Perp `available_notional`/leverage and spot balances are computed against
  Hyperliquid-native metadata (asset/collateral tokens, user fees), cached venue-wide and
  refreshed lazily.
- **`leverage`** (perp) is the account's per-asset setting from the `activeAssetData`
  info request (`leverage.value`), capped at the asset's `maxLeverage`; with no usable
  setting it falls back to `maxLeverage`. Hyperliquid reports its default setting for an
  asset the account never configured, so the fallback is defensive. Cross and isolated
  settings mean the same multiple. HIP-3 (builder-dex) markets query their `dex:`-prefixed
  coin. Reads with a `ttl` share one answer per coin; `maxLeverage` comes from the
  cached dex universe, which `rules(refetch=True)` reloads.
- **`available_notional`** (perp) is the collateral token's free spot balance
  (`total - hold`, the same figure as the cross bucket's `free_collateral`) times
  `leverage()`. It overrides the SDK default (`collateral().free_collateral × leverage()`)
  because an isolated position is opened from that account pool, not from its own
  bucket, and because it needs far fewer requests than the mode-aware collateral.
  Like the old figure, it does not check the account abstraction mode.
- **`remaining_position_limit`** (perp) is nothing either way while the coin is listed by
  `perpsAtOpenInterestCap` (reduce-only for everyone), else the margin table's bound at
  the position's leverage less the position held in each direction, `None` when no tier
  binds (ADR 0062). Every coin of a dex reads one `clearinghouseState` and one
  `perpsAtOpenInterestCap` answer, shared for `ttl` (30 s by default); a flat coin is
  bounded at its `maxLeverage`, the tightest bound any setting has, rather than reading
  its setting (`activeAssetData`) one coin per request, so it may read less room than
  the venue allows at a lower setting, never more (ADR 0069). Order errors at the open-interest cap raise `OpenInterestCapped`;
  the margin tier limit (`PerpMaxPosition`) raises `PositionLimitExceeded`.
- **Spot `balances`** are the base and quote tokens' `total` and `total - hold` from one
  `spot_clearinghouse_state` read. Spot rules name the pair by token index (`base='197'`,
  `quote='0'` for UBTC/USDC), Hyperliquid's asset IDs.
- **Collateral IDs** use token indices: `<account>:spot:<index>`. Accounts are unified, so
  every perpetual's `collateral_id()` is its dex collateral token's spot ID
  (`perp_meta[dex]['collateralToken']`, `<account>:spot:0` for USDC): perpetuals and the
  spot pairs quoted in USDC share one ID, and one balance (ADR 0051). Isolated positions
  return the same ID, since their margin comes from that balance. It is read from cached
  metadata, without a request. `sdk.collateral('<account>:spot:<index>')` reads the
  token's `total` and `total - hold`; token names are not asset IDs and raise
  `ValueError`.
- **`perp_collateral`** at the exchange level returns the account **cross** pool in **unified
  account** mode. The implementation asserts `user_abstraction == "unifiedAccount"` and raises
  on other modes. In unified mode, the real equity backing perps is the **spot collateral token
  balance** (determined by `perp_meta['collateralToken']`, USDC for the default DEX), not
  `crossMarginSummary.accountValue` (which only reflects USDC deposited into the perps engine).
  The cross positions of every dex with that token share the balance, so it reads one
  `clearinghouseState` per such dex (weight 2 each; shared for `ttl`).
  Fields: `equity` is the token's spot `total` less the `marginUsed` of isolated positions,
  which backs only them; `free_collateral=total-hold`
  for the collateral token (what backs positions and open orders is held, so this matches
  Hyperliquid's "available to trade"; `tokenToAvailableAfterMaintenance` only nets out
  maintenance margin and overstates it), `initial_margin=equity-free_collateral` (the hold
  without isolated margin), `maintenance_margin` = Σ`crossMaintenanceMarginUsed` and
  `leverage` = Σ`totalNtlPos/equity` over those dexes, `margin_mode='cross'`. So
  `maintenance_ratio` is Hyperliquid's
  [unified account ratio](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/account-abstraction-modes)
  for the token. `Market.perp_collateral()` is **mode-aware**: it finds the asset in
  `assetPositions` and branches on the position's leverage type — a cross position reports the
  same cross pool, while an **isolated** position gets its own bucket from that position's
  `marginUsed` (`equity`, PnL included), `positionValue / leverage` (`initial_margin`), and
  `margin_mode='isolated'`. HL gives no isolated maintenance figure directly, so it is
  approximated as `positionValue / (2 · maxLeverage)` (half the initial-margin fraction at max
  leverage).
- **`perp_position().liquidation_price`** is the position's `liquidationPx` in its dex's
  `clearinghouseState` (HIP-3 dexes included), `None` where the venue writes `null`: on
  mainnet (2026-11-19) cross longs the account's collateral covered read `null`, while
  cross shorts and isolated positions carried a price (ADR 0068).
- **`collateral`** (spot) returns the quote-token balance (`equity=total`,
  `free_collateral=total-hold`).
- **`fees`** and **`rules().fees`** apply Hyperliquid's published fee formula: the
  account's `userFees` rates (tier and staking included) with the active referral
  discount, or the standard schedule for `rules()`. Perpetuals add the asset's HIP-3
  `deployerFeeScale` (`×(1+s)` below 1, `×2s` from 1) and growth mode (`×0.1`); maker
  rebates get neither the HIP-3 scale nor the referral discount. Spot pairs between two
  spot quote tokens (e.g. USDT0/USDC) get the 80% stable-pair discount. Supported:
  USDC-collateral perpetuals, HIP-3 included, and USDC- or USDE-quoted spot. Other
  collateral or quote tokens (USDH, USDT0, ...) raise `NotImplementedError`, and their
  `rules().fees` is `None`: their aligned-quote-token adjustment cannot be read from the
  API.
- **Fee asset.** Perpetual `rules().fee_asset` is the collateral token index (`'0'`, USDC).
  Spot `rules().fee_asset` is `None` because the token depends on the fill: charges are paid
  in the token received (base on buys, quote on sells) and maker rebates are credited in
  the token given. `Trade.fee.asset` names each fill's token.
- **Funding** settles hourly on the default and HIP-3 dexes, in the dex's collateral token.
  A non-USDC-collateral dex would settle in that token; every such dex is currently
  delisted.
- **`place_order`** raises `OrderRejected` when the action is refused as a whole
  (`status: "err"`) or the order's own status is an `error`, e.g. an IOC (`MARKET`) that
  "could not immediately match against any resting orders". A non-200 HTTP response
  stays a plain `ApiError` (or `RateLimited` for 429): the order may have been placed.
- **`OrderResponse.filled_qty`** is the `filled` status's `totalSz`, so it is final for
  `MARKET` and IOC orders. A `resting` answer carries no fill size, and a GTC order that
  partly crosses on arrival also answers `resting`, so `filled_qty` is `None` there; read
  fills to learn what it took.
- **`place_order(..., confirm=...)`** returns at once on a `filled` status, the usual
  answer for `MARKET` and IOC orders, with no further request. A `resting` order is
  confirmed by polling `orderStatus` (`query_order`). An IOC that matched nothing still
  raises `OrderRejected`.
- **`volume_quota(ttl=...)`**, on every exchange, reads the address's `userRateLimit`:
  `remaining` is `nRequestsCap + nRequestsSurplus - nRequestsUsed` (at least zero),
  `cap`, `used` and `volume` (`cumVlm`, USD) as reported. Answers younger than `ttl` are
  shared between the account's exchanges.
- Builder-DEX perps use a DEX-scoped asset-id formula (`100000 + dex_idx*10000 + asset_idx`);
  default-DEX perps use the plain asset index. This only matters internally — you address
  markets by name.

## Example

```python
from tribulnation.sdk import MarketSDK, accounts

sdk = MarketSDK({'hl': accounts.Hyperliquid()})

# default-DEX perp
await sdk.index('hl::BTC')

# spot
book = await sdk.depth('hl:spot:UBTC/USDC:142')

await sdk.place_order(
  'hl::ETH',
  {
    'type': 'LIMIT',
    'qty': 0.01,
    'price': 1000,
  },
  settings={'hyperliquid': {'limit_tif': 'Alo', 'reduce_only': False}},
)
```

<!-- next -->

---

← [dYdX Market](dydx.md) · **Next:** [MEXC Market](mexc.md) →

<!-- /next -->
