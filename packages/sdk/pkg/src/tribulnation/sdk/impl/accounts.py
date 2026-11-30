from typing_extensions import (
  Literal as _Literal,
  Annotated as _Annotated,
  TypedDict as _TypedDict,
)
from dataclasses import dataclass as _dataclass
from pathlib import Path as _Path
import sys as _sys
import pydantic as _pydantic

if _sys.version_info >= (3, 11):
  import tomllib as _tomllib
else:
  import tomli as _tomllib


def resolve_env_var(value: str | None, *, require: bool) -> str | None:
  """Resolve an environment variable if the value is in the form $ENV_VAR."""
  import os

  if value is not None and value.startswith('$'):
    var = value.removeprefix('$')
    if (resolved := os.getenv(var)) is None and require:
      raise ValueError(f'Environment variable {var} is not set')
    return resolved
  return value


def resolve_url(value: str | None) -> str | None:
  """Resolve an optional venue URL setting; a `$ENV_VAR` that is set must resolve."""
  return resolve_env_var(value, require=True)


class AsterUrls(_TypedDict):
  """Resolved Aster futures endpoint overrides; `None` keeps the default."""

  rest_url: str | None
  ws_url: str | None
  user_stream_url: str | None


class BinanceUrls(_TypedDict):
  """Resolved Binance USDⓈ-M futures endpoint overrides; `None` keeps the default."""

  rest_url: str | None
  ws_url: str | None
  public_ws_url: str | None
  user_stream_url: str | None
  ws_api_url: str | None


class DydxUrls(_TypedDict):
  """Resolved dYdX indexer and validator overrides; `None` keeps the default."""

  indexer_rest_url: str | None
  indexer_ws_url: str | None
  validator_grpc: str | None
  validator_rpc: str | None


class DydxFills(_TypedDict, total=False):
  """Resolved dYdX fill-source options; only the ones the account sets."""

  fill_source: 'DydxFillSource'
  fill_socket: str


DydxFillSource = _Literal['indexer', 'node', 'socket', 'fastest']
"""Where a dYdX account's `trades_stream` reads fills from by default."""


class RestWsUrls(_TypedDict):
  """Resolved REST and WebSocket overrides; `None` keeps the default."""

  rest_url: str | None
  ws_url: str | None


VenueId = _Literal[
  'dydx',
  'dydx_testnet',
  'hyperliquid',
  'hyperliquid_testnet',
  'deribit',
  'deribit_testnet',
  'aster',
  'aster_testnet',
  'extended',
  'extended_testnet',
  'lighter',
  'lighter_testnet',
  'margin-trade',
  'margin-trade-testnet',
  'grvt',
  'grvt_testnet',
  'mexc',
  'nado',
  'nado_testnet',
  'risex',
  'risex_testnet',
  'evedex',
  'bit2me',
  'bitget',
  'binance',
  'bybit',
  'coinbase',
  'kraken',
  'kraken_testnet',
  'kucoin',
]
"""A trading venue, testnets included: the `venue` of a trading account and the
`venue_id` its venues, exchanges and markets report."""


@_dataclass(kw_only=True, frozen=True)
class BaseAccount:
  """Account configuration; immutable once constructed."""

  public: bool = False
  """Whether to allow public usage (i.e. whether unset credentials are OK)."""

  def verify_env_vars(self) -> None:
    """Verify that all required environment variables are set."""
    raise NotImplementedError('Subclasses must implement verify_env_vars()')


@_dataclass(kw_only=True, frozen=True)
class VenueAccount(BaseAccount):
  """An account on a trading venue; each subclass narrows `venue` to its own venues."""

  venue: VenueId
  """The venue this account trades on, e.g. `'dydx'` or `'dydx_testnet'`."""


class DydxCreds(_TypedDict, total=False):
  mnemonic: str | None
  private_key: str | None


