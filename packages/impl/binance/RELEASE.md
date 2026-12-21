# tribulnation-binance 0.11.0

Requires SDK >=5.0.0,<6 (was >=4.7.0) and typed-binance >=1.6.0 (unchanged).

A minor release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)). This
package places no orders, so its behaviour does not change with SDK 5; only the
`place_order` signature does.

Changed:

1. `place_order` on spot and USD-M perpetual markets takes SDK 5's `confirm` parameter
   and still raises `NotImplementedError`, with or without it.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[binance]"`; never upgrade the SDK alone.
tribulnation-binance 0.10.0 and earlier set no upper bound on tribulnation-sdk, so pip
lets SDK 5.0.0 in next to them. None of them sends an order: their `place_order` takes
no `confirm` and raises `NotImplementedError` when called directly, and SDK 5.0.0 passes
`confirm` on every placement through its exchange, venue and markets shortcuts and
`place_orders`, so there they raise `TypeError` (`place_orders` returns it per order)
before anything is sent. None can place an order twice. This release requires `<6`, so
the next major SDK cannot slip in under it.

Unchanged: `cancel_all_after` on USD-M perpetuals (0.10.0) and every read.

Release qualification on 2026-12-21 passed the read suites (32 passed, 31 excluded) and
market consistency (3930 pass, 225 deferred, 2 unavailable) with tribulnation-sdk 5.0.0
against pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account `binance`,
`private` mode); only read-only suites ran.
