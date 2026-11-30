# tribulnation-kucoin 0.10.0

Requires SDK >=4.2.0 and typed-kucoin >=0.7.0 (was typed-kucoin >=0.6.2).

Added:

1. Order entry over KuCoin's trade WebSocket (#419). `KucoinMarket.new(..., order_transport='rest'|'ws')`, or `KUCOIN_ORDER_TRANSPORT=ws` in the environment; the default stays `rest`. With `ws`, `place_order`, `cancel_order` and `replace_order` go over `wss://wsapi.kucoin.com`: `uta.order`/`uta.cancel` on a Unified Trading Account, `futures.order`/`futures.cancel` and `spot.sync_order`/`spot.sync_cancel` on Classic. The request bodies are the REST ones, and one connection per account serves every market.
2. The socket is used only when it is logged in. Otherwise the order goes over REST while the socket connects in the background, pausing 5 s after a drop or a failed attempt. A login failure just before sending also falls back to REST.
3. An order frame is never sent twice. A placement left without a reply is looked up once by `clientOid` over REST: if found, it is returned; if not, `NetworkError` is raised. A cancel left without a reply is sent again over REST.
4. WebSocket answers keep the REST fields and add KuCoin's gateway receive and send times, `inTime` and `outTime`, to `OrderResponse.details` and to the cancel acknowledgement.

Changed:

1. The typed-kucoin floor is now 0.7.0, which adds `streams.uta_trade` and `streams.trade_ws`.

Unchanged: batch placement and cancels, cancel-all, reads, and the REST order path, which is still the default. There is still no native amend.

The WebSocket order path is unit-tested against fake connections and a local fake host only. No order has been placed over it live.

Release qualification on 2026-11-30 passed the read suites (private UTA account) and market consistency with typed-kucoin 0.7.0. Committed evidence under `release-evidence/kucoin/` matches pinned Catalogue `e3ad9fbd6cd49fb84855c3d3fccbe9f1936a13f1`; offline release verification passes.
