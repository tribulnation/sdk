"""The Variational trading venue: one exchange, on one account."""

from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property

from typed_variational import Environment
from tribulnation.sdk.market import TradingVenue

from ..core import Shared
from .common import Public
from .exchanges import VariationalPerpExchange


@dataclass(frozen=True, kw_only=True)
class VariationalMarket(Public, TradingVenue):
  """Variational's perpetuals and swaps, on the account an API key belongs to."""

  @classmethod
  def new(
    cls,
    private_key: str | None = None,
    *,
    environment: Environment = 'mainnet',
    public: bool = False,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a venue for one account. Without a key (`public`), it lists the markets and
    serves their quotes, volume and funding.

    Args:
      private_key: Private half of an API key. Read from `VARIATIONAL_PRIVATE_KEY` when
        omitted, or `VARIATIONAL_TESTNET_PRIVATE_KEY` on testnet.
      environment: Environment to talk to. Each has its own API keys.
      public: Use no API key.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID; defaults
        to the venue ID.
    """
    return cls(
      shared=Shared.new(
        private_key,
        environment=environment,
        public=public,
        validate=validate,
        account_id=account_id,
      )
    )

  @cached_property
  def perp(self) -> VariationalPerpExchange:
    """The one exchange."""
    return VariationalPerpExchange(shared=self.shared)

  async def exchanges(self) -> Sequence[TradingVenue.ExchangeDescription]:
    """The one exchange."""
    return [{'id': 'perp', 'type': 'perp', 'name': 'Perpetuals & Swaps'}]

  async def exchange(self, exchange_id: str, /) -> VariationalPerpExchange:
    """An exchange by id: only `perp`."""
    return await self.perp_exchange(exchange_id)

  async def perp_exchange(self, exchange_id: str, /) -> VariationalPerpExchange:
    """An exchange by id: only `perp`.

    Raises:
      ValueError: It is another id.
    """
    if exchange_id != 'perp':
      raise ValueError(f'Unknown Variational exchange: {exchange_id!r}')
    return self.perp
