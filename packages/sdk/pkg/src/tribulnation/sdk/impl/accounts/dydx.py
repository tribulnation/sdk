"""dYdX account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal, TypedDict
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var, resolve_url


class DydxUrls(TypedDict):
  """Resolved dYdX indexer and validator overrides; `None` keeps the default."""

  indexer_rest_url: str | None
  indexer_ws_url: str | None
  validator_grpc: str | None
  validator_rpc: str | None


DydxFillSource = Literal['indexer', 'node', 'socket', 'fastest']
"""Where a dYdX account's `trades_stream` reads fills from by default."""


class DydxFills(TypedDict, total=False):
  """Resolved dYdX fill-source options; only the ones the account sets."""

  fill_source: 'DydxFillSource'
  fill_socket: str


class DydxCreds(TypedDict, total=False):
  mnemonic: str | None
  private_key: str | None


@dataclass(frozen=True)
class Dydx(VenueAccount):
  venue: Literal['dydx', 'dydx_testnet'] = 'dydx'
  address: str = '$DYDX_ADDRESS'
  """Account address (`dydx1...`). For an API wallet, the account it trades for."""
  mnemonic: str | None = None
  """Account mnemonic (12-24 words)"""
  private_key: str | None = None
  """Account or API wallet private key (`0x...`)"""
  parent_subaccount: int = 0
  """dYdX parent subaccount number"""
  full_node_grpc: str | None = None
  """A full node's gRPC streaming endpoint (`StreamOrderbookUpdates`, started with
  `--grpc-streaming-enabled`): `host[:port]` in plaintext, e.g. `'203.0.113.10:9090'`,
  or `https://host[:port]` over TLS. Needed by the
  `trades_source` settings `'node'` and `'fastest'`. May be a `$ENV_VAR`."""
  full_node_rpc: str | None = None
  """The same node's CometBFT RPC URL, e.g. `'http://203.0.113.10:26657'`; read for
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
  """gRPC endpoint used for chain queries and order broadcasts, instead of the default
  provider: `host[:port]` in plaintext (port 9090 by default) or `https://host[:port]`
  over TLS (port 443 by default), e.g.
  `'https://dydx-grpc.publicnode.com'`. Set with `validator_rpc`. May be a
  `$ENV_VAR`."""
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
