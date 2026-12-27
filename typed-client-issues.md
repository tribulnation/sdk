# Open typed-client issues

## typed-aster

### Request decimals reach the wire as their `str()`, in exponent form when round or tiny

`dump_request` round-trips every request through the validator's JSON dump, so a
`Decimal` reaches the transport already turned into its `str()`. `wire_value` writes a
`Decimal` positionally (`format(value, 'f')`, `core/transport/http.py:48`), but it only
ever sees the string. `Decimal('1.9E+2')` goes out as `quantity=1.9E%2B2`, and so does any
decimal below `1E-6`, even one built positionally (`Decimal('0.0000001')` is `1E-7`). The
venue rejects both.

`core/endpoint/wire.py:20`:

```python
  return json.loads(validator(cast(type, request_type)).dump(request))
```

- Kind: wrong-serialization (a valid `Decimal` the venue cannot parse)
- Observed: `{'code': -1102, 'msg': "Mandatory parameter 'quantity' was not sent, was empty/null, or malformed."}` for a step-rounded 190-unit `ENAUSDT` order
- Blocks: nothing listed today. `native_order` writes quantities and prices through `plain_decimal`, which is enough for every value of `1E-6` or more. A price below `1E-6` would still be rejected; the lowest Aster price is `0.0000095` (`1000SATSUSDT`), against a smallest tick of `1E-8`.

## typed-evedex

### `Instruments.instruments` returns the union of every `fields` shape

`exchange.market.instruments` sends a different record per `fields` (full records by
default, summaries for `short`, full records with funding, volume and open interest for
`metrics`), but declares one return type for all three, so a caller who asked for
`metrics` still gets the union and has to cast to reach `fundingRate` or `openInterest`.
The values validate as the right member (prod, 2026-11-19: `fields='metrics'` rows keep
every metric), so this is a typing gap, not a validation one.

`exchange/market/instruments.py:177`:

```python
Response = list[InstrumentInfo] | list[InstrumentSummary] | list[Instrument]
```

- Kind: wrong-type (declared wider than any one call returns)
- Observed: `fields=None` sends `InstrumentInfo` rows, `fields='metrics'` sends
  `Instrument` rows (70 of each on prod)
- Blocks: `pkg/src/tribulnation/evedex/core.py` (`load_instruments`) and
  `pkg/src/tribulnation/evedex/market/exchanges.py` (`metrics`): a `cast` bridging the
  union to the requested shape; `poc/market/perp.py` cells 1, 6 and 22
- Suggestion (unverified): `@overload` on `fields`

### Centrifugo `temporary` subscribe errors raise the final `ApiError`

