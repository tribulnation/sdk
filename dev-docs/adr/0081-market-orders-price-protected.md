# ADR 0081: MARKET orders are price-protected and immediate

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; decision 4 amended by [ADR 0083](0083-confirm-is-a-place-order-parameter.md);
   amended for Variational by [ADR 0090](0090-variational-market-orders.md) (proposed)
2. Date: 2026-12-18
3. Amends: the `Market.place_order` contract and
   [ADR 0076](0076-confirmed-order-placement.md)'s list of venues not yet confirming.

## Context

A hedger wants one call that takes liquidity up to a price and answers how much filled.
`place_order` documented `MARKET` as "immediate execution with price protection", but
let venues with native market orders ignore `price`, and the `Order.type` docstring said
`MARKET` could become a resting limit order. In practice Aster, Bybit and GRVT sent plain
market orders, as did MEXC spot, Coinbase and Bit2Me, so `price` bounded nothing, and
dYdX settings could turn `MARKET` into a resting order. A caller could not rely on
`MARKET` for either property without reading each venue's code. Confirmation (ADR 0076)
answered the fill, but on fewer venues than trade.

## Decision

1. `MARKET` is immediate and price-protected: it never rests, and never fills worse than
   `price`, the most a buy pays and the least a sell accepts. It may fill partly or not
   at all; the rest is cancelled.
2. Venues implement it as their own IOC (or stricter, such as FOK) limit at `price`, or
   as a native market order the venue bounds by a price sent with it. A venue that
   cannot bound a market order sends an IOC limit instead. Lighter's native market
   order bounds the average fill price, not each fill: the average, and so the total
   cost, is never worse than `price`, but one fill can be.
3. Venue settings must not make `MARKET` rest or drop the bound; a venue whose settings
   could do so raises on them before sending anything.
4. Every venue that trades takes `place_order(..., confirm=...)` (ADR 0076), so
   `place_order({'type': 'MARKET', ...}, confirm=...)` is the one call: the definitive
   total fill, or `None` when the order was not final in time. A venue whose reply is
   always final accepts `confirm` and answers from the reply.

## Alternatives considered

1. A separate `IOC` order type, leaving `MARKET` as "whatever the venue calls market":
   two types for what callers use one way, and `MARKET` would stay unusable for hedging.
2. Keeping native market orders and checking the fill price afterwards: the bad fill has
   already happened.
3. A slippage percentage instead of `price`: every caller already computes a worst price
   from the book, and a percentage needs a reference price the venue may not share.

## Consequences

1. Aster, Bybit, GRVT, MEXC spot, Coinbase and Bit2Me `MARKET` orders become IOC limits
   at `price`; dYdX raises `ValueError` on a `MARKET` `tif` or `flags` that could rest.
2. Bybit, Nado, Extended, GRVT, MEXC spot, Coinbase, Bit2Me and RISEx take `confirm`, so
   every venue that trades confirms. This supersedes ADR 0076's list of venues not yet
   confirming (its Consequences 2): only Binance, Bitget spot, Deribit and MEXC
   perpetuals remain, and they do not trade.
3. A `MARKET` order priced inside the book may now fill less, or nothing, where a plain
   market order used to fill in full. Callers set `price` to the worst price they accept.
4. Venues may refuse a price off their tick grid or outside their price band. Callers
   round protectively, a buy down (`trunc_price`) and a sell up (`ceil_price`), since
   rounding to the nearest tick (`round_price`) can loosen the bound by half a tick.