@_dataclass(frozen=True)
class Dydx(VenueAccount):
  venue: _Literal['dydx', 'dydx_testnet'] = 'dydx'
  address: str = '$DYDX_ADDRESS'
  """Account address (`dydx1...`). For an API wallet, the account it trades for."""
  mnemonic: str | None = None
  """Account mnemonic (12-24 words)"""
  private_key: str | None = None
  """Account or API wallet private key (`0x...`)"""
  parent_subaccount: int = 0
  """dYdX parent subaccount number"""
  full_node_grpc: str | None = None
  """`host:port` of a full node's plaintext gRPC streaming endpoint (`StreamOrderbookUpdates`,
  started with `--grpc-streaming-enabled`), e.g. `'20.222.23.181:9090'`. Needed by the
  `trades_source` settings `'node'` and `'fastest'`. May be a `$ENV_VAR`."""
  full_node_rpc: str | None = None
  """The same node's CometBFT RPC URL, e.g. `'http://20.222.23.181:26657'`; read for
  deleveraging fills (`block_results`). Needed alongside `full_node_grpc`. May be a
  `$ENV_VAR`."""
  fill_source: DydxFillSource | None = None
  """Default `trades_source` of this account's `trades_stream`: `'indexer'`, `'node'`
  (the full node above), `'socket'` (a local fill daemon, see `fill_socket`) or
  `'fastest'` (every configured source raced, the indexer as the floor). Unset keeps
  `'indexer'`; a per-call `trades_source` setting overrides it."""
  fill_socket: str | None = None
  """Unix socket of a fill daemon on this host, e.g. `'/run/dydx-fills.sock'`, for the
  `trades_source` settings `'socket'` and `'fastest'`. May be a `$ENV_VAR`."""
  indexer_rest_url: str | None = None
  """Indexer HTTP base URL, e.g. `'http://127.0.0.1:8080'`; unset uses the network's
  (`https://indexer.dydx.trade/`). May be a `$ENV_VAR`."""
  indexer_ws_url: str | None = None
  """Indexer WebSocket URL, e.g. `'ws://127.0.0.1:8080/v4/ws'`; unset uses the
  network's (`wss://indexer.dydx.trade/v4/ws`). May be a `$ENV_VAR`."""
  validator_grpc: str | None = None
  """Plaintext gRPC `host:port` (port defaults to 9090) used for chain queries and
  order broadcasts, instead of the default provider. Set with `validator_rpc`. May be
  a `$ENV_VAR`."""
  validator_rpc: str | None = None
  """The same node's CometBFT RPC URL. Set with `validator_grpc`. May be a
  `$ENV_VAR`."""

  @property
  def resolved_address(self) -> str | None:
    return resolve_env_var(self.address, require=not self.public)

  @property
  def resolved_full_node_grpc(self) -> str | None:
    return resolve_env_var(self.full_node_grpc, require=True)

  @property
  def resolved_full_node_rpc(self) -> str | None:
    return resolve_env_var(self.full_node_rpc, require=True)

  @property
  def resolved_fills(self) -> DydxFills:
    """Fill-source options to pass on: only those set, so a dYdX package that predates
    them keeps working until an account uses them."""
    fills: DydxFills = {}
    if self.fill_source is not None:
      fills['fill_source'] = self.fill_source
    if (socket := resolve_env_var(self.fill_socket, require=True)) is not None:
      fills['fill_socket'] = socket
    return fills

  @property
  def resolved_urls(self) -> DydxUrls:
    """Endpoint overrides; `None` keeps the network's default."""
    return {
      'indexer_rest_url': resolve_url(self.indexer_rest_url),
      'indexer_ws_url': resolve_url(self.indexer_ws_url),
      'validator_grpc': resolve_url(self.validator_grpc),
      'validator_rpc': resolve_url(self.validator_rpc),
    }

  @property
  def resolved_creds(self) -> DydxCreds:
    mnemonic = resolve_env_var(self.mnemonic, require=False)
    private_key = resolve_env_var(self.private_key, require=False)
    if not self.public and mnemonic is None and private_key is None:
      raise ValueError(
        'Either mnemonic or private_key must be set for a non-public dYdX account. '
        'Either provide a mnemonic (12-24 words) or a private key (0x...) in the account configuration.'
      )
    else:
      return {'mnemonic': mnemonic, 'private_key': private_key}

  def verify_env_vars(self):
    self.resolved_address
    self.resolved_creds
    self.resolved_full_node_grpc
    self.resolved_full_node_rpc
    self.resolved_fills
    self.resolved_urls


@_dataclass(frozen=True)
class Hyperliquid(VenueAccount):
  venue: _Literal['hyperliquid', 'hyperliquid_testnet'] = 'hyperliquid'
  address: str = '$HYPERLIQUID_ADDRESS'
  """Wallet address (`0x...`). Read-only if no private key is provided."""
  private_key: str = '$HYPERLIQUID_PRIVATE_KEY'
  """Wallet private key (`0x...`)"""
  rest_url: str | None = None
  """HTTP API root serving `/info` and `/exchange`, e.g. `'http://127.0.0.1:8080'`;
  unset uses the network's (`https://api.hyperliquid.xyz`). May be a `$ENV_VAR`."""
  ws_url: str | None = None
  """WebSocket URL, e.g. `'ws://127.0.0.1:8080/ws'`; unset uses the network's
  (`wss://api.hyperliquid.xyz/ws`). May be a `$ENV_VAR`."""

  @property
  def resolved_address(self) -> str | None:
    return resolve_env_var(self.address, require=not self.public)

  @property
  def resolved_private_key(self) -> str | None:
    return resolve_env_var(self.private_key, require=not self.public)

  @property
  def resolved_urls(self) -> RestWsUrls:
    """Endpoint overrides; `None` keeps the network's default."""
    return {'rest_url': resolve_url(self.rest_url), 'ws_url': resolve_url(self.ws_url)}

  def verify_env_vars(self):
    self.resolved_address
    self.resolved_private_key
    self.resolved_urls


@_dataclass(frozen=True)
class Mexc(VenueAccount):
  venue: _Literal['mexc'] = 'mexc'
  api_key: str = '$MEXC_API_KEY'
  """MEXC API key"""
  api_secret: str = '$MEXC_API_SECRET'
  """MEXC API secret"""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def resolved_api_key(self) -> str | None:
    return resolve_env_var(self.api_key, require=not self.public)

  @property
  def resolved_api_secret(self) -> str | None:
    return resolve_env_var(self.api_secret, require=not self.public)

  def verify_env_vars(self):
    self.resolved_api_key
    self.resolved_api_secret


