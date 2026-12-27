# tribulnation-sdk 5.2.0

One new venue and one fix. Nothing breaking: the SDK's own interfaces are unchanged.

New venue, with its account class and its extra:

1. **Bitstamp** (`tribulnation-sdk[bitstamp]`): spot and perpetuals. Public market data on both;
   account reads and orders on spot only. Market.

```python
from tribulnation.sdk import MarketSDK
from tribulnation.sdk.impl import accounts

sdk = MarketSDK({'bitstamp': accounts.Bitstamp(public=True)})
```

What it supports, and what has not been tried with real orders, is in its page under
[docs/market/implementations](../../docs/market/implementations/bitstamp.md) and in its README.

Fixed:

1. **Streams closed and reopened at the same moment.** Subscribing to a market's stream just as
   its last subscriber left could fail with "Already subscribed". The new subscriber now waits
   until the old stream is closed. It affected every venue; no code change is needed.

`tribulnation-bitstamp` 0.2.0 is released after this one, and `tribulnation-sdk[bitstamp]`
installs once it is out. The other venue packages keep their releases and their requirements; no
upgrade is needed.

Release qualification re-records the read suites and market consistency of every venue, since
shared SDK code changed. Only read-only suites run. EVEDEX, edgeX, gTrade and Bitstamp qualify on
public data only (ADR 0072).
