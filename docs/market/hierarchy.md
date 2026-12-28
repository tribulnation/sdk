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

# Hierarchy & Scoping

The markets implementation is structured following the market IDs: `account` → `venue` → `exchange` → `market`.

| Level | Instantiation | Example |
| --- | --- | --- |
| Top-level | `sdk = MarketSDK({'mexc': accounts.Mexc(public=True)})` | `sdk.depth('mexc:spot:BTCUSDT')` |
| Venue | `venue = await sdk.venue('mexc')` | `venue.depth('spot:BTCUSDT')` |
| Exchange | `exchange = await sdk.exchange('mexc:spot')` | `exchange.depth('BTCUSDT')` |
| Market | `market = await sdk.market('mexc:spot:BTCUSDT')` | `market.depth()` |

## Examples

### Exchange discovery metadata

`await venue.exchanges()` returns `ExchangeDescription` records with required
`id`, `type` (`spot`, `margin` or `perp`, the kind of its markets) and nonempty `name`, plus an optional official
HTTPS `url`. Names describe product families within a venue, not necessarily
distinct legal entities. They may change and are never identifiers.

For Coinbase, `spot` is named `Advanced Trade`. Resolve the object with
`await venue.exchange(id)`;
never substitute its display name. Hyperliquid's empty default ID stays empty,
and dynamically discovered DEXs carry their API-provided full names. Consumers
persisting metadata should key it by `(venue_id, exchange_id)`, the venue
rather than the account key. URLs may be
omitted rather than guessed. No discovery ordering or trading-access guarantee
is implied by a name.

**Top-level**: For example, if you're working across multiple venues, you'd likely work at the top level:

```python
sdk = MarketSDK({
  'mexc': accounts.Mexc(public=True),
  'binance': accounts.Binance(public=True),
})

mexc_book, binance_book = await asyncio.gather(
  sdk.depth('mexc:spot:BTCUSDT'),
  sdk.depth('binance:usdm:BTCUSDT'),
)
if mexc_book.best_bid.price > binance_book.best_ask.price:
  print('Arbitrage opportunity!')
```

**Exchange**: If you're managing collateral within a same exchange, you'll want to scope to the exchange level:

```python
exchange = await sdk.perp_exchange('mexc:perp')
collateral = await exchange.collateral()
if collateral.maintenance_margin > 0.5*collateral.equity:
  print('You are near liquidation!')
```

**Market**: If instead you're doing many operations on a single venue, you may scope down instead:

```python
market = await sdk.market('mexc:spot:BTCUSDT')
rules, book = await asyncio.gather(
  market.rules(),
  market.depth(),
)
```

**Spot, margin or perpetual?** Every `Market` has books, trades, orders, rules and fees. Account
reads depend on what it trades: a `SpotMarket` has `balances()` and `collateral_ids()`, a
`MarginMarket` `position()`, `collateral()`, `leverage()`,
`available_notional()`, `remaining_position_limit()`, `collateral_id()` and
`interest_payments()`. A spot pair traded on borrowed money (`bitget:margin:LITUSDT`) is a
`MarginMarket` of kind `margin`; a `PerpMarket` is a `MarginMarket` too, of kind `perp`, and
adds funding and index. So `market.position()` on a plain `Market`
fails type checking, and on a spot market at runtime. `is_spot`, `is_margin` (true for
perpetuals as well) and `is_perp` narrow the type for your type checker; `market.kind`
(`'spot'`, `'margin'` or `'perp'`) names it (ADR 0073):

![Market splits into SpotMarket, with balances() and collateral_ids(), and MarginMarket, with position(), collateral(), leverage(), available_notional() and collateral_id(); PerpMarket derives from MarginMarket and adds funding and index.](media/market-types.svg)

```python
from tribulnation.sdk.market import is_spot

market = await sdk.market('hyperliquid:spot:UBTC/USDC:142')
if is_spot(market):
  balances = await market.balances()
```

`sdk.spot_market(id)`, `sdk.margin_market(id)` (margin or perpetual) and
`sdk.perp_market(id)` resolve and check the kind in one call. Exchanges split the same
way, into `SpotExchange`, `MarginExchange` and `PerpExchange(MarginExchange)`.

Borrow interest is a margin position's carry, as funding is a perpetual's:

```python
async for page in sdk.interest_payments('bitget:margin:LITUSDT', start, end):
  for payment in page:
    print(payment.time, payment.asset, payment.amount)  # negative when paid
```

