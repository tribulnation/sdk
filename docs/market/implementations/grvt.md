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

# GRVT Market

> USDT-margined perpetuals and spot. `tribulnation-grvt`, venue names `grvt` and `grvt_testnet`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is GRVT-specific.

## Account

Three credential modes, by what the account configures:

| Method | Public | API key | API key and private key |
| --- | --- | --- | --- |
| Market data | yes | yes | yes |
| `fees`, `query_order`, `open_orders`, `trades_history`, `trades_stream`, `position`, `collateral`, `balances`, `perp_position`, `perp_collateral`, `leverage`, `available_notional`, `remaining_position_limit`, `funding_payments` | no | yes | yes |
| `cancel_order`, `cancel_orders`, `cancel_open_orders` | no | yes (unsigned; the venue checks the key's permissions) | yes |
| `place_order`, `place_orders` | no | no | yes |

```toml
[accounts.grvt]          # trading: the API key and its signer's private key
venue = "grvt"           # or "grvt_testnet"
api_key = "$GRVT_API_KEY"
private_key = "$GRVT_PRIVATE_KEY"

[accounts.grvt_readonly] # every account read; a read-only API key suffices
venue = "grvt"
api_key = "$GRVT_API_KEY"

[accounts.grvt_public]   # market data only
venue = "grvt"
public = true
```

`trading_account_id` selects the trading sub-account the account reads and orders use;
unset, it is the one the API key is scoped to. With the fields omitted, `grvt` reads
`GRVT_API_KEY`, `GRVT_PRIVATE_KEY` and `GRVT_TRADING_ACCOUNT_ID`, and `grvt_testnet` the
same names prefixed `GRVT_TESTNET_`. Testnet never falls back to mainnet variables.
Methods outside the account's mode raise `AuthError` naming what is missing. `validate`
toggles response validation.

## Exchange & ID conventions

- Two exchanges, `perp` and `spot`. Market ids are instrument names, the same on
  mainnet and testnet: `grvt:perp:BTC_USDT_Perp`, `grvt:spot:GRVT_USDT_SpotSwap`.
  Delisted instruments stay listed; `rules().api` says whether one trades.
- Asset ids are currency codes (`USDT`, `USDC`). Perpetual fees, margin and funding
  are in USDT.
- `spot` is GRVT's `SPOT_SWAP` instruments: ordinary order books, traded with the same
  orders as perpetuals, settled in the trading sub-account's spot wallet (separate from
  its futures wallet). Spot collateral IDs are `<account>:spot:<asset>`, the wallet's
  balance of one currency: `grvt:spot:USDT`. The perpetual pool stays `<account>:perp`.

## Settings

`place_order` reads `settings['grvt']`, typed by the `Settings` TypedDict
(`market/common.py`); other venues' keys are ignored.

| Key | Type | Applies to | Meaning |
| --- | --- | --- | --- |
| `time_in_force` | `'IMMEDIATE_OR_CANCEL'` | `place_order` (`LIMIT`) | Send the order immediate-or-cancel instead of good-till-time. |

## Venue-specific semantics

- `rules().fees` is tier 1 of GRVT's published schedule (maker -0.0001%, taker
  0.0450%), which the API also reports as tier 1. `fees()` reads the account's tier, the
  same for every perpetual and both sides.
- `rules()`: `step_size` and `fixed_min_qty` are the instrument's `min_size`, and
  `min_value` its minimum notional. The position-size cap stays in `details`.
- REST `depth` asks for the smallest venue depth (10, 50, 100 or 500 levels per side)
  covering `levels`. Depth streams maintain the full book from a snapshot and 50 ms
  deltas, shared per market, and fail on a sequence gap.
- `depth_stream(levels=1)` reads the best bid and ask of the raw mini ticker (`v1.mini.d` at
  rate 0) instead, sent on every change and ahead of the 50 ms deltas. GRVT sends the current
  quote on subscribe. Changes of the mark, index or last price alone yield no book.
  `Book.time` is the `event_time` of the change; the deltas' is that of their 50 ms batch.
  The first book's is that of the last ticker event of any kind, which can be later than the
  last quote change.
- GRVT sends a side without orders as zeros, which is an empty list. Its docs also allow an
  empty string, not seen live, which typed-grvt 0.2.1 rejects: the `levels=1` stream would
  then fail when a side empties.
- GRVT has no bulk ticker: `tickers` and `perp_stats` send one `ticker` request per
  market, concurrently. Prices of an empty book side are `None`; 24h volumes are taker
  buys plus taker sells.
- Order ids are client order ids. `place_order` sends `Order['client_order_id']`
  unchanged (GRVT takes integers, and reserves `[2^63, 2^64)` for API clients), else
  `random_client_order_id()`'s; fills report it as both `order_id` and
  `client_order_id`. `query_order` finds filled and cancelled orders too.
