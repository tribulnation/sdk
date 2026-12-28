# tribulnation-bitstamp 0.2.0

First release: public market data of spot markets and perpetuals, and spot account reads and
orders. Report, Wallet and Earn are not supported.

Run on a real account: the requests behind spot `fees`, `balances` and `query_order`, a
`POST_ONLY` order that rested and was cancelled, and small `MARKET` orders, filled and unfilled.
`open_orders` was only seen empty. Resting `LIMIT` orders, `replace_order`,
`cancel_open_orders`, partial fills and refused orders have not been seen. Perpetuals are public
data only.

Requires SDK >=5.0.0,<6, typed-bitstamp >=0.2.0 and typed-core >=0.17.0.

1. Market: Bitstamp's spot markets and linear perpetuals (support `partial`). Public data
   needs no credentials: discovery, `depth`, `depth_stream`, `tickers`, `perp_stats`, `candles`,
   `index`, `next_funding` and `funding_rates`. Market ids are Bitstamp's names (`BTC/USD`, `BTC/USD-PERP`).
2. `depth_stream` serves at most 100 levels per side, also with `levels=None`; `depth`
   serves the whole book.
3. Funding: `next_funding` and `funding_rates`. A positive rate is expected to mean that
   longs pay shorts, inferred from public data and not confirmed on an account.
   `perp_stats` leaves its funding fields `None`.
4. Spot account, with an API key: `balances`, `fees`, `open_orders` and `query_order`. Right
   after an order was placed, resting or ended, its price can be missing: the list of open
   orders can be 10 seconds old and the order events come late. `query_order` then raises
   `MissingData`. It also does for a closed order from 24 hours after it was placed.
   `place_order` with `confirm` does not need the price.
5. Spot orders: `place_order` (`LIMIT`, `POST_ONLY` and `MARKET`, an immediate-or-cancel limit
   at your price), `replace_order`, `cancel_order` and `cancel_open_orders`. Every order
   carries a `client_order_id` and is sent at most once: when its outcome is unclear, it is
   looked up by that ID. `OrderRejected` is raised only for a refusal with Bitstamp's own code.
   Cancels go by ID alone, so an ID of another market, a perpetual included, is cancelled
   too. There are no order settings: placing or replacing with `bitstamp` settings raises
   `ValueError`.
6. On perpetuals every account read and order raises `NotImplementedError`.
7. Spot `rules`, and with them `collateral_ids` and `hold`, without credentials. `fee_asset` is
   the counter currency: Bitstamp does not document it, but a real account was charged in it on
   buys and sales, in markets quoted in USD. `fees` is `None`: the market list has no rates.
   On perpetuals `rules` raises `NotImplementedError`.
8. The account's fills raise `NotImplementedError`: Bitstamp does not say whether a fill was
   maker or taker.
9. `BitstampMarket` works with SDK 5.0.0 and later. Prefer SDK 5.2.0: it brings the `bitstamp`
   account of `MarketSDK` and the `bitstamp` extra, and fixes streams that failed when they
   were closed and reopened at the same moment.
