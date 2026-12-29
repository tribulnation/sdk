# tribulnation-kucoin 0.15.1

Requires SDK >=5.0.0,<6, typed-kucoin >=0.8.0 and typed-core >=0.17.0 (unchanged).

Changed:

1. **An order without an answer raises a plain `NetworkError`.** When KuCoin's trade
   WebSocket gives no reply to an order and the lookup by client order ID does not find
   it, `place_order` raised `Unacknowledged`, a subclass of `NetworkError`. It now raises
   `NetworkError` itself, with the same message, so `except NetworkError` works as before.
   `Unacknowledged` is now internal and no longer an SDK error: code that caught it catches
   `NetworkError`.

Unchanged: such an order is still looked up once and never sent twice, and it may still
arrive after the error.
