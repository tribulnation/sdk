# ADR 0082: Gateway-owned EVEDEX browser sessions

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
lifecycle overrides or owner-signature fallbacks are introduced. The gateway enters
each browser account at start, retrying in the background, and hooks the session to
its login links, so a later revocation prints a fresh link even if nobody opened the
startup one. Links print at most every 5 minutes unless replaced.

Only a refresh answered `401 unauthorized_error`, which EVEDEX returns for a revoked
or logged-out refresh token, clears the pair and requires browser login. Any other
failure (another `401`/`403` such as an edge challenge, `5xx`, network) keeps the pair
and retries with backoff; the unexpired access token is still served meanwhile.
Three consecutive refresh rejections (`AuthError`) with the access token already
expired also clear the pair and request a login, so an unrecognized rejection cannot
keep a dead pair forever; a network or server error restarts that count. A
pair restored at start is identity-checked before first use, and an outage at start
leaves that check to the renew loop instead of failing entry. A pair that belongs to
another wallet, found at start or later, is removed and a wallet login is requested;
an API key of another wallet is a configuration error and fails entry. One-time links and
challenges expire; a pending challenge is reused for its wallet and cannot be
replaced by another wallet for a minute. Origin/Host checks do not trust forwarded
headers. Reports never build a browser session nor take the file lease; they read
with the API key.

## Consequences

The optional session enables delegate private streams only. Order writes, cancels
and REST reads use the One-Click key and the API key and do not wait on the owner
session, so an Auth outage or a revoked login does not block hedges or closes. A
`401 unauthorized_error` sent by a faulty Auth service cannot be told apart from a
revocation and still clears the pair. A process that reads through a `MarketSDK`
market, not a Report, still builds the session and needs the lease. JWT refresh is
automatic, but does not update an open WebSocket subscription in place. Reopening
uses a current token and retries an expired subscribe once. Broken streams propagate;
consumer reconciliation remains necessary and exactly-once delivery is not claimed.
Injected EOA wallets are supported first; actual SIWE domain acceptance and private
fills through expiry/reconnection remain manual acceptance tests. No release version
is selected until compatible dependencies exist.
