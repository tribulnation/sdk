"""GMX account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass, field
from decimal import Decimal

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class GMX(VenueAccount):
  """One wallet on GMX, on Arbitrum or on its testnet. Every account read is public, so
  the wallet's `address` alone serves them; its `private_key` also trades. With `public`
  and neither, market data only."""

  venue: Literal['gmx', 'gmx_testnet'] = 'gmx'
  address: str | None = None
  """The wallet to read; defaults to the network's `ADDRESS` variable (`GMX_ADDRESS`, or
  `GMX_TESTNET_ADDRESS`). Not needed with a private key, which has its own address."""
  private_key: str | None = field(default=None, repr=False)
  """The wallet's own key, to trade; defaults to the network's `PRIVATE_KEY` variable,
  unless `public` or with an `address` of its own. Optional: without it the account only
  reads."""
  rpc_url: str | None = field(default=None, repr=False)
  """URL of a node of the network; defaults to the network's `RPC_URL` variable, unless
  `public` without a private key of its own, and else to the network's public node. A
  secret: it often carries a key."""
  max_order_fee: Decimal = Decimal(2)
  """The most USDC an order may pay for being sent and executed. An order that would pay
  more is refused, closes included."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def prefix(self) -> str:
    """The variables' prefix: `GMX` on Arbitrum, `GMX_TESTNET` on its testnet."""
    return 'GMX' if self.venue == 'gmx' else 'GMX_TESTNET'

  @property
  def resolved_private_key(self) -> str | None:
    """The wallet's key, never mixing networks; optional unless the account names one. An
    account meant to read never takes it from the environment, where it would make it
    trade."""
    reads = self.public or self.address is not None
    default = None if reads else f'${self.prefix}_PRIVATE_KEY'
    key = default if self.private_key is None else self.private_key
    return resolve_env_var(key, require=self.private_key is not None) or None

  @property
  def resolved_address(self) -> str | None:
    """The wallet to read, never mixing networks. `None` when a private key stands for it
    and the account names no address; required without a key, unless `public`."""
    if self.address is not None or not self.resolved_private_key:
      return resolve_env_var(
        self.address or f'${self.prefix}_ADDRESS', require=not self.public
      )

  @property
  def resolved_rpc_url(self) -> str | None:
    """The node's URL, never mixing networks; optional unless the account names one."""
    reads = self.public and self.private_key is None
    default = None if reads else f'${self.prefix}_RPC_URL'
    return resolve_env_var(self.rpc_url or default, require=self.rpc_url is not None)

  def verify_env_vars(self):
    """Fail before constructing clients when a private account has neither an address nor
    a key, or a variable the account names is not set."""
    self.resolved_address
    self.resolved_private_key
    self.resolved_rpc_url
