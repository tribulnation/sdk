# ADR 0074: Per-venue SDK account and factory modules count only for their venue

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: accepted; amends [ADR 0033](0033-change-scoped-release-evidence.md).
2. Date: 2026-11-30

## Context

ADR 0033 counts every file under the SDK package's source as shared, so it affects
every venue. Each venue's account configuration and its Market, Earn, Wallet and
Report factories lived in shared files (`impl/accounts.py`, `impl/market.py`,
`impl/earn.py`, `impl/wallet.py`, `impl/report.py`). The SDK 4.5.0 release only
added `order_transport` to `accounts.Kucoin` and passed it on in KuCoin's Market
factory, yet it needed fresh live evidence for all 20 venues. That code cannot
change any other venue's behavior: one venue's account class and factories are
only used for accounts whose `venue` selects them.

## Decision

1. Each venue's account classes live in `tribulnation/sdk/impl/accounts/<module>.py`
   and its factories in `tribulnation/sdk/impl/factories/<module>.py`, where
   `<module>` is the venue's package directory name with `-` replaced by `_`
   (`margin-trade` is `margin_trade`; `Evm` belongs to `ethereum`). A change to one
   of these modules affects only that venue.
2. Code every venue shares stays shared: `impl/accounts/base.py` (environment-variable
   resolution, `VenueId`, `BaseAccount`, `VenueAccount`, `load_accounts`) and the
   SDK classes in `impl/market.py`, `impl/earn.py`, `impl/wallet.py` and
   `impl/report.py` (accounts mapping, loading, venue caching and lookup). Any
   other file in the venue-module directories, including files in subdirectories,
   is also treated as shared.
3. Wiring is outside every venue's scope: `impl/accounts/__init__.py` (imports, the
   `Account` union and re-exports), `impl/factories/__init__.py`, and the `.py`
   files directly in `impl/dispatch/`. A dispatch file holds one class with each
   per-venue method of an SDK class (`MarketSDK.kucoin` and so on). Each method only
   delegates to its venue's factory module, and `dispatch` only matches
   `account.venue` to those methods. Public import paths and per-venue methods are
   unchanged.
4. A structural test, `packages/sdk-dev/test/test_venue_scope_structure.py`, makes
   the exclusion safe. Wiring files may contain only imports, the `Account` type
   alias, attribute annotations without values, and single-statement delegations
   or the venue match. A delegation's account class must come from the same
   venue's account module. Every matched venue must be one that the routed
   account class accepts. Venue modules may not import another venue's modules,
   another venue's package or the wiring. Every module in these directories must
   be named after a venue package.
5. The same boundaries apply to source and installed-package fingerprints. The
   installed SDK is filtered for the venue being qualified rather than the SDK's
   own name. Fingerprint and manifest schema version 3 marks the changed boundary.
   Schema-2 reports are rejected, not relabeled or rehashed.
6. This migration moves code out of shared files, and deleting a shared file is
   a change relevant to every venue. The next SDK release therefore needs fresh
   evidence for every venue. After that, a venue-module-only change needs only
   that venue's evidence.

## Alternatives considered

1. Keep the per-venue methods and the dispatch in the shared SDK classes: changing
   one venue's routing or method signature would still require every venue.
2. Count the wiring as shared: safe, but any edit to one venue's routing or entry in
   the `Account` union would again require all 20 venues. The structural test
   prevents behavior from hiding there.
3. Map changes to venues by reading Python imports at release time: precise, but
   the release planner runs with only `packaging` installed and must stay a pure
   path rule shared by CI, publication and fingerprints.

## Consequences

A KuCoin-only account or factory change, like SDK 4.5.0's, now requires only KuCoin
evidence. A wiring mistake that routes a venue to another venue's factory, or a
default hidden in the wiring, fails the offline structural test rather than live
evidence. An import-time error in any venue module still breaks importing the
SDK. Offline tests and type checks catch that; live evidence for other venues
would not add coverage. Adding a venue still changes shared files such as
`VenueId` in `base.py`, so it still requires every venue.
