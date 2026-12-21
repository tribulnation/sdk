# ADR 0076: Confirmed order placement

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: superseded by [ADR 0083](0083-confirm-is-a-place-order-parameter.md); amended by
   [ADR 0081](0081-market-orders-price-protected.md)
2. Date: 2026-12-08

## Context

A hedger or taker placing an IOC needs one number: how much filled, once the order is
done. `OrderResponse.filled_qty` cannot always give it. Lighter, dYdX, Evedex, Bitget
and Kraken spot answer before matching (`None`); an Aster perpetual `RESULT` reply can
be `NEW` with `executedQty` 0, which reads as "filled 0" though the order is still
live; Hyperliquid, margin.trade and Kraken Futures answer after matching. Callers today
re-implement "poll until done" per venue, or read a non-final reply as final.

## Decision

1. `place_order(order, *, settings, confirm: timedelta | None = None)`. `None` places as
   before. A `timedelta` waits up to that long after placement for the order to be
   final (no longer active) and returns the response with `filled_qty` its total
   unsigned fill. Not final in time, `filled_qty` is `None`, as for any unconfirmed
   placement: the order was placed, its fill is unknown. `place_orders` and the
   ID-addressed `TradingMarkets`, `TradingVenue` and `Exchange` shortcuts take the same
   parameter.
2. Confirmation is meant for immediate orders; a resting order waits out `confirm`.
3. Venues keep implementing `place_order`. The abstract `Market.place_order` has no
   `confirm`, so venues that do not confirm type-check unchanged. A venue that confirms
   adds `confirm` and returns `Market.confirm_order(order, response, settings=..., timeout=confirm)` (bulk:
   `confirm_orders`). The helper answers at once when `filled_qty` is set and
   `placement_final(order, response, settings=...)` is true; otherwise it polls
   `final_fill` (by default `query_order` until inactive), first after
   `CONFIRM_FIRST_POLL`, the wait doubling up to `CONFIRM_MAX_POLL`, which venues tune
   to their rate limits. A failed read is retried until the deadline (the last one is
   logged); it never loses the response or its id. Each read gets at least
   `CONFIRM_MAX_POLL`, so the call may end that much past `confirm`.
4. `confirms_orders()` is true when the market's `place_order` takes `confirm` and it
   overrides `query_order` (the default scans `open_orders` and cannot see finished
   orders). Asking a market that cannot confirm raises `NotImplementedError` before
   anything is placed; the shortcuts and the default `place_orders` pass `confirm` only
   when set.
5. The gateway carries it as `confirm`, in seconds, on `place_order` requests, omitted
   when `None`, so unconfirmed traffic is byte-for-byte unchanged; it must be 0 to 60.
   The gateway's own market confirms and replies `confirmed: true`; a client that gets a reply without it
   (an older gateway) returns `filled_qty` `None`.

## Alternatives considered

1. `confirm=True, timeout=...` with overloads returning a `ConfirmedOrder`, an
   `Unconfirmed` exception on timeout, and venues moved to an abstract `submit_order`
   behind an `__init_subclass__` adapter for released packages. It puts a non-`None`
   fill in the type, but costs a new exception and gateway error data, overloads on
   five methods and a placement split in every venue, while a `None` fill already
   means "unknown" to callers. Rejected as heavier.
2. A separate `place_and_confirm` method: two ways to place, and two signatures for
   the gateway, for one difference in waiting.
3. A class flag declaring "placement reply final": the reply is final per order (IOC
   or not, `RESULT` status or not), so `placement_final` receives the order, response
   and settings.
4. Confirming through order streams: cheaper on Lighter and Evedex, but needs a
   subscription per market before placement. Venues may add it later behind the same
   parameter.

## Consequences

1. Confirming venues: Hyperliquid, margin.trade and Kraken Futures answer IOC/`MARKET`
   from the reply; Aster perpetuals only for `FILLED`/`CANCELED`/`EXPIRED`/`REJECTED`;
   KuCoin and Bitget (perpetual, margin) from a reply or read-back that found the
   order done; RISEx from its mined reply; Bit2Me from a `filled` or `cancelled`
   reply; Kraken spot, Lighter, Evedex, Bybit, Nado, Extended, GRVT, MEXC spot and
   Coinbase poll. dYdX confirms short-term orders by the indexer height passing
   `good_til_block`, since its indexer drops unfilled short-term orders, and stateful
   orders once `FILLED` or `CANCELED`.
2. Every venue that trades confirms ([ADR 0081](0081-market-orders-price-protected.md)
   added the last ones). Binance, Bitget spot, Deribit and MEXC perpetuals do not
   place orders. A venue overriding `place_orders` takes `confirm` there.
3. Polling costs one `query_order` per poll, about a dozen over 5 s; bulk confirms
   poll concurrently, which a Standard Lighter account's 60 requests a minute limits.
4. Release note: Evedex `filled_qty` on a sell is now unsigned, as on every venue
   (it was negative).
