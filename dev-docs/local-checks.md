# Local SDK consistency and release evidence

[Developer documentation](README.md)

Run exchange-dependent checks locally; CI only verifies recorded evidence. These
are maintainer-recorded drift checks, not independent proof of execution.

For the qualification environment, install the portable `crcmod` build before the
candidate requirements (using that environment's Python):

```sh
CC=/bin/false python -m pip install --force-reinstall --no-cache-dir --no-binary=crcmod crcmod==1.7
```

Upstream falls back to its pure-Python implementation when its optional C extension
cannot compile. CI uses this same build recipe. This avoids comparing a locally
pure build with a CI-compiled extension; installed contents are still fingerprinted.
Run this before recording evidence, never modify dependencies during a live run.

## Qualification accounts

Record evidence with the tracked `sdk.test.toml`; do not write per-release accounts
files. It holds no secrets: `$VAR` values resolve from the `.env` in the accounts
file's own directory, so an accounts file elsewhere silently runs without credentials.

1. Each mainnet account is named by its venue slug and is the only configured
   account of that venue, so `sdk-dev test surfaces|consistency <venue>` selects it
   without `--account`. dYdX and Hyperliquid are `public = true` and carry the
   mainnet address their Report and account Market reads need. The Hyperliquid
   address must be in unified account mode: perpetual collateral reads raise on
   default-mode accounts. Lighter carries its
   address plus a read-only `LIGHTER_AUTH_TOKEN`; Aster is signed with `ASTER_USER`
   and `ASTER_SIGNER_PRIVATE_KEY`. margin.trade is `public = true` with a third-party
   `MARGIN_TRADE_ADDRESS`, `ArYFxvQY7y33FgoCPSTJpzVcejzMP6ED5aFeVKKLkgJo`: picked from
   the public `/public/leaderboard` because its whole fill history stays under the
   venue's 10000-fill retention (perp and `PRL/USDC` spot fills from July 2026),
   alongside hourly funding, on-chain deposits and withdrawals, perp/spot transfers and
   non-zero perp and spot balances. GRVT carries a read-only `GRVT_API_KEY` and its
   `GRVT_TRADING_ACCOUNT_ID`: an API key without its private key is a `token`
   ([ADR 0047](adr/0047-grvt-credential-modes.md)). Extended carries
   `EXTENDED_API_KEY`, a read-only key of one mainnet sub-account with no funds: every
   account read is private, and an Extended account is one sub-account (the key's).
   `extended_testnet` signs for the testnet wallet's main sub-account
   (`EXTENDED_TESTNET_*`); the same wallet's sub-account 1 has its own key and Stark key
   (`EXTENDED_TESTNET_SUB1_*`), the counterparty and transfer target of testnet trading
   runs, since testnet order books are usually empty. Nado, RISEx, Pacifica and Phoenix are
   `public = true` with public third-party addresses (`NADO_ADDRESS`, `RISEX_ADDRESS`,
   `PACIFICA_ADDRESS`, `PHOENIX_ADDRESS`) and no keys:
   every account read of theirs is public, so they qualify in address mode, and
   RISEx's logged-in `fees` read is a `credential_mode` exclusion. EVEDEX, edgeX, gTrade,
   Bitstamp, GMX, Ondo Perps and Backpack are `public = true` with no key: they run no private-data tests by policy
   ([ADR 0072](adr/0072-public-only-release-qualification.md)). Gate is `public = true` too:
   none of its account methods has run against the exchange. OKX reads `OKX_API_KEY`,
   `OKX_API_SECRET` and `OKX_PASSPHRASE`, a key of its `eea` site; its demo account,
   `okx_testnet`, the same names prefixed `OKX_TESTNET_`. The `okx` account is in futures
   mode; its waivers cover figures OKX does not give for X-Perps or USDT swaps. BingX reads `BINGX_API_KEY` and `BINGX_API_SECRET`;
   its demo account, `bingx_testnet`, the same names prefixed `BINGX_TESTNET_`.
2. Each account must reach its venue's `[qualification.market] min_mode` in
   `impl.toml`: `address`, `token` or `private`. The recorded account mode is derived
   from the credentials actually resolved, so a missing variable lowers it and the
   verifier rejects the report ([ADR 0042](adr/0042-read-only-account-method-qualification.md)).
   A venue may instead opt in to `min_mode = "public"`, with a `note` giving the reason
   (EVEDEX, edgeX, gTrade, Bitstamp, Gate, GMX, Ondo Perps and Backpack do). Its account reads and an authenticated Report are then
   `public_only` exclusions on a public account: recorded, never passed, and NOT
   verified by release evidence. The summary and `sdk-dev results verify` say so
   ([ADR 0072](adr/0072-public-only-release-qualification.md)).
3. Testnet accounts use `<venue>_testnet` ids and venues (`<venue>-testnet` for a
   hyphenated slug such as `margin-trade`), so no mainnet slug selects them. Name them explicitly for testnet diagnostics.
4. Bitget has one mainnet account, `bitget_uta`, with an explicit `uta = true`: the
   former Classic account was upgraded to UTA. Qualify with `--account bitget_uta`
   ([ADR 0060](adr/0060-bitget-qualifies-uta.md)). GRVT has two: qualify
   with `--account grvt`, the read-only key; `grvt_trade` holds a trading key on the
   same sub-account, for mainnet order checks. EVEDEX has two: qualify with
   `--account evedex`, the public account; `evedex_trade` holds the API and wallet
   keys for hand-run account reads and order checks, never for release evidence.
5. Deribit's split qualification pairs `deribit_public` with `deribit_testnet`
   (see below).

`packages/sdk-dev/test/test_qualification_accounts.py` enforces this layout for every
venue the SDK release requires.

## Run and verify

```sh
sdk-dev test consistency binance \
  --catalogue /path/to/catalogue/data \
  --accounts sdk.test.toml \
  --output /path/to/new-run

sdk-dev results verify /path/to/new-run \
  --catalogue /path/to/catalogue/data
```

1. `--accounts` is required: SDK roots have no implicit public accounts
   ([ADR 0036](adr/0036-no-implicit-accounts.md)). With multiple matching configured
   accounts, select one explicitly with `--account`. Only mainnet matches count
   toward this release policy; testnet observations cannot attest mainnet behavior.
2. The output must be a new directory: recording never silently replaces old
   evidence. Fingerprints are captured before and after the checks automatically.
   Code or dependency changes during a run prevent a valid attestation.
3. Missing credentials, request errors, unavailable required observations, missing
   checks, stale fingerprints, and failed comparisons block verification. A declared
   unsupported method is a visible exclusion, not a successful observation.
   Consistency reads retry only `RateLimited`, up to five times with delays of
   1, 2, 4, 8 and 8 seconds. The existing request timeout and quote-bracket
   duration still apply; exhausted retries fail normally. Retry logging omits
   upstream payloads.
   The traceback of a failed read goes to `<output>.failures.log`, beside the report and
   ignored by git. **It is private: never share it.** Only the run's credentials are
   removed, so it can hold balances, orders and account ids.
4. The initial suite checks exact exchange/market identities, bulk and selected
   ticker/perpetual-stat keys, empty selections, and sampled ticker/depth quotes.
   It checks every non-delisted Catalogue spot/perpetual entry's exchange, kind and
   known native ID convention. Asset base/quote verification is retired from this
   suite: the Catalogue owns asset identity, and `Rules` no longer returns those fields.
   Missing markets remain `deferred` coverage findings, not release blockers.
   An empty exchange
   ID is valid; a missing exchange field is not an implicit empty ID.
5. SDK-only instruments absent from the Catalogue do not fail these checks. Adding
   Catalogue coverage, checking instrument URLs, and Terminal cross-venue outliers
   remain separate work. The runner neither fixes data nor opens issues.
6. Bitget UTA `coin` remains an explicitly excluded capability, not a passing check.
   Coinbase `intx` Catalogue rows are excluded the same way since the adapter dropped
   INTX perpetuals ahead of their Advanced Trade retirement; see
   [ADR 0031](adr/0031-coinbase-drop-intx.md).
   Kraken linear perpetuals are now in scope under `perp`; see
   [ADR 0020](adr/0020-kraken-public-perpetuals.md). Missing Catalogue markets remain
   deferred coverage rather than automatic product exclusions.
7. Market payload version 6 includes the narrow MEXC missing-index exclusion in
   [ADR 0025](adr/0025-missing-market-data.md). Only the documented bulk stats failure
   for KOKUSAISTOCK_USDT qualifies, after a successful exact read for every other
   discovered market. MissingData is not a general waiver. The exclusion remains
   visible in results and summaries. Fresh reports are required; old reports cannot
   be relabeled as passing.

## Quote comparison and scope

For each discovered exchange, selected markets are a deterministic sample plus
the venue's reference cases. gTrade's sample is named, all crypto markets: its stocks and
forex have no price while their session is closed. Compare each ticker bid/ask with depth taken just
before and after that ticker, allowing a 0.5% band around the observed depth range.
Require a bracket no longer than 15 seconds; retry three fresh brackets before
reporting persistent mismatch. Compare each available side and require all three
snapshots to agree on absent sides. A one-sided book can pass for its observed side.
Never compare a last trade to a current midprice as if they
were simultaneous observations.

Fully empty books have one narrow exception: if all three timely brackets return
the exact ticker ID and neither the ticker nor either book has a bid or ask, the
sample stays `unavailable` with code `empty_book` but does not itself block release.
No other market is required to have liquidity. Inconsistent missing sides, invalid
prices, slow brackets and request errors remain blocking. Explicit Catalogue delistings
are `excluded/delisted` quote checks, matched by venue/kind/exchange/native ID; discovery
and SDK identity checks remain required. Never infer delisting from an empty book.
See [ADR 0011](adr/0011-liquidity-independent-consistency.md).

Bit2Me `spot` has one reviewed upstream limitation: its native ticker bid/ask can
be stale or zero even with a live book, including symbol-specific reads. Keep native
values and request `depth()` explicitly when current book quotes are needed.
Three timely, exact-ID discrepancies against valid books with the same nonempty
side inventory across all six depth snapshots are recorded as
`limitation/native_ticker_quotes`, not passes, but do not block release. Public
brackets and a warning in the evidence summary remain visible. Request errors,
wrong IDs, invalid books, malformed/negative prices and other checks still block.
See [ADR 0014](adr/0014-bit2me-native-ticker-limitation.md) and
[ADR 0022](adr/0022-bit2me-one-sided-ticker-limitation.md); this is not a general
venue exemption or permission to relabel old reports.

Extended `perp` has the same limitation on RFQ markets only, from when `depth` there was
the RFQ stream. Since [ADR 0084](adr/0084-extended-rfq-indicative-depth.md) both are the
venue's indicative book and should match. A failed comparison records the
market's RFQ flag (`rules().details['is_rfq']`), and only `rfq: true` checks of the
same observation shape become `limitation/native_ticker_quotes`; order-book markets
such as the `BTC-USD` reference must pass. See
[ADR 0048](adr/0048-extended-rfq-indicative-tickers.md).

RISEx `perp` tickers, Pacifica's, gTrade's, GMX's and Phoenix's publish no best bid or ask at all. Checks of the same
observation shape whose ticker sides are missing in every bracket become
`limitation/native_ticker_quotes`; one that quotes a side must match. See
[ADR 0067](adr/0067-risex-quoteless-ticker-limitation.md),
[ADR 0085](adr/0085-pacifica-quoteless-ticker-limitation.md),
[ADR 0087](adr/0087-gtrade-quoteless-ticker-limitation.md),
[ADR 0092](adr/0092-phoenix-quoteless-ticker-limitation.md) and
[ADR 0093](adr/0093-gmx-quoteless-tickers-and-indicative-depth.md).

margin.trade `perp` tickers (its CoinGecko feed) can quote a side its `l2Book` omits,
such as a sub-dollar resting order. Checks of the same observation shape where, in every
bracket, the ticker quotes each side absent from the book and matches each side the book
shows become `limitation/native_ticker_quotes`; a ticker that disagrees with a shown
level blocks. See [ADR 0077](adr/0077-margin-trade-hidden-book-level-limitation.md).

Gate `spot` and `perp` tickers can quote better prices than the best levels of the book.
Checks of the same observation shape where, in every bracket, the ticker quotes both sides,
its bid below its ask, and neither is worse than the book's by more than the 0.5% tolerance become
`limitation/native_ticker_quotes`; a worse side blocks. See
[ADR 0095](adr/0095-gate-tickers-inside-the-book.md).

This suite does not call personal `fees()` or other account reads, place orders, transfer funds, or claim
every discovery-only instrument received a depth comparison. The report preserves
its inventory so that sample coverage is inspectable. Existing `sdk-dev test
market|earn|wallet|report` suites and adapter regression tests remain complementary;
a consistency report does not replace their verification. The release gate now
requires a separate recorded run of all applicable read suites as described below.

## Publication gate

Reviewed reports belong in `release-evidence/<venue>/surfaces/` and, for market
implementations, also `release-evidence/<venue>/consistency/`. Verify a candidate with:

```sh
git -C /path/to/catalogue worktree add --detach /tmp/sdk-release-catalogue \
  "$(cat release-evidence/catalogue-ref.txt)"
sdk-dev results release sdk --catalogue /tmp/sdk-release-catalogue/data
```

1. Releases require reports for venues affected since the previous published
   package tag. Shared SDK or live qualification changes affect all declared venues;
   adapter changes, and the SDK's per-venue account and factory modules, affect that
   venue ([ADR 0074](adr/0074-venue-scoped-sdk-modules.md)). Gateway-only, SDK
   wiring-only and version-only changes
   require no live evidence, including no seven-day freshness check. First releases
   require every venue in scope. Already-published adapter releases can advance
   their venue’s baseline (ADR 0034). Market implementations additionally require market
   consistency. See [ADR 0033](adr/0033-change-scoped-release-evidence.md). A report of the wrong scope cannot substitute for required evidence.
2. Required reports expire after seven days and must match current relevant SDK, adapter,
   test, support and dependency inputs, plus their recorded Catalogue snapshot.
   `release-evidence/catalogue-ref.txt` pins that snapshot to a full commit SHA.
   Its actual data must still match every required report's content fingerprint;
   a commit reference alone is insufficient. Reports and generated documentation
   are not source inputs.
3. Verification also checks the installed code, so a matching checkout cannot
   attest a run that imported a different editable installation. Reproduce the
   recorded dependency versions with each report's `dependency-pins.txt`; actual
   content fingerprints still govern. Conflicting report pins require reconciled
   runs, not resolver overrides. Evidence CI uses Python 3.12, matching local runs.
4. Release PRs and publication check out the Catalogue commit recorded in
   `release-evidence/catalogue-ref.txt`, never its moving `main` branch.
   Publication verifies the exact merged SDK candidate and its committed pin.
   Later Catalogue edits do not invalidate the release. CI makes no exchange API
   calls and receives no exchange credentials.
5. A passing report is necessary, not release approval. Merge and publication
   still require explicit approval and the other release checks.

### Choosing the qualification snapshot

Use a clean Catalogue checkout for every report in a release evidence set. Before
recording, save its commit locator:

```sh
git -C /path/to/catalogue rev-parse HEAD > release-evidence/catalogue-ref.txt
```

Record and verify using that checkout's `data/` directory, and commit the reference
alongside the reports. Changing the reference without matching observations will
fail the existing content-hash and inventory checks. Do not rewrite old report
fingerprints to match newer Catalogue data.

Checking compatibility with current Catalogue `main` is a separate live check:
run `sdk-dev test consistency` against a current checkout into a new diagnostic
output directory. It does not update the release's pin or invalidate otherwise
current release evidence. See [ADR 0026](adr/0026-pin-qualification-catalogue.md).

## All supported read-only suites

```sh
sdk-dev test surfaces binance --accounts sdk.test.toml --account my-binance \
  --catalogue /path/to/catalogue/data --output /path/to/new-run/surfaces
sdk-dev test consistency binance --accounts sdk.test.toml --account my-binance \
  --catalogue /path/to/catalogue/data --output /path/to/new-run/consistency
sdk-dev results verify /path/to/new-run/surfaces --catalogue /path/to/catalogue/data
sdk-dev results verify /path/to/new-run/consistency --catalogue /path/to/catalogue/data
```

This records the existing market, Earn/Report and applicable Bitget-specific
read-only suites. Wallet is not release evidence
([ADR 0079](adr/0079-wallet-out-of-release-evidence.md)). Non-market implementations need only `surfaces`. Standalone
`sdk-dev test market|wallet|earn|report|bitget` remains useful for diagnostics but
does not write qualification evidence; `surfaces` is the recording wrapper.

It stores public test/market/method identities, per-case outcomes and explicit
exclusion codes, not account IDs, balances, records or error text. Missing
credentials, unexpected skips, setup/teardown failures and incomplete inventories
block qualification. Market discovery also resolves every advertised perpetual exchange through both the
generic and typed accessors, checking perpetual types and matching venue/exchange IDs.
An unexpected typed-accessor rejection fails discovery.
Every supported market reference case must pass candles,
rules, public depth/streams, ticker and applicable perpetual reads, plus the
read-only account methods of `account.py` (fees, open orders, 30 days of trades and
funding, positions, collateral, leverage and available notional) on the recorded
account. Account reads check shapes and internal consistency, never contents: an
empty account passes. The declared unsupported MEXC perpetual stream, spot-only
methods and single-page retention cases are excluded, not passed. Account cases
carry their own codes: `order_lifecycle` (`query_order`), `perp_only`,
`unsupported` (undeclared, or listed per exchange in `impl.toml`),
`credential_mode` (the recorded account mode cannot serve the method; `public_only`
on a venue that qualifies public-only, ADR 0072) and
`bitget_classic` (perpetual collateral reads on a Classic account; the tracked UTA
account never records it). A declared read raising `NotImplementedError` or `AuthError`
fails, unless `impl.toml` waives it (`waived:credential_scope` for `AuthError`,
`waived:account_setting` for `NotImplementedError`). A waived read still runs: its
expected error is a visible, non-blocking skip, a pass is recorded as a pass (the
waiver may be stale), and any other failure blocks. The summary lists every waived
case. Current waivers: Binance USD-M `fees` and MEXC spot `fees` (ADR 0042). Bitget additionally requires its existing private
read tests and mode detection, with an explicit expected `uta` account setting.
No trading or transfers are tested.
Hyperliquid and dYdX Report reads require a configured mainnet address only; a
`public = true` account with that address needs no private key or mnemonic.
An empty or incomplete history is valid: the suite checks successful reads,
returned-record bounds and provenance, not historical completeness.

One report qualifies the selected mainnet account, not all account configurations,
chains or providers. See [ADR 0013](adr/0013-all-read-suites-release-gate.md) for scope.
Read reports use payload version 5, which records the account mode; older reports
are rejected, not relabelled.

For dYdX Report checks, select an archive provider in the accounts TOML. The runner
forwards the existing SDK configuration; it does not shorten history to a pruned
node's retention. Public mainnet market checks remain independent of this selection.

```toml
[report.dydx]
archive_node = "polkachu" # or "kingnodes"
```

EVM Report checks read Alchemy by default. To read a public node instead, which needs no
Alchemy key, select it the same way. It reports the native balance only, so say in the
release PR that the default source was not run. An unknown setting is an error.

```toml
[report.evm.sources]
snapshot = "node"
```

It applies to every EVM account in the file. The history provider's key (`ETHERSCAN_API_KEY`
or `MORALIS_API_KEY`, by chain) must still be set, to any value: these checks never read
history. The chain's RPC variable, such as `ETHEREUM_RPC_URL`, or `rpc_url` under
`[report.evm]` replaces the public node; neither has any effect on the Alchemy source.

Deribit additionally supports the explicitly approved split qualification:

```sh
sdk-dev test surfaces deribit --accounts sdk.test.toml --account deribit_public \
  --testnet-account deribit_testnet --catalogue /path/to/catalogue/data \
  --output /path/to/new-run
```

The primary account must use `venue = "deribit"`; it may use `public = true`.
The private account must use `venue = "deribit_testnet"`. Earn metadata is
checked on mainnet; only private Report functionality is checked on testnet.
Every result records its network. Mainnet private-account behavior remains
unverified and must be noted in the release. This exception cannot qualify market
data or other venues. See [ADR 0012](adr/0012-deribit-public-mainnet-private-testnet.md).

### Release impact and fingerprint migration

`sdk-dev results release-scope sdk` prints the venues requiring evidence. Use a
checkout with full history and tags and commit relevant edits before checking
release impact. The comparison includes all changes since the prior package tag,
not just the release PR. Unrelated local files and the CI Catalogue checkout do
not affect this calculation.

Schema-2 fingerprints exclude gateway source/tests and gateway-only packaging,
and normalize candidate version labels. Runtime dependencies, shared SDK and
live qualification behavior still invalidate evidence. Offline report verification,
release selection, their regression tests and SDK command discovery do not. Installed imports and candidate
versions must still match the checkout. Old reports remain untouched;
do not edit their manifests. Schema-2 reports are needed when relevant behavior
changes next require qualification, not merely to migrate the verifier. See
[ADR 0034](adr/0034-offline-evidence-maintenance.md).

Schema-3 fingerprints also scope the SDK's per-venue modules
([ADR 0074](adr/0074-venue-scoped-sdk-modules.md)):

1. `tribulnation/sdk/impl/accounts/<venue>.py` and
   `tribulnation/sdk/impl/factories/<venue>.py` count only for that venue (module
   names use `_` for `-`, so `margin_trade` is `margin-trade`; `ethereum` holds
   `Evm`). Put a venue's account class and its Market, Earn, Wallet and Report
   factories there, never in shared files.
2. `impl/accounts/__init__.py`, `impl/factories/__init__.py` and `impl/dispatch/*.py`
   are wiring and count for no venue. They may hold only imports, the `Account`
   union, and per-venue methods that delegate to a factory module and are matched by
   `account.venue`. `packages/sdk-dev/test/test_venue_scope_structure.py` enforces
   that shape and that venue modules import no other venue.
3. `impl/accounts/base.py`, the SDK classes in `impl/market.py`, `impl/earn.py`,
   `impl/wallet.py` and `impl/report.py`, and anything else under the SDK source
   remain shared.
4. Schema-2 reports are rejected. The release that first ships this layout deletes
   the shared `impl/accounts.py`, so it needs fresh schema-3 evidence for every
   venue. Later venue-module-only changes need only that venue's evidence.
