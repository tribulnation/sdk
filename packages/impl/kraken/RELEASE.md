# tribulnation-kraken 0.10.1

Requires SDK >=4.6.0 and typed-kraken >=0.6.1, unchanged.

Fixed:

1. Perpetual `fees()` raised `ValueError: Kraken instrument PF_... has no known fee schedule ()` for every perpetual once a process loaded instruments: Kraken dropped `feeScheduleUid` from `GET /instruments` on 2026-12-10. Kraken's Futures fee schedules stopped reflecting the fees charged on 2026-06-22, and `/feeschedules/volumes` has returned no volumes since 2026-12-03; the documented replacement, Spot `TradeVolume`, needs a Spot API key, which a Futures-only account lacks. `fees()` now returns Kraken's first derivatives tier, 0.02% maker and 0.05% taker (the same for crypto, FX and RWA perpetuals), without a request. An account past $5M of 30-day futures volume pays less than that.

Every other method is unchanged.

Release qualification on 2026-12-11 passed the read suites (private account: a read-only Futures key and a Spot key) and market consistency with typed-kraken 0.6.2. Committed evidence under `release-evidence/kraken/` matches pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification passes.
