# tribulnation-gtrade 0.1.0

First release. Requires SDK >=5.1.0,<6 and typed-gtrade >=0.3.0.

1. Market: gTrade's perpetuals quoted in USD and margined in USDC on Arbitrum, exchange
   `arbitrum-usdc` (support `partial`). Market data needs no credentials. The trader's
   address adds its fills, a read-only API key the other account reads, and an agent key
   with a node URL trades.
2. gTrade has no order book. `depth` and `depth_stream` give a virtual one: the prices a new
   market order would fill at, by size. It is indicative.
3. Orders are `MARKET` only, sent to gTrade's contract through your node. An order against a
   position closes it, and none fills worse than its price. They take
   `settings['gtrade']['reduce_only']`. Give every order your own `client_order_id`: only
   that id retries one whose outcome is unknown.
4. After gTrade upgrades its contract, positions can be closed but not opened until
   `typed-gtrade` is updated.
5. No candles or funding.
6. Report: `snapshot()` from the trader's address.
7. Checked on Arbitrum: public data, account reads, and small market orders on one account
   that opened, partly closed and closed a long and a short. Checked on its testnet only:
   `open_orders`, cancels, orders that time out, and finding an order after a restart. Not
   checked: adding to a position in the same direction, and a real upgrade of gTrade's
   contract.
8. The `gtrade` account of `MarketSDK`, the `gtrade` key of `Settings` and the `gtrade`
   extra come with SDK 5.1.0.
