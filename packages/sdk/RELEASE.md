# tribulnation-sdk 4.7.0

A minor release: two new account-safety reads and controls, through the gateway too.
Nothing is removed or renamed; adapters keep working on their current releases.

Added:

1. `Market.cancel_all_after(after: timedelta) -> CancelAfter`: arms (or, with `0`,
   disarms) the venue's cancel-all timer, a dead man's switch. The default raises
   `NotSupported`; Aster, Binance USD-M, Kraken Spot, Hyperliquid and Lighter implement it
   in their next releases (#475). Through the gateway it is the `cancel_all_after`
   message; with no reply in 30 s the proxy raises `NetworkError`, since the timer's state
   is then unknown.
2. `Exchange.volume_quota(*, ttl=None) -> VolumeQuota | None` and the `VolumeQuota` type:
   the account's volume-earned action budget (`remaining`, `observed_at`; `cap`, `used`,
   `volume` when the venue reports them). The default answers `None`: no volume quota.
   Lighter and Hyperliquid implement it in their next releases (#479, ADR 0078). Through
   the gateway it is the `volume_quota` message; a gateway older than it drops the request,
   and the proxy then answers `None` after 10 s.

Gateways and proxies of different versions interoperate: the new messages are the only
protocol change, and an older peer ignores what it does not know.

Release qualification re-records the read suites and market consistency of every venue
in scope, since `Market` and `Exchange` are shared SDK inputs. Only read-only suites run.
