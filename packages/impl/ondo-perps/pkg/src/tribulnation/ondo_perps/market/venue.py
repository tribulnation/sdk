"""The Ondo Perps trading venue."""

from dataclasses import dataclass
from functools import cached_property

from typing_extensions import Sequence
from typed_ondo_perps import OndoPerps
from tribulnation.sdk.market import TradingVenue

from ..core import Shared
from .common import Public
from .exchanges import OndoPerpExchange


@dataclass(frozen=True, kw_only=True)
class OndoPerpsMarket(Public, TradingVenue):
  """Ondo Perps' perpetuals, settled in USDC."""

  @classmethod
  def new(
    cls,
    *,
    api_key: str | None = None,
    api_secret: str | None = None,
    public: bool = False,
    sandbox: bool = False,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a venue for one account.

    Args:
      api_key: Id of the API key; the client reads both from the environment if left out.
      api_secret: Secret of the API key.
      public: Use no credentials: market data only.
      sandbox: Use the sandbox, which has its own accounts and API keys.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.

    Raises:
      AuthError: No credentials were found, and `public` is false.
    """
    client = OndoPerps.new(
      api_key=api_key,
      api_secret=api_secret,
      public=public,
      sandbox=sandbox,
      validate=validate,
    )
    return cls(shared=Shared(client=client, sandbox=sandbox, account_id=account_id))

  @cached_property
  def perp(self) -> OndoPerpExchange:
    """The perpetual exchange."""
    return OndoPerpExchange(shared=self.shared)

  async def exchanges(self) -> Sequence[TradingVenue.ExchangeDescription]:
    """The perpetual exchange."""
    return [{'id': 'perp', 'type': 'perp', 'name': 'Perpetuals'}]

  async def exchange(self, exchange_id: str, /) -> OndoPerpExchange:
    """The exchange by its id, `perp`.

    Raises:
      ValueError: The venue has no such exchange.
    """
    if exchange_id == 'perp':
      return self.perp
    else:
      raise ValueError(f'Unknown Ondo Perps exchange: {exchange_id!r}')
