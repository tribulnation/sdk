# ADR 0096: The gateway answers requests it cannot read, and clients time out

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: accepted; implemented, not release-verified
2. Date: 2026-12-29
3. Amends: [ADR 0078](0078-account-volume-quota.md) (decision 5: `volume_quota` through a
   gateway that predates it).

## Context

A gateway dropped any frame it could not decode and answered nothing, so a client newer than
its gateway, or one sending a bad field, waited for ever. Only `cancel_all_after` (30 s) and
`volume_quota` (10 s, then `None`) had a timeout of their own. An order had none.

## Decision

1. The gateway answers a frame it cannot decode with a `ValueError`, if the frame has a
   readable string `id`: `end` when its `tag` ends in `_stream`, which is what a stream's
   client listens to, else `err`. New stream requests must keep that suffix. The answer never
   quotes the frame. Without an `id`, the gateway only logs.
2. `ProxySDK.at(url, timeout=timedelta(minutes=1))` is one timeout for connecting and for
   every request. `None` waits for ever. An order's `confirm` is added to it. An open stream is not timed.
3. A request that times out raises `NetworkError` and says that its outcome is unknown. The
   proxy never sends it again: an order may be live.
4. `cancel_all_after` and `volume_quota` have no timeout of their own.

## Alternatives considered

- **A timeout per method.** More to know and to keep right, for no request that needs it.
- **Keep `None` for `volume_quota` on silence.** It hides a stuck gateway, and gateways now
  answer requests they do not know.

## Consequences

- `cancel_all_after` can take a minute to fail instead of 30 s. Clients that need to know
  sooner set a shorter timeout.
- `volume_quota` through a gateway that predates it (SDK 4.6 and earlier) raises
  `NetworkError` after the timeout, no longer `None` after 10 s.
- A history window that takes longer than the timeout now fails: raise the timeout.
- The protocol version stays v2: clients already handle `err` and `end`.
