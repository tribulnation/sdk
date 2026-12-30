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

# Implementations

What each venue does differently behind the shared `Market` interface: account fields,
exchange and market ID conventions, accepted `settings`, and venue-specific semantics.
Per-method differences are on the [Methods](../methods.md) page, under each method.

- [dYdX](dydx.md) — perpetuals only; subaccounts as the exchange qualifier
- [Hyperliquid](hyperliquid.md) — spot and perpetuals, several exchanges under one venue
- [MEXC](mexc.md) — spot only
- [Bitget](bitget.md) — spot and USDT-, USDC- and coin-margined perpetual data; account reads and UTA trading on spot, spot margin and USDT
- [Coinbase](coinbase.md) — spot only; authenticated access recommended, explicit public fallback
- [Kraken](kraken.md) — spot and USD linear perpetuals, trading on both; separate Spot and Futures API keys, altname spot market ids

- [Backpack](backpack.md): spot and perpetuals; symbol market ids, one API secret
- [BingX](bingx.md) — spot and USDT-M perpetuals (USDT and USDC); one pool per settlement coin, one-way mode to trade
- [Bit2Me](bit2me.md) — Trading Spot only; `<base>/<quote>` market ids, `MARKET` as a price-protected IOC limit
- [Bitstamp](bitstamp.md) — spot, and public data of linear perpetuals; Bitstamp's market names (`BTC/USD`, `BTC/USD-PERP`) as market ids
- [Deribit](deribit.md) — public spot and linear perpetuals; four intraday candle intervals
- [edgeX](edgex.md) — perpetuals; contract-name market ids, an API key for account reads, signer-key orders
- [EVEDEX](evedex.md) — perpetuals; instrument-name market ids, an API key for account reads, wallet-signed orders
- [Extended](extended.md) — perpetuals; one sub-account per API key, indicative books on RFQ markets
- [Gate](gate.md) — spot and USDT perpetuals; separate spot and futures accounts, classic one-way account to trade perpetuals
- [GMX](gmx.md) — perpetuals on Arbitrum against liquidity pools, USDC collateral; `MARKET` orders signed with the wallet's key
- [GRVT](grvt.md) — perpetuals and spot; instrument-name market ids, a read-only API key for account reads
- [gTrade](gtrade.md) — perpetuals on Arbitrum, USDC collateral; market orders sent through your own node
- [KuCoin](kucoin.md) — Classic spot and linear perpetuals; contracts converted to base units, cross-margin trading
- [Lighter](lighter.md) — perpetuals and spot; numeric market ids, unified accounts for spot collateral
- [margin.trade](margin-trade.md) — perpetuals and spot; Solana keys with agent wallets, per-market fee rates
- [Nado](nado.md) — perpetuals and spot on one unified account; symbol market ids, an address for account reads
- [OKX](okx.md) — spot, linear swaps and X-Perps on one of four sites; spot or futures account mode to trade
- [Ondo Perps](ondo-perps.md) — perpetuals; market names as ids
- [Pacifica](pacifica.md): spot and perpetuals; symbol market ids, an address for account reads, books of 10 levels a side
- [Phoenix](phoenix.md): perpetuals on Solana, USDC collateral; symbol market ids, an address for account reads, orders sent through your own node (not yet tried on Solana)
- [RISEx](risex.md) — perpetuals; numeric market ids, address-only account reads, signer-key trading

<!-- next -->

---

← [Methods](../methods.md) · **Next:** [dYdX Market](dydx.md) →

<!-- /next -->
