# tribulnation-backpack 0.1.0

First release. Requires typed-backpack >=0.1.0.

1. Market: Backpack spot (exchange `spot`) and USDC-margined perpetuals (exchange `perp`).
   Market data needs no credentials; an API secret adds account reads,
   orders and the fills stream.
2. Tickers carry the last price and 24h volumes, without a bid or ask. Books are whole.
3. Leverage is one setting for the whole account, so `set_leverage` is not supported.
4. Report: `snapshot()` of one account.
5. Market data is verified live. Account reads, orders, the fills stream and the report
   have not been tried on a real account yet.
