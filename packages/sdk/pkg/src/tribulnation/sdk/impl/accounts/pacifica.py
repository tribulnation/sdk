"""Pacifica account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount, resolve_env_var


@dataclass(frozen=True)
class Pacifica(VenueAccount):
  """Pacifica account, isolated by network. Every account read is public, so the
  account's `address` alone serves them; a `private_key` also places and cancels orders
  and sets leverage. A `public` account only reads, and without an address serves market
  data only."""

  venue: Literal['pacifica', 'pacifica_testnet'] = 'pacifica'
  address: str | None = None
  """The account's address; required with an agent key. Defaults to the address of a
  configured `private_key`, else to the network's `ADDRESS` variable (`PACIFICA_ADDRESS`,
  or `PACIFICA_TESTNET_ADDRESS`), else to that of the key in the environment."""
  private_key: str | None = None
  """The account's own key, or an agent key bound to it; defaults to the network's
  `PRIVATE_KEY` variable. Without either the account only reads. Not for a `public` one."""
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
    """The signing key, never mixing networks. A `public` account has none.

    Raises:
      ValueError: A configured key is not set, or the account is `public`.
    """
    if self.private_key is None:
      default = None if self.public else f'${self.prefix}_PRIVATE_KEY'
      return resolve_env_var(default, require=False) or None
    elif self.public:
      raise ValueError('A public Pacifica account takes no private_key')
    else:
      return required('private_key', self.private_key)

  @property
  def resolved_api_key(self) -> str | None:
    """The rate limit key, never mixing networks; always optional."""
    return resolve_env_var(self.api_key or f'${self.prefix}_API_KEY', require=False)

  @property
  def resolved_address(self) -> str | None:
    """The account's address, never mixing networks; `None` when the key stands for it. A
    configured key is never paired with the environment's address, which may be another
    account's.

    Raises:
      ValueError: A configured address is not set, or there is neither an address nor a
        key. A `public` account may go without.
    """
    default = f'${self.prefix}_ADDRESS'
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
        raise ValueError(f'Set {default[1:]}, or configure an address or private_key')
      return address

  def verify_env_vars(self):
    """Fail before constructing clients when a private account has neither an address nor
    a key, or one it configures is not set, and when a public one configures a key."""
    self.resolved_address
    self.resolved_private_key


def required(field: str, value: str) -> str:
  """Resolve a configured credential: left out, another account's could take its place.

  Raises:
    ValueError: It is blank, or names a variable that is unset or blank.
  """
  resolved = resolve_env_var(value, require=True)
  if not resolved:
    raise ValueError(f'The configured Pacifica {field} is blank')
  return resolved
