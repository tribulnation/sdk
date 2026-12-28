# tribulnation-phoenix 0.1.0

First release. Requires SDK >=5.1.0,<6 and typed-phoenix >=0.1.0.

1. Market: Phoenix's perpetuals on Solana, margined in USDC, exchange `perp` (support
   `partial`). Market data needs no credentials, the wallet's address adds every account
   read and the fills stream, and a key with a Solana node URL trades.
2. **No order has been sent to Solana with it yet.** Reads are checked on mainnet. Orders,
   cancels and replacements ran only on Phoenix's real programs, copied to a local virtual
   machine. `typed-phoenix`, which builds them, has traded small SOL orders on mainnet. Start
   with small ones.
3. Orders are Solana transactions: `LIMIT`, `POST_ONLY` and `MARKET`, which take
   `settings['phoenix']['reduce_only']`. Use a separate trading key, which cannot withdraw,
   and send it a little SOL for the fees. There is no priority fee in this version.
4. `place_order` waits until the transaction lands, for up to two minutes. `OrderRejected` is
   always Phoenix's own refusal, `Expired` means that nothing was done, and any other
   `NetworkError` that nothing was sent or that the outcome is unknown, as it says. Place the
   same order again with the same `client_order_id` to find out: it never sends a second one,
   as long as the same client runs.
5. Maker fills in `trades_stream` have no order id: Phoenix does not say it there.
   `trades_history` has it.
6. The market surface is the wallet's cross-margin account. Orders on markets that take
   isolated positions only raise `NotSupported`, and so does `set_leverage`, since Phoenix has
   no leverage setting.
7. Report: `snapshot()` from the wallet's address, isolated positions included. A wallet can
   open more than one trader account on Phoenix: only the first is read and traded.
8. The `phoenix` account of `MarketSDK`, the `phoenix` key of `Settings` and the `phoenix`
   extra come with the first SDK release after 5.3.0.
