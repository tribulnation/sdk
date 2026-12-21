# ADR 0083: `confirm` is a `place_order` parameter, and nothing more

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed
2. Date: 2026-12-19
3. Supersedes: [ADR 0076](0076-confirmed-order-placement.md). Amends: decision 4 of
   [ADR 0081](0081-market-orders-price-protected.md), whose `confirm` is now on the
   abstract `place_order`

## Context

[ADR 0076](0076-confirmed-order-placement.md) added `place_order(..., confirm=timedelta)`
and, around it, public API on `Market`: `confirms_orders()`, `confirm_order` and
`confirm_orders`, the `placement_final` and `final_fill` hooks, the
`CONFIRM_FIRST_POLL` / `CONFIRM_MAX_POLL` tuning attributes, and module functions
(`check_confirm`, `place_on`, `place_many_on`) the shortcuts and the gateway placed
through. The abstract `Market.place_order` had no `confirm`, so callers reached it
through those functions and an `Any` cast. Since [ADR 0081](0081-market-orders-price-protected.md)
every venue that trades confirms, so the capability check guards nothing a caller
needs. The parameter is the contract; the rest is API to learn, document and keep
stable for one keyword argument.

## Decision

1. The public API is `Market.place_order(order, *, settings={}, confirm: timedelta |
   None = None)` and `Market.place_orders(orders, *, settings={}, confirm: timedelta |
   None = None)` on the abstract `Market`, typed; every implementation takes them.
   With `confirm` set, the call waits up to that long for the order to be final and
   `OrderResponse.filled_qty` is its final unsigned total fill, or `None` if it was not
   final in time. The meaning is ADR 0076's decision 1 and 2, unchanged.
2. Removed from the public API: `Market.confirms_orders`, `confirm_order`,
   `confirm_orders`, `placement_final`, `final_fill`, `CONFIRM_FIRST_POLL`,
   `CONFIRM_MAX_POLL`, and the module functions `check_confirm`, `place_on` and
   `place_many_on`.
3. Venue implementations confirm with three functions in `tribulnation.sdk.util`, not
   part of the user-facing API. `wait_final(response, read, timeout)` polls a venue's
   `read` (the order's final unsigned fill, or `None` while not final) on one schedule
   for every venue, the first read after 100 ms and the wait doubling up to 1 s, and
   returns `response` with that fill. Every failed read is logged with its traceback
   and retried until the deadline, so the placement response is never lost.
   `inactive_fill(market, id)` is the common `read`: the fill once `query_order` shows
   the order no longer active. `confirm_each` confirms each order of a batch placement
   concurrently. Each venue decides in its own `place_order` whether its reply is
   already final, and passes its own `read` where `inactive_fill` is not its finality
   rule; poll timing is not tunable per venue. The default `place_orders` places and
   confirms each order concurrently.
4. Markets that do not trade (Binance, Bitget spot, Deribit, MEXC perpetuals) keep
   raising `NotImplementedError` from `place_order`, whatever `confirm` is.
5. `TradingMarkets`, `TradingVenue`, `Exchange` and the gateway server pass `confirm`
   straight to `place_order` / `place_orders`.

## Alternatives considered

1. Keep ADR 0076's helpers public: they let a venue confirm in one line, but put six
   names and two tuning attributes on every `Market` for one keyword argument, and a
   capability check no trading venue fails.
2. A default `confirm` on the abstract `Market` that polls `query_order`: it would
   hide each venue's finality rule (Nado's archive, dYdX's `good_til_block`, status
   sets, Lighter's index lag) behind a hook again.

## Consequences

1. SDK 5.0.0, a major release: venue packages built on the removed API break against
   it, and every venue package is re-released requiring `tribulnation-sdk>=5,<6`; the
   SDK's extras require those releases.
2. Per-venue finality rules are as in ADR 0076's consequences 1 to 3, now inside each
   venue's `place_order`. Poll timing is no longer per venue: every venue polls on
   decision 3's one schedule.
3. The `place_order` reply no longer carries ADR 0076's `confirmed` flag, which only
   told a proxy whether a gateway older than 4.6 had ignored `confirm`. Run gateway and
   proxy on 5.x: a 4.6 or 4.7 proxy reads a 5.0 gateway's confirmed fill as `None`
   (unknown), and a gateway older than 4.6 ignores `confirm`, so a 5.0 proxy would
   read its placement reply as final.