@_dataclass(frozen=True)
class Bit2Me(VenueAccount):
  venue: _Literal['bit2me'] = 'bit2me'
  api_key: str = '$BIT2ME_API_KEY'
  """Bit2Me API key"""
  api_secret: str = '$BIT2ME_SECRET_KEY'
  """Bit2Me API secret (note: the client reads `BIT2ME_SECRET_KEY`, not `BIT2ME_API_SECRET`)"""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def resolved_api_key(self) -> str | None:
    return resolve_env_var(self.api_key, require=not self.public)

  @property
  def resolved_api_secret(self) -> str | None:
    return resolve_env_var(self.api_secret, require=not self.public)

  def verify_env_vars(self):
    self.resolved_api_key
    self.resolved_api_secret


@_dataclass(frozen=True)
class Bitget(VenueAccount):
  venue: _Literal['bitget'] = 'bitget'
  access_key: str = '$BITGET_ACCESS_KEY'
  """Bitget API access key"""
  secret_key: str = '$BITGET_SECRET_KEY'
  """Bitget API secret key"""
  passphrase: str = '$BITGET_PASSPHRASE'
  """Bitget API passphrase"""
  validate: bool = True
  """Whether to type-validate incoming responses."""
  uta: bool | None = None
  """Is this account in UTA mode? If None, it will be auto-detected on first use."""

  @property
  def resolved_access_key(self) -> str | None:
    return resolve_env_var(self.access_key, require=not self.public)

  @property
  def resolved_secret_key(self) -> str | None:
    return resolve_env_var(self.secret_key, require=not self.public)

  @property
  def resolved_passphrase(self) -> str | None:
    return resolve_env_var(self.passphrase, require=not self.public)

  def verify_env_vars(self):
    self.resolved_access_key
    self.resolved_secret_key
    self.resolved_passphrase


@_dataclass(frozen=True)
class Binance(VenueAccount):
  venue: _Literal['binance'] = 'binance'
  api_key: str = '$BINANCE_API_KEY'
  """Binance API key"""
  secret_key: str = '$BINANCE_SECRET_KEY'
  """Binance API secret"""
  validate: bool = True
  """Whether to type-validate incoming responses."""
  rest_url: str | None = None
  """USDⓈ-M futures REST base URL, e.g. `'http://127.0.0.1:8080'`; unset uses
  `https://fapi.binance.com`. May be a `$ENV_VAR`."""
  ws_url: str | None = None
  """USDⓈ-M futures combined market stream URL; unset uses
  `wss://fstream.binance.com/market/stream`. May be a `$ENV_VAR`."""
  public_ws_url: str | None = None
  """USDⓈ-M futures combined public (book ticker, depth) stream URL; unset uses
  `wss://fstream.binance.com/public/stream`. May be a `$ENV_VAR`."""
  user_stream_url: str | None = None
  """USDⓈ-M futures user-data stream base URL, the listenKey appended; unset uses
  `wss://fstream.binance.com/private/ws`. May be a `$ENV_VAR`."""
  ws_api_url: str | None = None
  """USDⓈ-M futures WS API URL; unset uses `wss://ws-fapi.binance.com/ws-fapi/v1`. May
  be a `$ENV_VAR`."""

  @property
  def resolved_api_key(self) -> str | None:
    return resolve_env_var(self.api_key, require=not self.public)

  @property
  def resolved_secret_key(self) -> str | None:
    return resolve_env_var(self.secret_key, require=not self.public)

  @property
  def resolved_urls(self) -> BinanceUrls:
    """USDⓈ-M futures endpoint overrides; `None` keeps the default."""
    return {
      'rest_url': resolve_url(self.rest_url),
      'ws_url': resolve_url(self.ws_url),
      'public_ws_url': resolve_url(self.public_ws_url),
      'user_stream_url': resolve_url(self.user_stream_url),
      'ws_api_url': resolve_url(self.ws_api_url),
    }

  def verify_env_vars(self):
    self.resolved_api_key
    self.resolved_secret_key
    self.resolved_urls


@_dataclass(frozen=True)
class Bybit(VenueAccount):
  venue: _Literal['bybit'] = 'bybit'
  api_key: str = '$BYBIT_API_KEY'
  """Bybit API key"""
  api_secret: str = '$BYBIT_API_SECRET'
  """Bybit API secret"""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def resolved_api_key(self) -> str | None:
    return resolve_env_var(self.api_key, require=not self.public)

  @property
  def resolved_api_secret(self) -> str | None:
    return resolve_env_var(self.api_secret, require=not self.public)

  def verify_env_vars(self):
    self.resolved_api_key
    self.resolved_api_secret


