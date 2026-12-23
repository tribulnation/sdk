"""The BingX trading venue: one `spot` exchange on live, none on demo."""

from dataclasses import dataclass

from tribulnation.sdk.market import TradingVenue

from ..core import Shared
from .common import Public
from .exchanges import BingXSpotExchange


@dataclass(frozen=True, kw_only=True)
class BingXMarket(Public, TradingVenue):
  """BingX's spot markets. Demo trading has none.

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
    """The spot exchange; none on demo."""
    if self.shared.demo:
      return []
    else:
      return [{'id': 'spot', 'type': 'spot', 'name': 'Spot'}]

  async def exchange(self, exchange_id: str, /) -> BingXSpotExchange:
    """An exchange by ID.

    Raises:
      ValueError: The ID is not `spot`, or the venue is demo trading, which has no spot.
    """
    if exchange_id != 'spot':
      raise ValueError(f'Unknown BingX exchange: {exchange_id!r}')
    elif self.shared.demo:
      raise ValueError('BingX demo trading has no spot')
    else:
      return BingXSpotExchange(shared=self.shared)
