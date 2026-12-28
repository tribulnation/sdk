<!-- github-only -->
<table><tr>
<td align="center"><a href="../../index.md">Docs</a></td>
<td align="center"><b>Market</b></td>
<td align="center"><a href="../../earn/index.md">Earn</a></td>
<td align="center"><a href="../../wallet/index.md">Wallet</a></td>
<td align="center"><a href="../../report/index.md">Report</a></td>
<td align="center"><a href="../../reference/index.md">Reference</a></td>
<td align="center"><a href="https://tribulnation.com/sdk/docs/support">Support matrix</a></td>
</tr></table>
<!-- /github-only -->

# Variational Market

> Perpetuals and swaps. `tribulnation-variational`, venue name `variational`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Variational-specific.

Variational has no order book: one liquidity provider quotes a price for each whole order.
`depth` gives an [indicative book](#indicative-book), made from its public quotes.

## Account

```toml
[accounts.variational]          # market data without an API key
venue = "variational"
public = true

[accounts.variational-key]      # trading and account reads too
venue = "variational"
private_key = "$VARIATIONAL_PRIVATE_KEY"
```

`private_key` is the private half of an API key; the variable shown is the default. On
testnet, use `venue = "variational_testnet"`, whose default is
`$VARIATIONAL_TESTNET_PRIVATE_KEY`. To trade, create the key with **Allow Trading**.

What needs a key has run on testnet only: on mainnet the venue gives API access to selected
accounts for now.

## Markets

One exchange, `perp`, with the venue's symbols as market ids: `variational:perp:BTC-PERP`,
`variational:perp:XAU-SWAP`. Swaps have trading hours. Everything settles in USDC, and there
are no trading fees.

`rules` gives the price step at the mark price. The step can change at a power of ten, so a
limit price on the other side of one from the mark may need a coarser step.

## Indicative book

The venue publishes a bid and an ask for orders of 1,000, 100,000 and, on the largest
markets, 1,000,000 USDC. `depth` turns them into levels, so that `Book.market_buy_price` and
`Book.market_sell_price` give the quoted price for those sizes, or a slightly worse one, and
an estimate in between.

- It is **not executable**: an order may fill at another price. Bound every order by its own
  price, never by the book.
- `Book.time` is when the venue made the quotes, usually up to 100 seconds ago.
- `depth` raises `MissingData` for a market without quotes, such as a closed swap, and when
  they are more than 3 minutes old. `tickers` then leave the bid and ask out.

## Orders

An order fills whole or not at all, and never at a worse price than its own.

- `LIMIT` waits until the venue would fill it at `price`, then fills or is rejected.
- `MARKET` is that same order, cancelled if it has not filled in about two seconds. The call
  returns once the order is over, so `filled_qty` is always its final fill, with or without
  `confirm`.
- `POST_ONLY` is refused: the venue has none.

> **A `MARKET` order can wait on the venue for a moment, until it is cancelled. If your
> process dies in that moment, it keeps waiting:** check `open_orders` when you start again.

When the SDK cannot tell what became of an order, it raises `ApiError` with your client
order ID, or the random one it sent: the order may wait or fill. If you cancel the task of a
`MARKET` order, the SDK still follows the order to its end first and logs that end. This can
take some seconds, or minutes when the venue limits your requests.

**Do not place orders inside `Context.retried()`:** a retry places another order.

`confirm` reads a `LIMIT` order at once, then ever less often, down to about every 8 seconds.

```python
await market.place_order(order, settings={'variational': {'reduce_only': True}})
```

`reduce_only` is the only setting; anything else raises `ValueError`.

`cancel_order` raises `OrderNotFound` for an order that filled or was rejected, and
`BadRequest` for one being executed, which may still fill.

**`cancel_open_orders` also removes the market's take-profit, stop-loss and stop-limit
orders, and with them the protection of an open position.** `open_orders` leaves those out,
so an empty `open_orders` does not mean there are none. An order being executed may still
fill, but the take-profit and stop-loss attached to it are cancelled.

## Rate limit

The venue allows 60 request weight a minute per account, and per IP address, and bans clients
that go on over it. Most requests weigh 1. A `MARKET` order sends two to four requests, ten in
the worst case. `trades_history` sends at least one for each week: a year is 53.

After a 429, or when the venue says it is overloaded or down, the SDK sends nothing signed
until the wait the venue asked for is over, or a minute when it asked for none: calls raise
`RateLimited` at once, while a `MARKET` order under way sits it out. When the venue asks for
more than 90 seconds, as in a ban, that order is left where it is, and `place_order` raises
the `ApiError` above. The limit is kept per client: other programs using the same account
are not seen.

## Margin and fills

`perp_collateral` is the account's cross pool, or the collateral set aside for the market in
isolated margin. New margin always comes from the pool, `<account_id>:perp`. `leverage` reads
the market's setting; the API cannot change it.

`trades_history` has liquidations too. Fills carry no fee, since the venue charges none, and
can appear a few seconds late.

## Reading many markets

Each public request reads every market, and the venue allows 10 in 10 seconds per IP address.
`depth` shares one for 2 seconds. To read `next_funding` of many markets, pass it a `ttl`.

## Not supported

- `set_leverage` and `funding_payments`: the API has neither.
- `depth_stream` and `trades_stream`: the venue has no streams.
- `candles` and `funding_rates`: it has no history of either.
- Funding of swaps: longs and shorts have their own rates, so the one rate these methods
  return would be wrong for a side.
- Open interest in `perp_stats`: the venue gives it in USDC only.
- The last price in `tickers`: the venue has none.

What works without a key comes from the venue's older public API, which it plans to retire.

<!-- next -->

---

← [RISEx Market](risex.md) · **Next:** [Earn](../../earn/index.md) →

<!-- /next -->
