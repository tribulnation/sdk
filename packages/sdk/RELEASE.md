# tribulnation-sdk 5.3.0

Three new venues. Nothing breaking: the SDK's own interfaces are unchanged.

New venues, each with its account class and its extra. All of them serve market data without
credentials; how far account reads and orders have been tried differs:

1. **Gate** (`tribulnation-sdk[gate]`): spot, and perpetuals settled in USDT. Market.
   Beta: only public market data has run against Gate. Account reads and orders have never run
   on a real or test account, only against a simulated Gate. If Gate changes the size of a
   contract, orders can go out in the old size for up to an hour, until the lists are read
   again; `rules(refetch=True)` reads them at once.
2. **Ondo Perps** (`tribulnation-sdk[ondo-perps]`): perpetuals settled in USDC, no spot
   markets. Market. Orders and account reads have run on Ondo Perps' sandbox only.
3. **Backpack** (`tribulnation-sdk[backpack]`): spot, and perpetuals settled in USDC. Market,
   and a Report `snapshot()`. Account reads, orders, cancels and the fills stream have run on a
   real EU account. `leverage`, `available_notional` and `funding_payments` have only run
   offline.

```python
from tribulnation.sdk import MarketSDK
from tribulnation.sdk.impl import accounts

sdk = MarketSDK({
  'gate': accounts.Gate(public=True),
  'ondo-perps': accounts.OndoPerps(public=True),
  'backpack': accounts.Backpack(public=True),
})
```

What each supports is in its page under
[docs/market/implementations](../../docs/market/implementations/index.md) and in its README.

`tribulnation-gate` 0.2.0, `tribulnation-ondo-perps` 0.1.0 and `tribulnation-backpack` 0.2.0 are
released after this one, and each extra installs once its package is out. The other venue
packages keep their releases and their requirements; no upgrade is needed.

Release qualification re-records the read suites and market consistency of every venue, since
shared SDK code changed. Only read-only suites run. EVEDEX, edgeX, gTrade, Bitstamp, Gate, Ondo
Perps and Backpack qualify on public data only (ADR 0072).
