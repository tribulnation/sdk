# tribulnation-gmx 0.1.0

First release. Requires SDK >=5.0.0,<6 and typed-gmx >=0.1.0.
It needs Python 3.11 or newer.

1. Market: GMX's perpetuals on Arbitrum whose pool has USDC as its short token, exchange
   `arbitrum-usdc` (support `partial`), and its testnet as `gmx_testnet`. A market's id is the
   address of its pool's market token, as in the catalogue, not GMX's name of it. Market data needs
   no credentials. A wallet's address reads its account, and its private key trades.
2. **Orders have run on GMX's testnet only. None has been placed on Arbitrum itself.** On
   2026-12-27, opening 10 to 20 USD at a time, these worked through this package:
   - Opening, adding, closing in part and whole, on both sides. Each order filled and returned in
     5 to 8 seconds, and position, fills and snapshot agreed after it.
   - The same `client_order_id` again, also from a new client: the first order, and no second one.
   - Orders that GMX cancelled for their price or for an unbalanced pool: `OrderRejected` with the
     reason, and the position unchanged.
   - `cancel_order` and `cancel_open_orders` on limit orders, in 9 to 14 seconds.

   On 2026-12-28, through the wallet's own node (`route: 'rpc'`):
   - Opening and adding, a close of everything with GMX's API blocked and no USDC approved, and a
     cancel of a stop order, in 6 to 8 seconds each.
   - Two orders whose every answer from the node was lost: placed again by the same client, and by
     new ones on both routes, each was executed once.

   Market data was checked on Arbitrum, on all 117 markets, and a book that GMX closed went on by
   itself. **Not checked**: any order or its real cost on Arbitrum, larger sizes, a liquidation, and
   an order whose outcome stays unknown, which is only tested against a copy of GMX's answers.
3. Orders are `MARKET` only. An order against a position closes it, and none fills worse than its
   price. That price does not cover the swap of a long's profit into USDC, which has no limit. They
   take `settings['gmx']['reduce_only']`. Give every order your own
   `client_order_id`: only that id retries one whose outcome is unknown. An `rpc_url` of your own must serve
   `eth_getLogs` over a day for orders with an id.
4. The wallet needs USDC approved to GMX's router, and USDC for fees besides the collateral, also
   to close. An order that would pay more than `max_order_fee`, 2 USDC by default, is refused.
   Each order leaves some WETH and ETH in the wallet. An open is also refused while two of GMX's
   prices for the market are more than 2% apart.
   `settings['gmx']['route'] = 'rpc'` sends an order or a cancel through `rpc_url` instead of GMX's
   API, for ETH. A close by it needs neither the API nor USDC. The route never changes by itself.
5. A close can be refused when the pool is too unbalanced. A smaller size or a looser price does
   not help.
6. GMX has no order book. `depth` and `depth_stream` give its price impact as one, for opening. It
   is indicative, and the testnet has none.
7. No candles or funding: longs and shorts pay different rates, which are in `rules().details`.
8. Report: `snapshot()` from the wallet's address, without its ETH.
9. `GMXMarket` works with SDK 5.0.0 and later. The `gmx` account of `MarketSDK`, the `gmx` key of
   `Settings` and the `gmx` extra need SDK 5.4.0.
