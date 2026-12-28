"""The Backpack trading venue: spot and perpetuals, on one account."""

from dataclasses import dataclass
from functools import cached_property

from typing_extensions import Sequence
from typed_backpack.core import Region
from tribulnation.sdk.market import TradingVenue

from ..core import Shared
from .common import Public
from .exchanges import BackpackPerpExchange, BackpackSpotExchange


@dataclass(frozen=True, kw_only=True)
class BackpackMarket(Public, TradingVenue):
  """Backpack's spot markets and USDC-margined perpetuals, on one account."""

  @classmethod
  def new(
    cls,
    api_secret: str | None = None,
    *,
    region: Region = 'global',
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a venue for one account.

    Args:
      api_secret: The API secret, which the API key derives from; without it, market data
        only.
      region: Where the account was registered.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID; defaults to
        the venue ID.
    """
    return cls(
      shared=Shared.new(
        api_secret, region=region, validate=validate, account_id=account_id
      )
    )

  @cached_property
  def spot(self) -> BackpackSpotExchange:
    """The spot exchange."""
    return BackpackSpotExchange(shared=self.shared)

  @cached_property
  def perp(self) -> BackpackPerpExchange:
    """The perpetual exchange."""
    return BackpackPerpExchange(shared=self.shared)

  async def exchanges(self) -> Sequence[TradingVenue.ExchangeDescription]:
    """The spot and perpetual exchanges."""
    return [
      {'id': 'spot', 'type': 'spot', 'name': 'Spot'},
      {'id': 'perp', 'type': 'perp', 'name': 'Perpetuals'},
    ]

  async def exchange(
    self, exchange_id: str, /
  ) -> BackpackSpotExchange | BackpackPerpExchange:
    """An exchange by id: `spot` or `perp`.

    Raises:
      ValueError: The venue has no such exchange.
    """
    if exchange_id == 'spot':
      return self.spot
    elif exchange_id == 'perp':
      return self.perp
    else:
      raise ValueError(f'Unknown Backpack exchange: {exchange_id!r}')