@_dataclass(frozen=True)
class Coinbase(VenueAccount):
  venue: _Literal['coinbase'] = 'coinbase'
  key_name: str = '$COINBASE_API_KEY_NAME'
  private_key: str = '$COINBASE_PRIVATE_KEY'

  @property
  def resolved_key_name(self) -> str | None:
    return resolve_env_var(self.key_name, require=not self.public)

  @property
  def resolved_private_key(self) -> str | None:
    return resolve_env_var(self.private_key, require=not self.public)

  def verify_env_vars(self):
    self.resolved_key_name
    self.resolved_private_key


@_dataclass(frozen=True)
class Kraken(VenueAccount):
  """Kraken account: Spot keys for Spot, and the separate Futures keys for the
  perpetuals. `kraken_testnet` is the Futures demo environment (perpetuals only, with
  its own Futures keys)."""

  venue: _Literal['kraken', 'kraken_testnet'] = 'kraken'
  api_key: str = '$KRAKEN_API_KEY'
  """Kraken API key"""
  private_key: str = '$KRAKEN_PRIVATE_KEY'
  """Kraken private key (the API secret; the client reads `KRAKEN_PRIVATE_KEY`)"""
  futures_api_key: str | None = None
  """Futures API key; defaults to the network's `KRAKEN_FUTURES_API_KEY` (or
  `KRAKEN_FUTURES_TESTNET_API_KEY`) variable. Without one, perpetuals are public only."""
  futures_private_key: str | None = None
  """Futures API secret; defaults to the network's `..._PRIVATE_KEY` variable."""
  margin_schedule: str | None = None
  """`marginSchedules` platform (e.g. `europa`) whose retail margin sets cross leverage;
  `None` reads the instrument's `retailMarginLevels`."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def futures_prefix(self) -> str:
    """The Futures credential variables' prefix, never mixing networks."""
    return 'KRAKEN_FUTURES' if self.venue == 'kraken' else 'KRAKEN_FUTURES_TESTNET'

  @property
  def resolved_futures_api_key(self) -> str | None:
    """The Futures API key; optional."""
    return resolve_env_var(
      self.futures_api_key or f'${self.futures_prefix}_API_KEY', require=False
    )

  @property
  def resolved_futures_private_key(self) -> str | None:
    """The Futures API secret; optional."""
    return resolve_env_var(
      self.futures_private_key or f'${self.futures_prefix}_PRIVATE_KEY', require=False
    )

  @property
  def spot_required(self) -> bool:
    """Whether Spot keys are required: on the live venue, unless public or the account
    has Futures keys (a Futures-only account)."""
    futures = self.resolved_futures_api_key and self.resolved_futures_private_key
    return self.venue == 'kraken' and not self.public and not futures

  @property
  def resolved_api_key(self) -> str | None:
    """The Spot credential; the demo venue has no Spot."""
    if self.venue == 'kraken':
      return resolve_env_var(self.api_key, require=self.spot_required)

  @property
  def resolved_private_key(self) -> str | None:
    """The Spot credential; the demo venue has no Spot."""
    if self.venue == 'kraken':
      return resolve_env_var(self.private_key, require=self.spot_required)

  def verify_env_vars(self):
    self.resolved_api_key
    self.resolved_private_key
    self.resolved_futures_api_key
    self.resolved_futures_private_key


@_dataclass(frozen=True)
class Kucoin(VenueAccount):
  """Kucoin account, Classic or Unified Trading Account (UTA).

  One API key (key, secret and the passphrase chosen when creating it) serves the spot
  and futures hosts. A sub-account's own API key reads and trades that sub-account;
  `public=True` needs none, for public market data.
  """

  venue: _Literal['kucoin'] = 'kucoin'
  api_key: str = '$KUCOIN_API_KEY'
  api_secret: str = '$KUCOIN_API_SECRET'
  api_passphrase: str = '$KUCOIN_API_PASSPHRASE'
  validate: bool = True
  mode: _Literal['classic', 'unified'] | None = None
  """`'classic'` or `'unified'` (UTA). `None` lets the Market surface detect it once, on
  the first account read or trade. Needs `tribulnation-kucoin>=0.9.0` when set."""
  order_transport: _Literal['rest', 'ws'] | None = None
  """How orders and cancels reach KuCoin: `'rest'`, or `'ws'` for the trade WebSocket
  with REST as the fallback whenever it is not logged in. `None` reads
  `KUCOIN_ORDER_TRANSPORT`, defaulting to `'rest'`. Needs `tribulnation-kucoin>=0.10.0`."""

  @property
  def resolved_api_key(self) -> str | None:
    """Resolve the API key without requiring credentials for public reads."""
    return resolve_env_var(self.api_key, require=not self.public)

  @property
  def resolved_api_secret(self) -> str | None:
    """Resolve the signing secret."""
    return resolve_env_var(self.api_secret, require=not self.public)

  @property
  def resolved_api_passphrase(self) -> str | None:
    """Resolve the API passphrase."""
    return resolve_env_var(self.api_passphrase, require=not self.public)

  def verify_env_vars(self):
    """Validate every required credential before constructing a client."""
    self.resolved_api_key
    self.resolved_api_secret
    self.resolved_api_passphrase


