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

# MEXC Market

Spot uses the full 24h ticker endpoint to return quotes, last price and native base and quote volumes in one request. Linear perpetual tickers also return native `quote_volume_24h`.

> Spot and public linear perpetuals. `tribulnation-mexc`, venue name `mexc`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is MEXC-specific.

## Account

Mainnet only, no testnet. `validate` toggles pydantic validation of API responses. An
`accounts.Mexc(public=True)` account is read-only and needs no keys.

## Exchange & ID conventions

- Exchanges are `spot` and public linear perpetuals (`perp`).
- Market IDs are native MEXC symbols: `BTCUSDT` for spot and `BTC_USDT` for perpetuals.
- Full SDK IDs: `mexc:spot:BTCUSDT` and `mexc:perp:BTC_USDT` (or `<your-account-key>:spot:BTCUSDT`).
- `Exchange.markets()` returns the symbol keys from the venue's exchange-info.

## Venue-specific semantics

- Perpetuals are public data only: `depth`, `tickers`, `perp_stats`, `index`, `next_funding`,
  `funding_rates`, `candles` and `rules` work, while `place_order`, `cancel_order`,
  `open_orders`, `perp_position`, `perp_collateral`, `fees` and the other account reads raise
  `NotImplementedError`. Trading and account reads are spot only.
- SDK 3.0 removed the spot stand-ins from `Market` (ADR 0051); this venue does not map spot `balances` or collateral IDs yet, so spot `position`, `collateral` and `available_notional` are no longer part of
  the SDK interface.
- Spot `depth_stream(levels=1)` reads the best bid and offer from MEXC's
  `bookTicker.batch` channel, ahead of the depth feed. It sends nothing on subscribe, only
  when the best bid or ask changes, so on a quiet market the first book can wait. Any other
  `levels` trims the full book, kept from a REST snapshot and the 10 ms depth updates.
  Consumers of one market and feed share a subscription, and MEXC allows 30 of those per
  connection. Books of both feeds have no time (`Book.time` is `None`).
- `collateral` (spot) reports the quote-asset balance: `equity = free + locked`,
  `free_collateral = free`. There is no perp bucket, so only the base `Collateral` type
  applies (no `maintenance_margin`/`leverage`/`margin_mode`).
- Spot `MARKET` is never a native market order: it is sent as an `IMMEDIATE_OR_CANCEL`
  limit at the order's `price`, rounded to the tick so it never fills worse (buys down,
  sells up). It fills what it can at that price or better and never rests. `LIMIT` is a
  GTC `LIMIT` and `POST_ONLY` a `LIMIT_MAKER`.
- Because spot `MARKET` is a limit, MEXC's `PERCENT_PRICE_BY_SIDE` band applies to its
  `price`: `rules()` gives it as `rel_min_price`/`rel_max_price`, relative to MEXC's
  current price (about ±0.5% on BTCUSDT and ETHUSDT, wider on most other symbols). A
  price outside the band is expected to be refused, so nothing trades (inferred from
  `exchangeInfo`, not verified live). The SDK does not clamp it,
  because the reference price would need another request; keep the protective price
  within the band.
- MEXC answers a placement before matching, so `filled_qty` is `None`.
  `place_order(..., confirm=...)` polls `query_order` until the order is done and
  returns its total fill (`None` if it is not done in time).
  An IOC that matched nothing is expected to read as `CANCELED` with `executedQty` `0`
  and confirm `0` (not yet verified live); if MEXC instead forgets it and answers
  not-found, `confirm` ends with `filled_qty` `None`.
- `query_order` returns `None` for an order MEXC does not know (codes `-2011` and
  `-2013`), including just after placement.
- `place_order`/`cancel_order` take no MEXC-specific `settings` keys today (there is no
  MEXC entry in the shared `Settings` TypedDict).
- `candles` serves every `CandleInterval` (`CANDLE_INTERVALS` is the full set; the hour is
  MEXC's `60m`) in pages of 500, the cap the venue really serves whatever `limit` says. An
  explicit `start` is required: without one MEXC answers its latest page rather than its
  earliest, and an epoch-zero start answers nothing.

## Example

```python
from tribulnation.sdk import MarketSDK, accounts

sdk = MarketSDK({'mexc_account1': accounts.Mexc()})

book = await sdk.depth('mexc_account1:spot:BTCUSDT')
await sdk.place_order(
  'mexc_account1:spot:BTCUSDT',
  {
    'type': 'LIMIT',
    'qty': 0.001,
    'price': 60_000,
  },
)
```

<!-- next -->

---

← [Hyperliquid Market](hyperliquid.md) · **Next:** [Bitget Market](bitget.md) →

<!-- /next -->
