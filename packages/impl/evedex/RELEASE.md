# tribulnation-evedex 0.4.1

Requires SDK >=5.0.0,<6 and typed-evedex >=0.4.0 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

Changed:

1. **The browser login's own exceptions are internal.** `SessionHeld`, `WrongWallet` and
   `WrongApiKey` no longer extend `AuthError`. SDK calls raise the SDK's `AuthError` with
   the same messages, as in 0.4.0; code that uses `BrowserSession` directly now gets
   typed-evedex's plain `AuthError`.

Unchanged: the login itself, its renewal, when a saved session is dropped, and the
gateway's warning when another process holds the session file.

# tribulnation-evedex 0.4.0

Requires SDK >=5.0.0,<6 (was >=4.6.0) and typed-evedex >=0.4.0 (unchanged). A minor
release for tribulnation-sdk 5.0.0 (SDK 5.0, #521,
[ADR 0083](../../../dev-docs/adr/0083-confirm-is-a-place-order-parameter.md)): placing,
cancelling and every read work as in 0.3.0; confirming returns the same results on the
SDK's shared poll schedule, which reads sooner and logs every failed read, and the API
around `confirm` shrinks.

Changed:

1. **`confirm` is a `place_order` parameter, and nothing more** (SDK 5.0). The whole
   confirmation API is `place_order(order, *, settings, confirm: timedelta | None =
   None)` and `confirm` on `place_orders`: with a `timedelta` the call waits up to that
   long for the order to be final and returns its total unsigned fill in `filled_qty`,
   or `None` if it is not final in time, as in 0.3.0. A reply that already shows the
   order done (`FILLED`, `CANCELLED`, `EXPIRED`) is its fill; the usual `NEW` is polled
   with `query_order` on the SDK's poll schedule, the same for every venue: the first
   read after 100 ms (was 200 ms), the wait doubling up to 1 s, and each read given at
   least 1 s, so a call can end up to about 1 s past `confirm` (the 1 s cap and read
   time are as in 0.3.0, which overrode the SDK 4.x defaults of 50 ms and 500 ms with
   200 ms and 1 s). A lookup the venue
   answers `order_not_found_error` just after placement is looked up again, not read
   as an answer.
2. **Every failed confirmation read is logged.** A `query_order` that fails while
   `place_order` confirms is logged at `WARNING` with its traceback and retried until
   the deadline; before, failed reads were retried silently and only one that failed
   at the deadline was logged, without a traceback. A failed read never makes
   `place_order` raise: `filled_qty` is `None` only if no read finds the order final
   by the deadline.
3. **The confirm helpers are removed** from this package's markets, as from the SDK's
   `Market`: `confirms_orders()`, `confirm_order`, `confirm_orders`, `placement_final`,
   `final_fill`, `CONFIRM_FIRST_POLL` and `CONFIRM_MAX_POLL`. Code that called them
   calls `place_order(..., confirm=...)` instead.

The SDK account fields of 0.3.0 (`delegate_private_key`, `owner_address`, `login`,
`session_file`) and the gateway's login listener (`[auth.browser]`) ship in
tribulnation-sdk 5.0.0, so `tn gateway` can now run EVEDEX delegate accounts and the
browser login from an `accounts.Evedex` entry, not only through `EvedexMarket.new`.

Upgrade: install this release in the same command as tribulnation-sdk 5.0.0, for example
`pip install -U "tribulnation-sdk[evedex]"`; never upgrade the SDK alone. Releases
before this one set no upper bound on `tribulnation-sdk` (0.1.x require `>=4.1.0`, 0.2.0
to 0.3.0 `>=4.6.0`), so pip lets SDK 5.0.0 in next to them. The `place_order` of 0.2.0,
0.2.1 and 0.3.0 sends the order and only then calls `confirm_order`, which 5.0.0
removed, on every call with or without `confirm`: the call raises `AttributeError` for
an order that is live on the venue, and a retry places it twice. 0.1.x `place_order`
takes no `confirm`; SDK 5.0.0 passes `confirm` on every placement through its exchange,
venue and markets shortcuts and `place_orders`, so there they raise `TypeError`
(`place_orders` returns it per order) before anything is sent. The gateway passes it
too. This release requires `<6`, so the next major SDK cannot slip in under it the same
way.

Unchanged: delegate (One-Click Trading) credentials and the browser login (0.3.0), owner
mode, `LIMIT` with its `time_in_force` setting, `MARKET`, `replace_order`, cancels and
every read.

