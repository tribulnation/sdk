# tribulnation-hyperliquid 0.24.0

Requires SDK >=4.7.0 (was >=4.6.0) and typed-hyperliquid >=2.6.0 (unchanged).

Added:

1. `cancel_all_after(after)` on spot and perpetual markets (#475): sets the account's
   `scheduleCancel` time `after` from now, and `timedelta(0)` clears it. When it fires,
   every open order of the account is cancelled, not only that market's. `after` must be
   at least 6 s (`BadRequest` otherwise). Hyperliquid counts each firing against a limit of
   10 a day (reset at 00:00 UTC), and may refuse the action until the account has traded
   enough volume; that gate is not verified on mainnet.
2. `volume_quota(*, ttl=None)` on the perpetual and spot exchanges (#479, ADR 0078): the
   requests the account may still send to `/exchange` before Hyperliquid throttles it,
   from `userRateLimit`. `remaining` is `cap + surplus - used`, never below zero. Cancels
   have a higher limit of their own, not reported here.

Release qualification re-recorded the read suites and market consistency. Only
read-only suites ran.
