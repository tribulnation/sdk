"""The GMX trading venue: one perpetual exchange on one chain."""

from dataclasses import dataclass
from decimal import Decimal
from functools import cached_property

from typing_extensions import Sequence
from tribulnation.sdk.market import TradingVenue

from ..core import MAX_ORDER_FEE, Shared
from ..network import VenueId
from .common import Public
from .exchanges import GMXPerpExchange


@dataclass(frozen=True, kw_only=True)
class GMXMarket(Public, TradingVenue):
  """GMX's USDC-margined perpetuals on Arbitrum, or on its testnet."""

  @classmethod
  def new(
    cls,
    *,
    venue: VenueId = 'gmx',
    private_key: str | None = None,
    address: str | None = None,
    rpc_url: str | None = None,
    max_order_fee: Decimal = MAX_ORDER_FEE,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a venue for one wallet: its address reads the account, its key also trades.
    Market data needs neither.

    Args:
      venue: `gmx` for Arbitrum, `gmx_testnet` for its testnet.
      private_key: The wallet's own key.
      address: The wallet's address; not needed with its key.
      rpc_url: URL of a node of the chain; its public one by default.
      max_order_fee: The most USDC an order may pay to be sent and executed.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.

    Raises:
      ValueError: `address` is not that of `private_key`.
    """
    return cls(
      shared=Shared.new(
        venue=venue,
        private_key=private_key,
        address=address,
        rpc_url=rpc_url,
        max_order_fee=max_order_fee,
        validate=validate,
        account_id=account_id,
      )
    )

  @cached_property
  def perp(self) -> GMXPerpExchange:
    """The perpetual exchange."""
    return GMXPerpExchange(shared=self.shared)

  async def exchanges(self) -> Sequence[TradingVenue.ExchangeDescription]:
    """The perpetual exchange."""
    network = self.shared.network
    return [{'id': network.exchange_id, 'type': 'perp', 'name': network.name}]

  async def exchange(self, exchange_id: str, /) -> GMXPerpExchange:
    """An exchange by id: only the perpetual one."""
    return await self.perp_exchange(exchange_id)

  async def perp_exchange(self, exchange_id: str, /) -> GMXPerpExchange:
    """The perpetual exchange.

    Raises:
      ValueError: The ID is another one.
    """
    if exchange_id != self.shared.network.exchange_id:
      raise ValueError(f'Unknown GMX exchange: {exchange_id!r}')
    return self.perp