Release qualification on 2026-12-21 passed the read suites (12 passed, 20 excluded) and
market consistency (135 pass, 1 deferred) with tribulnation-sdk 5.0.0 against pinned
Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3` (account `evedex`, `public` mode),
on a public account only, by policy ([ADR
0072](../../../dev-docs/adr/0072-public-only-release-qualification.md)): account reads,
orders and Report are NOT verified by release evidence. Only read-only suites ran, and
no order was placed. The package's offline tests pass against SDK 5.0.0.

# tribulnation-evedex 0.3.0

Requires typed-evedex >=0.4.0 (was >=0.3.1) and SDK >=4.6.0 (unchanged). A minor
release: EVEDEX markets can trade with a One-Click Trading key instead of the wallet's
private key, and can keep an owner login alive from one browser signature. Accounts
built with `private_key` behave as in 0.2.1.

Added:

1. **Delegate (One-Click Trading) credentials** (#473, ADR 0080).
   `EvedexMarket.new(delegate_private_key=..., owner_address=..., api_key=...)` trades
   with a key already authorized through EVEDEX One-Click Trading; the wallet's private
   key never reaches the trading host. `owner_address` is the exchange account's
   `wallet`: the client checks it against the API key and checks the delegate's
   registration before any private REST call. Orders, cancels and account reads work;
   withdrawals and other owner-only calls fail locally, before any request. Delegate
   mode never reads `$EVEDEX_PRIVATE_KEY` and never logs in with the delegate key; a
   mixed or partial set of credentials is refused.
   `Report.new` takes the same three fields.
2. **Browser login for private streams** (#473, ADR 0082). Without an owner login,
   delegate mode refuses `trades_stream` with `AuthError` before connecting, since the
   EVEDEX fills socket needs an owner JWT; `trades_history` still works, but a polling
   loop without durable acknowledgements can miss or repeat fills across restarts. To
   get the stream, pass `session_file` with the delegate credentials (inside an
   `async with`), or set `login = "browser"` and `session_file` on the account in
   `tn gateway`:
   1. The gateway prints a one-time login link. Open it in a browser with an Ethereum
      wallet extension and sign EVEDEX's login message with the owner wallet, once.
      The key stays in the wallet; only the gateway receives the tokens.
   2. The token pair is saved to `session_file` (mode 0600, written atomically, leased
      to one process, bound to the wallet and environment), so a restart resumes
      without another signature. The gateway enters each browser account at start and
      refreshes the session in the background, even with no traffic; an EVEDEX outage
      at start keeps the saved pair and retries.
   3. Only a refresh answered `401 unauthorized_error` (a logout or revocation) clears
      the pair at once. Other failures keep it, serve the unexpired access token and
      retry with backoff, up to every 5 minutes; three rejected refreshes in a row
      after the access token expired also clear it. A saved pair of another wallet is
      removed.
   4. Whenever a login is needed, including days after a restart, the gateway prints a
      fresh link: the same link at most every 5 minutes, a new one once it is used or
      expired.
   5. The login page needs an EOA wallet that can `personal_sign`; WalletConnect is
      not supported. EVEDEX's login message names EVEDEX while the page runs on your
      gateway, so the wallet shows a domain warning.

   A saved session authenticates the private fills stream only. Refreshing does not
   update an open subscription: a broken stream raises, and the consumer reopens it and
   reconciles from history. Exactly-once fills are not promised.

Changed:

1. **Order writes do not wait on the owner session.** In delegate mode, orders,
   cancels and REST reads sign with the One-Click key and authenticate with the API
   key, so an EVEDEX Auth outage or a revoked login does not block hedges or closes.
2. `Report` never opens the browser session or takes the session file's lease: it
   reads with the API key, so a report can run next to a gateway that holds the file.

Owner mode is unchanged: an account with `private_key` (and optionally `api_key`)
still signs in by itself, signs orders with the wallet key and opens `trades_stream`
with no browser step. Every other method is unchanged.

The SDK account fields (`delegate_private_key`, `owner_address`, `login`,
`session_file`) and the gateway's login listener (`[auth.browser]`) ship in the next
tribulnation-sdk release; with SDK 4.7.0, delegate mode is available through
`EvedexMarket.new` only. See
[EVEDEX browser login](../../../docs/gateway.md#evedex-browser-login) for the gateway
configuration and VM port forwarding.

Delegate trading, browser login and session renewal are tested offline only; a live
wallet login and private fills through a token expiry and reconnection are still to be
checked by hand. Release evidence stays public-only (ADR 0072).

# tribulnation-evedex 0.2.1

Requires typed-evedex >=0.3.1 (was >=0.1.0) and SDK >=4.6.0 (unchanged). A patch
release with no code change: it raises the typed-evedex floor past a bug that stopped
every EVEDEX market before it could quote.

Fixed:

1. **`rules()` no longer raises `KeyError: 'quantityIncrement'`.** typed-evedex 0.3.0
   and earlier validated the instrument list against every record shape at once, so
   when a single instrument (one with `trading: closeOrMarketMaker`) did not match the
   full shape, every row came back trimmed to the 12-key summary. The adapter's cached
   instruments then had no `quantityIncrement`, `minQuantity`, `minVolume` or
   `markPriceLimit`, and `rules()`, `place_order` and anything else that reads the
   instrument's tick, step or bounds failed. typed-evedex 0.3.1 validates the instrument
   list against the shape the request selects, so full records stay full.

Upgrade with `pip install -U tribulnation-evedex`; an environment that already has
typed-evedex 0.3.1 or later is not affected. Every method is unchanged.

# tribulnation-evedex 0.2.0

Requires SDK >=4.6.0 (was >=4.1.0) and typed-evedex >=0.1.0 (unchanged). A minor
release: `place_order` can confirm an order's final fill, and a sell's `filled_qty` is
now unsigned.

Added:

1. `place_order(..., confirm=timedelta)` (#448, ADR 0076): EVEDEX now confirms orders.
   With a `timedelta`, `place_order` (and `place_orders`, each order concurrently) waits up
   to that long for the order to be final and returns its total unsigned fill in
   `filled_qty`; still active at the timeout, `filled_qty` is `None`. A placement reply
   that already shows the order done (`FILLED`, `CANCELLED`, `EXPIRED`) answers at once,
   with no lookup. Any other reply (usually `NEW`) is confirmed by polling `query_order`,
   first after 200 ms (the venue knows an order only 0.1 to 0.2 s after accepting it),
   backing off to one lookup a second to spare the account's rate limit. A lookup answered
   `order_not_found_error` right after placement is waited out, not read as an answer.
   Meant for `IOC` limits and `MARKET` orders: a resting `GTC` order waits out the whole
   `confirm`. `confirm=None`, the default, behaves as in 0.1.4.
   `confirms_orders()` is true for EVEDEX markets.

Changed:

1. `filled_qty` is unsigned on every placement (#448), as on every other venue and as
   `OrderResponse.filled_qty` is documented: a sell whose placement reply already shows
   it done reported its fill negative (`-3.5`), now `3.5`. Code that read the sign of an
   EVEDEX `filled_qty` to tell a sell must use the order's side instead.

Every other method is unchanged.

Confirmation is unit-tested against a fake client only; no confirmed order has been
placed on the venue. The polling timings come from the EVEDEX demo observations of
2026-12-01 (see 0.1.3).

# tribulnation-evedex 0.1.4

Requires SDK >=4.1.0 and typed-evedex >=0.1.0 (unchanged). A patch release that changes
behaviour in two places.

Changed:

1. Every EVEDEX rate-limit refusal is `RateLimited` (#434): an HTTP `429` (as before, now
   also from a client that raises it as a plain `ApiError`) and a WebSocket command
   refused with Centrifugo code `111` (too many requests), which was a plain `ApiError`.
   Placements, amends, cancels, lookups, reads and stream subscriptions all go through
   the same translation (`core.translate`). A rate-limited placement is never
   `OrderRejected` and a rate-limited cancel never `OrderNotFound`, so its outcome is
   unknown to the caller. The order methods' docstrings list `RateLimited`.
   Unit-tested; not observed against the venue.
2. `set_leverage` also stores the value as the instrument's leverage target, shared by
   every market object of the account (#435, ADR 0075). Every later order on that
   instrument signs the target, with no positions read and never the 1x default; before,
   orders signed the last stored positions answer's leverage, or 1 without a record, so a
   position set to 5x came back at 1x after going flat or flipping. `leverage()` and
   `remaining_position_limit` report the position record's leverage, else the target,
   else 1. A target above the instrument's `maxLeverage`, or after an order refusal that
   names leverage, is dropped with a warning. The target lives in memory (in the gateway
   behind one), so set it again after a restart.

# tribulnation-evedex 0.1.3

Requires SDK >=4.1.0 and typed-evedex >=0.1.0 (unchanged).

Changed:

1. `place_order` takes `settings={'evedex': {'time_in_force': ...}}` (`'GTC'`, `'IOC'`,
   `'FOK'` or `'DAY'`) for a `LIMIT` order (#426). `IOC` makes EVEDEX usable by takers
   and hedgers that send price-bounded immediate-or-cancel limits. Set on `MARKET`
   (already an IOC limit) it raises `ValueError` before signing.
2. A placement reply that already shows the order done reports its fill in
   `filled_qty`; done with nothing filled raises `OrderRejected`.
3. `query_order` of an order this client placed less than a second ago asks again until
   the venue knows it: the venue answers `order_not_found_error` for 0.1 to 0.2 s after
   accepting an order, which read as "unknown" before.
4. `replace_order` and `replace_orders` with a time in force other than `GTC` cancel,
   then place: the in-place amend keeps the order's time in force.

The SDK `Settings` TypedDict names the `evedex` key from the next tribulnation-sdk
release; at runtime any SDK >=4.1.0 passes the setting through.

Every other method is unchanged.

The time in force is verified on the EVEDEX demo only (2026-12-01): an `IOC` limit
3% under the bid went `NEW`, then `CANCELLED` within 0.4 s, nothing resting; one a tick
above the best bid ended `CANCELLED`; a crossing one filled at the best ask, bounded by
its limit. Not verified: the cancel of a remainder beyond the levels inside the limit,
`FOK`, `DAY`, and any order on mainnet. The placement and lookup paths are unit-tested
(`test_time_in_force.py`).

Release qualification passed the read suites and market consistency on a public
account only, by policy ([ADR 0072](../../../dev-docs/adr/0072-public-only-release-qualification.md)):
account reads, orders and Report are NOT verified by release evidence.
