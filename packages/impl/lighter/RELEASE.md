# tribulnation-lighter 0.15.2

Requires SDK >=4.2.0 and typed-lighter >=0.3.2, unchanged.

Fixed:

1. A self-trade, where an order crosses a resting order of the same account (`ask_account_id == bid_account_id`), is reported as both of the account's fills on `trades_stream()` and `trades_history()`: a sell and a buy of the same size that net to zero, each with its own `order_id`, `maker` flag and fee. It was reported as a sell only, so position tracking built from fills moved by the trade's size while the position did not change. The two fills' ids are the trade id with `:ask` and `:bid` appended, so deduplicating by id keeps both. Every other fill keeps the plain trade id.

Every other method is unchanged.
