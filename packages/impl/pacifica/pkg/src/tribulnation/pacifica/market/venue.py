"""The Pacifica trading venue: spot and perpetuals, on one account."""

from dataclasses import dataclass
from functools import cached_property

from typing_extensions import Sequence
from typed_pacifica.core import Network
from tribulnation.sdk.market import TradingVenue

from ..core import Shared
from .common import Public
from .exchanges import PacificaPerpExchange, PacificaSpotExchange


@dataclass(frozen=True, kw_only=True)
class PacificaMarket(Public, TradingVenue):
  """Pacifica's spot markets and USDC-margined perpetuals, on one account."""

  @classmethod
  def new(
    cls,
    *,
    address: str | None = None,
    private_key: str | None = None,
    api_key: str | None = None,
    network: Network = 'mainnet',
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a venue for one account.

    An address alone serves every account read, since Pacifica's are public; a private
    key also trades. Neither: market data only.

    Args:
      address: The account's address, Solana or EVM. Defaults to the private key's own,
        so it is required with an agent key.
      private_key: The account's own key, or an agent key bound to it.
      api_key: Raises the rate limits; gives no access.
      network: `mainnet` or `testnet`.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.
    """
    return cls(
      shared=Shared.new(
        address=address,
        private_key=private_key,
        api_key=api_key,
        network=network,
        validate=validate,
        account_id=account_id,
      )
    )

  @cached_property
  def spot(self) -> PacificaSpotExchange:
    """The spot exchange."""
    return PacificaSpotExchange(shared=self.shared)

  @cached_property
  def perp(self) -> PacificaPerpExchange:
    """The perpetual exchange."""
    return PacificaPerpExchange(shared=self.shared)

  async def exchanges(self) -> Sequence[TradingVenue.ExchangeDescription]:
    """The spot and perpetual exchanges."""
    return [
      {'id': 'spot', 'type': 'spot', 'name': 'Spot'},
      {'id': 'perp', 'type': 'perp', 'name': 'Perpetuals'},
    ]

  async def exchange(
    self, exchange_id: str, /
  ) -> PacificaSpotExchange | PacificaPerpExchange:
    """An exchange by id: `spot` or `perp`.

    Raises:
      ValueError: The venue has no such exchange.
    """
    if exchange_id == 'spot':
      return self.spot
    elif exchange_id == 'perp':
      return self.perp
    else:
      raise ValueError(f'Unknown Pacifica exchange: {exchange_id!r}')
