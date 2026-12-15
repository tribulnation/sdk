# ADR 0079: Wallet reads are not release evidence

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: accepted
2. Date: 2026-12-15
3. Amends: [ADR 0013](0013-all-read-suites-release-gate.md). Supersedes
   [ADR 0027](0027-bitget-withdrawal-suspension.md).

## Context

ADR 0013 made every supported read-only suite, Wallet included, required release
evidence. The Wallet interface is planned for removal from the SDK. Meanwhile its
checks block releases for reasons unrelated to the change being released: a core
release re-records every venue, and a read-only key without the venue's
funding or withdrawal permission fails `withdrawal_methods`, as Bitget's venue-wide
withdrawal suspension did before (ADR 0027).

## Decision

1. `sdk-dev test surfaces` no longer records Wallet checks, and the verifier no
   longer expects them, for every venue. Earn, Report, Market and the
   Bitget-specific suites stay required as in ADR 0013.
2. The Wallet suite stays runnable for diagnostics with `sdk-dev test wallet`.
3. The dated Bitget withdrawal exclusion (`venue_withdrawals_suspended`) and its
   report summary go with it: it applied only to a Wallet check, and it lapsed on
   2026-10-09.

## Consequences

Released Wallet implementations are no longer release-verified. Because the
verifier changed, every read-suite and consistency report must be recorded again
against the new candidate. Removing the Wallet interface itself is separate work.
