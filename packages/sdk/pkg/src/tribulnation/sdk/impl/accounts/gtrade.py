"""gTrade account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass, field
from decimal import Decimal

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class GTrade(VenueAccount):
  """gTrade account on Arbitrum: a trader's address, an agent key to trade with, and the
  node its transactions go through. A read-only API key instead serves the account's
  reads. With `public`, the address alone serves its fills and its Report."""

  venue: Literal['gtrade'] = 'gtrade'
  address: str | None = None
  """The trader's address; defaults to `GTRADE_ADDRESS`."""
  agent_private_key: str | None = field(default=None, repr=False)
  """Private key of an agent the trader delegated to, whose wallet pays the gas; defaults
  to `GTRADE_AGENT_PRIVATE_KEY`, unless `public` or with an `api_key` of its own."""
  api_key: str | None = field(default=None, repr=False)
  """Read-only API key; defaults to `GTRADE_API_KEY`, unless `public`. Optional with an
  agent key."""
  rpc_url: str | None = field(default=None, repr=False)
  """URL of an Arbitrum node, which orders are sent through; defaults to `GTRADE_RPC_URL`,
  unless `public` without an agent key of its own. Required with an agent key. A secret: it
  often carries a key."""
  max_fee_per_gas: int = 1_000_000_000
  """The most a transaction may pay for gas, in wei per unit; 1 gwei by default."""
  max_order_usd: Decimal | None = None
  """The largest order that may open a position, in USD; no limit by default."""
  max_leverage: Decimal | None = None
  """The highest leverage an order may open at; no limit of its own by default."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def resolved_address(self) -> str | None:
    """The trader's address; required unless `public`."""
    return resolve_env_var(self.address or '$GTRADE_ADDRESS', require=not self.public)

  @property
  def resolved_api_key(self) -> str | None:
    """The API key; optional unless the account names one."""
    default = None if self.public else '$GTRADE_API_KEY'
    return resolve_env_var(self.api_key or default, require=bool(self.api_key))

  @property
  def resolved_agent_private_key(self) -> str | None:
    """The agent key; required unless `public` or an API key is configured. An account
    meant to read never takes it from the environment, where it would make it trade."""
    default = None if self.public or self.api_key else '$GTRADE_AGENT_PRIVATE_KEY'
    return resolve_env_var(
      self.agent_private_key or default,
      require=not self.public and self.resolved_api_key is None,
    )

  @property
  def resolved_rpc_url(self) -> str | None:
    """The node's URL; required with an agent key unless `public`. A public account takes
    it from the environment only when it names an agent key."""
    default = None if self.public and not self.agent_private_key else '$GTRADE_RPC_URL'
    return resolve_env_var(
      self.rpc_url or default,
      require=not self.public and self.resolved_agent_private_key is not None,
    )

  def verify_env_vars(self):
    """Fail before constructing clients when a private account lacks its address, a key,
    or the node an agent key needs."""
    self.resolved_address
    self.resolved_rpc_url
