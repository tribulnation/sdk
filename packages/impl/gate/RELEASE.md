# tribulnation-gate 0.2.0

First release: 0.1.0 on PyPI is a placeholder of the same name. Requires SDK >=5.0.0,<6 and
typed-gate >=0.2.0.

1. Market: Gate's spot pairs, exchange `spot`, and its perpetuals settled in USDT, exchange
   `perp` (support `partial`). Market data needs no credentials; an API key and its secret
   serve account reads and trading.
2. **Beta: only public market data has run against Gate**, on the live exchange and the
   testnet. Account reads and orders have never run on a real or test account, only against a
   simulated Gate. They follow Gate's documentation. Gate's EU site offers no perpetuals.
3. `gate_testnet` is Gate's testnet, with its own key.
4. Perpetual orders, collateral, leverage and position limits need a classic account in one-way
   mode, and spot balances a classic account. Perpetual orders take
   `settings['gate']['reduce_only']`.
5. Gate refuses an order that reaches it more than 5 seconds after it was sent; an accepted
   one rests until it fills or is cancelled. None is sent twice.
6. Not included: dated futures, contracts settled in BTC or USD1, orders on pairs paid in one
   of several currencies (such as `BTC_USD`), margin trading, Gate's requests with several
   orders and orders over WebSocket.
7. If Gate changes the size of a contract, orders can go out in the old size for up to an hour,
   until the lists are read again; `rules(refetch=True)` reads them at once.
8. The bid and ask of a ticker can be better than any price in the book. Take the prices to
   trade at from `depth`.
9. `GateMarket` works with SDK 5.0.0. The `gate` account of `MarketSDK`, the `gate` key of
   `Settings` and the `gate` extra need SDK 5.3.0 or later.
