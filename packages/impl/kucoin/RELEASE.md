# tribulnation-kucoin 0.11.0

Requires SDK >=4.2.0, typed-kucoin >=0.8.0 and typed-core >=0.17.0 (was typed-kucoin >=0.7.0).

Added:

1. Per-connection host overrides (#429). `KucoinMarket.new(..., hosts={connection: hostname})`, and `Earn.new`, `Wallet.new` and `Report.new` with the same `hosts`, replace the public hostname of single connections, for the dedicated hosts KuCoin assigns a colocated account. The connections are typed-kucoin's: `rest`, `futures_rest`, `broker_rest`, `spot_ws`, `futures_ws`, `uta_private_ws`, `trade_ws` and `uta_trade_ws`; the others keep their public host. `accounts.Kucoin.hosts` (on SDK main since #429, unreleased) carries it from an accounts TOML table to every surface built from the account. Unset, typed-kucoin reads `KUCOIN_HOSTS` (`connection=hostname` pairs separated by commas).

Changed:

1. The typed-kucoin floor is now 0.8.0, which adds `KuCoin.new(hosts=...)`, and typed-core >=0.17.0 is now a direct dependency (typed-kucoin 0.8.0 requires it, and the adapter imports typed-core itself).
2. `rules(refetch=True)` reads only its own instrument (#444): `GET /api/v1/contracts/{symbol}` for a perpetual, `GET /api/v2/symbols/{symbol}` for spot, and updates that cache entry. It used to download the whole list (for perpetuals about 1.5 MB and 730+ contracts, decoded in one step that blocked the event loop for about 40 ms) to read one row. A market that is no longer listed, or no longer an open linear perpetual, leaves the cache and raises `KeyError`, as before. The first read still loads the complete list.
3. The cached spot and perpetual instrument lists are downloaded again on the first read after an hour (#444), so `markets()` and `market()` pick up new listings and drop delisted ones. Before, that happened only as a side effect of `rules(refetch=True)`. Concurrent full-list refreshes share one download: a refresh that waited on another reuses the list it fetched instead of asking again.

Fixed:

1. `tickers()` and `perp_stats()` honour `ttl` (#443). Both refetched the bulk contract list (and `tickers()` the bulk ticker snapshot) on every call, whatever `ttl` said. They now go through the client's shared reads: with a `ttl`, a call reuses an answer whose request started less than `ttl` ago, or joins one in flight, and keeps only the markets it asked for. `ttl=None` still asks afresh. Spot `tickers()` shares its bulk snapshot the same way, and the shared contract refetch still refreshes the instrument cache.
2. The SDK on main (#429) builds every KuCoin surface with `hosts=account.hosts`, which tribulnation-kucoin 0.10.0 rejects with a `TypeError`. 0.11.0 accepts it, so the next tribulnation-sdk release can use it.

Unchanged: the other reads, the order paths (REST by default, the trade WebSocket opt-in) and the account modes.

Host overrides are unit-tested against a fake typed client only; no dedicated host has been used live.

Release qualification on 2026-12-07 passed the read suites (private account) and market consistency with typed-kucoin 0.8.0 and typed-core 0.17.0. Committed evidence under `release-evidence/kucoin/` matches pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification passes.
