<p align="center">
  <a href="https://tribulnation.com/sdk/docs/market/implementations/evedex">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://tribulnation.com/media/lockups/evedex-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://tribulnation.com/media/lockups/evedex-light.svg">
      <img alt="Tribulnation SDK EVEDEX" src="https://tribulnation.com/media/lockups/evedex-light.svg" width="520">
    </picture>
  </a>
</p>

<p align="center">
  <em>Tribulnation SDK implementation for EVEDEX perpetuals.</em>
</p>

Perpetual Market and Report support for [EVEDEX](https://evedex.com/), built on
`typed-evedex`. Install with `pip install tribulnation-evedex`.

```python
from tribulnation.evedex import EvedexMarket

async with EvedexMarket.new() as venue:
  perp = await venue.perp_exchange('perp')
  market = await perp.market('BTCUSD')
  book = await market.depth(levels=5)
```

An API key reads the account; the wallet's private key also signs orders and opens the
private fills stream:

```python
venue = EvedexMarket.new(api_key='…')  # account reads only
venue = EvedexMarket.new(private_key='0x…')  # reads and trading
```

`MarketSDK` resolves `EVEDEX_API_KEY` and `EVEDEX_PRIVATE_KEY`; `typed-evedex` also
fills an unset key from them when the other one is given.

1. One exchange, `perp`, on the production exchange (evedex.com). Market ids are
   instrument names (`BTCUSD`); the collateral, fee and funding coin is `usdt`.
2. Public data: discovery, tickers (best bid and ask, last price, 24h volumes), rules,
   depth, a shared book stream, candles in the six SDK intervals, index, `perp_stats`
   and the next hourly funding settlement. No funding-rate history is published.
3. Account and trading: fees, order queries, open orders, trade history, positions,
   collateral, leverage, available notional and remaining position limit with an API
   key; `set_leverage` too. The fills stream, `MARKET` (an IOC limit) and `LIMIT`
   orders (good-till-cancelled, or `settings={'evedex': {'time_in_force': 'IOC'}}`)
   and every cancellation method with the private key. EVEDEX refuses post-only
   orders, so `POST_ONLY` raises `NotImplementedError`. Stream fills carry no fee, and
   their ids differ from `trades_history`'s. Refusals
   raise `OrderRejected`. Funding payments are not supported.

`Report` snapshots one account, its trading balance and positions and its wallet:

```python
from tribulnation.evedex import Report

async with Report.new(api_key='…') as report:
  record = await report.snapshot()
```

See [EVEDEX Market](../../../docs/market/implementations/evedex.md) for account
configuration through `MarketSDK` and venue-specific semantics.

## One-Click Trading credentials

Use `EvedexMarket.new(delegate_private_key=..., owner_address=..., api_key=...)`.
The key must already be authorized through EVEDEX One-Click Trading. The identity
is the exchange account's `wallet` field; the client validates it against the API
key and verifies the delegate registration before private REST calls. Withdrawals
and owner-only calls fail locally. Existing owner-key construction is unchanged.

The SDK account configuration accepts the same three fields, including explicit
environment references such as `$EVEDEX_DELEGATE_PRIVATE_KEY`. Delegate mode never
resolves `$EVEDEX_PRIVATE_KEY` and never logs in with the delegate. Mixed or partial
configuration is refused. No owner key belongs on the trading host.

Without an explicitly provisioned browser session, private `trades_stream` is
unavailable in delegate mode. The upstream socket needs an owner JWT. REST `trades_history` remains available, but a polling
wrapper without durable consumer acknowledgements cannot guarantee no missed or
duplicate fills across restarts. Callers must provide durable reconciliation before
using this mode for automated hedging. Public market streams are unaffected.

This feature requires a typed-evedex build with delegate credentials and the current
uint32 leverage signature schema. The dependency floor will be set after that build
is released; this feature does not publish or select an unreleased package version.


For optional persistent ownerless login through `tn gateway`, see
[EVEDEX browser login](../../../docs/gateway.md#evedex-browser-login).
`EvedexMarket.new` accepts `session_file` with explicit delegate credentials and
requires an async context for storage ownership and background renewal. `Report`
takes no session: it reads with the API key and never takes the file's lease. The gateway supplies
the browser interaction; direct library use alone does not start a login listener.

See [Export an EVEDEX One-Click Trading key](../../../docs/evedex-export.md) for
the external-wallet Settings → Security export workflow and account validation.
