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

> Perpetuals and swaps, market data only. `tribulnation-variational`, venue name `variational`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Variational-specific.

Variational has no order book: one liquidity provider quotes a price for each whole order.
`depth` gives an [indicative book](#indicative-book), made from its public quotes.

## Account

```toml
[accounts.variational]          # market data without an API key
venue = "variational"
public = true

[accounts.variational-key]      # also rules, index and perp_stats
venue = "variational"
private_key = "$VARIATIONAL_PRIVATE_KEY"
```

`private_key` is the private half of an API key; the variable shown is the default. On
testnet, use `venue = "variational_testnet"`, whose default is
`$VARIATIONAL_TESTNET_PRIVATE_KEY`.

`rules`, `index` and `perp_stats` follow the venue's published specification and have not run
with a real key yet. Accounts and orders are not implemented yet.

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

## Reading many markets

Each public request reads every market, and the venue allows 10 in 10 seconds per IP address.
`depth` shares one for 2 seconds. To read `next_funding` of many markets, pass it a `ttl`.

## Not supported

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
