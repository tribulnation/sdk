# tribulnation-sdk 5.0.0

A breaking release. `confirm` is now a parameter of the abstract `Market.place_order`
and `place_orders`, and the public confirm helpers around it are removed
([ADR 0083](../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)). Callers
that only pass `confirm=` keep working unchanged. Every venue package is re-released
for it; see the end of these notes.

Breaking changes:

1. **`confirm` on the abstract `Market`.** `Market.place_order(order, *, settings={},
   confirm: timedelta | None = None)` and `Market.place_orders(orders, *, settings={},
   confirm=None)` declare it, and every implementation takes it. With `confirm` set,
   `OrderResponse.filled_qty` is the order's final unsigned total fill, or `None` if it
   was not final in time, as since 4.6. Markets that do not trade (Binance, Bitget spot,
   Deribit, MEXC perpetuals) raise `NotImplementedError` with or without it. The
   default `place_orders` places, and with `confirm` confirms, each order concurrently.
2. **Removed:** `Market.confirms_orders`, `confirm_order`, `confirm_orders`,
   `placement_final`, `final_fill`, `CONFIRM_FIRST_POLL`, `CONFIRM_MAX_POLL`, and the
   module functions `check_confirm`, `place_on` and `place_many_on` in
   `tribulnation.sdk.market.market`. Call `place_order(..., confirm=...)` directly; a
   venue's finality rule now lives in its own `place_order`, and every venue polls on
   one schedule (first read after 100 ms, doubling up to 1 s), logging every failed
   read. Venue implementations confirm with `wait_final`, `inactive_fill` and
   `confirm_each` from `tribulnation.sdk.util`.
3. **No capability check.** The shortcuts no longer raise `NotImplementedError` before
   placing when a market cannot confirm: every market that trades confirms.
4. **Adapter floors.** Venue packages released before 5.0 call the removed helpers or
   lack `confirm` in `place_order`, so each venue is re-released requiring
   `tribulnation-sdk>=5.0.0,<6`, and each venue extra requires that release.

**Upgrade the SDK and every venue package together; never the SDK alone.** Venue
packages released before 5.0 require `tribulnation-sdk>=4.x` with no upper bound, so
`pip install -U tribulnation-sdk` by itself installs 5.0.0 next to them. Their
`place_order` sends the order and only then calls a removed helper, so the call raises
`AttributeError` for an order that is live on the venue: a retry places it twice.
Install through the extras (`tribulnation-sdk[aster,...]`), or upgrade each venue
package to its 5.0 release in the same command.

New since 4.7.0:

1. **`MARKET` is immediate and price-protected** (#495,
   [ADR 0081](../../dev-docs/adr/0081-market-orders-price-protected.md)): a `MARKET`
   order never rests and never fills worse than `price`, the worst acceptable price; it
   may fill partly or not at all. With `confirm`, one call places it and answers its
   definitive fill, or `None`. Round `price` protectively: a buy down (`trunc_price`),
   a sell up (`ceil_price`).
2. **EVEDEX delegated trading and gateway browser login** (#473,
   [ADR 0080](../../dev-docs/adr/0080-evedex-delegate-credentials.md),
   [ADR 0082](../../dev-docs/adr/0082-browser-owned-evedex-session.md)):
   `accounts.Evedex` takes `delegate_private_key`, `owner_address`, `login = "browser"`
   and `session_file` (relative to the config file). The gateway reads an optional
   `[auth.browser]` block (`host`, `port`, `public_url`), prints a wallet-login link and
   keeps the owner session refreshed, so the owner key stays in the browser wallet.
   Reports read with the API key and never open the session file. The EVEDEX factory
   passes the new fields, so it needs tribulnation-evedex 0.3.0 or later.

The gateway's `place_order` reply no longer carries `confirmed`. Run gateway and proxy
on 5.x together: a 4.6 or 4.7 proxy reads a 5.0 gateway's confirmed fill as `None`
(unknown), and a gateway older than 4.6 ignores `confirm`, so a 5.0 proxy would read its
placement reply as final.

This release goes with tribulnation-aster 0.20.0, -binance 0.11.0, -bit2me 0.12.0,
-bitget 0.17.0, -bybit 0.12.0, -coinbase 0.8.0, -deribit 0.8.0, -dydx 0.25.0,
-ethereum 0.7.0, -evedex 0.4.0, -extended 0.7.0, -grvt 0.7.0, -hyperliquid 0.25.0,
-kraken 0.13.0, -kucoin 0.15.0, -lighter 0.18.0, -margin-trade 0.6.0, -mexc 3.2.0,
-nado 0.5.0 and -risex 0.4.0, which require SDK >=5.0.0,<6 and are the floors of the
SDK's venue extras. They are published in the same go as this release, back to back,
so the window with only an old venue package next to 5.0.0 stays as short as possible.
Release qualification re-records the read suites and market consistency of every
venue, since `Market` is a shared SDK input; only read-only suites run.
