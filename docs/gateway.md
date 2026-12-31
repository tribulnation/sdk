<!-- github-only -->
<table><tr>
<td align="center"><b>Docs</b></td>
<td align="center"><a href="market/index.md">Market</a></td>
<td align="center"><a href="earn/index.md">Earn</a></td>
<td align="center"><a href="wallet/index.md">Wallet</a></td>
<td align="center"><a href="report/index.md">Report</a></td>
<td align="center"><a href="reference/index.md">Reference</a></td>
<td align="center"><a href="https://tribulnation.com/sdk/docs/support">Support matrix</a></td>
</tr></table>
<!-- /github-only -->

# SDK gateway

The optional gateway hosts SDK venue connections in a standalone process. Its
`ProxySDK` exposes the supported market operations over a local Unix socket.
It does not provide remote coverage of every SDK surface.

## Install and run

```sh
pip install 'tribulnation-sdk[gateway,hyperliquid]'
tn gateway --config sdk.toml
```

The `tn` launcher is supplied by `tribulnation-cli`. Install providers in the same
Python environment. `tn --help` discovers the gateway without importing it;
`tn gateway --help` does not load venue drivers. Running the command without the
`gateway` extra reports the installation command.

```toml
[gateway]
socket = "/tmp/tribulnation-sdk.sock"

[accounts.hl]
venue = "hyperliquid"
address = "$HYPERLIQUID_ADDRESS"
private_key = "$HYPERLIQUID_PRIVATE_KEY"
```

1. `--config/-c` defaults to `sdk.toml`; `.env` beside that file is loaded first.
   Accounts use the existing SDK `[accounts.<id>]` model and environment checks.
