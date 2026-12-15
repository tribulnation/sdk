# tribulnation-binance 0.10.0

Requires SDK >=4.7.0 (was >=3.0.0) and typed-binance >=1.6.0 (unchanged).

Added:

1. `cancel_all_after(after)` on USD-M perpetual markets (#475): arms the symbol's
   `countdownCancelAll` countdown, in milliseconds, and `timedelta(0)` disarms it. Each
   contract has its own countdown, which cancels only that symbol's orders. The request
   mirrors Aster's verified one; like the other private USD-M endpoints, it has not been
   run against an account with USD-M Futures access.
2. The package ships `py.typed`, and its public names are exported explicitly, so type
   checkers read its annotations.

Release qualification re-recorded the read suites and market consistency. Only
read-only suites ran.
