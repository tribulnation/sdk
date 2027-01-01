# tribulnation-bit2me 0.12.1

Requires SDK >=5.0.0,<6 and typed-bit2me >=0.4.0 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

Fixed:

1. **`open_orders` and `query_order` return an order's size.** `qty` was always 0, because
   Bit2Me sends the size as `orderAmount` and this package read `amount`. An answer without
   a size now raises `ValidationError`.
2. **A `filled` order whose answer leaves out `filledAmount` counts as filled in full**, both
   when it is placed and when it is read. `place_order` left its `filled_qty` `None`, and
   `query_order` returned 0. When Bit2Me sends the fill, it was right before too.