Each `InterestPayment` names the borrowed `asset` and an `amount` in its units. A charge
is reported by one market only, so summing over markets counts it once; where the venue
adds interest to the debt, `position()` already includes it. Positions are not per
market in the same way: every spot pair of a base, and on a unified account every margin
pair of a base, reads the same holding, so sum `delta()` once per account and asset.
`exchange.interest_payments(None, start, end)` lists every asset the exchange's pool
owes, quote debt included, where the venue supports it. For how markets map to
the money they spend, see [Collateral & Risk](collateral.md#at-a-glance).

## Exchange-wide account history

Pass `None` as the market selector to read across a supported exchange:

```python
exchange = await sdk.perp_exchange('dydx:perp')
async for page in exchange.trades_history(None, start, end):
  for trade in page:
    print(trade.market_id, trade.time, trade.qty)

async for page in exchange.funding_payments(None, start, end):
  for payment in page:
    print(payment.market_id, payment.time, payment.amount)
```

Both datetime bounds are required and inclusive. Exchange-wide rows are
`ExchangeTrade` or `ExchangeFundingPayment`, with the existing record fields plus
`market_id`, the native ID within that exchange. Funding received is positive and
funding paid is negative. All implementations apply that sign convention
to both exchange-wide and selected-market results. Passing a string market ID
keeps the existing single-market API and base record types.

Hyperliquid supports trades on spot and perpetual exchanges, and funding payments
on perpetual exchanges. Each builder DEX is scoped separately. dYdX supports both
methods across all subaccounts of the configured address, for both `perp` and
`perp.<N>` exchange objects; selecting one market still includes every subaccount.
Aster also supports exchange-wide perpetual funding payments. Lighter, GRVT, edgeX,
Extended, Ondo Perps and Pacifica support exchange-wide trades and perpetual funding payments;
GRVT's and Pacifica's trades are exchange-wide on their spot exchanges too. Nado supports exchange-wide trades on both
exchanges and perpetual funding payments. So does OKX, whose perpetual trades leave out
delisted contracts, and so do Gate, BingX and Backpack. GMX supports exchange-wide trades.
Other implementations raise `NotImplementedError` where
exchange-wide reads are unsupported; consult their support declarations for method coverage.

These reads use native account feeds, with their retention and pagination limits.
Pages have no global ordering guarantee. Hyperliquid's fills feed retains only its
recent history and does not include TWAP slice fills. A current market catalogue
is never scanned as a substitute for historical account data.

## Volume quota

Some venues budget an account's order actions by its trading volume. Read what is left
from any exchange of the account:

```python
from datetime import timedelta

exchange = await sdk.exchange('lighter:perp')
quota = await exchange.volume_quota(ttl=timedelta(seconds=30))
if quota is not None:
  print(quota.remaining, quota.cap, quota.observed_at)
```

It answers a `VolumeQuota`, or `None` when the venue, or the account's tier, has no
volume quota. A read that fails raises; it never answers `None`. The quota is the
account's, so every exchange of the account answers the same. `ttl` works as for the
other account reads: `None` asks the venue afresh, and a `timedelta` accepts an answer
up to that old, including, on Lighter, the quota the account's latest order reply
reported, so a gauge of an account that trades rarely sends a request.

- Lighter: Plus and Premium accounts, read from `accountLimits` with the refill cap, or
  from the last order reply within `ttl`. The quota is the L1 address's, shared by its
  sub-accounts, and the read needs an API key or a read-only auth token. Standard
  accounts answer `None`: Lighter enforces no quota on them.
- Hyperliquid: the address's `/exchange` request budget from `userRateLimit`, with
  `cap` (`nRequestsCap`), `used` (`nRequestsUsed`) and `volume` (`cumVlm`); `remaining`
  is `cap + nRequestsSurplus - used`, at least zero. Cancels have a higher limit of
  their own, not reported here.
- Other venues answer `None`.

Through a gateway that predates the request, `volume_quota` answers `None` after 10
seconds without a reply; see the
[gateway protocol](../gateway-protocol.md).

## Perpetuals

Perpetual markets are scope similarly, just use different methods:

**Top/Venue level**:

```python
await sdk.next_funding('mexc:perp:BTC_USDT') # raises if the market isn't a perpetual
venue = await sdk.venue('mexc')
await venue.next_funding('perp:BTC_USDT') # raises if the market isn't a perpetual
```

**Exchange**:

```python
exchange = await sdk.perp_exchange('mexc:perp') # raises ValueError if you pass a non-perpetual exchange ID
await exchange.next_funding('BTC_USDT')
```

**Market**:

```python
market = await sdk.perp_market('mexc:perp:BTC_USDT') # raises ValueError if you pass a non-perpetual market ID
await market.next_funding()
```

<!-- next -->

---

← [Market Identifiers](identifiers.md) · **Next:** [Your First Order](first-order.md) →

<!-- /next -->
