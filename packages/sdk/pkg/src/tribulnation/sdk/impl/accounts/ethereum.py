"""EVM wallet (`tribulnation-ethereum`) account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import BaseAccount, resolve_env_var


@dataclass(frozen=True)
class Evm(BaseAccount):
  Venue = Literal[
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