@_dataclass(frozen=True)
class Deribit(VenueAccount):
  """Deribit account with separate mainnet and testnet credential defaults."""

  venue: _Literal['deribit', 'deribit_testnet'] = 'deribit'
  client_id: str | None = None
  client_secret: str | None = None
  validate: bool = True

  @property
  def resolved_client_id(self) -> str | None:
    """Select the credential default for this account's environment."""
    default = (
      '$TEST_DERIBIT_CLIENT_ID'
      if self.venue == 'deribit_testnet'
      else '$DERIBIT_CLIENT_ID'
    )
    return resolve_env_var(self.client_id or default, require=not self.public)

  @property
  def resolved_client_secret(self) -> str | None:
    """Never fall back from a missing mainnet secret to a testnet secret."""
    default = (
      '$TEST_DERIBIT_CLIENT_SECRET'
      if self.venue == 'deribit_testnet'
      else '$DERIBIT_CLIENT_SECRET'
    )
    return resolve_env_var(self.client_secret or default, require=not self.public)

  def verify_env_vars(self):
    """Validate the credentials for the selected environment."""
    self.resolved_client_id
    self.resolved_client_secret


@_dataclass(frozen=True)
class Aster(VenueAccount):
  """Aster main-wallet address and trading agent, isolated by network."""

  venue: _Literal['aster', 'aster_testnet'] = 'aster'
  user: str | None = None
  """Main-wallet address; defaults to the selected network's USER variable."""
  signer: str | None = None
  """Trading agent private key; no main-wallet signing key is needed."""
  validate: bool = True
  """Whether to type-validate incoming responses."""
  rest_url: str | None = None
  """Futures REST base URL, version prefix included, e.g.
  `'http://127.0.0.1:8080/fapi/v3'`; unset uses the network's
  (`https://fapi.asterdex.com/fapi/v3`). May be a `$ENV_VAR`."""
  ws_url: str | None = None
  """Futures combined market stream URL, e.g. `'ws://127.0.0.1:8080/stream'`; unset
  uses the network's (`wss://fstream.asterdex.com/stream`). May be a `$ENV_VAR`."""
  user_stream_url: str | None = None
  """Futures user-data stream base URL, the listenKey appended, e.g.
  `'ws://127.0.0.1:8080/ws'`; unset uses the network's
  (`wss://fstream.asterdex.com/ws`). May be a `$ENV_VAR`."""

  @property
  def resolved_user(self) -> str | None:
    """Resolve the account address without mixing mainnet and testnet defaults."""
    prefix = 'ASTER' if self.venue == 'aster' else 'TEST_ASTER'
    return resolve_env_var(self.user or f'${prefix}_USER', require=not self.public)

  @property
  def resolved_signer(self) -> str | None:
    """Resolve only the selected network's trading-agent secret."""
    prefix = 'ASTER' if self.venue == 'aster' else 'TEST_ASTER'
    return resolve_env_var(
      self.signer or f'${prefix}_SIGNER_PRIVATE_KEY', require=not self.public
    )

  @property
  def resolved_urls(self) -> AsterUrls:
    """Futures endpoint overrides; `None` keeps the network's default."""
    return {
      'rest_url': resolve_url(self.rest_url),
      'ws_url': resolve_url(self.ws_url),
      'user_stream_url': resolve_url(self.user_stream_url),
    }

  def verify_env_vars(self):
    """Fail before constructing private clients when credentials are missing."""
    self.resolved_user
    self.resolved_signer
    self.resolved_urls


