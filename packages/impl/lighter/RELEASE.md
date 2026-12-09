# tribulnation-lighter 0.17.0

Requires SDK >=4.6.0 (unchanged) and typed-lighter >=0.4.0 (was >=0.3.2).

Added:

1. ECDSA API keys. Lighter now creates 32-byte ECDSA (secp256k1) API keys and is
   deprecating the 40-byte ECgFp5 ones. `api_private_key` (and
   `LIGHTER_API_PRIVATE_KEY`) takes either, told apart by length: 64 hex characters
   for an ECDSA key, 80 for an ECgFp5 key, `0x` optional. Orders, modifications,
   cancellations, `set_leverage` and the auth tokens of private reads and streams sign
   with the configured key's scheme. A key of any other length is refused when the
   venue is built.

Unchanged: ECgFp5 keys sign exactly as before; every read, the order types and the
error mapping.

Signing is typed-lighter's, checked there against golden vectors from Lighter's own Go
signer for both key types. The SDK tests build a venue with a fake key of each kind and
check that it signs an auth token; no order was placed with an ECDSA key here.

# tribulnation-lighter 0.16.0

Requires SDK >=4.6.0 (was >=4.2.0) and typed-lighter >=0.3.2 (unchanged).

Added:

1. `place_order(..., confirm=timedelta)` on spot and perpetual markets (#448, ADR 0076).
   With a `timedelta`, the call waits up to that long for the order to be final and
   returns `filled_qty` as its total unsigned fill; not final in time, `filled_qty` is
   `None`. Lighter's placement answer is the API server's acceptance, before the
   sequencer executes the order, so confirming always polls `query_order`
   (`accountOrders`): first after 100 ms, the wait doubling up to one read a second per
   order, so a single confirmation stays under a Standard account's 60 requests a minute.
   An order not yet indexed is polled on. An IOC or `MARKET` order that matched nothing is cancelled,
   not refused, and confirms with a fill of `0`. Lighter indexes a finished order seconds
   after it leaves the active set, so confirming can take seconds. `place_orders` takes
   the same `confirm` and polls every order concurrently, so on a Standard account confirm
   few orders at a time. `confirms_orders()` is true. Without `confirm`, placement
   behaves as before.

Changed:

1. The package ships `py.typed` (#441), so type checkers read its annotations, and
   `tribulnation.lighter` and `tribulnation.lighter.market` list their public names in
   `__all__`, so strict checkers accept imports such as
   `from tribulnation.lighter import LighterMarket`.

Unchanged: every read, cancellation, the order types and the error mapping.

Release qualification on 2026-12-08 passed the read suites (token account) and market
consistency. Committed evidence under `release-evidence/lighter/` matches pinned Catalogue
`ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification passes.
Confirmation is unit-tested against a fake client only (`test/test_confirm.py`); no order
was placed live.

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