- Orders: `MARKET` is a limit order immediate-or-cancel at `price` rounded to the tick,
  down for a buy and up for a sell, so it never rests and never fills worse than
  `price`. GRVT's own market order is not used: it refuses a limit price (`2020`), so
  its fill would be unbounded. `LIMIT` rests good-till-time and `POST_ONLY` is a
  post-only good-till-time order; both expire 29 days after signing, since GRVT caps a
  signature at 30 days. `settings={'grvt': {'time_in_force': 'IMMEDIATE_OR_CANCEL'}}`
  sends a `LIMIT` immediate-or-cancel instead: it fills what it can at its price or
  better, and the venue cancels the rest. On mainnet (2026-11-16) one that found nothing
  ended `REJECTED` with reason `IOC_CANCEL`, nothing filled or resting, as a `MARKET`
  order (the same venue order) does. Set on `MARKET` or `POST_ONLY` it raises
  `ValueError` before signing.
- `place_order` raises `OrderRejected` when the venue refuses the order before accepting
  it: an off-tick price (`2064`), a size off the step (`2065`), a notional below the
  minimum (`2066`), a margin or reduce-only check. A client order id already in use
  (`2012`) stays `BadRequest`, since that order may be the caller's own earlier attempt.
  The reply is the order as accepted (`PENDING`), so `OrderResponse.filled_qty` is
  `None`; a refusal after acceptance, such as a post-only order that would cross, shows
  as a `REJECTED` order state.
- `place_order(..., confirm=...)` polls `query_order` by client order id until the
  order is `FILLED`, `CANCELLED` or `REJECTED`, since the reply is never final; an
  order with no state or status `UNSPECIFIED` keeps polling. An
  immediate-or-cancel order that matched nothing, or one refused after acceptance,
  ends `REJECTED` and confirms with `filled_qty` `0`, not `OrderRejected`.
- The venue acknowledges a cancellation of any id, known or not; read the outcome with
  `query_order`.
- Trade history trails the fills stream by a few seconds.
- Funding settles every 4 or 8 hours, by instrument. `next_funding` is the indicative
  rate of the current interval, positive when longs pay, with no premium. Funding-rate
  history drops the rows GRVT recorded every minute before mid-October 2025, which are
  not settlements; a walk without `start` still reads through them. Funding payments are
  positive when received.
- History bounds are inclusive, applied to the venue's nanosecond times.
- `perp_collateral()` is the trading sub-account's cross bucket: its cross equity
  (isolated positions' own balances and PnL excluded), and the cross positions'
  margins. Free collateral is GRVT's margin balance (the cross equity valued at each
  asset's collateral ratio, 99.8% for USDT in multi-asset mode) less the initial
  margin: the most the venue lets a position draw from the pool, slightly below
  equity minus initial margin.
- A market holding an isolated position has its own bucket: the position's isolated
  balance plus its unrealized PnL, against its own initial and maintenance margin;
  free collateral is the part above the initial margin, which the venue lets you
  remove. This was checked only with a negative unrealized PnL: if GRVT does not let
  an unrealized profit be removed, free collateral overstates it while in profit. A
  market without a position reads the cross bucket, whatever its margin type, since an
  isolated position's margin is taken from the cross pool when it opens.
- `perp_position().liquidation_price` is the position's `est_liquidation_price`, `None`
  where GRVT writes `0.0`: recorded on a cross long its collateral covered, while
  isolated positions carried a price. Whether GRVT estimates a price for cross positions
  at all is unverified (ADR 0068).
- `leverage` is the account's initial leverage on the market (10 unless changed), in
  either margin type. `available_notional` is the cross bucket's free collateral times it, for
  isolated markets too, without GRVT's position-size cap or risk brackets. The SDK
  does not set margin types or leverage; set them on the venue.
- `remaining_position_limit` (ADR 0062) is the instrument's `max_position_size` (base
  units, 1000 on BTC) less the position held in each direction, at the ticker's mark
  price. The risk brackets (`margin_rules`) are not read: whether GRVT refuses an order
  past a bracket at the account's leverage is unverified. GRVT publishes no
  open-interest cap. Every instrument reads one all-perpetual `positions` answer shared
  for `ttl` (30 s by default); GRVT has no all-instrument ticker, so a capped
  instrument reads its own ticker, shared for `ttl`, and an uncapped one none
  (ADR 0069).
- Spot `rules()` name the pair (`base`, `quote`); `fee_asset` is `None`, since the fee
  is charged in the asset a fill delivers (base on a buy, quote on a sell), and
  `rules().fees` is `None`: GRVT publishes no standard spot schedule. `fees()` reads the
  account tier's spot rates.
- Spot `balances()` and `balance()` read the trading sub-account's spot wallet
  (`spot_account_summary`): `total` is its `balance`, `free` its
  `available_to_transfer`, which excludes what open spot orders hold, and a currency
  it does not list is zero.
- Spot orders, cancellations and fills use the perpetual paths above, scoped to the
  `SPOT_SWAP` kind (a spot instrument can share its base and quote with a perpetual).
- Public and account reads are verified on mainnet; perpetual and spot trading on
  testnet only. A venue market order (placed outside the SDK, or by earlier SDK
  versions) reads with `query_order` price `0`: it has no limit price. A fill reaches
  the fills stream at once, but trade history a few seconds later.

<!-- next -->

---

← [GMX Market](gmx.md) · **Next:** [gTrade Market](gtrade.md) →

<!-- /next -->
