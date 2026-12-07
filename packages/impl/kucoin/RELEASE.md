# tribulnation-kucoin 0.11.0

Requires SDK >=4.2.0 and typed-kucoin >=0.7.0 (unchanged).

Added:

1. Per-connection host overrides (#429). `KucoinMarket.new(..., hosts={connection: hostname})`, and `Earn.new`, `Wallet.new` and `Report.new` with the same `hosts`, replace the public hostname of single connections, for the dedicated hosts KuCoin assigns a colocated account. The connections are typed-kucoin's: `rest`, `futures_rest`, `broker_rest`, `spot_ws`, `futures_ws`, `uta_private_ws`, `trade_ws` and `uta_trade_ws`; the others keep their public host. `accounts.Kucoin.hosts` (tribulnation-sdk 4.5.1) carries it from an accounts TOML table to every surface built from the account.
2. `hosts` is passed to the typed client only when set. Setting it needs a typed-kucoin release with `KuCoin.new(hosts=...)`. typed-kucoin 0.7.0, the latest on PyPI, has none, so the floor stays 0.7.0 and every client that sets no hosts builds as before. Unset, a typed-kucoin release with overrides reads `KUCOIN_HOSTS`.

Fixed:

1. `tickers()` and `perp_stats()` honour `ttl` (#443). Both refetched the bulk contract list (and `tickers()` the bulk ticker snapshot) on every call, whatever `ttl` said. They now go through the client's shared reads: with a `ttl`, a call reuses an answer whose request started less than `ttl` ago, or joins one in flight, and keeps only the markets it asked for. `ttl=None` still asks afresh. Spot `tickers()` shares its bulk snapshot the same way, and the shared contract refetch still refreshes the instrument cache.
2. tribulnation-sdk 4.5.1 builds every KuCoin surface with `hosts=account.hosts`, which tribulnation-kucoin 0.10.0 rejects with a `TypeError`. 0.11.0 accepts it.

Unchanged: every other read, the order paths (REST by default, the trade WebSocket opt-in) and the account modes.

Host overrides are unit-tested against a fake typed client only; no dedicated host has been used live.

Release qualification on 2026-12-07 passed the read suites (private account) and market consistency with typed-kucoin 0.7.0 and typed-core 0.16.0. Committed evidence under `release-evidence/kucoin/` matches pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification passes.
