# tribulnation-deribit 0.8.0

Requires SDK >=5.0.0,<6 (was >=3.0.0) and typed-deribit >=0.3.0 (unchanged).

A minor release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)). This
package places no orders; its only change for SDK 5 is the `confirm` parameter on
`place_order`.

Changed:

1. `place_order` takes SDK 5's `confirm` parameter and still raises
   `NotImplementedError`, with or without it: the adapter reads public data only.
2. The package ships `py.typed`, and its top-level `__init__` lists its public names
   (`DeribitMarket`, `Earn`, `Report`, `Wallet`) in `__all__`, so type checkers read its
   annotations and pyright accepts imports of them.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[deribit]"`; never upgrade the SDK alone. Releases
before this one set no upper bound on tribulnation-sdk, so pip lets SDK 5.0.0 in next to
them. None of them places orders, so nothing is sent twice. From 0.3.0 their
`place_order` takes no `confirm`; SDK 5.0.0 passes `confirm` on every placement through
its exchange, venue and markets shortcuts and `place_orders`, so there they raise
`TypeError` (`place_orders` returns it per order) before anything is sent. A direct call
still raises `NotImplementedError`. This release requires `<6`, so the next major SDK
cannot slip in under it.

Unchanged: bulk `perp_stats()` (0.7.2) and every read.

Release qualification on 2026-12-21 passed the read suites (25 passed: 22 public on
mainnet and 3 private Report on testnet; 38 excluded) and market consistency (417 pass,
2 deferred) with tribulnation-sdk 5.0.0 against pinned Catalogue
`ae579e546653a998abe87996be09e12ad06f5cf3` (account `deribit_public`, `public` mode on
mainnet; Report on account `deribit_testnet` on testnet only, so mainnet private-account
behavior is unverified); only read-only suites ran.
