<!-- github-only -->
<table><tr>
<td align="center"><a href="../index.md">Docs</a></td>
<td align="center"><b>Market</b></td>
<td align="center"><a href="../earn/index.md">Earn</a></td>
<td align="center"><a href="../wallet/index.md">Wallet</a></td>
<td align="center"><a href="../report/index.md">Report</a></td>
<td align="center"><a href="../reference/index.md">Reference</a></td>
<td align="center"><a href="https://tribulnation.com/sdk/docs/support">Support matrix</a></td>
</tr></table>
<!-- /github-only -->

# Client Order IDs

Every fill names the order it executed as `Trade.order_id`, the `response.id` that
`place_order` returned. That is enough to follow an order once you hold its response. A
strategy reacting to its own fills, such as a hedger, can see a fill on
[`trades_stream()`](streaming.md) before `place_order` has returned, though. Tagging the order
with an ID of your own lets you recognise its fills either way.

Put it in the order as `client_order_id`. The market's `random_client_order_id()` generates
one in the form it accepts:

```python
market = await sdk.market('mexc_account1:spot:BTCUSDT')
client_order_id = market.random_client_order_id()

async with market.trades_stream() as my_trades:
  await market.place_order({
    'type': 'LIMIT', 'qty': qty, 'price': price, 'client_order_id': client_order_id,
  })
  async for trade in my_trades:
    if trade.client_order_id == client_order_id:
      print(trade.order_id, trade.qty, '@', trade.price)
```

## Format and support

The SDK sends the string unchanged, so an ID of your own must follow the venue's rules:
most limit its length and characters and reject an ID already in use.
`random_client_order_id()` follows them by construction: 128 random bits as 32 hex digits on
most venues, with `0x` in front on Hyperliquid, `t-` and 28 hex digits on Gate, a UUID on Coinbase, Kraken and Pacifica, an integer in
`[2^63, 2^64)` on GRVT, one below `2^32` on Backpack, a decimal integer below `2^63` on Nado and edgeX, and the
venue's own order-id form on EVEDEX. On markets without client order IDs it returns
`None`, which `place_order` treats like no ID at all, so the code above runs unchanged
everywhere. Either field is `None` on fills that don't report it:

| Venue | Sent as | `order_id` on fills | `client_order_id` on fills |
| --- | --- | --- | --- |
| Aster | `newClientOrderId`; perpetuals take up to 36 of `A-Z a-z 0-9 . : / _ -` | Perpetual history and stream | Stream |
| Backpack | `clientId`: a whole number below `2^32`; not yet seen on a real fill | History and stream | History and stream |
| Binance | No trading | History and stream | Stream |
| BingX | `newClientOrderId` (spot), `clientOrderId` (perpetuals, no capitals): 1 to 40 letters, digits or `_`; 32 hex digits generated when none is given | History; spot stream | Spot stream; perpetual history |
| Bit2Me | `clientOrderId` | History and stream | History and stream |
| Bitget | `clientOid` (UTA `spot`, `usdt` and `margin`); 32 hex digits generated | History and stream | UTA history and stream; Classic futures stream |
| Bitstamp | `client_order_id` (spot), up to 180 characters; 32 hex digits generated when none is given | — | — |
| Bybit | `orderLinkId`, up to 36 characters | History and stream | History and stream |
| Coinbase | `client_order_id` | History and stream | Stream |
| dYdX | Ignored | Stream | — |
| edgeX | `clientOrderId`; a decimal integer below `2^63` generated when none is given | History and stream | Stream |
| EVEDEX | The order's `id`: `DDDDD:<26 hex>`, days since 2025-07-24 then random hex; generated when none is given | History and stream | History and stream (the order id) |
| Extended | The order's `id` (`externalId`), not kept unique; 32 hex digits generated | History and stream | History and stream, except on RFQ markets (`None`) |
| Gate | `text`: `t-` and 1 to 28 of `A-Z a-z 0-9 _ - .`; `t-` and 28 hex digits generated when none is given | History and stream | History and stream |
| GMX | Any text; the order carries a mark made from it, not the text itself; 32 hex digits generated when none is given | History and stream | Only fills of orders this client placed |
| GRVT | `client_order_id`: an integer, also the SDK order id | History and stream | History and stream |
| gTrade | `clientId` when opening; a close sends none, and the client keeps it in memory; 32 hex digits generated | — | — |
| Hyperliquid | `cloid`: `0x` and 32 hex digits | History and stream | History and stream |
| Kraken | `cl_ord_id` (spot), `cliOrdId` (perpetuals) | History and stream | Spot stream; perpetual history and stream |
| KuCoin | `clientOid`, up to 40 characters; 32 hex digits generated when none is given | History and stream | Stream |
| Lighter | Ignored | History and stream | — |
| MEXC | `newClientOrderId` (spot) | History and stream | History and stream |
| Nado | The order's `id`: a decimal integer below `2^64`, not kept unique | History and stream | Stream |
| OKX | `clOrdId`, up to 32 letters and digits, unique among open orders; 32 hex digits generated when none is given | History and stream | History and stream |
| Ondo Perps | `clientOrderId`, up to 64 characters, never taken twice; 32 hex digits when none is given | History and stream | History and stream |
| Pacifica | `client_order_id`: a full UUID | History and stream | History and stream |
| Phoenix | The order's client id: 32 lowercase hex digits, not kept unique by the venue; generated when none is given | History, except what a resting order filled on arrival; stream, for the taker fills of this client's own orders | As `order_id`; on maker fills in history, for this client's own orders |

Where you give none, Aster, Binance and Bybit spot generate an ID, and so does the SDK on
Coinbase, which requires one: fills report that one. On Coinbase, reusing an ID doesn't
place a second order; you get back the order already placed under it. BingX can do the same, and
raises `BadRequest` if that order has another side, price or size. On Extended it
does: the venue accepts a second order under the same ID. So does Phoenix, but the client
remembers the IDs it sent for a day, and gives back the first order. Deribit serves public data
only.

<!-- next -->

---

← [Streaming](streaming.md) · **Next:** [Types](types.md) →

<!-- /next -->
