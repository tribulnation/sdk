# ADR 0090: Variational MARKET orders are limits, cancelled if they wait

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented offline, not release-verified
2. Date: 2026-12-27
3. Amends: [ADR 0081](0081-market-orders-price-protected.md) for Variational: a `MARKET`
   order may wait for a moment.

## Context

ADR 0081 promises that a `MARKET` order never rests and never fills worse than `price`.
Variational has no order that does both:

1. Its market order never waits, but is bounded by a distance from the mark price, which can
   move before the order fills.
2. Its limit order is refused when the quote is "on the wrong side of the order's limit
   price", so it never fills worse. It has no time in force: until its price is reached, it
   waits.

Placing only accepts an order. It is executed afterwards, whole or not at all, so an order
just accepted may be waiting for its price or not have been looked at yet.

## Decision

1. `MARKET` is a limit order at `price`, compared with the venue's quote. The price is the
   promise that protects money, so it is the one that holds.
2. It gets two reads, one a second, to be over (`filled`, `rejected` or `canceled`). An order
   in any other status then counts as waiting, and is cancelled. This is a fixed limit, not a
   setting.
3. The cancel is always sent: also when a read fails, when the placement had no answer (by
   client order ID, generated when none was given), and when the caller's task is cancelled.
   That task ends only once the order is over, or could not be followed.
4. After the cancel, the order is read until it is over, up to four times in about eight
   seconds. A fill that won the
   race is a fill.
5. When the cancel is not answered in three tries, or the order is not over after those
   reads, or is not listed, `place_order` raises `ApiError` with the order's ids. It never says `OrderRejected`
   or "no fill" there.
6. After a 429, or any refusal that names a wait, the next request waits that long, and a
   whole minute when a 429 names none: the venue bans clients that go on over the limit. The
   cancel waits too, then goes. A longer wait than a minute, which is how long the venue
   takes to give all weight back, means a ban: `place_order` raises the `ApiError` of
   point 5 at once.
7. The answer is always final, so `confirm` changes nothing
   ([ADR 0083](0083-confirm-is-a-place-order-parameter.md)).

## Alternatives considered

1. The venue's market order, its bound worked out from the mark price: a fill can be worse
   than `price`.
2. No `MARKET`: callers would write the same place, wait and cancel, without its edge cases.
3. Cancelling at once: it could cancel orders the venue has not looked at yet.

## Consequences

1. For about two seconds the order can wait. **If the process dies then, it keeps waiting.**
   The venue's docs page says so.
2. A `MARKET` order usually takes one to three seconds. Its requests, against the 60 weight
   a minute of the account:

   | Case | Requests | Weight, at 5 each |
   |---|---|---:|
   | Fills by the first read | 1 placement, 1 read | 10 |
   | Waits, then is cancelled | 1 placement, 2 reads, 1 cancel | 20 |
   | Worst case | 1 placement, 2 reads, 3 cancels, 4 reads | 50 |

   The venue publishes no weight per request, only that most cost 1 to 5, so 5 is an
   assumption until testnet's `X-RateLimit-Remaining` shows them. One order fits in a
   minute even in the worst case; several in the same minute may not.
3. Under repeated 429s the call can take minutes, and the order can wait on the venue all
   that time.
4. To be shown on testnet before release: that a limit through the quote fills within those
   two seconds, that one away from it can be cancelled, and what each request weighs.
