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

# Ondo Perps Market

> Market data of perpetuals and spot. `tribulnation-ondo-perps`, venue names `ondo-perps` and `ondo-perps-testnet`.

See the [generic market interface](../index.md) for the shared method surface. This page
covers only what is Ondo Perps-specific.

For now this venue gives market data, and an account's fees and leverage. Trading and the
other account reads raise `NotImplementedError`.

## Account

```toml
[accounts.ondo-perps]
venue = "ondo-perps"            # or "ondo-perps-testnet", Ondo Perps' sandbox
api_key = "$ONDO_PERPS_API_KEY"
api_secret = "$ONDO_PERPS_API_SECRET"

[accounts.ondo-perps-public]    # no credentials
venue = "ondo-perps"
public = true
```

A `public` account serves everything but `candles`, `fees` and `leverage`, which raise
`AuthError`: Ondo Perps gives candles to accounts only. With the fields omitted,
`ondo-perps` reads `ONDO_PERPS_API_KEY` and `ONDO_PERPS_API_SECRET`, and
`ondo-perps-testnet` the same names prefixed `ONDO_PERPS_TESTNET_`. The sandbox has its own
accounts and API keys.

## IDs

- Two exchanges, `perp` and `spot`. Market ids are Ondo Perps' names, case-sensitive:
  `ondo-perps:perp:XAU-USD.P`, `ondo-perps:spot:SPY-USDC`.
- Perpetuals are quoted in USD, and margined in USDC in a wallet of their own: their
  `collateral_id()` is `<account>:perp`. Spot assets are `<account>:spot:SPY` and
  `<account>:spot:USDC`, and funds move between the two wallets only by a transfer.

## Semantics

- `depth` and `depth_stream` hold at most 100 levels a side. Every stream message is a whole
  book, and consumers of one market share one subscription.
- `tickers` come from one request per exchange, with 24h base and quote volume and without
  the sizes at the best prices. A `last`, `bid` or `ask` is `None` when there is none.
- `rules().fees` is the lowest tier of the fee schedule, `None` on the sandbox, which
  publishes none. `fees()` is the account's own rates. A perpetual's fees are in USDC. On
  spot `rules().fee_asset` is `None`: a buy pays in the asset bought, a sell in USDC.
- The smallest order is one `step_size`. The largest position and the leverage brackets stay
  in `rules().details`.
- `rules().api` is false for a market Ondo Perps has disabled or halted. Such a market is
  still listed, its book is empty, and its stream can be refused with `BadRequest`.
- Candles serve `1m`, `5m`, `15m`, `1h`, `4h` and `1d`, with base volume only. Periods
  without trades are included, with a volume of zero.
- `index` and the index in `perp_stats` are the oracle price.
- Funding is paid every hour, positive when longs pay. `next_funding` and the funding in
  `perp_stats` are the estimate for the current hour. `funding_rates` holds the paid rates,
  stamped a fraction of a second after the hour.
- `leverage()` is the account's setting on the market.

Market data is checked on live and on the sandbox (2026-12-27); `candles`, `fees` and
`leverage` on the sandbox only.

## Not supported yet

Orders, fills, positions, margin, balances and funding payments raise
`NotImplementedError`: they have not been checked on an account with funds. `set_leverage`
is not supported either.

<!-- next -->

---

← [OKX Market](okx.md) · **Next:** [Pacifica Market](pacifica.md) →

<!-- /next -->
