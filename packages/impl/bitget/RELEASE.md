# tribulnation-bitget 0.21.0

Requires SDK >=5.0.0,<6 and typed-bitget >=0.6.5 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream` reads the channel that suits `levels`, and books have a time.

Changed:

1. **`levels` picks the channel of `depth_stream`**
   ([ADR 0101](../../../dev-docs/adr/0101-levels-choose-the-depth-feed.md)). `levels=1` reads
   `books1`, the best bid and ask on change, and 2 to 50 `books50`, every 20 ms, where both were
   cut from the full book, every 50 ms. More levels, and none given, are as before. With
   `overflow='fail'`, the first two deliver more books. An estimate (`estimated_depth_stream`)
   reads all three. `books1` can send nothing on subscribe, so on a quiet market the first
   `levels=1` book can take minutes; the other channels still send a book at once.
2. **Books have a time**: `Book.time` is the matching engine's on `depth_stream`, and the
   snapshot's on `depth`. It was `None`.

# tribulnation-bitget 0.20.0

Requires typed-bitget >=0.6.5 and SDK >=5.0.0,<6, as 0.19.0 did. A minor release: USDC-margined
futures trade (#601), daily candles open at 00:00 UTC (#604), and one market's rules no longer
read the whole catalogue (#590).

Added:

1. **Trading and account reads on `usdc`** (`bitget:usdc:BTCPERP`), on a Unified Trading
   Account: orders, open orders, position, fills, fees, leverage and collateral, as on `usdt`.
   Until now `usdc` had public data only. A Classic account still raises
   `NotImplementedError`.
2. **`funding_payments`** on `usdt` and `usdc`, from the unified account's ledger, which
   keeps 90 days.

Changed:

1. **`rules().min_value` on `usdc`** is Bitget's minimum order value, in USDC. It was `None`.
2. **`rules()` of one market asks Bitget for that symbol only.** A `spot` refresh reads
   0.5 kB, not 1.7 MB.
3. **`rules(refetch=True)` refreshes that market only.** `markets()` refreshes them all, once
   the catalogue is 15 minutes old. `tickers()` on `margin` and futures, and `perp_stats()`,
   leave out a symbol listed since then until `market()` or `markets()` has read it.
4. **A Classic account with API keys can no longer open a `margin` market**, not even for
   public data: `market()` raises `NotImplementedError`, instead of each account call.
   Read the pair on `spot`: it is the same book. Unified accounts, and clients without
   keys, are unchanged.

Fixed:

1. **Daily candles (`1d`) open at 00:00 UTC**, on `spot`, `margin`, `usdt` and `usdc`. They
   opened at 16:00 UTC, so each covered a different 24 hours. If you saved daily candles
   from Bitget, download them again: old and new ones do not line up. Other intervals are
   unchanged.
2. **Futures daily candles over more than about 90 days** no longer fail with
   `BadRequest(40017)`: the range is split into requests that Bitget accepts.
3. **Spot and margin daily candles over more than about 300 days are complete.** The oldest
   days of the range were missing, with no error.
4. **Spot and margin `1h`, `4h` and `1d` candles** return everything Bitget keeps, 60, 240
   and 1440 days, when `start` is older than that. Up to hundreds of candles were missing,
   with no error.
5. **`query_order` on `margin` with a Classic account** raises `NotImplementedError`, like
   the other margin calls, and no longer `ValueError: MARGIN is not a futures product`.

Know before you upgrade:

1. **Leverage.** Set a cross leverage once on each `usdc` contract with `set_leverage()`.
   Until then `leverage()` raises `LeverageNotSet`.
2. **One margin pool.** `usdt` and `usdc` share it, and `collateral_id()` is
   `<account>:usdt` on both. Do not add the two.
3. **USDC balance.** `usdc` contracts settle fees, funding and P&L in USDC. An account short
   of it borrows it from Bitget, with interest.

Not checked live: an order on a `usdc` contract, and a real funding payment, whose sign is
taken from Bitget's ledger type. Compare your first ones with the Bitget app.

Unchanged: order books, tickers, and the Report, Wallet and Earn surfaces.

Upgrade: `pip install -U tribulnation-bitget`.

Release qualification on 2026-12-31 passed the read suites (93 passed, 20 excluded) and
market consistency (2838 pass, 38 excluded, 19 deferred) with SDK 5.3.0 and typed-bitget
0.6.5, against pinned Catalogue `fb0824b0f9f87c27907dfd1dfa3d5d546193a201` (account
`bitget_uta`). Evidence is in `release-evidence/bitget/`.

# tribulnation-bitget 0.19.0

Requires typed-bitget >=0.6.5 (was 0.6.4) and SDK >=5.0.0,<6. A minor release: every order
book is read from Bitget's v3 API (#567), and fees take far fewer requests (#569, #570).

Added:

1. **Order books of stock tokens**, such as `RMSTRUSDT`, on `spot` and `margin`. Bitget's v2
   API refused `depth` for them (`40502`), and `depth_stream` delivered one empty book.

Changed:

1. **`depth_stream` gives 200 levels a side when `levels` is omitted.** Pass `levels` for
   more, up to 1000. Before, BTC and ETH had 500 and other coins at most 200. Ask for more
   only where you need it: with all 1000 levels, 30 busy futures took 89% of a CPU core,
   against 29% at 200.
2. **`depth` takes any `levels` up to 1000 on every market**, 150 a side by default. Futures
   used to round up to 5, 15, 50 or 100 and stop there, and `spot` stopped at 150.
   `levels=0` is now refused by Bitget.
3. **`depth` on `spot` and `margin` leaves out RPI (retail price improvement) orders**, as
   the live books always did. Its best prices can differ from what 0.18.0 showed.
4. **Busy books update about twice as often**: 16 to 20 times a second, from 5 to 10. The
   typical delay is the same.
5. `depth_stream` fails with `NetworkError` on a lost update on every market. Subscribe
   again to continue.
6. **`fees()` on a Unified Trading Account reads a product line's whole fee table once**
   and shares it between all markets of the client, instead of one request per symbol.
   Bitget allows 3 fee reads a second, so opening many markets at once used to fail.
   A symbol listed later is looked up again, at most once a minute, and `MissingData` is
   raised if Bitget lists no rate for it.
7. **A 429 from Bitget raises `RateLimited`**, no longer a plain `ApiError`, so retries on
   rate limits work (typed-bitget 0.6.5).

Know before you upgrade:

1. **CPU.** Streaming 30 busy futures takes about 29% of a core, from 19%; 10 take 12%, from
   9%.
2. **Slow readers.** Bitget can drop the connection of a client that reads too slowly, and
   v3 sends more data. It dropped one carrying 185 busy futures in two test runs, where v2
   kept its own. A client that kept up with 185, and this package with 150, were not dropped.
3. **ETHUSDT on `spot`.** The slowest 5% of its updates arrived about 190 ms after Bitget's
   timestamp, against 139 ms on v2. The median is the same.
4. **Quiet stock tokens.** `depth_stream` can deliver nothing until Bitget pushes a book,
   even while `depth` shows orders. Wait for a first book with a timeout.

Unchanged: tickers, candles, rules, funding, orders and account reads, and the Report,
Wallet and Earn surfaces.

Upgrade: `pip install -U tribulnation-bitget`.

Release qualification on 2026-12-26 passed the read suites (80 passed, 33 excluded) and
market consistency (2839 pass, 38 excluded, 18 deferred) with SDK 5.1.0 and typed-bitget
0.6.5, against pinned Catalogue `047280006e2654465ef2975cd3554fa6746719fc` (account
`bitget_uta`). Evidence is in `release-evidence/bitget/`. The order books were also compared
live with v2's on public feeds, on 22 markets. Not checked live: a symbol listed after the
client started (#570), and stock tokens' books on a US trading day.
