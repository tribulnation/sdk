# tribulnation-sdk 4.6.0

A minor release: `place_order` can wait for an order to be final and return its total
fill (ADR 0076). Nothing is removed or renamed; calls without `confirm` behave as before.
The `kucoin` extra rises to tribulnation-kucoin >=0.11.0.

Added:

1. `Market.place_order(order, *, settings, confirm: timedelta | None = None)`. With a
   `timedelta`, a confirming venue waits up to that long for the order to be final (no
   longer active) and returns the response with `filled_qty` its total unsigned fill. Not
   final in time, `filled_qty` is `None`, as for any unconfirmed placement. `place_orders`
   and the ID-addressed `TradingMarkets`, `TradingVenue` and `Exchange` shortcuts take the
   same parameter. It is meant for immediate (IOC, market) orders: a resting order waits
   out `confirm`. `confirms_orders()` tells whether a market can confirm; asking one that
   cannot raises `NotImplementedError` before anything is placed.
2. Gateway: `place_order` frames carry `confirm` in seconds (0 to 60; out of range is
   refused and nothing is placed), and the reply carries `confirmed: true` when the
   gateway's market confirmed. Both are omitted when unset, so unconfirmed traffic is
   byte-for-byte unchanged. A client talking to an older gateway, which ignores `confirm`,
   gets `filled_qty` `None`.
3. `accounts.Kucoin.hosts`: dedicated hostnames per KuCoin connection (e.g. the ones KuCoin
   assigns a colocated account), passed to every surface the account builds. Unknown
   connection names fail when the accounts load. Needs tribulnation-kucoin >=0.11.0,
   hence the new `kucoin` extra floor.

Changed:

1. The base `Market.set_leverage` docstring states what keeps the value per venue type:
   per-market settings (e.g. Hyperliquid, Bitget, Lighter) stay as set; per-order
   leverage venues (EVEDEX, KuCoin perpetuals) sign later orders with the value set.

Note for adapters: the abstract `Market.place_order` takes no `confirm`, so venues that do
not confirm (Binance, Bit2Me, Bitget spot, Bybit, Coinbase, Deribit, Extended, GRVT, MEXC,
Nado, RISEx) are unchanged and keep their current releases. A venue that confirms adds
`confirm` and returns `Market.confirm_order(...)` (bulk: `confirm_orders`), tuning
`CONFIRM_FIRST_POLL`/`CONFIRM_MAX_POLL` and overriding `placement_final` or `final_fill`
where needed. Confirmation on Hyperliquid, margin.trade, Kraken, Aster, Bitget (perpetual,
margin), KuCoin, EVEDEX, Lighter and dYdX ships in each adapter's next release, which
requires tribulnation-sdk >=4.6.0; until then those venues refuse `confirm`. EVEDEX
`filled_qty` on a sell becomes unsigned in that release, as on every venue (it was negative).
