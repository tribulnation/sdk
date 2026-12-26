# tribulnation-bybit 0.12.1

Requires SDK >=5.0.0,<6 and typed-bybit >=0.3.5, both unchanged.

Fixed:

1. **Order quantities and prices are sent as plain digits** (#568), on spot and linear
   perpetuals. A quantity such as `Decimal('2E+2')`, which is how the SDK's rounding helpers
   return 200, was sent to Bybit as the text `2E+2`; it is now sent as `200`. The price of a
   `LIMIT` or `POST_ONLY` order had the same problem (`1E-7` is now `0.0000001`).
   `replace_order` places its new order the same way, after cancelling the old one, so it is
   fixed too. How Bybit answered the old text was not checked.

Unchanged: numbers that already printed as plain digits, the price of a `MARKET` order,
leverage, cancels and every read.

Upgrade: `pip install -U tribulnation-bybit`.