@_dataclass(frozen=True)
class Lighter(VenueAccount):
  """Lighter account, isolated by network: an API key (trading and private reads), a
  read-only auth token (private reads), or neither (`public`, with an optional
  `account_index` or `address` for the account's public reads)."""

  venue: _Literal['lighter', 'lighter_testnet'] = 'lighter'
  account_index: int | str | None = None
  """Account index; defaults to the network's `ACCOUNT_INDEX` variable. Optional with an
  auth token, which names its account."""
  api_key_index: int | str | None = None
  """API key slot; defaults to the network's `API_KEY_INDEX` variable."""
  api_private_key: str | None = None
  """API key private key; defaults to the network's `API_PRIVATE_KEY` variable."""
  auth_token: str | None = None
  """Read-only (`ro:`) auth token, an alternative to the API key for private reads;
  defaults to the network's `AUTH_TOKEN` variable."""
  address: str | None = None
  """L1 address owning the accounts; defaults to the network's `ADDRESS` variable.
  Optional: reports otherwise resolve it from the account index, and public market
  reads use its master account when no account index is configured."""
  validate: bool = True
  """Whether to type-validate incoming responses."""
  rest_url: str | None = None
  """REST API base URL, e.g. `'http://127.0.0.1:8080'`; unset uses the network's
  (`https://mainnet.zklighter.elliot.ai`). The chain id still follows `venue`. May be
  a `$ENV_VAR`."""
  ws_url: str | None = None
  """WebSocket stream URL, e.g. `'ws://127.0.0.1:8080/stream'`; unset uses the
  network's (`wss://mainnet.zklighter.elliot.ai/stream`). May be a `$ENV_VAR`."""

  @property
  def prefix(self) -> str:
    """The credential variables' prefix: `LIGHTER` on mainnet, `LIGHTER_TESTNET`."""
    return 'LIGHTER' if self.venue == 'lighter' else 'LIGHTER_TESTNET'

  @property
  def resolved_auth_token(self) -> str | None:
    """The read-only auth token, never mixing networks; always optional on its own."""
    return resolve_env_var(
      self.auth_token or f'${self.prefix}_AUTH_TOKEN', require=False
    )

  @property
  def requires_api_key(self) -> bool:
    """Whether the API key variables must be set: a private account without a token."""
    return not self.public and self.resolved_auth_token is None

  def resolve_int(self, value: int | str | None, name: str) -> int | None:
    """An integer setting, or the network's variable when unset."""
    if isinstance(value, int):
      return value
    resolved = resolve_env_var(
      value or f'${self.prefix}_{name}', require=self.requires_api_key
    )
    return None if resolved is None else int(resolved)

  @property
  def resolved_account_index(self) -> int | None:
    """The account index."""
    return self.resolve_int(self.account_index, 'ACCOUNT_INDEX')

  @property
  def resolved_api_key_index(self) -> int | None:
    """The API key slot."""
    return self.resolve_int(self.api_key_index, 'API_KEY_INDEX')

  @property
  def resolved_api_private_key(self) -> str | None:
    """The API key's private key, never mixing networks."""
    return resolve_env_var(
      self.api_private_key or f'${self.prefix}_API_PRIVATE_KEY',
      require=self.requires_api_key,
    )

  @property
  def resolved_address(self) -> str | None:
    """The L1 address, never mixing networks; optional even for private accounts."""
    return resolve_env_var(self.address or f'${self.prefix}_ADDRESS', require=False)

  def verify_env_vars(self):
    """Fail before constructing private clients when neither an API key nor an auth
    token is configured."""
    self.resolved_account_index
    self.resolved_api_key_index
    self.resolved_api_private_key
    self.resolved_urls

  @property
  def resolved_urls(self) -> RestWsUrls:
    """Endpoint overrides; `None` keeps the network's default."""
    return {'rest_url': resolve_url(self.rest_url), 'ws_url': resolve_url(self.ws_url)}


@_dataclass(frozen=True)
class MarginTrade(VenueAccount):
  """margin.trade account, isolated by network: the master address, and the master's
  key or an approved agent's (API wallet) key. With `public`, the address alone serves
  the account's reads."""

  venue: _Literal['margin-trade', 'margin-trade-testnet'] = 'margin-trade'
  address: str | None = None
  """Master account address (base58); defaults to the network's `ADDRESS` variable.
  Optional with a key: derived from a master key."""
  private_key: str | None = None
  """The master's or an approved agent's private key (hex seed or base58 secret);
  defaults to the network's `PRIVATE_KEY` variable."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def prefix(self) -> str:
    """The credential variables' prefix: `MARGIN_TRADE`, or `MARGIN_TRADE_TESTNET`."""
    return 'MARGIN_TRADE' if self.venue == 'margin-trade' else 'MARGIN_TRADE_TESTNET'

  @property
  def resolved_address(self) -> str | None:
    """The master address, never mixing networks; optional on its own."""
    return resolve_env_var(self.address or f'${self.prefix}_ADDRESS', require=False)

  @property
  def resolved_private_key(self) -> str | None:
    """The signing key, never mixing networks; required unless `public`."""
    return resolve_env_var(
      self.private_key or f'${self.prefix}_PRIVATE_KEY', require=not self.public
    )

  def verify_env_vars(self):
    """Fail before constructing clients when a private account has no key."""
    self.resolved_address
    self.resolved_private_key


@_dataclass(frozen=True)
class Grvt(VenueAccount):
  """GRVT account, isolated by environment: an API key (every account read; a read-only
  key suffices), plus its signer's private key to place orders. With `public` and no API
  key, market data only."""

  venue: _Literal['grvt', 'grvt_testnet'] = 'grvt'
  api_key: str | None = None
  """API key; defaults to the network's `API_KEY` variable (`GRVT_API_KEY`, or
  `GRVT_TESTNET_API_KEY`)."""
  private_key: str | None = None
  """The API key's EIP-712 signer key, needed only to place orders; defaults to the
  network's `PRIVATE_KEY` variable."""
  trading_account_id: str | None = None
  """Trading sub-account; defaults to the network's `TRADING_ACCOUNT_ID` variable, else
  to the sub-account the API key is scoped to."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def prefix(self) -> str:
    """The credential variables' prefix: `GRVT` on mainnet, `GRVT_TESTNET`."""
    return 'GRVT' if self.venue == 'grvt' else 'GRVT_TESTNET'

  @property
  def resolved_api_key(self) -> str | None:
    """The API key, never mixing networks; required unless `public`."""
    return resolve_env_var(
      self.api_key or f'${self.prefix}_API_KEY', require=not self.public
    )

  @property
  def resolved_private_key(self) -> str | None:
    """The signer key, never mixing networks; always optional."""
    return resolve_env_var(
      self.private_key or f'${self.prefix}_PRIVATE_KEY', require=False
    )

  @property
  def resolved_trading_account_id(self) -> str | None:
    """The trading sub-account, never mixing networks; always optional."""
    return resolve_env_var(
      self.trading_account_id or f'${self.prefix}_TRADING_ACCOUNT_ID', require=False
    )

  def verify_env_vars(self):
    """Fail before constructing clients when a private account has no API key."""
    self.resolved_api_key
    self.resolved_private_key
    self.resolved_trading_account_id