`raise_error` maps every Centrifugo command error outside permission, token and
bad-request codes to `ApiError`, ignoring the error's `temporary` flag. On 2026-11-19
(probed read-only after the owner's 14:09 UTC run) prod answered every subscribe, public and private alike
(`futures-perp:orderBook-XRPUSD-0.1`, `futures-perp:heartbeat`,
`futures-perp:orderFills-83911`), with `{"code": 100, "message": "internal server
error", "temporary": true}`, after a successful `connect`. Centrifugo's `temporary`
means the client should retry; as an `ApiError` the SDK translates it to its final
`ApiError`, which no retry middleware treats as transient. Subscribes at 13:39 and
13:56 the same day succeeded.

`core/transport/ws.py:101`:

```python
  if code in (UNKNOWN_CHANNEL, BAD_REQUEST):
    raise BadRequest(context)
  raise ApiError(context)
```

- Kind: wrong-type (error classification: a transient failure raised as a final one)
- Observed: code `100`, `temporary: true`, on every channel, wallet session or none
- Blocks: `pkg/src/tribulnation/evedex/market/books.py` and `market/history.py`
  (`depth_stream` and `trades_stream` cannot be retried on it); the owner's 2026-11-19
  lifecycle run, whose `trades_stream` saw none of its 2 fills
- Suggestion (unverified): `NetworkError` when `temporary` is true

### `OrderFillUpdate` drops the fill's `matchId`

The `orderFills` channel sends each fill's `matchId`, the id the account's fill history
(`exchange.fills`, `AccountFill.matchId`) carries for the same execution, but
`OrderFillUpdate` does not declare it, so validation drops it. The stream's own id,
`executionId`, appears nowhere in the history, and the history's fill `id` (a UUID)
nowhere on the stream, so a stream fill cannot be matched to its history row.

`streams/account/fills.py:8`:

```python
class OrderFillUpdate(TypedDict):
  """One fill."""
```

- Kind: missing field (sent on every publication, undeclared)
- Observed: the client's own capture (`spec/endpoints/streams/account/fills/examples/01`)
  has `"matchId": "73229075469303826"` on the 12:16:30 XRPUSD buy, and
  `exchange.fills` lists that fill with the same `matchId` (prod, 2026-11-19)
- Blocks: `pkg/src/tribulnation/evedex/market/common.py` (`parse_stream_fill` uses
  `executionId`, `parse_fill` the history `id`: one fill, two SDK trade ids)
- Suggestion (unverified): declare `matchId: str`

## typed-hyperliquid

### `spotMetaAndAssetCtxs` contexts are documented as one per pair, in universe order

The module documents `SpotMeta.universe` as "in the same order as the asset contexts
that follow", and the response as "one asset context per entry of `universe`, in the
same order". The venue sends one context per spot index instead, delisted indices
included, while `universe` lists only the live pairs and skips the rest. On 2026-11-19
prod answered 353 pairs (indices 0 to 1191, the first gap at index 71) with 1192
contexts. Zipped by position, from the first gap on a pair reads another pair's context:
`UBTC/USDC` (`@142`) read `@140`'s 18.62 USDC of 24h volume instead of its own
38.6 million. Every context named its pair in `coin` (`ctxs[pair.index].coin ==
pair.name` held for 353 of 353), but `coin` is typed `NotRequired`.

`info/spot_meta_and_asset_ctxs.py` (typed-hyperliquid 2.6.0):

```python
  universe: list[SpotPair]
  """Every tradable spot pair, each combining a base and a quote token from `tokens`, in the same order as the asset contexts that follow."""
```

- Kind: wrong-doc (the documented alignment does not hold), and `SpotAssetCtx.coin` is
  `NotRequired` though every context carries it
- Observed: `len(universe) == 353`, `len(ctxs) == 1192`; `universe[71].index == 72`
- Blocks: nothing. `market/spot_exchange.py` (`spot_contexts`) joins by `coin`, and by
  the pair's index for a context without one
- Suggestion (unverified): document one context per spot index, joined by `coin` or
  `@{index}`, and declare `coin: str`

## typed-kucoin

### Futures account endpoints under `account` are rooted at the spot host

`KuCoin.account` is built on `default_client` (`api.kucoin.com`), but three of its
endpoints live on `api-futures.kucoin.com`: `futures_account` (`/api/v1/account-overview`),
`futures_ledgers` and `trade_fee.actual_fee_futures` (`/api/v1/trade-fees` on the
futures host; the spot host answers the same path with spot rates). Their own spec notes
say so (`spec/endpoints/account/futures_account/upstream.md`: "Reached via
`futures_client`").

`main.py`:

```python
  def account(self) -> Account:
    return Account(client=self.default_client)
```

- Kind: wrong-host routing
- Observed: in the spec capture notes; not called through the client against mainnet
- Blocks: nothing. `tribulnation.kucoin` rebinds `Account` to `futures_rest_client`
  (`Shared.futures_api`) for the futures overview and futures fee rates.

### `RateLimited` drops the `gw-ratelimit-reset` header

A throttled request (HTTP 429, `429000`) carries `gw-ratelimit-limit`,
`gw-ratelimit-remaining` and `gw-ratelimit-reset`, but `core/envelope.py` raises
`RateLimited(status, payload)` without them, so a caller cannot wait out the reset.

- Kind: missing data
- Fix: typed-dev PR attaching a `RateLimit` mapping as the error's last argument
- Blocks: nothing. `tribulnation.kucoin.retry_after` reads it once released and answers
  `None` before.

### Spot HF `get_by_order_id` cannot answer a missing order

KuCoin answers `GET /api/v1/hf/orders/{orderId}` for an unknown or expired order ID with
success (`200000`) and `data: null` (seen live on 2026-11-27), but the endpoint's
response type is `HfOrder`, so a validated call raises `ValidationError` instead of
returning `None`.

- Kind: wrong type (`HfOrder | None`)
- Fix: typed-dev spec change declaring the nullable response
- Blocks: nothing. `tribulnation.kucoin` reads the row with `validate=False` and
  validates it once it is known to exist.

## typed-lighter

### `Candle` OHLCV fields are `float`

The venue sends candle prices and volumes as JSON numbers, and the client declares them
`float`, so a `Decimal` consumer has to go through `Decimal(str(x))`. Volumes arrive with
binary noise (`12.927500000000002`, `4883.652435999999`) that a `Decimal` parse of the raw
JSON text would keep as sent, but a `float` round-trip cannot tell apart from real digits.

`schemas.py:94`:

```python
  o: NotRequired[float]
```

(and `h`, `l`, `c`, `v`, `V` at lines 96-104; `MarkPriceCandle` at 708-714 likewise)

- Kind: wrong-type (too loose for money: validates, but loses the textual form)
- Observed: `"o": 2680.38`, `"v": 12.927500000000002`
- Blocks: `poc/market/perp.py` cell 10 and `poc/market/spot.py` cell 9 (`parse_candle`); tracked fleet-wide in typed-dev#229

### `MarketStats` and `PerpsOrderBookDetail` volumes and open interest are `float`

`MarketStats.daily_base_token_volume` / `daily_quote_token_volume` and
`PerpsOrderBookDetail.open_interest` (and its daily volumes) are declared `float`, while the
prices beside them are `Decimal`.

`schemas.py:756`:

```python
  daily_base_token_volume: float
  """24-hour volume, in base units."""
  daily_quote_token_volume: float
```

`api/markets/order_book_details.py:164`:

```python
  open_interest: float
```

- Kind: wrong-type (too loose for money)
- Observed: `daily_base_token_volume: 104077.34300000001`, `open_interest: 213.494`
- Blocks: `poc/market/perp.py` cells 7 (`tickers`) and 28 (`perp_stats`); `poc/market/spot.py` cell 6 (`tickers`), where `SpotMarketStats` volumes are `float` likewise; tracked fleet-wide in typed-dev#229

## typed-margin-trade

### `DerivativeContract.next_funding_rate_timestamp` is epoch seconds, parsed as milliseconds

`coingecko.derivatives.contracts` sends the next funding time in seconds; the declared
`TimestampMillis` turns it into a January 1970 date.

`coingecko/derivatives/contracts.py:47`:

```python
  next_funding_rate_timestamp: TimestampMillis
```

- Kind: wrong-type
- Observed: `1970-01-21 17:56:38.400` for every contract at 15:2x UTC on 2026-10-21, i.e.
  the raw `1792598400`, which as seconds is 2026-10-21 16:00 UTC, the next hourly settlement
- Samples: BTC-USD and ETH-USD, testnet and mainnet
- Blocks: nothing yet: `next_funding` and `perp_stats` use the documented hourly cadence
  (settlements land on the hour in `userFunding`); the fix would let them read the venue's
  own next time

### `Info.order_status(cloid=...)` sends a field the venue does not read

The venue looks a client order id up through `oid` (`{"oid": "0x..."}` finds the order),
and answers a request carrying `cloid` instead with `oid or cloid is required`, raised as
`BadRequest`.

`info/order_status.py:60`:

```python
    if cloid is not None:
      request['cloid'] = cloid
```

- Kind: wrong request shape
- Observed: `order_status(user=..., cloid='0x1f1f...1f')` raises `BadRequest(oid or cloid is
  required)` for a resting order that `order_status(user=..., oid='0x1f1f...1f')` returns
  (testnet, 2026-10-21)
- Blocks: nothing: the SDK queries by exchange order id

### `Exchange.usd_class_transfer` amount is micro-USDC, and an agent signature moves the agent's own funds

The docstring and the deposits/withdrawals how-to call `amount` a USDC amount
(`usd_class_transfer(Decimal('1'), to_perp=False)` "perp -> spot"), but `'1'` moves
`0.000001` USDC: the venue reads micro-units, as `withdraw` does (documented there).
Signed by an approved agent with `vault`, the same call answers `failed to transfer:
insufficient balance` while the master's perp wallet holds ~100k: the venue acts on the
agent's own (empty) account, so the call is effectively master-only.

`exchange/usd_class_transfer.py:27` and `:38`:

```python
      amount: USDC amount, as a decimal string.
      ...
      meta={'auth': 'signed'},
```

- Kind: wrong-type (unit), plus an auth scope (`signed` where only the master works)
- Observed: master `amount='1'` moved `0.000001` (spot balance `0.000001`), `'20000000'`
  moved 20; agent with `vault` refused with `insufficient balance` (testnet, 2026-10-21)
- Blocks: nothing in the SDK (no transfer method); `poc/market/spot.py` lifecycle signs its
  transfers with the master key and micro-units

## typed-nado

### `archive_v2.tickers` declares prices and volumes as `float`

The archive's REST v2 sends `last_price`, `base_volume` and `quote_volume` as JSON numbers,
and typed-nado declares them `float`, so a price reaches Python already rounded to a
binary float. The same holds for `archive_v2.contracts` (`index_price`, `mark_price`,
`funding_rate`, `open_interest`, ...).

`archive_v2/tickers.py:26`:

```python
  last_price: float
```

- Kind: wrong-type
- Observed: `"last_price": 64304.0`, `"quote_volume": 212003391.2444924` (BTC-PERP, mainnet, 2026-11-17)
- Blocks: `pkg/src/tribulnation/nado/market/stats.py` (`decimal`, read back through the
  float's shortest repr) and `poc/market/{perp,spot}.py` `tickers`
- Suggestion (unverified): decode the v2 bodies with `parse_float=Decimal` and declare
  `Decimal`

### `archive.matches_paged` drops the `txs` that time each match

A `Match` carries no time: it is joined to its transaction in the page's `txs` by
`submission_idx`. `matches_paged` yields only `matches`, so a paged walk loses every
fill's time, and the adapter walks `matches` by hand with `idx` instead.
`matches_and_liquidations_paged` has the same gap.

`archive/matches.py:37`:

```python
  def matches_paged(
```

- Kind: missing-endpoint (a paged walk that keeps each row's transaction)
- Observed: `Matches = {matches, txs}`; `PaginatedResponse[Match, ...]`
- Blocks: `pkg/src/tribulnation/nado/market/history.py` (`matches`, a hand walk)
- Suggestion (unverified): page `(Match, Tx)` pairs, or attach the timestamp to each row

## typed-phoenix

### `orderSequenceNumber` is two different numbers under one name

`trader.state`, `OrderPlaced.sequence`, `OrderReduced.sequence` and `contract.orders.cancel`
use the book's own sequence number, which for a bid counts down from 2**64. `trader.trades_v2`,
`trader.orders_v2` and `trader.order_history` give `2**64 - 1 - sequence` for a bid. The
fields' docs do not say so, and a cancel sent with the histories' number succeeds and cancels
nothing.

`schemas.py` (`PlacedOrder`):

```python
  orderSequenceNumber: int
  """What identifies the order, with its price and market."""
```

- Kind: wrong-doc
- Condition: bids only; both agree for asks
- Observed (2026-12-27): a resting BTC bid is `18446744073632944704` in `trader.state`, that is
  `76606911` once turned round, while `order_history` lists the same wallet's previous bids as
  `76606910` and `76606909`. A fill that is `194168` in `trades_v2` is `18446744073709357447`
  in the events of its transaction
- Blocks: nothing. `pkg/src/tribulnation/phoenix/market/common.py` (`book_sequence`) converts
- Suggestion (unverified): say it in the docs of the three endpoints, or decode them to the
  book's number

### Fill prices carry binary rounding noise

`trades_v2` and the `tradeHistory` of `streams.trader_state` send prices such as
`676.1500000000001` for an order at 676.15. The client passes the digits on and does not
mention it. As the price is half of what identifies an order, a maker fill then names an order
that does not exist.

- Kind: wrong-doc
- Observed (2026-12-27): 52 of the 88 maker fills compared with their order differ from its
  price, all in the last digits; none do after rounding to 12 digits
- Blocks: nothing. `pkg/src/tribulnation/phoenix/market/history.py` (`clean`) rounds
- Suggestion (unverified): document it on `price`

### No public way to tell a program's error from Solana's

`ApiError.code` and `Receipt.error.code` hold either the name of a Phoenix program error
(`MarginInsufficient`) or one of Solana's own (`AccountNotFound`, `BlockhashNotFound`). Only
the first is the venue refusing the order. The names are in `core/program_errors.py`, which the
package does not export.

- Kind: missing-endpoint (a public name for the set, or a flag on the error)
- Blocks: nothing. `pkg/src/tribulnation/phoenix/sender.py` imports
  `typed_phoenix.core.program_errors`. Two more names it needs are not exported either:
  `core.instructions.ETERNAL`, the program's address, and `core.instructions.trader_account`,
  the account that a `TradeSummary` names (`market/orders.py`)
- Suggestion (unverified): export `PROGRAM_ERRORS`, or say on the error which program failed
