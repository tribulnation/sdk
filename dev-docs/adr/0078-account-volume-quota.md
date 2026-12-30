# ADR 0078: `Exchange.volume_quota`: the account's volume-earned action budget

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented in the SDK, gateway, Lighter and Hyperliquid, not
   release-verified; decision 5 amended by [ADR 0096](0096-gateway-refusals-and-client-timeout.md)
2. Date: 2026-12-15

## Context

Lighter and Hyperliquid budget an account's order actions by its trading volume. A
Plus or Premium Lighter account spends one quota per order create, modify or
cancel-all transaction, earned by volume and shared by every sub-account of its L1
address; Standard accounts are not subject to it. A Hyperliquid address may send one
`/exchange` request per USD traded, plus a starting buffer, and is throttled to one
request every 10 seconds past it. An account that runs out cannot quote, so a strategy
wants to watch the budget, per account, cheaply and without ever blocking on it.

Lighter reports the remaining quota on every `sendTx`/`sendTxBatch` reply, which the
adapter already logged, and on `accountLimits` (with the cap trading refills it to).
Hyperliquid reports it on the `userRateLimit` info request.

## Decision

1. `Exchange.volume_quota(*, ttl=None) -> VolumeQuota | None`, an account read on
   every exchange: the quota is the account's, so every exchange of one account answers
   the same. It is not a market method and is not on `TradingVenue`/`TradingMarkets`.
2. `VolumeQuota` is a frozen dataclass: `remaining` and `observed_at` required; `cap`,
   `used` (venue units, `int`) and `volume` (USD, `Decimal`) `None` when unknown. Units
   are the venue's (Lighter quota, Hyperliquid requests); the SDK does not convert.
3. `None` means the account has no volume quota: the default, venues without one, and a
   Lighter Standard account. A failed read raises the SDK's errors and never answers
   `None`.
4. `ttl` follows ADR 0054: `None` asks the venue afresh; a `timedelta` accepts an
   answer up to that old. On Lighter that includes the quota the account's latest order
   reply reported, once an `accountLimits` read in the last 10 minutes has established
   the account's tier enforces a quota, so a gauge of a trading account sends a request
   only that often, and a tier or cap change shows within it.
5. Gateway: an exchange-addressed `volume_quota` request. A gateway that predates it
   cannot decode it and answers nothing, so the proxy waits `VOLUME_QUOTA_TIMEOUT`
   (10 s) and then answers `None`, as for a venue without a quota, with a warning.
   Errors the gateway answers are raised as usual.

## Alternatives considered

- **Raise `NetworkError` on any silence, as `cancel_all_after` does.** Right for a dead
  man's switch, whose state is then unknown; a gauge would instead fail on every read
  for as long as an older gateway runs.
- **Tell an older gateway from a stuck one** (a bounded server reply plus a probe
  request after the silence, remembering the verdict per connection). Exact, but a
  lot of connection state for a gauge read; a stuck gateway already fails every other
  call, so reading it as "no quota" here costs nothing more. Chosen instead: `None`
  on any silence.
- **A capability flag in an existing reply.** Deterministic, but every client would
  resolve and cache capabilities before its first read, and an older gateway still
  omits the flag, which needs the same fallback.
- **A field on `Fees` or `Rules`.** The quota is account-wide, changes with every order
  and has its own staleness; it fits neither.

## Consequences

- New base-class method: adapters overriding it need the SDK release that adds it, and
  Lighter's `accountLimits` fields need the typed-lighter release that adds them.
- Every read through an older gateway takes `VOLUME_QUOTA_TIMEOUT` (10 s) before
  answering `None`; a stuck gateway also reads as `None`. Readers should call it off
  their hot path.
- Lighter's `volume_quota` needs an API key or a read-only auth token; address-only
  accounts raise `AuthError`. Hyperliquid reads the account's address and does not
  report the separate, higher cancel limit.
- The Lighter fields are documented but were not yet seen in live answers. The tier
  alone decides whether the account has a quota; a Plus or Premium answer without
  `volume_quota_remaining` answers the last order reply's quota, or raises `ApiError`
  before any order reply reported one.
