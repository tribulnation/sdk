# tribulnation-nado 0.3.0

Requires SDK >=4.6.0 (was >=4.2.0), typed-nado >=0.1.0 and typed-core >=0.14 (unchanged).
A minor release: a new `time_in_force` setting, and `place_orders` takes the SDK 4.6.0
`confirm` argument.

Added:

1. `settings['nado']['time_in_force']` (`'ioc'` or `'fok'`, #474) signs a `LIMIT` or
   `MARKET` order immediate-or-cancel (fill what crosses, cancel the rest) or
   fill-or-kill (fill entirely or not at all) instead of its type's default. A
   `POST_ONLY` order with it raises `ValueError` before anything is signed. Without it,
   orders are signed as in 0.2.1.

Changed:

1. `place_orders` takes `confirm` (ADR 0076). Nado cannot confirm orders: any
   `confirm` other than `None` raises `NotImplementedError` before placing, and
   `confirms_orders()` is false. It uses the SDK's `check_confirm`, added in
   tribulnation-sdk 4.6.0, hence the new floor.

Unchanged: every read, order placement without these arguments, cancels and the
public, address and signed account modes. The time in force is unit-tested against
signed order structs only; no IOC or FOK order has been placed live.

README: unchanged.

Release qualification on 2026-12-14, re-recorded after `Market.cancel_all_after` (#475)
reached main, passed the read suites (address account) and
market consistency with typed-nado 0.2.0 and typed-core 0.17.0. Committed evidence
under `release-evidence/nado/` matches pinned Catalogue
`ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification passes.