@_dataclass(frozen=True)
class Extended(VenueAccount):
  """Extended sub-account, isolated by network. An API key belongs to one sub-account:
  it reads that sub-account and cancels its orders, and the sub-account's Stark private
  key and vault also place orders. With `public`, market data only."""

  venue: _Literal['extended', 'extended_testnet'] = 'extended'
  api_key: str | None = None
  """The sub-account's API key; defaults to the network's `API_KEY` variable."""
  stark_private_key: str | None = None
  """The sub-account's Stark private key (hex), for placing orders; defaults to the
  network's `STARK_PRIVATE_KEY` variable. Optional: without it the account only reads
  and cancels."""
  stark_public_key: str | None = None
  """Its Stark public key (hex), checked against the private key; defaults to the
  network's `STARK_PUBLIC_KEY` variable. Optional."""
  vault: int | str | None = None
  """The sub-account's vault (position id), required with the Stark private key;
  defaults to the network's `VAULT` variable."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def prefix(self) -> str:
    """The credential variables' prefix: `EXTENDED` on mainnet, `EXTENDED_TESTNET`."""
    return 'EXTENDED' if self.venue == 'extended' else 'EXTENDED_TESTNET'

  @property
  def resolved_api_key(self) -> str | None:
    """The API key, never mixing networks; required unless `public`."""
    return resolve_env_var(
      self.api_key or f'${self.prefix}_API_KEY', require=not self.public
    )

  @property
  def resolved_stark_private_key(self) -> str | None:
    """The Stark private key, never mixing networks; always optional on its own."""
    return resolve_env_var(
      self.stark_private_key or f'${self.prefix}_STARK_PRIVATE_KEY', require=False
    )

  @property
  def resolved_stark_public_key(self) -> str | None:
    """The Stark public key, never mixing networks; always optional."""
    return resolve_env_var(
      self.stark_public_key or f'${self.prefix}_STARK_PUBLIC_KEY', require=False
    )

  @property
  def resolved_vault(self) -> str | None:
    """The vault, never mixing networks; required with a Stark private key."""
    if isinstance(self.vault, int):
      return str(self.vault)
    return resolve_env_var(
      self.vault or f'${self.prefix}_VAULT',
      require=self.resolved_stark_private_key is not None,
    )

  def verify_env_vars(self):
    """Fail before constructing clients when a private account has no API key, or a
    Stark key has no vault."""
    self.resolved_api_key
    self.resolved_vault


@_dataclass(frozen=True)
class Nado(VenueAccount):
  """Nado subaccount, isolated by network. Nado has no API keys: every account read is
  public, so the owner wallet's `address` alone serves them, and the EIP-712
  `private_key` (the owner's, or its linked signer's) also places and cancels orders.
  With `public` and neither, market data only."""

  venue: _Literal['nado', 'nado_testnet'] = 'nado'
  address: str | None = None
  """Owner wallet of the subaccount; defaults to the network's `ADDRESS` variable
  (`NADO_ADDRESS`, or `NADO_TESTNET_ADDRESS`), else to the private key's own address."""
  private_key: str | None = None
  """Signing key, for orders; defaults to the network's `PRIVATE_KEY` variable.
  Optional: without it the account only reads."""
  subaccount: str | None = None
  """Subaccount name; defaults to the network's `SUBACCOUNT` variable, else `default`."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def prefix(self) -> str:
    """The credential variables' prefix: `NADO` on mainnet, `NADO_TESTNET`."""
    return 'NADO' if self.venue == 'nado' else 'NADO_TESTNET'

  @property
  def resolved_private_key(self) -> str | None:
    """The signing key, never mixing networks; always optional on its own."""
    return resolve_env_var(
      self.private_key or f'${self.prefix}_PRIVATE_KEY', require=False
    )

  @property
  def resolved_address(self) -> str | None:
    """The owner wallet, never mixing networks; required unless `public` or a private
    key is configured."""
    return resolve_env_var(
      self.address or f'${self.prefix}_ADDRESS',
      require=not self.public and self.resolved_private_key is None,
    )

  @property
  def resolved_subaccount(self) -> str | None:
    """The subaccount name, never mixing networks; always optional."""
    return resolve_env_var(
      self.subaccount or f'${self.prefix}_SUBACCOUNT', require=False
    )

  def verify_env_vars(self):
    """Fail before constructing clients when a private account has neither an address
    nor a private key."""
    self.resolved_address
    self.resolved_subaccount


