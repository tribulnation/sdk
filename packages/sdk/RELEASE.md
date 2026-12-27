# tribulnation-sdk 5.1.0

Five new venues. Nothing breaking: existing venues and the SDK's own interfaces are
unchanged.

New venues, each with its account class, its key in `Settings` and its extra:

1. **OKX** (`tribulnation-sdk[okx]`): spot, linear swaps and X-Perps (OKX's perpetuals for EU
   accounts), on the `global`, `eea`, `us` and `tr` sites, and demo trading as
   `okx_testnet`. Market and Report snapshots.
2. **BingX** (`[bingx]`): spot and perpetuals settled in USDT or USDC, and demo trading as
   `bingx_testnet`. Market.
3. **Pacifica** (`[pacifica]`): spot and USDC-margined perpetuals, on mainnet and testnet. An
   address alone serves every account read. Market and Report snapshots.
4. **edgeX** (`[edgex]`): USDC-margined perpetuals. Market and Report snapshots.
5. **gTrade** (`[gtrade]`): perpetuals margined in USDC on Arbitrum. Its order book is virtual:
   `depth` gives the prices a new market order would fill at. Market and Report snapshots.

```python
from tribulnation.sdk import MarketSDK
from tribulnation.sdk.impl import accounts

sdk = MarketSDK({'okx': accounts.Okx(public=True)})
```

What each venue supports, and what has not been tried with real orders, is in its page under
[docs/market/implementations](../../docs/market/implementations/) and in its README.

The five packages are released with this one: tribulnation-okx 0.2.0, -bingx 0.2.0,
-pacifica 0.1.0, -edgex 0.1.0 and -gtrade 0.1.0. They require `tribulnation-sdk>=5.1.0,<6`,
which brings their accounts and settings. The other venue packages keep their releases and
their `>=5.0.0,<6` requirement; no upgrade is needed.

Release qualification re-records the read suites and market consistency of every venue,
since shared SDK modules changed. Only read-only suites run. EVEDEX, edgeX and gTrade qualify
on public data only (ADR 0072).
