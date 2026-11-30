# tribulnation-sdk 4.5.0

A minor release: a KuCoin account chooses how its orders reach KuCoin, so an engine
config can set it per account, and each venue's account and factory code moves to its
own module, so a change there needs only that venue's release evidence (ADR 0074). Nothing is removed; the `kucoin` extra rises to
tribulnation-kucoin 0.10.0, released before it.

New:

1. `accounts.Kucoin.order_transport`: `'rest'`, `'ws'` (the trade WebSocket, with REST
   as the fallback whenever it is not logged in) or `None` (the default), which reads
   `KUCOIN_ORDER_TRANSPORT` and defaults to `'rest'`. Needs tribulnation-kucoin
   >=0.10.0.

Changed:

1. `MarketSDK` passes the account's `mode` and `order_transport` to KuCoin's Market
   surface; both `None` keep the adapter's defaults (mode detected once, REST unless
   the variable says otherwise).
2. The `kucoin` extra rises to `tribulnation-kucoin>=0.10.0`: 0.9 releases take no
   `order_transport`.
3. `from tribulnation.sdk import accounts` works on its own: the lazy stub of
   `tribulnation.sdk.impl` now declares the `accounts` submodule. Until 4.4.0 it only
   resolved after another import had loaded it.
4. Each venue's account classes live in `impl/accounts/<venue>.py` and its builders in
   `impl/factories/<venue>.py`; `accounts/__init__.py` keeps the `Account` union and
   re-exports every name, so `accounts.Kucoin(...)`, `TypeAdapter(dict[str, Account])`
   and existing imports are unchanged. The per-venue `MarketSDK`/`EarnSDK`/`WalletSDK`/
   `ReportSDK` methods stay, now one-line calls from `impl/dispatch/`.
5. Release evidence uses fingerprint schema 3 (ADR 0074): schema-2 reports are rejected.

The other adapters keep their current releases and floors.
