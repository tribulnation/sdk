# ADR 0097: Several gateways, each serving some accounts

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: accepted; implemented, not release-verified
2. Date: 2026-12-29
3. Amends: [ADR 0032](0032-sdk-gateway.md) (one gateway per config file).

## Context

A gateway handles every venue in one Python thread, so one busy venue delays the orders and
books of all the others.

## Decision

1. Any table inside `[gateway]` is one more gateway, with its own `socket` and `accounts`.
   `[gateway]` itself serves every account that none of them lists, as before.
2. `tn gateway` starts the default gateway and `tn gateway <name>` a named one. Each is its
   own process.
3. `ProxySDK.load(path)` picks the gateway by the account, the first part of every ID. It is
   a plain lookup: a gateway that is down is an error for its accounts, and no other is
   tried. It connects on the first request, so entering the client needs no gateway up.
   `ProxySDK.at(url)` is unchanged.
4. A gateway that cannot be reached raises `NetworkError`, saying that nothing was sent. A
   connection that drops before the reply raises it too, with the outcome unknown.
   `GatewayError` is left for a gateway of another protocol version.
5. An unknown account, one in two gateways, and two gateways on one socket are refused at
   load.

## Alternatives considered

- **Fall back to another gateway.** Two processes would trade one account, each with its own
  streams, caches and rate limits.
- **One command that starts them all.** A process manager already restarts and logs separate
  processes.

## Consequences

- Each gateway costs about 100 MB of memory.
- Venues limit requests per machine and gateways do not share that count, so all accounts of
  a venue belong in one gateway. This is documented, not enforced.
- `venues()` needs every gateway up.
