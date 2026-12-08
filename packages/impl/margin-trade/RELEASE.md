# tribulnation-margin-trade 0.5.0

Requires SDK >=4.6.0 (was >=4.1.0), typed-margin-trade >=0.1.3 (unchanged) and
typed-core >=0.11 (newly declared; typed-margin-trade 0.1.3 already required it).

Added:

1. `place_order(..., confirm=timedelta)` (ADR 0076), with `place_orders` and the SDK's
   ID-addressed shortcuts. With a `timedelta`, the adapter waits up to that long for the
   order to be final and returns `filled_qty` as its total unsigned fill. An order whose
   placement status is `filled` (an `Ioc` filled in whole or in part, the rest
   cancelled, or another order filled in whole) is final at once, with no further
   request. A `resting` order is polled with `query_order`, which reads `orderStatus` and
   trails the venue by about a second. Not final in time, `filled_qty` is `None`.
   `confirm=None`, the default, places as before. Requires tribulnation-sdk 4.6.0, hence
   the new floor.

Fixed:

1. A perpetual the venue halts reports `rules().api` false. margin.trade marks it in
   `meta` with `tradingState: "halted"` or `venueHalted: true`, which typed-margin-trade's
   schema drops, so 0.4.2 read only `isDelisted` and reported halted markets as
   tradable. The adapter now reads `meta` unvalidated and validates the universe itself,
   keeping both fields (`rules().details` carries them too). Halted markets stay listed
   by `markets()`.

Unchanged: every other read, order placement without `confirm`, spot rules, and the
public, address and signed account modes.

Docs: the support note says perpetual ticker bid/ask follow the matching engine's top of
book, which can include a resting level `depth` (`l2Book`) omits (ADR 0077).
