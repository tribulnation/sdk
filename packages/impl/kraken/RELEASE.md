# tribulnation-kraken 0.10.1

Requires SDK >=4.6.0 and typed-kraken >=0.6.1, unchanged.

Fixed:

1. Perpetual `fees()` raised `ValueError: Kraken instrument PF_... has no known fee schedule ()` for every perpetual once a process loaded instruments: Kraken dropped `feeScheduleUid` from `GET /instruments` on 2026-12-10. Kraken's Futures fee schedules stopped reflecting the fees charged on 2026-06-22, and `/feeschedules/volumes` has returned no volumes since 2026-12-03; the documented replacement, Spot `TradeVolume`, needs a Spot API key, which a Futures-only account lacks. `fees()` now returns Kraken's first derivatives tier, 0.02% maker and 0.05% taker (the same for crypto, FX and RWA perpetuals), without a request. An account past $5M of 30-day futures volume pays less than that.

Every other method is unchanged.
