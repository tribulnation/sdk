# tribulnation-bitget 0.16.1

Requires SDK >=4.6.0 and typed-bitget >=0.6.2, both unchanged. A patch release: fewer
account reads when many markets of one client start together (#490).

Changed:

1. `fees()` keeps each symbol's rates for the client. Later calls on any market of the
   same client reuse them, and concurrent calls share one request. `fees(refetch=True)`
   asks Bitget again and stores the new answer.
2. A `perp` market's `leverage(ttl=...)` reads the UTA `account.settings` through one
   read shared by every market of the client: an answer younger than `ttl` is reused,
   and concurrent reads with a `ttl` share one request. Without a `ttl` it reads
   afresh, as in 0.16.0. `set_leverage()` drops the stored answer, so the next
   `leverage()` reads the new setting.

Why: in a gateway, tasks that restart together each sent their own fee-rate and
settings requests, and Bitget answered some of them with 429. They now share them.

Unchanged: `margin` markets' `leverage()`, every other read, order placement, cancels
and the Classic and UTA account modes. A fee schedule that changes while a client runs
is seen only after `fees(refetch=True)` or by a new client.

Release qualification on 2026-12-17 passed the read suites and market consistency
(account `bitget_uta`). Committed evidence under `release-evidence/bitget/` matches
pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release
verification passes. The shared reads are unit-tested against a fake typed client
(`test_shared_reads.py`).
