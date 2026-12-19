# tribulnation-nado 0.4.0

Requires SDK >=4.6.0, typed-nado >=0.1.0 and typed-core >=0.14, all unchanged.
A minor release: `place_order` and `place_orders` now confirm orders (#499), and a
`MARKET` price is rounded to the tick in the protective direction.

Added:

1. `place_order(order, *, settings, confirm: timedelta | None = None)`, and `confirm` on
   `place_orders` (ADR 0076). With a `timedelta`, the call waits up to that long for
   the order to be final and returns `filled_qty` as its total unsigned fill; not final
   in time, `filled_qty` is `None`. `confirms_orders()` is now true. In 0.3.0
   `place_order` had no `confirm` parameter and `place_orders` raised
   `NotImplementedError` for any `confirm`.
2. Nado replies with the order's digest alone, so confirmation polls the archive: reads
   start after 200 ms and slow to one a second. A `MARKET` order (or any `ioc`/`fok`
   one) the venue did not refuse crossed, so it confirms with its total fill once the
   archive has indexed it; until then it is not read as unfilled. A resting order
   confirms only once archived fully filled. One cancelled unfilled is never archived,
   so its `confirm` waits out the timeout and returns `None`.

Changed:

1. `MARKET` stays what it was: an immediate-or-cancel limit at `price`, the worst
   acceptable, that never rests (ADR 0081). Its `price` is now rounded to the
   product's tick protectively, a buy down and a sell up, in `place_order`,
   `place_orders` and `replace_order`, so an off-tick price is no longer refused with
   `2000`. The rounded price is never worse than the one given, so the order may fill
   less, never at a worse price. `LIMIT` and `POST_ONLY` prices are sent as given.

Why: a hedger needs one call that takes liquidity up to a price and says how much
filled (ADR 0081). Nado already bounded the price; it did not report the fill.

Unchanged: every read, cancels, the `time_in_force`, `reduce_only` and `spot_leverage`
settings, and the public, address and signed account modes. `confirm=None`, the
default, behaves as in 0.3.0 apart from the `MARKET` rounding above. A refusal (an IOC that does not cross, `2056`; below
the 100 USDT0 minimum notional, `2094`; health) still raises `OrderRejected` with
nothing to confirm. Confirmation is unit-tested against a fake typed client; no
confirmed order has been placed live.

README: unchanged.

Release qualification on 2026-12-19 passed the read suites (address account) and market
consistency with typed-nado 0.2.0 and typed-core 0.17.0. Committed evidence under
`release-evidence/nado/` matches pinned Catalogue
`ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification passes.
