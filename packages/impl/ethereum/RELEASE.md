# tribulnation-ethereum 0.7.0

Requires SDK >=5.0.0,<6 (was >=2.0.2) and web3, httpx, pydantic, typed-ethereum >=0.2.0,
typed-alchemy >=2.1.0, typed-etherscan >=0.4.0 and typed-moralis >=0.3.0 (unchanged).

A minor release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)). SDK 5
changes the signature of `place_order`; this package places no orders and implements no
`place_order`, so that change does not touch it.

Changed:

1. The package ships `py.typed`, and its package `__init__` modules that re-export names
   list them in `__all__` (including `Network` in `tribulnation.ethereum.reporting`, the
   same typed-ethereum type as before), so type checkers read its annotations and
   pyright accepts imports of them.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[ethereum]"`; never upgrade the SDK alone.
tribulnation-ethereum 0.6.1 and 0.6.2 require `tribulnation-sdk>=2.0.2` and 0.6.0
requires `tribulnation-sdk>=2.0.0`; none has an upper bound, so pip lets SDK 5.0.0 in
next to them. This release requires `<6`, so the next major SDK cannot slip in under it.

Unchanged: every report and read.

Release qualification on 2026-12-21 passed the read suites (3 passed) with
tribulnation-sdk 5.0.0 against pinned Catalogue
`ae579e546653a998abe87996be09e12ad06f5cf3` (account `ethereum`, `private` mode); only
read-only suites ran.
