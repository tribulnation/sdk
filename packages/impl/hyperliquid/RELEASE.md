# tribulnation-hyperliquid 0.26.0

Requires SDK >=5.0.0,<6, typed-hyperliquid >=2.6.0, sqlalchemy >=2.0 and sqltypes >=0.1.11 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **`depth_stream(levels=1)` reads the `'bbo'` source** when `settings` name no `depth_source`:
   it pushes on change, where `'l2'` pushes about every 18 seconds.
   `{'hyperliquid': {'depth_source': 'l2'}}` brings `'l2'` back. Every other `levels` is as
   before.

`'bbo'` sends nothing on subscribe. On a quiet market the first `levels=1` book waits for the next
change of the best bid or ask, where `'l2'` sent one at once.

With `overflow='fail'`, `levels=1` delivers more books than before. The default keeps only the
newest one.

Fixed:

1. **`perp_collateral()` of the cross pool counts the whole pool.** Its maintenance margin was
   that of one dex, though the cross positions of every dex with the same collateral token share
   one balance, and its equity included the margin of isolated positions, which backs only them.
   With positions on several dexes, or isolated ones, `maintenance_ratio` was too low: it
   understated the risk of liquidation. It now follows Hyperliquid's own unified account ratio.
   `equity`, `initial_margin` and `leverage` change with it; `free_collateral` does not.
2. **`perp_collateral()` of an isolated position reports its real equity**, the position's
   `marginUsed`. It added `leverage.rawUsd` to the PnL, so a short's `maintenance_ratio` was far
   too low (about a tenth of the real one at 10x) and a leveraged long's was infinite.
   `initial_margin` is now the position's value over its leverage, and `free_collateral` the
   equity above it.

If you act on `maintenance_ratio`, check your thresholds: it now reads higher on such accounts.

`perp_collateral()` of the cross pool sends one `clearinghouseState` (weight 2) per dex on the
collateral token, where it sent one, and one `allPerpMetas` a minute. Pass a `ttl` to share them
between markets, above all on testnet, where hundreds of dexes use USDC: one call there takes
about 490 of the 1200 weight a minute.
