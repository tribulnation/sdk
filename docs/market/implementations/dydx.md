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

# dYdX Market

`tickers()` returns native `quote_volume_24h`; `base_volume_24h` remains `None` because the indexer reports quote turnover.

> Perpetuals only. `tribulnation-dydx`, venue name `dydx`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is dYdX-specific.

## Account

`venue` selects the network: `dydx` is mainnet, `dydx_testnet` is testnet. An `accounts.Dydx(public=True)` account is read-only.

**Either `address` or `mnemonic` must resolve to a value.** The address is required for all
indexer reads (subaccount, positions, orders, collateral). The mnemonic is only needed for
signing (placing/canceling orders). When both are provided, `address` is used directly;
when only `mnemonic` is given, the address is derived from it at construction time.
`parent_subaccount` picks the parent subaccount (see below).

`full_node_grpc` and `full_node_rpc` (both optional, `None` by default, `$ENV_VAR` allowed)
point at a full node you run: its plaintext gRPC streaming endpoint (`host:port`, e.g.
`'20.222.23.181:9090'`) and its CometBFT RPC URL (e.g. `'http://20.222.23.181:26657'`).
They are only read by the [node fill sources](#fill-sources), which need both.

`fill_socket` (optional, `$ENV_VAR` allowed) is the unix socket of a fill daemon on the
same host (e.g. `'/run/dydx-fills.sock'`), read by the socket fill sources. `fill_source` (`'indexer' | 'node' | 'socket' | 'fastest'`, optional) is the
account's default `trades_source`; unset keeps `'indexer'`, and a per-call
`trades_source` overrides it. Both are only passed to the dYdX package when set.

`indexer_rest_url` and `indexer_ws_url` (optional, `$ENV_VAR` allowed) override the
indexer's HTTP and WebSocket URLs. `validator_grpc` (plaintext `host:port`) and
`validator_rpc` (CometBFT RPC URL), set together, replace the default chain provider for
chain queries and order broadcasts. Unset, all four follow `venue`.

## Exchange & ID conventions

- The only exchange is `perp` (`exchange_id == 'perp'`); any other exchange ID raises.
- Market IDs are dYdX tickers: `<BASE>-USD`, e.g. `BTC-USD`, `ETH-USD`. A market the venue
  does not list raises `ValueError`, like the SDK's other invalid-input refusals.
- Full SDK ID: `dydx:perp:BTC-USD` (or `<your-account-key>:perp:BTC-USD`).

### Subaccounts — the exchange qualifier

A dYdX subaccount is a margin/liquidation bucket, so it lives on the **exchange**, not on the
market ID. The exchange qualifier selects it:

| `exchange_id` | Selects |
| --- | --- |
| `perp` | the account's **parent** subaccount (`parent_subaccount`, the default cross pool). |
| `perp.<N>` | subaccount `<N>`, validated `N % 128 == parent_subaccount`. |

So `dydx:perp:BTC-USD` addresses the parent/cross pool and `dydx:perp.256:XAUT-USD` addresses
child subaccount `256` (isolated). Child subaccounts of parent `p` are `p, 128+p, 256+p, …`;
any `N` failing `N % 128 == p` raises. Markets **inherit** the subaccount from their exchange,
so trading and position methods (`place_order`, `open_orders`, `query_order`, `perp_position`,
`available_notional`, `perp_collateral`) keys off the same bucket by construction.

> **Migration:** the old `<BASE>-USD:<N>` market-ID suffix (`parse_market_id`) has been
> **retired** in both `exchange.py` and `venue.py`. It was only half-wired — `place_order`/
> `cancel_order`/`available_notional` honored it while `open_orders`/`query_order`/
> `perp_position` ignored it and read the parent subaccount — and grep confirmed no callers
> used it. Move any `dydx:perp:BTC-USD:<N>` usage to `dydx:perp.<N>:BTC-USD`. The `.`-qualifier
> lives inside the exchange segment, so it does not disturb the top-level
> `<account>:<exchange>:<market>` colon split.

### Historical trades and funding

`trades_history` and `funding_payments` include **all subaccounts of the configured
address**, including isolated child accounts. This applies to both selected-market
and exchange-wide history, regardless of which `perp` or `perp.<N>` object is used.
Exchange-wide records carry `market_id`, the native instrument ticker (for example,
`BTC-USD`). Positions and collateral continue to use the selected margin bucket.

## Settings

`place_order` / `cancel_order` and `trades_stream` accept `settings={'dydx': {...}}`, typed
by the dYdX `Settings` TypedDict (`market/impl/mixin.py`). All keys are optional:

| Key | Type | Default | Meaning |
| --- | --- | --- | --- |
| `flags` | `'SHORT_TERM' \| 'LONG_TERM' \| 'CONDITIONAL'` | `'SHORT_TERM'` for `MARKET`, else `'LONG_TERM'` | dYdX order flags. A `MARKET` order takes only `'SHORT_TERM'`. |
| `tif` | `TimeInForce` | `'IMMEDIATE_OR_CANCEL'` for `MARKET`, `'POST_ONLY'` for `POST_ONLY`, else `'GOOD_TIL_TIME'` | Time-in-force. A `MARKET` order takes only `'IMMEDIATE_OR_CANCEL'` (the protocol has deprecated `'FILL_OR_KILL'`). |
| `short_term_gtb` | `int` | — | GTB delta for short-term orders: good-til-block = `latest_block + short_term_gtb`. Only applied to `SHORT_TERM` orders. |
| `long_term_gtbt` | `int` | — | GTBT delta (seconds) for stateful orders: good-til-block-time = `latest_block_time + long_term_gtbt`. Only applied to `LONG_TERM`/`CONDITIONAL` orders. |
| `good_til_block` | `int` | — | Absolute good-til-block for `SHORT_TERM` orders, sent as is; see [Order expiry](#order-expiry). |
| `good_til_block_time` | timezone-aware `datetime` | — | Absolute good-til-block-time for `LONG_TERM`/`CONDITIONAL` orders, sent as is (whole seconds); see [Order expiry](#order-expiry). |
| `reduce_only` | `bool` | `False` | Place as reduce-only. |
| `tickers_fetch_depth` | `bool` | `True` | Whether bulk tickers fetch order books for best bid and ask. |
| `tickers_depth_concurrent` | `int` | `20` | Maximum concurrent order-book requests used to enrich bulk tickers. |
| `trades_source` | `'indexer' \| 'node' \| 'socket' \| 'fastest'` | the account's `fill_source`, else `'indexer'` | Where `trades_stream` reads fills from; see [Fill sources](#fill-sources). |

Unknown keys are rejected. A `MARKET` order given a `tif` or `flags` that could rest
raises `ValueError` before anything is sent (see [Order types](#order-types)).

## Order types

- **`MARKET`** is a short-term immediate-or-cancel limit order at the order's price, so
  the price bounds every fill and the protocol cancels any remainder: it never rests. The
  price is rounded to the tick so it never fills worse: down for buys, up for sells.
- **`LIMIT`** is a long-term good-til-time order, and **`POST_ONLY`** a long-term
  post-only one; `flags` and `tif` change both.

## Order expiry

Every dYdX order carries an expiry: a block height (good-til-block) for short-term
orders, a block time (good-til-block-time) for long-term and conditional ones. The chain
accepts a short-term good-til-block from the next block up to its short-term window
(20 blocks) past the current height.

1. **No expiry setting**: the dYdX client reads the latest block and uses the widest
   window: `height + 20` for short-term orders, `time + 95 days` for stateful ones.
2. **Delta** (`short_term_gtb`, `long_term_gtbt`): the SDK reads the latest block and adds
   the delta to its height or time.
3. **Absolute** (`good_til_block`, `good_til_block_time`): the value is sent as is, and
   neither the SDK nor the client reads the chain tip. A caller already tracking the
   height (for example from the indexer's `v4_block_height` stream) saves a request per
   order and controls the expiry exactly. The chain validates the window: a height
   already past, or too far ahead, is refused.

An absolute setting and its delta counterpart are exclusive, and an absolute setting on
the wrong order kind (`good_til_block` on a stateful order, `good_til_block_time` on a
short-term one) raises `ValueError` before anything is sent. Cancellations always read
the latest block, so a cancel's good-til-block covers any short-term order still live.

## Fill sources

`trades_stream` covers the parent subaccount and all its children. `trades_source` (or,
when the call doesn't set it, the account's `fill_source`) picks where it reads your
fills from:

| `trades_source` | Source | Notes |
| --- | --- | --- |
| `'indexer'` (default) | The indexer's `v4_parent_subaccounts` WebSocket channel | Indexer fill ids, block `time`. A dropped indexer connection ends the stream with `NetworkError`. |
| `'node'` | Your full node only | About 0.4 s ahead of the indexer. No fallback. `time` is `None`. |
| `'socket'` | A local fill daemon only | No fallback. `time` is `None`. |
| `'fastest'` | The indexer plus every configured node or socket, raced | Each fill once, from whichever source delivers it first; the indexer is the floor, but it may reconnect for up to `indexer_reconnect_window` seconds (default 3). |

`'node'` and `'fastest'` need both `full_node_grpc` and `full_node_rpc` on the account;
without them, entering the stream raises `ValueError`. The node must run with
`--grpc-streaming-enabled`, and with the fix for
[v4-chain#3414](https://github.com/dydxprotocol/v4-chain/issues/3414): the SDK sets
`filter_orders_by_subaccount_id`, which crashes an unpatched v9.7.1 node on a liquidation.

How indexer fills are read:

- Every indexer channel of a client (your parent subaccount's, and each book of
  `depth_stream`) shares one WebSocket, which the indexer drops now and then, usually
  for about 1.5 s. A dropped channel is reopened with backoff (0.5 s, doubling to 8 s)
  while any stream still follows it; a channel down for 60 s gives up with
  `NetworkError`.
- An `'indexer'` trades stream ends with `NetworkError` as the connection drops, so a
  strategy reading it stops rather than trade on without its fills. The fills of the
  gap are not read; a stream opened again starts from its new subscription.
- A `'fastest'` trades stream races on through a drop (see below). After the
  reconnection the fills between the last block the channel reached and the new
  subscription's block are read from REST (`/v4/fills/parentSubaccountNumber`) and
  delivered before the live ones, with their order ids, so the drop skips no fill. Fills
  are remembered by id for 100 blocks, so none is delivered twice. A backfill that fails
  counts as a failed reconnection and is retried.
- A book stream rides through a drop: it restarts from the new subscription's snapshot,
  delivered at once, and only a book down for 60 s ends it.

How node fills are read:

- One `StreamOrderbookUpdates` subscription per client, shared by every market: all CLOB
  pairs listed when it connects, the parent subaccount and its children. Connecting costs
  one snapshot of every book (a few MB); after that only your own updates flow. A market
  listed after it connected is covered from the next reconnection.
- Finalized updates only (`exec_mode == 7`). Optimistic updates (below 7) and post-commit
  replays (102) can be reverted or name a different maker, and are ignored.
- Fills of your orders (as maker or taker, including as maker against a liquidation) and
  fills liquidating your subaccount come from the stream, priced at the maker order.
  Deleveraging fills carry no price or side in the stream; they come from the block's
  CometBFT `match` event (`block_results` on `full_node_rpc`), read as soon as the fill
  arrives.
- `time` is `None`: the stream carries block heights, not block times, and waiting for
  the block time would delay the fill. `details['height']` is the fill's block height;
  resolve its time later if you need it (the block header, or the matching indexer fill's
  `createdAt`, which is the same block time), or reconcile with `trades_history`, whose
  fills carry it.
- `id` is synthetic, `<height>:<subject>:<n>`: the subject is the SDK order id for your
  orders, `<subaccount>:<kind>:<perpetual id>` for liquidated, deleveraged and offsetting
  fills, and `n` counts that subject's fills in the block. It differs from the indexer's id.
- `order_id` is the SDK (protocol) order id, `None` when you were liquidated or
  deleveraged; `fee` is `None`; `details` is
  `{'source': 'node', 'height', 'exec_mode', 'kind', 'subaccount'}`.
- The node feed reconnects with backoff. With `'node'`, fills finalized while the node is
  unreachable are missed: reconcile with `trades_history`.
- Before every connection, the first and each reconnection, the feed reads the node's
  CometBFT `/status`. If the node is catching up, or its latest block is more than 10 s
  old, the stream fails with `NetworkError` (with `'fastest'`, the node is dropped instead) rather than connecting:
  a node replaying old blocks streams them as finalized updates, so their fills would
  read as new. Use `'indexer'` until the node is synced. A node that falls behind while
  connected is not detected.

How socket fills are read:

- The fill daemon (one per host, shared by every process, not part of the SDK)
  publishes every fill of every block on its unix socket, as a WebSocket with
  subprotocol `tribulnation-dydx-fills.v1`.
- Whether fills arrive when their block commits or earlier, at proposal time, is the
  daemon's setting, not the SDK's. `details['level']` says which (`'committed'` or
  `'proposed'`). When a proposed fill's proposal does not commit, the stream emits a
  reversing trade: the same trade with opposite `qty`, `id` suffixed `:revert` and
  `details['revert'] = True`.
- Fills are built like node fills: the same synthetic `id`, `order_id`, maker price,
  `time=None` and `fee=None`; `details` is
  `{'source': 'socket', 'height', 'round', 'level', 'kind', 'subaccount'}`. A fill whose
  stateful maker order the daemon could not price is skipped with a warning (with
  `'fastest'` another source delivers it).
- One connection per client, reconnecting with backoff forever. Each connection
  resubscribes from the last complete block, and the daemon replays up to 300 blocks, so
  a short disconnection loses nothing; the daemon never replays old blocks as new ones.

With `'fastest'`, the indexer races every source the account configures: the node when
both `full_node_grpc` and `full_node_rpc` are set, the socket when `fill_socket` is set
(at least one is required; entering the stream raises `ValueError` otherwise). A fill is
identified on every source by its block height, order (the indexer's order id is derived
from the protocol order id) and size; orderless fills by height, subaccount, market, side
and size. Identical fills in one block are counted, not merged. The first copy wins and
the others are dropped; indexer trades carry their block `time` and
`details={'source': 'indexer', 'fill': <indexer fill>}`, node and socket trades
`time=None`. Keys are kept for 1000 blocks. The indexer is the floor: while its channel
reconnects the other sources race on and its backfilled fills are deduplicated like any
copy (and not counted as leads), but an indexer down for over
`indexer_reconnect_window` seconds (a dYdX setting; default 3, `0` for at once) ends the
stream with `NetworkError`, so a strategy stops rather than trade on unhealthy. A
node or socket source that fails or ends (a node behind the chain tip as it connects,
see above) is dropped with a warning and the others race on. Each later copy of a fill logs, at INFO on the `tribulnation.dydx` loggers,
which source was first and by how many milliseconds
(`dYdX fill <height>:<order>:<size>: socket first, indexer +180 ms`). The client keeps
the totals (fills each source delivered first, and per pair of sources the number of
fills and the p50/p90 lead over the last 1000) and logs them every 10 minutes
(`dYdX fill race: ...`) while any `'fastest'` stream is open. When several `'fastest'`
streams follow one market, only the oldest records and logs its fills, so each fill is
logged and counted once.

```python
async with sdk.trades_stream(
  'dydx-account1:perp:BTC-USD', settings={'dydx': {'trades_source': 'fastest'}}
) as my_trades:
  async for trade in my_trades:
    print(trade.details['source'], trade.qty, trade.price)
```

## Candles

`candles` serves every `CandleInterval` (`CANDLE_INTERVALS` is the full set) from the
indexer in its native newest-first pages without buffering the whole history. Both
timezone-aware bounds are required: `start <= candle.time < end`. The SDK does not
guarantee ordering. `volume` is `baseTokenVolume`, `quote_volume` is
`usdVolume`, and `trades` is reported.

## Venue-specific semantics

- **`leverage`** = `1 / IMF`, the larger of two initial-margin fractions: the market's,
  adjusted upward by open-interest caps per the dYdX margining docs, and the subaccount's
  own setting for the market (`set_leverage`), read from the chain (shared for `ttl`). The open
  interest and oracle price come from the cached market list shared with `rules()`;
  `refetch=True` reloads it.
- **`available_notional`** is the addressed subaccount's
  `perp_collateral().free_collateral` × `leverage()`, both at the current open interest.
- **`remaining_position_limit`** reads no limits and returns `None` both ways (the SDK default, ADR 0062): dYdX's `openInterestLowerCap`/`UpperCap`
  scale margin requirements rather than cap positions.
- **`collateral_id`** is the addressed subaccount's pool: `<account>:perp` for the parent,
  `<account>:perp.<N>` for child subaccount `N`. Orders are margined by that subaccount's
  own free collateral; nothing moves collateral between subaccounts on placement
  (ADR 0051).
- **`perp_collateral`** returns the addressed subaccount's bucket. `equity` comes
  straight from the indexer's `get_subaccount`. `initial_margin` is what the chain asks for:
  Σ`|notional|·IMF`, with the same IMF as `leverage`, and never less than the indexer's
  own figure, which takes every market at its base IMF.
  `free_collateral` = `equity - initial_margin`, and 0 below it. A call reads the
  subaccount, the market list and, from the chain, the leverage settings. With a `ttl` the
  markets of one subaccount share all three, `available_notional` and `leverage` included,
  and `perp_position` shares the parent's position list;
  `maintenance_margin` = Σ`|notional|·effective_mmf` and `leverage` = Σ`|notional|/equity`
  over the subaccount's open positions, priced at each market's `oraclePrice`. `margin_mode`
  is `'cross'` when the subaccount is `< 128` (parent) else `'isolated'` (child). dYdX
  exposes no per-market mode, so `Market.perp_collateral()` just delegates to its exchange.
  Maintenance margin is derived via `effective_mmf` — the base `maintenanceMarginFraction`
  scaled by the same open-interest factor as `effective_IMF`
  (`effective_imf · base_mmf / base_imf`), so it isn't understated at high OI.
- **`index`** returns the market's `oraclePrice`; it raises `ApiError` if unavailable.
- **`perp_position`** aggregates all open positions for the parent subaccount in that
  market into a single net size and average entry price.
- **`query_order`** reads the order from the indexer by its id (`GET /v4/orders/{id}`), so
  it can return filled/canceled states, not just open ones. The indexer keeps a
  short-term order only while a node holds it or once it filled: an unfilled short-term
  order that expired or was cancelled is not found (`None`).
- **`place_order(..., confirm=...)`** returns the definitive filled quantity, or
  `filled_qty=None` when `confirm` runs out first. It confirms a short-term order (every
  `MARKET` order) when the indexer
  reports it `FILLED`, or once the indexer has indexed a block past its
  `good_til_block`: its fill is then the order's `totalFilled`, or `0` when the indexer
  has no row. `BEST_EFFORT_CANCELED` is not final, as another node's block can still
  match the order. The default expiry is 20 blocks ahead, so confirm short-term IOCs
  with a short `short_term_gtb` (e.g. 3) or a longer `confirm`. Long-term and
  conditional orders are confirmed by polling `query_order`.
- **`cancel_orders`** splits by flag: short-term orders (`order_flags == 0`) go through a
  batch cancel, long-term orders are cancelled one by one.
- Order IDs returned by the SDK are base64-encoded dYdX protocol `OrderId`s.
- **`place_order`** never raises `OrderRejected` yet: a failed broadcast arrives without
  its CheckTx code, so a refusal cannot be told from a transaction already pending in the
  mempool. Treat every placement error as ambiguous and check `open_orders`/fills.
- **`OrderResponse.filled_qty`** is `None`: the broadcast answers before the order is
  matched in a block, so it carries no execution.

## Example: short-term IOC order

A `MARKET` order is already a short-term IOC; for a `LIMIT` order, the `settings` payload
maps directly onto dYdX order flags and expiry:

```python
import os
from tribulnation.sdk import MarketSDK, accounts

market = MarketSDK(
  {
    'dydx-account1': accounts.Dydx(),
  }
)

await market.place_order(
  'dydx-account1:perp:BTC-USD',
  {'price': 10, 'qty': 0.00001, 'type': 'LIMIT'},
  settings={
    'dydx': {
      'tif': 'IMMEDIATE_OR_CANCEL',
      'flags': 'SHORT_TERM',
      'short_term_gtb': 2,
    }
  },
)
```

<!-- next -->

---

← [Implementations](index.md) · **Next:** [Hyperliquid Market](hyperliquid.md) →

<!-- /next -->
