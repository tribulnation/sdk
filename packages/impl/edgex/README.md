<p align="center">
  <a href="https://tribulnation.com/sdk/docs/market/implementations/edgex">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://tribulnation.com/media/lockups/edgex-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://tribulnation.com/media/lockups/edgex-light.svg">
      <img alt="Tribulnation SDK edgeX" src="https://tribulnation.com/media/lockups/edgex-light.svg" width="520">
    </picture>
  </a>
</p>

<p align="center">
  <em>Tribulnation SDK implementation for edgeX perpetuals.</em>
</p>

Perpetual Market and Report support for [edgeX](https://www.edgex.exchange/), built on
`typed-edgex`. Install with `pip install tribulnation-edgex`, or with the SDK:
`pip install 'tribulnation-sdk[edgex]'`.

```python
from tribulnation.edgex import EdgexMarket

async with EdgexMarket.new(public=True) as venue:
  perp = await venue.perp_exchange('perp')
  market = await perp.market('BTCUSDC')
  book = await market.depth(levels=5)
```

An API key reads the account, cancels its orders and sets its leverage; the signer key also
places orders:

```python
venue = EdgexMarket.new(
  trading_account_id='…',
  api_key='…',
  api_secret='…',
  passphrase='…',
  signer_private_key='0x…',  # optional: only placing orders needs it
)
```

edgeX lets you create an API key only after you stake 1,000 EDGE from your Spot account, on
[its API page](https://pro.edgex.exchange/en-US/edgex-api). Unset credentials fall back to
`EDGEX_ACCOUNT_ID`, `EDGEX_API_KEY`, `EDGEX_API_SECRET`, `EDGEX_PASSPHRASE` and
`EDGEX_SIGNER_PRIVATE_KEY`, the last only when `api_key` is unset too.

> **Orders, account methods and `Report` are only partly verified on a live account**, with a
> few orders of minimum size: see
> [what is and is not](../../../docs/market/implementations/edgex.md#account). Public market
> data is verified live.

1. One exchange, `perp`. Market ids are contract names (`BTCUSDC`); the collateral, fee
   and funding asset is `USDC`.
2. Public data: discovery, rules, tickers, depth, a shared book stream, candles in the six
   SDK intervals, index, `perp_stats`, the funding forecast and funding-rate history.
3. Account and trading: `LIMIT`, `POST_ONLY` and `MARKET` orders (an immediate-or-cancel
   limit at your price), cancels, order queries, fills and their stream, funding payments,
   positions, cross collateral, leverage, position limits and fees.
   `settings={'edgex': {'reduce_only': True}}` only reduces the position. If you retry
   `place_order`, pass a `client_order_id`: without one a retry can place a second order.

`Report` snapshots the account's USDC balance and positions:

```python
from tribulnation.edgex import Report

async with Report.new(
  trading_account_id='…', api_key='…', api_secret='…', passphrase='…'
) as report:
  record = await report.snapshot()
```

See [edgeX Market](../../../docs/market/implementations/edgex.md) for account
configuration through `MarketSDK` and venue-specific semantics.
