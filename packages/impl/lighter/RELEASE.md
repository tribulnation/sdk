# tribulnation-lighter 0.15.2

Requires SDK >=4.2.0 and typed-lighter >=0.3.2, unchanged.

Fixed:

1. A self-trade is reported as both of the account's fills (#433). Each Lighter trade
   row names both accounts; the side was read from `ask_account_id` alone, so a trade
   between two orders of the same account came out as a sell only, and position tracking
   from `trades_stream()` or `trades_history()` moved while the real position did not.
   Now such a row yields a sell and a buy of the same size that net to zero, each with
   its own `order_id`, `maker` flag and fee, and ids `<trade id>:ask` / `<trade id>:bid`.
   Other fills keep the plain trade id. Fees follow the leg's side; on spot the sell pays
   in the quote asset and the buy in the base asset.
2. A trade row where the account is on neither side yields no fill and logs a warning
   with the trade, market and account ids. It used to be treated as a buy.

Self-trades are rare: typed-lighter's signer defaults to `expire-maker` per account, so
they come only from orders placed with another self-trade setting or outside the SDK.

# tribulnation-lighter 0.15.1

Requires SDK >=4.2.0 and typed-lighter >=0.3.2, unchanged.

README: logo header.

No code changes.

Release qualification on 2026-11-19 passed the read suites and market consistency.
Committed evidence under `release-evidence/lighter/` matches pinned Catalogue
`e3ad9fbd6cd49fb84855c3d3fccbe9f1936a13f1`; offline release verification passes.
