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

# Extended Market

> Perpetuals. `tribulnation-extended`, venue names `extended` and `extended_testnet`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Extended-specific.

## Account

```toml
[accounts.extended]             # one sub-account: reads, cancels and orders
venue = "extended"              # or "extended_testnet"
api_key = "$EXTENDED_API_KEY"
stark_private_key = "$EXTENDED_STARK_PRIVATE_KEY"
vault = "$EXTENDED_VAULT"

[accounts.extended-read]        # the same sub-account, read-only
venue = "extended"
api_key = "$EXTENDED_API_KEY"
```

An API key belongs to one sub-account of a wallet, and every account read is that
sub-account's. The key alone reads and cancels; placing orders also needs the
sub-account's Stark private key and vault (and optionally `stark_public_key`, checked
against it), all shown on the venue's API management page. Another sub-account needs its
own account entry. With the fields omitted, `extended` reads `EXTENDED_API_KEY`,
`EXTENDED_STARK_PRIVATE_KEY`, `EXTENDED_STARK_PUBLIC_KEY` and `EXTENDED_VAULT`, and
`extended_testnet` the same names prefixed `EXTENDED_TESTNET_`. `public = true` serves
market data only.

## IDs

- One exchange, `perp`. Market ids are the venue's market names (`BTC-USD`), the same on
  mainnet and testnet. `markets()` lists the `ACTIVE`, `REDUCE_ONLY`, `REDUCE_ONLY_OI`
  (reduce-only while open interest is above the market's limit) and `PRELISTED` ones;
  `rules().api` is true for `ACTIVE` ones within their trading hours: outside them the
  venue refuses orders. Rules are cached; pass `refetch=True` to follow a market that
  closes or reopens.
- The collateral, fee and funding asset is `USD`. Order ids are Extended's numeric order
  ids.

## Semantics

- `depth` is the whole aggregated REST book, with no timestamp. Tickers carry no
  best-level sizes.
- `depth_stream` keeps the full book from a snapshot and 100 ms deltas. At `levels=1` it reads
  Extended's best bid and ask stream (`orderbooks` with `depth=1`) instead, sent up to every
  10 ms, each message a whole quote. No quote is sent on subscribe: on a quiet market the first
  book can wait. `Book.time` is when Extended generated the message on both.
- Every Extended stream opens its own connection, so a `levels=1` stream beside a deeper one
  of the same market takes a second one. Connections differ in speed, and a slow one can cost
  more than the faster feed gains.
- Most markets are RFQ markets (`rules().details['is_rfq']`), where market makers pick
  orders up instead of a public book matching them. Their `depth`, `depth_stream` and
  tickers' bid and ask are the venue's indicative book, derived from makers' quotes: **not
  executable**. A `MARKET` order is offered to makers for about 1.1 s, starting at the
  indicative best price and moving towards the order's `price`, so it may fill anywhere
  between the two: set `price` to the worst you accept
  ([ADR 0084](https://github.com/tribulnation/sdk/blob/main/dev-docs/adr/0084-extended-rfq-indicative-depth.md)).
  `estimated_depth_stream` raises `NotImplementedError` there.
- `rules().fees` is `None`: no standard schedule is published. `fees()` is the
  sub-account's maker and taker rate; RFQ markets charge the taker rate even on resting
  orders, and the maker rate only for picking up a waiting one.
- `place_order`: `LIMIT` rests good-till-time until the network's longest expiry (90
  days on mainnet, 28 on testnet, less a minute), `POST_ONLY` adds the post-only flag
  (RFQ markets refuse it, before signing), and `MARKET` is the venue's IOC market order
  bounded by `price`. `settings={'extended': {'time_in_force': 'IOC'}}` sends a `LIMIT`
  immediate-or-cancel instead (with the client's default one-hour expiry, as `MARKET`
  carries); set on `MARKET` or `POST_ONLY` it raises `ValueError`. On an RFQ market such
  an order only meets other users' waiting orders, not makers' quotes: use `MARKET`. RFQ
  markets' orders go through the RFQ endpoint, and the venue turns a resting `LIMIT`
  that crosses the indicative book there into a `MARKET` order (immediate-or-cancel):
  what does not fill is cancelled. Off-grid prices and sizes raise `ValueError` before
  signing. `client_order_id` is the order's client id (`externalId`), 32 hex digits from
  `random_client_order_id()`. The venue does not keep client ids unique: reusing one
  places a second order. RFQ fills have been seen without it (their
  `Trade.client_order_id` is `None`): match them by `order_id`.
- Acceptance is asynchronous: without `confirm`, `OrderResponse.filled_qty` is `None`,
  and an order the matching engine refuses later shows as `REJECTED` in `query_order`
  (a crossing `POST_ONLY` ends `REJECTED` with `statusReason` `POST_ONLY_FAILED`).
  `OrderRejected` is raised only for a refusal the venue answers with an error code,
  such as `1140` (the order's cost exceeds the available balance) or `1120` (a size
  below the minimum), other than `1134` (the same signed order sent twice, so the first
  may rest) and `1006` (unhandled error).
- `place_order(..., confirm=...)` polls `query_order` (open or closed, by id), since
  the acceptance carries no execution, until the order is `FILLED`, `CANCELLED`,
  `REJECTED` or `EXPIRED`. An order the matching engine refuses after acceptance, or an
  IOC that matched nothing, confirms with `filled_qty` `0` rather than raising
  `OrderRejected`; should the venue not serve such an order by id, confirm ends at the
  timeout with `None`. Allow `confirm` at least 3 s: on mainnet, confirmed orders took
  0.9 to 2.3 s on order-book markets and 1.5 to 2.9 s on RFQ ones, sending included.
- `open_orders` lists the market's open `LIMIT` orders, and `cancel_open_orders` cancels
  exactly those, in one mass cancel: conditional, TP/SL and TWAP orders placed elsewhere
  are neither listed nor cancelled. `cancel_order` takes any order id, a conditional
  order's included. Cancellation is asynchronous.
- Trade history reads the 10,000 most recent fills; the exchange-wide form leaves out
  spot fills and keeps delisted perpetuals.
- Collateral is the sub-account's one cross bucket, whatever the market, and every
  market's `collateral_id()` is that pool, `<account>:perp` (ADR 0051). The account is
  unified: spot holdings add to equity and spot buy orders reserve collateral too, but
  orders spend the pool's `availableForTrade`, not the `USD` spot balance, so the ID names
  the pool; a spot exchange added later must give its `USD` quote the same ID. The maintenance
  requirement is `marginRatio x equity`. `marginRatio` is a fraction rounded up to four
  decimals, so the figure can overstate the requirement by up to `0.0001 x equity`.
  `available_notional` is free collateral times the account's leverage, without the
  margin schedule's position-value cap.
- `remaining_position_limit` (ADR 0062) is, per direction, the margin schedule's cap at
  the account's leverage (the highest `upperBound` of a bracket open to users whose
  `riskFactor` still allows the leverage, at most `maxPositionValue`) less the position
  value held in that direction, bounded for both directions by `openInterestLimit` less
  the market's `openInterest` (both USD; `0` is no limit). Extended counts resting and
  triggered orders against the cap too; the SDK does not subtract them. The position's
  own `maxPositionSize` (base units) is not used. Every market reads one all-market
  `markets`, `positions` and `leverage` answer, each shared for `ttl` (30 s by default,
  ADR 0069).
- Funding settles hourly, on the hour, and the payment is stamped shortly after (45 s
  on testnet). Funding-rate history is positive when longs pay; `funding_payments`, per
  market or exchange-wide, are positive when received, as the venue signs them.
- Verified on mainnet: public and account reads, streams, a resting `POST_ONLY` queried
  and cancelled, `LIMIT` with `time_in_force` `IOC` and `MARKET` on an order-book market,
  `MARKET` on an RFQ market, `confirm`, fees, trade history and the fills stream. Verified
  on testnet only: funding payments and resting RFQ `LIMIT` orders. The testnet stream host
  refuses connections (`503`).

## Settings

`place_order` reads `settings['extended']`; other venues' keys are ignored.

| Key | Type | Applies to | Meaning |
| --- | --- | --- | --- |
| `time_in_force` | `'IOC'` | `place_order` (`LIMIT`) | Send the order immediate-or-cancel instead of good-till-time. |

<!-- next -->

---

← [EVEDEX Market](evedex.md) · **Next:** [Gate Market](gate.md) →

<!-- /next -->
