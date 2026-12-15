# tribulnation-kraken 0.11.0

Requires SDK >=4.7.0 (was >=4.6.0) and typed-kraken >=0.6.1 (unchanged).

Added:

1. `cancel_all_after(after)` on Spot markets (#475): sets the account's
   `CancelAllOrdersAfter` timer, and `timedelta(0)` disarms it. It is account-wide: when it
   fires, it cancels every Spot order of the API key's account. Kraken takes whole seconds
   from 1 to 86399; any other `after` raises `BadRequest`.

Release qualification re-recorded the read suites and market consistency. Only
read-only suites ran.
