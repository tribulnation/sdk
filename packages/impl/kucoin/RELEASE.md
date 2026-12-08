# tribulnation-kucoin 0.12.0

Requires SDK >=4.6.0 (was >=4.2.0), typed-kucoin >=0.8.0 and typed-core >=0.17.0 (unchanged).

Added:

1. `place_order(order, *, settings, confirm: timedelta | None = None)` on spot and perpetual markets, in Classic and Unified Trading Account mode (#448, ADR 0076). With a `timedelta`, the call waits up to that long for the order to be final and returns `filled_qty` as its total unsigned fill; not final in time, `filled_qty` is `None`. `place_orders` takes the same `confirm`, and `confirms_orders()` is `True`. Without `confirm`, placement behaves as in 0.11.0.
2. When confirming, an answer that is already final costs no extra request: a Classic spot synchronous reply with status `done` (a `MARKET` order, or a batch item), a perpetual or UTA `MARKET` order whose one read-back found it done, and an unanswered placement whose `clientOid` lookup found it no longer active. Anything else, including a Classic spot reply still `open` (it reports only what filled on arrival) and every acknowledged-only perpetual or UTA order or batch item, is confirmed by polling `query_order` until the order is no longer active; an order the venue does not know yet is polled on. A resting order waits out `confirm`. A refused order, or a refused batch item, still raises or stays its error, with nothing to confirm.
3. The package ships `py.typed` (#441), so type checkers read its annotations, and `tribulnation.kucoin` lists its public names in `__all__`, so pyright accepts imports of them.

Changed:

1. The tribulnation-sdk floor is now 4.6.0, which adds `confirm` to `Market.place_order`.

Unchanged: every read, the order types and requests, the order paths (REST by default, the trade WebSocket opt-in), cancels and the account modes.

Confirmation is unit-tested against fake typed clients; no confirmed order has been placed live.

Release qualification on 2026-12-08 passed the read suites (private account) and market consistency with typed-kucoin 0.8.0 and typed-core 0.17.0. Committed evidence under `release-evidence/kucoin/` matches pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification passes.
