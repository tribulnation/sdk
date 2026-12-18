# ADR 0081: Gateway-owned EVEDEX browser sessions

1. Status: proposed; offline implemented and tested, live wallet/fills verification pending
2. Date: 2026-12-18
3. Amends: [0080](0080-evedex-delegate-credentials.md)

## Context

OCT trading authority and account login are separate. A persisted owner refresh token
can renew without another signature, but carries broad account permissions. Gateway
and Engine users on a VM need one wallet interaction and unattended subsequent starts,
without storing the owner signing key there.

## Decision

Opt in with `login = "browser"`, explicit delegate credentials and `session_file`.
The gateway owns a separate loopback HTTP listener configured by `[auth.browser]`.
Engine forwards the same configuration to that implementation. A browser signs the
server-issued SIWE message; tokens go only to the backend after signature and
JWT/API-key account-identity checks. File state is bound to account/environment,
private, atomically replaced and leased to one process. Owner mode remains unchanged.

Session ownership follows `SDK.resources`: client first, persisted session second;
renewal and the file lease stop before the client's HTTP pool closes. No venue
lifecycle overrides or owner-signature fallbacks are introduced. A rejected refresh
requires browser login; transient failures retain the pair. One-time links and
challenges expire, and origin/Host checks do not trust forwarded headers.

## Consequences

The optional session enables delegate private streams and gates new signed writes
when no valid login exists. Cancels and REST reads still use the API key. JWT refresh
is automatic, but does not update an open WebSocket subscription in place. Reopening
uses a current token and retries an expired subscribe once. Broken streams propagate;
consumer reconciliation remains necessary and exactly-once delivery is not claimed.
Injected EOA wallets are supported first; actual SIWE domain acceptance and private
fills through expiry/reconnection remain manual acceptance tests. No release version
is selected until compatible dependencies exist.
