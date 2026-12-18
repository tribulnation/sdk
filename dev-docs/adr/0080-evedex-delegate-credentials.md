# ADR 0080: EVEDEX delegated trading credentials

1. Status: proposed; implemented, not live-verified
2. Date: 2026-12-13

## Context

EVEDEX authorizes an OCT EVM signer separately from API-key account authentication.
An OCT signer must never be treated as the owner's login wallet. The ordinary fills
socket requires a JWT; the API-key session in the official SDK supplies no such token.

## Decision

Accept explicit delegate_private_key, owner_address and api_key throughout account
configuration, factories and venue construction. Resolve no implicit owner key in
this mode. Delegate credentials require a Typed client that validates API identity
and delegate registration and blocks nontrading actions. Owner mode is unchanged.

Refuse private trades_stream in delegate mode before connecting. REST history with
IDs remains available, but time-window/offset polling alone has no durable consumer
acknowledgement boundary. In-memory deduplication can duplicate fills after a crash;
advancing a persisted cursor before delivery can miss them. Delayed indexing and
history retention also need a supported bound. We cannot promise exactly-once
reconciliation without application persistence and an acknowledgement protocol.

## Consequences

REST order management is available without the owner's private key. Consumers that
require a private fills stream must keep delegate mode disabled until they implement
and verify durable reconciliation or a supported delegated socket authentication.
No automatic owner login or JWT export is introduced. No release version is selected
by this feature; integration testing uses the dependent Typed change locally.

Amended by [ADR 0081](0081-browser-owned-evedex-session.md): optional explicit browser
sessions can supply private-stream authentication; delegate-only mode still refuses it.
