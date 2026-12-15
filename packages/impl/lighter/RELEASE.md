# tribulnation-lighter 0.17.0

Requires SDK >=4.7.0 (was >=4.6.0) and typed-lighter >=0.4.1 (was >=0.3.2).

Added:

1. `cancel_all_after(after)` on every market (#475): schedules Lighter's account-wide
   cancel-all (`ScheduledCancelAll`) `after` from now, and `timedelta(0)` aborts it. When it
   fires, every open order of the account is cancelled, not only that market's. Lighter
   takes a time at least 5 minutes ahead, so `after` must be at least 301 s (`BadRequest`
   otherwise). It is sent through the client's nonce manager, like other transactions.
2. `volume_quota(*, ttl=None)` on the perpetual and spot exchanges (#479, ADR 0078): the
   account's volume-earned action budget, `None` on a Standard account. With a `ttl`,
   the quota the last order reply reported answers while it is that fresh; otherwise
   `accountLimits` is read. The quota is the L1 address's, shared by its sub-accounts,
   and both exchanges answer the same.

Fixed:

1. `set_leverage` on an isolated-only market (`market_margin_mode` 1 in
   `orderBookDetails`, such as FOLKS) sends isolated margin. Lighter rejected the cross
   margin mode it sent before with code 21613 (#480).

Release qualification re-recorded the read suites and market consistency. Only
read-only suites ran.
