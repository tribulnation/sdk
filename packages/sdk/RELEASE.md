# tribulnation-sdk 4.5.0

A minor release: a KuCoin account chooses how its orders reach KuCoin, so an engine
config can set it per account. Nothing is removed; the `kucoin` extra rises to
tribulnation-kucoin 0.10.0, released before it.

New:

1. `accounts.Kucoin.order_transport`: `'rest'`, `'ws'` (the trade WebSocket, with REST
   as the fallback whenever it is not logged in) or `None` (the default), which reads
   `KUCOIN_ORDER_TRANSPORT` and defaults to `'rest'`. Needs tribulnation-kucoin
   >=0.10.0.

Changed:

1. `MarketSDK` passes the account's `mode` and `order_transport` to KuCoin's Market
   surface; both `None` keep the adapter's defaults (mode detected once, REST unless
   the variable says otherwise).
2. The `kucoin` extra rises to `tribulnation-kucoin>=0.10.0`: 0.9 releases take no
   `order_transport`.

The other adapters keep their current releases and floors.
