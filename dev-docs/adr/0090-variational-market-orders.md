# ADR 0090: Variational MARKET orders are limits, cancelled if they wait

[ADR index](README.md) · [Developer documentation](../README.md)

1. Status: proposed; implemented and run on testnet, not on mainnet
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
   setting. A failed read brings the cancel forward.
3. Unless the venue refused the placement, an order that is not over is cancelled by its
   client order ID, generated when none was given: also when the placement had no answer,
   and when the caller's task is cancelled or the loop shuts down. The caller's task ends
   only once the order is over, or could not be followed, and that end is logged.
4. After the cancel, the order is read until it is over, up to four times in about eight
   seconds. A fill that won the race is a fill.
5. When the cancel does not succeed in three tries, or the order is not over after those
   reads, or is not listed, `place_order` raises `ApiError` with the order's ids. It never
   says `OrderRejected` or "no fill" there.
6. A 429, or a reply that the whole API is overloaded or unavailable, closes the client for
   as long as it
   asks, or for a whole minute when it names no time: the limit is the account's, and the
   venue bans clients that go on over it. Other calls raise `RateLimited` unsent. The cancel
   waits, then goes. The one exception to decision 3: when the wait is over 90 seconds the
   client is banned, a cancel would be refused, and `place_order` raises the error of
   decision 5. A refusal about one market can name a wait too, but closes nothing.
7. Placing and following an order is outside SDK retries, which would place it twice and
   ignore the venue's wait.
8. The answer is always final, so `confirm` changes nothing
   ([ADR 0083](0083-confirm-is-a-place-order-parameter.md)). On `LIMIT`, `confirm` uses
   `wait_final` with a `read` that only asks the venue when one is due: after 1 s, doubling
   to 8 s.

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

   | Case | Requests | Weight |
   |---|---|---:|
   | Fills by the first read | 1 placement, 1 read | 2 |
   | Waits, then is cancelled | 1 placement, 2 reads, 1 cancel | 4 |
   | Worst case | 1 placement, 2 reads, 3 cancels, 4 reads | 10 |
   | `LIMIT` with `confirm`, each minute | up to 10 reads | 10 |

   Each of these requests weighs 1: the venue's OpenAPI document says so, and testnet's
   `X-RateLimit-Remaining` agrees. The limit also counts per IP address.
3. Under repeated 429s the call can take minutes, and the order can wait on the venue all
   that time.
4. Shown on testnet on 2026-12-27, on one market with orders of about 1.45 USDC: six limits
   out of six through the quote were still open about 0.6 seconds after placing and filled
   by 1.9 seconds, so by the second read. A `MARKET` away from the quote was cancelled after
   3.7 seconds. Not shown: larger orders, a busy market, or a real 429.