2. `--socket/-s` overrides the configured socket. The default gateway's is
   `/tmp/tribulnation-sdk.sock` when `[gateway].socket` is omitted. `ProxySDK.load` reads
   the socket from the file, so with [several gateways](#several-gateways) set it there.
3. `--verbose/-v` enables gateway debug logging, with the [order timings](#order-timings);
   `-vv` enables all debug logging.
4. SIGINT/SIGTERM closes the gateway and SDK resources and removes the socket.

## Several gateways

A gateway runs in one Python thread, so a venue with a lot of traffic delays the orders and
books of all the others in it. Give that venue a gateway of its own: each one is a separate
process, at a cost of about 100 MB of memory.

```toml
[gateway]
socket = "/tmp/tribulnation-sdk.sock"

[gateway.bitget]
socket = "/tmp/tribulnation-bitget.sock"
accounts = ["bitget1"]
```

```sh
tn gateway          # every account that no other gateway lists
tn gateway bitget   # only bitget1
```

1. Any table inside `[gateway]` is one more gateway. Its name is free, and `socket` and
   `accounts` are required.
2. `[gateway]` serves the rest. If the others list every account, it need not run.
3. Keep all accounts of a venue in one gateway. Venues limit requests per machine, and two
   gateways do not know what the other has used.
4. An account that is unknown or in two gateways, or a socket used twice, is refused at
   start.
5. An EVEDEX account with [browser login](#evedex-browser-login) logs in through the gateway
   that serves it: that one prints the link and listens on the `[auth.browser]` port. There
   is one port, so keep all such accounts in one gateway.

A client reads the same file and reaches each account through its gateway:

```python
from tribulnation.sdk.gateway import ProxySDK

async def read_books():
    async with ProxySDK.load('sdk.toml') as sdk:
        hyperliquid = await sdk.market('hl::BTC')
        bitget = await sdk.market('bitget1:usdt:BTCUSDT')  # through the bitget gateway
        return await hyperliquid.depth(), await bitget.depth()
```

It connects to a gateway on the first request for one of its accounts. When a gateway is
down, requests for its accounts raise `NetworkError`, and no other gateway is tried; the
other accounts keep working. `venues()` asks all of them, so it needs all of them up.
Credentials are not read.

## Python API

```python
import asyncio
from tribulnation.sdk import MarketSDK
from tribulnation.sdk.gateway.server import run_gateway

asyncio.run(run_gateway('/tmp/tribulnation-sdk.sock', MarketSDK.load('sdk.toml')))
```

`run_gateway(socket_path, sdk)` takes a `TradingMarkets` instance. `gateway_app(sdk)` returns an aiohttp application for embedding;
it owns the supplied SDK's async resource lifetime, so do not enter that SDK
separately. `Gateway` is the lower-level request handler.

```python
from tribulnation.sdk.gateway import ProxySDK

async def read_book():
    async with ProxySDK.at('unix:///tmp/tribulnation-sdk.sock') as sdk:
        market = await sdk.market('hl::BTC')
        return await market.depth()
```

IDs given to `ProxySDK` are account-based addresses, and each proxy's `id` stays
that address: every later request (`depth`, `place_order`, ...) is routed with it.
As with the direct SDK, `account_id` is the address's account key and `venue_id` is
the venue the gateway-side object reports, so a market resolved as
`hl::BTC` with the account above has `id == 'hl::BTC'`,
`account_id == 'hl'` and `venue_id == 'hyperliquid'`.

1. `market`, `perp_market`, `exchange` and `perp_exchange` make one round trip,
   which resolves the exchange at the gateway and returns its product type and
   venue. `venue` makes one round trip (a `venue` request carrying the
   `account_id`) returning the venue.
2. Resolutions are cached per address for the lifetime of the `ProxySDK`; repeated
   calls make no further round trips. Failed resolutions are not cached.
3. Every request addressing a venue or exchange carries the account key as
   `account_id`; replies carry `venue_id` as a `VenueId`. Upgrade the client and
   the gateway together: older peers name the account field `venue_id`.

`ProxySDK.at(url, timeout=timedelta(minutes=1))`, like `ProxySDK.load`, sets how long connecting, and
each request, waits for the gateway; `None` waits for ever.

1. A request without a reply in time raises `NetworkError`, and its outcome is unknown: an
   order may be live, so check `open_orders` or your fills before sending another. The
   proxy never sends a request again by itself. The same goes for a connection that drops
   before the reply. When the gateway cannot be reached at all, the `NetworkError` says that
   nothing was sent.
2. `place_order` waits for its `confirm` on top of the timeout.
3. `cancel_all_after` waits as long as any other request, a minute by default. Set a
   shorter timeout if you need to know sooner that the timer may not be set.
4. An open stream is not timed: it can stay quiet for as long as the market does.
5. A long `candles`, `trades_history`, `funding_rates` or `funding_payments` window is one
   request. Raise the timeout if it needs more than a minute.
6. A gateway that does not know a request raises `ValueError` at once. Gateways of SDK 5.3
   and earlier do not answer it: a call times out, and a stream stays silent without an
   error.

Clients need the `gateway` extra but do not need installed venue adapters or
credentials. Each gateway needs the adapters for the accounts it
serves, and the credentials of every account in the file: all are checked at start.
The server binds a Unix socket and exposes `/debug/memory` diagnostics.
It does not configure authentication or a TCP listener. Treat access to the socket
as access to the configured accounts, including their trading operations.

## Order timings

The gateway can log where the time of each order request goes. It is off by default; the
`tribulnation.sdk.gateway.timings` logger at `INFO`, set before the gateway starts, turns
it on, as does a root logger at `INFO`:

```python
import logging

logging.basicConfig()
logging.getLogger('tribulnation.sdk.gateway.timings').setLevel(logging.INFO)
```

Once a minute, and at shutdown, every venue and operation used in that minute gets a
summary and its slowest request, on one line each (wrapped here):

```
kucoin cancel_order n=120 failed=0
  | queue p50=0.05ms p90=0.06ms p99=0.16ms max=1.02ms | out p50=… | venue p50=…
  | back p50=… | total p50=…
kucoin cancel_order slowest: 2026-12-28T17:45:52.691533Z perp:BTCUSDT
  queue=0.05ms out=0.95ms venue=11.29ms back=0.14ms total=12.43ms
```

A request's parts add up to its `total`, from the gateway reading it to the reply written:

1. `queue`: waiting for the event loop to start on it.
2. `out`: until the venue has been called: resolving, signing, encoding and sending.
3. `venue`: the longest single wait of the call, which is normally the venue's round trip.
   It ends when the event loop picks the answer up, so a busy loop makes it longer.
4. `back`: decoding the answer and writing the reply.

`slowest here` is a second line, when another request spent more time outside `venue`.
Placements are split by order type, and by whether they wait for confirmation. `failed`
counts requests answered with an error; they are part of the summary. A request whose
market could not be loaded is under `unresolved` instead of its venue.

1. A call that makes several venue requests, such as one that opens a connection or reads
   the order back, has the others in `out` or `back`. If the venue answers faster than the
   gateway's own waits, `venue` can be one of those. A call that never waits, such as an
   order refused before it is sent, is all `out`.
2. A request that reaches the gateway while its event loop is blocked is only seen once
   the loop reads it. That delay is not in `total`; the client's own round trip has it.
3. The lines name venues and markets, never accounts, order IDs, prices or sizes.

## Preserved scope and compatibility

1. The frames are specified in [Gateway wire protocol](gateway-protocol.md), with a
   JSON Schema, for clients in other languages. The upgrade negotiates the
   `tribulnation-gateway.v2` subprotocol (SDK 3.0, ADR 0051, which split spot from
   margin requests); v1 peers, including those from SDK 2.17 and earlier that name no
   subprotocol, are refused. The codec uses msgspec
   instead of pydantic, so the `gateway` extra installs `msgspec`.
2. Binary JSON WebSocket frames, request tags and correlation IDs are unchanged,
   except for the added `venue` request, the `venue_id` on `exchange` replies, and
   the account field of venue and exchange requests, renamed from `venue_id` to
   `account_id`.
   Decimal/time serialization, error transport, bounded stream inboxes and
   reconnection behavior retain the existing implementation.
3. Supported calls include venue/exchange discovery, market rules, fees, books,
   tickers, statistics, candles, orders, positions, collateral, account leverage and
   funding. Streams
   cover depth and trades. Wallet, Earn, Report, and newer exchange history methods
   are not added by this migration. Unsupported inherited SDK methods remain
   unsupported; this is not a general RPC adapter for arbitrary SDK methods.
4. Public gateway types are `ProxySDK`, `Gateway` and `GatewayError`.
5. Venue settings remain nested JSON objects, but the codec no longer imports
   dYdX/Hyperliquid (or mutates the SDK Settings module) to build its schema. It
   preserves Lighter and future venue settings too. Validation of venue-specific
   values belongs to the selected adapter; the transport validates the object
   shape. This intentionally removes the old codec's eager venue validation and
   unknown-key dropping.
6. This port does not add venue-native `random_client_order_id()` generation to
   proxy markets. Callers may supply an already-valid `Order.client_order_id`;
   the codec preserves it.
7. No new fan-out, book-integrity, rate-limit, retry, replay, or slow-client
   guarantees are introduced here. These remain properties of the existing
   implementation and selected venue adapters.

The ownership decision and release qualification boundaries are recorded in
[ADR 0032](https://github.com/tribulnation/sdk/blob/main/dev-docs/adr/0032-sdk-gateway.md).

## EVEDEX browser login

Follow [Export an EVEDEX One-Click Trading key](evedex-export.md) to obtain the
authorized key, then create an API key for the same exchange wallet.
The owner private key stays in the browser wallet. This is opt-in; existing
`private_key` accounts continue to sign in automatically.

```toml
[accounts.evedex]
venue = "evedex"
delegate_private_key = "$EVEDEX_DELEGATE_PRIVATE_KEY"
owner_address = "$EVEDEX_OWNER_ADDRESS"
api_key = "$EVEDEX_API_KEY"
login = "browser"
session_file = ".state/evedex-session.json"

[auth.browser]
host = "127.0.0.1"
port = 3122
```

Start `tn gateway --config accounts.toml`, with the gateway's name if the account is in one
of [several](#several-gateways). The gateway prints a temporary wallet-login
URL. On a VM, forward the port from your laptop:

```sh
ssh -N -L 3122:127.0.0.1:3122 user@your-vm
```

Open the printed URL in a browser with an Ethereum wallet extension, connect the
owner wallet, check the full signing/exchange addresses, then sign in. The page
requires a personal-sign capable EOA wallet; WalletConnect and embedded-wallet
export are not implemented. EVEDEX's SIWE message names EVEDEX while this setup page
runs on your gateway: review the wallet's domain warning. Actual wallet acceptance
and live fills through expiry/reconnection still require manual verification.

Only the server receives and saves tokens. The path is relative to the config file;
keep its parent directory private, outside Git, on persistent storage. The token file
is written atomically with mode 0600 and leased to one process. Do not share that
file between two gateways. Reports never open it: they read with the API key. The
saved pair is bound to the configured exchange wallet and environment, and
owner-JWT/API-key identity are checked before use. A saved pair of another wallet
is removed and the gateway prints a login link; an API key of another wallet stops
the account from starting until the configuration is fixed. The injected wallet's EOA can
differ from the exchange wallet only if EVEDEX maps the login to that account.

The gateway enters each browser account at start and owns automatic refresh from
then on, even without REST traffic. Restart restores the saved pair without another
owner signature. An EVEDEX outage at start keeps the saved pair, and the gateway
retries entering the account in the background. Only a refresh rejected as revoked (`401
unauthorized_error`, as after a logout) clears the pair at once. Other failures, such
as a `403` from the network edge, keep it and retry with backoff, up to every 5
minutes; after 3 rejections in a row (any `401`/`403`) with the access token already
expired, the pair is treated as dead and cleared too. A network or server error
between them restarts that count. If another process holds the token file, the
gateway logs that, with the holder's pid when known, and retries.
Whenever a wallet login is needed, the gateway prints a live login link, the same one
at most every 5 minutes and a new one once it is used or expired. Browser mode never
uses an owner key from the environment. Order writes, reads and cancels authenticate
with the One-Click key and the API key, so they do not depend on the owner session;
the session only authenticates private streams. An owner session is broad account
access, including settings permissions, although the delegate client continues to
block nontrading writes locally.

Private fills use the supplied session. Reconnect/subscription attempts use its
current token; an expired subscription request refreshes and retries once. Refresh
does not update an already-open subscription in place. Stream failures propagate,
so the consumer must reopen and reconcile history. This feature does not promise
exactly-once fills or automatically resume a strategy after a gap.

For an HTTPS reverse proxy, set `public_url = "https://login.example.com"`; preserve
that Host header. A non-loopback bind requires this explicit HTTPS origin. Forwarded
headers are not trusted. Setup links expire and are consumed after successful login.
The listener does not expose a generic token-upload or signing API.

<!-- next -->

---

← [Export an EVEDEX One-Click Trading key](evedex-export.md) · **Next:** [Gateway wire protocol](gateway-protocol.md) →

<!-- /next -->