@_dataclass(frozen=True)
class Risex(VenueAccount):
  """RISEx account, isolated by network. RISEx has no API keys: every account read is
  public, so the account's `address` alone serves them; a registered `signer_key`
  also places and cancels orders, and either key logs in for the fee tier. With
  `public` and none of them, market data only."""

  venue: _Literal['risex', 'risex_testnet'] = 'risex'
  address: str | None = None
  """The account's address; defaults to the network's `ADDRESS` variable
  (`RISEX_ADDRESS`, or `RISEX_TESTNET_ADDRESS`). Optional with an account key, whose
  address it is."""
  account_key: str | None = None
  """The account wallet's private key; defaults to the network's `ACCOUNT_KEY`
  variable. Optional: it only logs in (fees) and is never used to trade."""
  signer_key: str | None = None
  """A registered signer's private key, for orders, cancels and the fills stream;
  defaults to the network's `SIGNER_KEY` variable. Optional: without it the account
  only reads."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def prefix(self) -> str:
    """The credential variables' prefix: `RISEX` on mainnet, `RISEX_TESTNET`."""
    return 'RISEX' if self.venue == 'risex' else 'RISEX_TESTNET'

  @property
  def resolved_account_key(self) -> str | None:
    """The account key, never mixing networks; always optional on its own."""
    return resolve_env_var(
      self.account_key or f'${self.prefix}_ACCOUNT_KEY', require=False
    )

  @property
  def resolved_signer_key(self) -> str | None:
    """The signer key, never mixing networks; always optional on its own."""
    return resolve_env_var(
      self.signer_key or f'${self.prefix}_SIGNER_KEY', require=False
    )

  @property
  def resolved_address(self) -> str | None:
    """The account's address, never mixing networks; required unless `public` or an
    account key is configured."""
    return resolve_env_var(
      self.address or f'${self.prefix}_ADDRESS',
      require=not self.public and self.resolved_account_key is None,
    )

  def verify_env_vars(self):
    """Fail before constructing clients when a private account has neither an address
    nor an account key."""
    self.resolved_address


@_dataclass(frozen=True)
class Evedex(VenueAccount):
  """EVEDEX account on the production exchange (evedex.com). An API key alone serves
  every account read, as a read-only token; the wallet's `private_key` also reads,
  places and cancels orders and opens the private fills stream. With `public` and
  neither, market data only."""

  venue: _Literal['evedex'] = 'evedex'
  api_key: str | None = None
  """API key, for account reads; defaults to `EVEDEX_API_KEY`. Optional with a
  private key."""
  private_key: str | None = None
  """The wallet's private key, which signs orders; defaults to `EVEDEX_PRIVATE_KEY`.
  Optional: without it the account only reads."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def resolved_private_key(self) -> str | None:
    """The wallet key; always optional on its own."""
    return resolve_env_var(self.private_key or '$EVEDEX_PRIVATE_KEY', require=False)

  @property
  def resolved_api_key(self) -> str | None:
    """The API key; required unless `public` or a private key is configured."""
    return resolve_env_var(
      self.api_key or '$EVEDEX_API_KEY',
      require=not self.public and self.resolved_private_key is None,
    )

  def verify_env_vars(self):
    """Fail before constructing clients when a private account has neither key."""
    self.resolved_api_key


@_dataclass(frozen=True)
class Evm(BaseAccount):
  Venue = _Literal[
    'ethereum',
    'arbitrum',
    'polygon',
    'bnb-chain',
    'base',
    'avalanche',
    'optimism',
    'hyperevm',
  ]

  venue: Venue
  address: str = '$EVM_ADDRESS'
  """Wallet address (`0x...`)"""

  @property
  def resolved_address(self) -> str | None:
    return resolve_env_var(self.address, require=not self.public)

  def verify_env_vars(self):
    self.resolved_address


Account = _Annotated[
  Dydx
  | Hyperliquid
  | Mexc
  | Bitget
  | Bit2Me
  | Binance
  | Bybit
  | Coinbase
  | Kraken
  | Kucoin
  | Deribit
  | Aster
  | Extended
  | Lighter
  | MarginTrade
  | Grvt
  | Nado
  | Risex
  | Evedex
  | Evm,
  _pydantic.Discriminator('venue'),
]


def load_accounts(path: _Path | str) -> dict[str, Account]:
  """Load and validate accounts from a TOML file's `[accounts.<id>]` tables.

  Mirrors the fail-fast behavior expected of any accounts source: every parsed
  account has `verify_env_vars()` called immediately, so a missing required
  environment variable raises here rather than on first use.

  Args:
    path: Path to a TOML file with an `[accounts]` table, e.g.:
      ```toml
      [accounts.hl]
      venue = "hyperliquid"
      address = "$HYPERLIQUID_ADDRESS"
      private_key = "$HYPERLIQUID_PRIVATE_KEY"
      ```

  Returns:
    Accounts keyed by id, ready to pass as an SDK's `accounts` field.

  Raises:
    ValueError: If the file does not exist.
  """
  p = _Path(path)
  if not p.exists():
    raise ValueError(f'Config file not found at "{p}"')
  with open(p, 'rb') as f:
    data = _tomllib.load(f)
  accounts = _pydantic.TypeAdapter(dict[str, Account]).validate_python(
    data.get('accounts', {})
  )
  for acc in accounts.values():
    acc.verify_env_vars()
  return accounts
