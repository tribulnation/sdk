"""Phoenix account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass, field
from decimal import Decimal

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Phoenix(VenueAccount):
  """Phoenix account on Solana. Every account read is public, so the wallet's `address`
  alone serves them; a `private_key` with the node its transactions go through also trades.
  A `public` account only reads, and without an address serves market data only."""

  venue: Literal['phoenix'] = 'phoenix'
  address: str | None = None
  """The wallet that owns the account; required with a position authority's key. Defaults to
  the address of a configured `private_key`, else to `PHOENIX_ADDRESS`, else to that of the
  key in the environment."""
  private_key: str | None = field(default=None, repr=False)
  """The key that signs orders, in base58: a position authority's, which can trade and not
  withdraw (turn off its swaps, or it can take the collateral), or the wallet's own. Defaults
  to `PHOENIX_PRIVATE_KEY`. Without either the account only reads. Not for a `public` one."""
  rpc_url: str | None = field(default=None, repr=False)
  """URL of a Solana node, which orders are sent through; defaults to `PHOENIX_RPC_URL`,
  unless `public`. Required with a key. A secret: it often carries one."""
  priority_fee: Decimal = Decimal('0.00001')
  """SOL that each transaction pays to land sooner, on top of Solana's own fee, unless the
  `priority_fee` of its settings says otherwise."""

  @property
  def resolved_private_key(self) -> str | None:
    """The signing key. A `public` account has none.

    Raises:
      ValueError: A configured key is not set, or the account is `public`.
    """
    if self.private_key is None:
      default = None if self.public else '$PHOENIX_PRIVATE_KEY'
      return resolve_env_var(default, require=False) or None
    elif self.public:
      raise ValueError('A public Phoenix account takes no private_key')
    else:
      return required('private_key', self.private_key)

  @property
  def resolved_rpc_url(self) -> str | None:
    """The node's URL.

    Raises:
      ValueError: A configured one is not set, or there is a key and no node.
    """
    if self.rpc_url is not None:
      return required('rpc_url', self.rpc_url)
    elif self.public:
      return None
    url = resolve_env_var('$PHOENIX_RPC_URL', require=False) or None
    if url is None and self.resolved_private_key is not None:
      raise ValueError('Phoenix orders need a node: set PHOENIX_RPC_URL, or an rpc_url')
    return url

  @property
  def resolved_address(self) -> str | None:
    """The wallet's address; `None` when the key stands for it. A configured key is never
    paired with the environment's address, which may be another account's.

    Raises:
      ValueError: A configured address is not set, or there is neither an address nor a
        key. A `public` account may go without.
    """
    default = '$PHOENIX_ADDRESS'
    if self.public:
      address = default if self.address is None else self.address
      return resolve_env_var(address, require=False) or None
    elif self.address is not None:
      return required('address', self.address)
    elif self.private_key is not None:
      return None
    else:
      address = resolve_env_var(default, require=False) or None
      if address is None and self.resolved_private_key is None:
        raise ValueError('Set PHOENIX_ADDRESS, or configure an address or private_key')
      return address

  def verify_env_vars(self):
    """Fail before constructing clients when a private account has neither an address nor a
    key, a key without a node, or a field that is not set, and when a public one configures
    a key."""
    self.resolved_address
    self.resolved_private_key
    self.resolved_rpc_url


def required(field: str, value: str) -> str:
  """Resolve a configured field: left out, another account's could take its place.

  Raises:
    ValueError: It is blank, or names a variable that is unset or blank.
  """
  resolved = resolve_env_var(value, require=True)
  if not resolved:
    raise ValueError(f'The configured Phoenix {field} is blank')
  return resolved
