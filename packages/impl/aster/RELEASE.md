# tribulnation-aster 0.18.0

Requires SDK >=4.7.0 (was >=4.6.0) and typed-aster >=0.8.1 (was >=0.7.0).

Added:

1. `cancel_all_after(after)` on perpetual markets (#475): arms the symbol's
   `countdownCancelAll` countdown, in milliseconds, and `timedelta(0)` disarms it. Each
   perpetual has its own countdown, which cancels only that symbol's orders. `after` rounds
   to the nearest millisecond, and a positive value never rounds to `0`.

Changed:

1. typed-aster 0.8.1 paces market-stream subscribe and unsubscribe frames to 5 a second per
   connection. Aster closes a connection that sends more than 10 messages a second (close
   3002), which made a dropped shared connection resubscribe in a loop.

Release qualification re-recorded the read suites and market consistency. Only
read-only suites ran.
