# tribulnation-sdk 4.6.1

A patch release: `market.Settings` types a `kucoin` entry, and account fields carry their
docstrings into the Account JSON schema. Nothing is removed or renamed; behavior is
unchanged, and adapters keep their current releases and floors.

Changed:

1. `market.Settings` types a `kucoin` entry (`tribulnation.kucoin.market.orders.KucoinSettings`):
   `time_in_force='IOC'` for KuCoin limit orders and `reduce_only` on perpetuals, which
   need tribulnation-kucoin >=0.13.0 (#464). The import is type-only; the `kucoin` extra
   keeps its floor.
2. `BaseAccount` sets pydantic's `use_attribute_docstrings`, so each account field's
   docstring is its description in the Account JSON schema (`tn engine schema`). The
   Coinbase, Deribit and KuCoin credential fields gain the docstrings they lacked. The
   `pydantic>=2.7` dependency is now declared; `accounts/base.py` already imported it (#460).
