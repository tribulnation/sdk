"""Pacifica account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Pacifica(VenueAccount):
  """Pacifica account, isolated by network. Every account read is public, so the
  account's `address` alone serves them; a `private_key` also places and cancels orders
  and sets leverage. With `public` and neither, market data only."""

  venue: Literal['pacifica', 'pacifica_testnet'] = 'pacifica'
  address: str | None = None
  """The account's address; required with an agent key. Defaults to the address of a
  configured `private_key`, else to the network's `ADDRESS` variable (`PACIFICA_ADDRESS`,
  or `PACIFICA_TESTNET_ADDRESS`), else to that of the key in the environment."""
  private_key: str | None = None
  """The account's own key, or an agent key bound to it; defaults to the network's
  `PRIVATE_KEY` variable, unless `public`. Optional: without it the account only reads."""
  api_key: str | None = None
  """Raises the rate limits and gives no access; defaults to the network's `API_KEY`
  variable. Optional."""
  validate: bool = True
  """Whether to type-validate incoming responses."""

  @property
  def prefix(self) -> str:
    """The credential variables' prefix: `PACIFICA` on mainnet, `PACIFICA_TESTNET`."""
    return 'PACIFICA' if self.venue == 'pacifica' else 'PACIFICA_TESTNET'

  @property
  def resolved_private_key(self) -> str | None:
    """The signing key, never mixing networks; optional, unless one is configured without
    an `address`, which it then stands for. A `public` account signs only with a key of
    its own."""
    default = None if self.public else f'${self.prefix}_PRIVATE_KEY'
    return resolve_env_var(
      self.private_key or default,
      require=self.private_key is not None and self.address is None,
    )

  @property
  def resolved_api_key(self) -> str | None:
    """The rate limit key, never mixing networks; always optional."""
    return resolve_env_var(self.api_key or f'${self.prefix}_API_KEY', require=False)

  @property
  def resolved_address(self) -> str | None:
    """The account's address, never mixing networks; required unless `public` or a
    private key is configured, and whenever it is itself configured. A configured key is never paired with the environment's
    address, which may be another account's."""
    default = None if self.private_key else f'${self.prefix}_ADDRESS'
    return resolve_env_var(
      self.address or default,
      require=not self.public
      and (self.address is not None or self.resolved_private_key is None),
    )

  def verify_env_vars(self):
    """Fail before constructing clients when a private account has neither an address
    nor a private key."""
    self.resolved_address
