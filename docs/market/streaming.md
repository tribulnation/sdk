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

# Streaming

`depth_stream()` and `trades_stream()` are async context managers that yield an async
iterable. Enter one, iterate it, and leave the block to unsubscribe:

```python
async with sdk.depth_stream('mexc_account1:spot:BTCUSDT') as books:
  async for book in books:
    print(book.best_bid, book.best_ask)
```

```
(Decimal('60123.40'), Decimal('60124.00'))
(Decimal('60123.50'), Decimal('60124.00'))
(Decimal('60122.90'), Decimal('60123.60'))
```

Venues that stream incremental diffs fold them into the book with `Book.update`, which
also uncrosses it: a level a diff sets removes the existing levels on the other side that
it crosses (see [Types](types.md#market-data)).

`trades_stream()` works the same way and yields your own fills, which is how you follow an
order from [Your First Order](first-order.md) without polling `query_order`:

```python
async with sdk.trades_stream('mexc_account1:spot:BTCUSDT') as my_trades:
  async for trade in my_trades:
    print(trade.qty, '@', trade.price, 'maker' if trade.maker else 'taker')
```

## Which venues stream

Almost every venue with a Market implementation streams both, natively over the venue's own
websocket. There's no polling fallback anywhere in the SDK: a venue that didn't stream
would raise instead.

<!-- streams -->
| Venue | `depth_stream` | `trades_stream` |
| --- | --- | --- |
| dYdX | ✅ | ✅ |
| Hyperliquid | ✅ | ✅ |
| MEXC | ✅ | ✅ |
| Binance | ✅ | ✅ |
| Bitget | ✅ | ✅ |
| Bit2Me | ✅ | ✅ |
| Coinbase | ✅ | ✅ |
| Kraken | ✅ | ✅ |
| Bybit | ✅ | ✅ |
| KuCoin | ✅ | ✅ |
| Deribit | ✅ | — |
| Aster | ✅ | ✅ |
| Lighter | ✅ | ✅ |
| margin.trade | ✅ | ✅ |
| GRVT | ✅ | ✅ |
| Extended | ✅ | ✅ |
| Nado | ✅ | ✅ |
| RISEx | ✅ | ✅ |
| edgeX | ✅ | ✅ |
| Pacifica | ✅ | ✅ |
| Backpack | ✅ | ✅ |
| EVEDEX | ✅ | ✅ |
| OKX | ✅ | ✅ |
| BingX | ✅ | ✅ |
| gTrade | ✅ | ✅ |
| Bitstamp | ✅ | — |
| Gate | ✅ | ✅ |
| GMX | ✅ | ✅ |
| Ondo Perps | ✅ | ✅ |
| Phoenix | ✅ | ✅ |
<!-- /streams -->

Per-venue caveats are on the
[support matrix](https://tribulnation.com/sdk/docs/support). Coinbase's `trades_stream`,
for one, reports order-level cumulative quantities rather than itemized fills, so
`trades_history` is the reliable source there for per-fill maker/taker and fee.

## Choosing a venue's depth feed

Some venues publish more than one order-book feed. `depth` and `depth_stream` take the
same venue-keyed `settings` as orders, so one dict can cover every venue you stream; each
venue reads only its own key and ignores the rest:

```python
settings = {'hyperliquid': {'depth_source': 'fast'}}
async with sdk.depth_stream(market_id, settings=settings) as books:
  ...
```

Different feeds are different streams and need not agree tick-for-tick. An explicit
`depth_source` always wins. The options are documented per venue:
[Hyperliquid](implementations/hyperliquid.md#depth-sources),
[Aster](implementations/aster.md#depth-sources) and
[Lighter](implementations/lighter.md#depth-sources).

### The best bid and offer only

`depth_stream(levels=1)` reads the venue's fastest feed of the best bid and offer, with
their sizes, unless `settings` choose a feed. It usually pushes on every change, ahead of the
venue's depth feed:

| Venue | Feed at `levels=1` |
| --- | --- |
| Binance spot and USD-M | `bookTicker` |
| Bybit spot and linear | `orderbook.1` |
| Aster | `bookTicker`, its `'bbo'` source |
| Hyperliquid | `bbo`, its `'bbo'` source |
| Lighter | `ticker`, its `'bbo'` source |
| BingX perpetuals, except `BTC-USDT` and `ETH-USDT` | `bookTicker` |
| Deribit | `quote` |
| Extended | `orderbooks` at `depth=1` |
| Gate | `book_ticker` |
| GRVT | `mini.d`, the raw mini ticker |
| Kraken spot | `ticker`, triggered by the best bid and offer |
| KuCoin | `level1` for spot, `tickerV2` for futures |
| MEXC spot | `bookTicker.batch` |
| Nado | `best_bid_offer` |
| OKX | `bbo-tbt` |
| Ondo Perps | `topOfBooksPerps` |
| Pacifica | `bbo` |

Every other venue serves its depth feed, trimmed to one level.

Bybit, Deribit, GRVT, Kraken, Lighter, OKX and Ondo send the current quote on subscribe. On
the others the first book waits for the next change of the best bid or offer. On a quiet
market that can take minutes: read `depth(levels=1)` first if you need a quote at once.

**Far from Binance, `levels=1` can fall behind.** On busy USD-M markets `bookTicker` sends
hundreds of messages a second, and over a long round trip (300 ms and more) BTCUSDT books
arrived 5 to 15 seconds late, getting later with time. Compare `Book.time` with your clock, and
read `levels=2` if it lags: that is partial depth, ten messages a second.

Any other `levels` trims the depth feed. It is an upper bound: a venue serves at most
`levels` per side, and fewer when it publishes fewer, so a `levels` above a venue's maximum
is served at that maximum rather than refused.

## Choosing a venue's fill source

`trades_stream` takes the same venue-keyed `settings`, to pick where a venue reads your
fills from:

```python
settings = {'dydx': {'trades_source': 'fastest'}}
async with sdk.trades_stream(market_id, settings=settings) as my_trades:
  ...
```

Venues without a choice ignore it. dYdX can read fills from your own full node or a
local fill daemon ahead of the indexer, or race them all (and an account can set its
default with `fill_source`): see [dYdX](implementations/dydx.md#fill-sources).

## Estimating what a size costs now

A venue's fast feeds are shallow and its deep ones slow. `market.estimated_depth_stream()`
combines them, and yields a [`Depth`](types.md#market-data): an estimate, not a book the
venue published.

```python
market = await sdk.market('aster:perp:BTCUSDT')
async with market.estimated_depth_stream() as depths:
  async for depth in depths:
    price = depth.buy_price(qty=Decimal('0.5'))  # average, no fees; None if not held in full
    if price is not None and depth.age < 2:
      print(price)
```

The best levels are the freshest feed's. Older, deeper feeds only add what lies beyond them,
shifted to the freshest best price. It takes no parameters: the venue declares its feeds.

| Venue | Feeds combined | `age` on a healthy but quiet market | Longest seen in one minute |
| --- | --- | --- | --- |
| Hyperliquid | `'bbo'`, `'fast'` | stays low: `'fast'` repeats every ~0.5 s | 1.2 s |
| Aster perpetuals | `'bbo'`, `'fast'`, `'depth'` | stays low: `'fast'` and `'depth'` repeat unchanged books | 1.4 s |
| Aster spot | `'bbo'`, `'fast'`, `'depth'` | **grows**: every feed pushes only on change | 44 s |
| Lighter | `'bbo'`, `'order_book'` | **grows**: both feeds push only on change | 73 s |
| Binance USD-M | `bookTicker`, 20 levels | **grows**: both feeds push only on change | 16 s |
| Binance spot | `bookTicker`, 20 levels | **grows**: both feeds push only on change | 28 s |
| Bybit | 1 level, 50 levels | **grows**: the 50 levels push only on change | 59 s |
| Others | the default feed | depends on that feed | not measured |

- **A high `age` does not always mean stale data.** `age` is the seconds since the oldest
  message that gave the estimate a level. Where no feed repeats an unchanged book, a quiet
  market and a stalled feed look the same, and `age` has no upper limit. The figures are from
  some of each venue's quietest markets, in one run on 2026-12-30; Lighter's first book was
  already old when it arrived. Choose your limit per venue.
- **The first estimate waits for the first push of any feed.** Aster's and Binance's feeds may
  send nothing on subscribe: 5 of Aster's 6 quietest spot pairs gave no estimate in that
  minute, and one Binance contract took 48 s.
- **Books without an exchange time** (`Book.time` is `None`) are dated by their arrival, so
  `age` leaves out the network delay: Bybit, Binance spot, dYdX, Kraken spot, MEXC and Bitget,
  among others. If one of several feeds sends none, all are ordered by arrival, and a feed
  that lags can replace a newer one: always on Bybit and Binance spot, and on Aster spot when
  a `bookTicker` push omits its time.
- **On Binance, one connection takes each feed once.** A `depth_stream` and an
  `estimated_depth_stream` of the same market, or two of either, need separate SDK objects:
  the second raises `RuntimeError` when both read the same feed. Through a gateway they share
  its connection whatever you do, and the error arrives as a plain `Exception`.
- **The first estimates can be shallow**, until every feed has pushed.
- **Hyperliquid holds 5 levels per side**, so larger sizes often have no price.
- **Quantities can be late**: a level may still include an order just cancelled or filled,
  yours included.
- **gTrade, GMX and Extended's RFQ markets raise `NotImplementedError`**: their depth is
  indicative, and an estimate would look executable.
- If a feed ends or fails, so does the stream. A new one starts empty.

Through a [gateway](../gateway.md), the gateway combines the feeds and sends the estimates.
`age` compares the venue's clock (or the gateway's, for a feed without times) with yours, so
keep your clock synchronized.

## When your consumer falls behind

A venue opens one shared upstream subscription and fans it out to every subscriber through a
*bounded per-subscriber queue*. Two arguments control yours:

- `queue_size`: how many items to buffer for *this* subscriber.
- `overflow`: what happens when that buffer is full.
  - `'latest'`: keep only the newest item. A slow consumer silently skips stale ones.
  - `'fail'`: fail the subscriber with a `NetworkError`, so you can reconnect instead of
    losing data without noticing.

The defaults follow from what each stream is for:

| Stream | `queue_size` | `overflow` | Rationale |
| --- | --- | --- | --- |
| `depth_stream` | `1` | `'latest'` | You only care about the freshest book. |
| `trades_stream` | `1000` | `'fail'` | Don't drop your own fills silently. |

To capture *every* book, say if you're recording full depth history, ask for both:

```python
async with sdk.depth_stream(market_id, queue_size=10_000, overflow='fail') as books:
  ...
```

<!-- next -->

---

← [Collateral & Risk](collateral.md) · **Next:** [Client Order IDs](client-order-ids.md) →

<!-- /next -->
