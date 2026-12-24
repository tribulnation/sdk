"""The BingX trading venue: `spot` and `perp` on live, `perp` on demo."""

from dataclasses import dataclass

from tribulnation.sdk.market import TradingVenue

from ..core import Shared
from .common import Public
from .exchanges import BingXPerpExchange, BingXSpotExchange


@dataclass(frozen=True, kw_only=True)
class BingXMarket(Public, TradingVenue):
  """BingX's spot markets and USDT-M perpetuals. Demo trading has perpetuals only.

  Market IDs are BingX's symbols (`BTC-USDT`).
  """

  @classmethod
  def new(
    cls,
    *,
    api_key: str | None = None,
    api_secret: str | None = None,
    public: bool = False,
    demo: bool = False,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a venue from explicit credentials; none are read from the environment.

    Args:
      api_key: API key. Required unless `public`.
      api_secret: The key's secret. Required unless `public`.
      public: Serve market data only, without credentials.
      demo: Use demo trading.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.

    Raises:
      ValueError: `public` is false, and the key or the secret is missing or blank.
    """
    return cls(
      shared=Shared.new(
        api_key=api_key,
        api_secret=api_secret,
        public=public,
        demo=demo,
        validate=validate,
        account_id=account_id,
      )
    )

  async def exchanges(self) -> list[TradingVenue.ExchangeDescription]:
    """The perpetuals, and spot except on demo."""
    perp: TradingVenue.ExchangeDescription = {
      'id': 'perp',
      'type': 'perp',
      'name': 'Perpetuals',
    }
    if self.shared.demo:
      return [perp]
    else:
      return [{'id': 'spot', 'type': 'spot', 'name': 'Spot'}, perp]

  async def exchange(
    self, exchange_id: str, /
  ) -> BingXSpotExchange | BingXPerpExchange:
    """An exchange by ID. `perp.USDT` and `perp.USDC` name the pool of one coin, as
    `collateral_id()` does; demo trading has neither them nor `spot`.

    Raises:
      ValueError: The venue has no such exchange.
    """
    if exchange_id == 'perp':
      return BingXPerpExchange(shared=self.shared)
    elif exchange_id == 'spot' and not self.shared.demo:
      return BingXSpotExchange(shared=self.shared)
    elif exchange_id == 'perp.USDT' and not self.shared.demo:
      return BingXPerpExchange(shared=self.shared, coin='USDT')
    elif exchange_id == 'perp.USDC' and not self.shared.demo:
      return BingXPerpExchange(shared=self.shared, coin='USDC')
    else:
      raise ValueError(f'Unknown {self.venue_id} exchange: {exchange_id!r}')
