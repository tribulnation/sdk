# tribulnation-kucoin 0.14.0

Requires SDK >=4.6.1, typed-kucoin >=0.8.0 and typed-core >=0.17.0 (unchanged).

Changed:

1. **Orders and cancels go over KuCoin's trade WebSocket by default** (`order_transport`
   now defaults to `'ws'`; it was `'rest'`).
   - **What goes over the socket:** `place_order`, `cancel_order` and `replace_order`.
     They use `uta.order`/`uta.cancel` on a Unified Trading Account, and `futures.order`/
     `futures.cancel` and `spot.sync_order`/`spot.sync_cancel` on Classic.
   - **What stays on REST:** batch placement and batch cancels, cancel-all and every read.
   - **Why:** a few market makers on one account reach KuCoin's REST user-level throttle
     (`429000`); in live use on a Classic account, orders over the socket have not.
   - **Opting out:** for REST only, pass `order_transport='rest'` to `KucoinMarket.new`
     or `accounts.Kucoin`, or set `KUCOIN_ORDER_TRANSPORT=rest`. The argument wins over
     the variable.

Unchanged:

- **When REST is still used:** the socket is used only once it is connected and logged
  in. Until then, and for 5 s after a drop or a failed login, orders go over REST while
  the socket reconnects in the background.
- **Outcome handling:**
  - A placement left without a reply within 2 s is looked up by its `clientOid` and
    never sent twice.
  - A cancel left without a reply within 1 s is sent again over REST.
- **Clients that only read** never open the socket.
- **Answers** keep the REST fields. Over the socket they add KuCoin's gateway
  `inTime`/`outTime`.

Check on upgrade: a key restricted by IP must also allow the trade WebSocket's host
(`wsapi.kucoin.com`, or the `trade_ws`/`uta_trade_ws` entry of `hosts`). Otherwise every
login fails, orders keep going over REST, and a warning is logged on every reconnect
attempt.

Live status: Classic orders over the WebSocket have run on a mainnet account. The UTA
WebSocket path (`uta.order`/`uta.cancel`) is unit-tested against fake connections and a
local fake host only.
