"""The gTrade trading venue: one perpetual exchange, for one trader."""

from dataclasses import dataclass
from decimal import Decimal
from functools import cached_property

from typing_extensions import Sequence
from tribulnation.sdk.market import TradingVenue

from ..core import EXCHANGE_ID, MAX_FEE_PER_GAS, Shared
from .common import Public
from .exchanges import GTradePerpExchange


@dataclass(frozen=True, kw_only=True)
class GTradeMarket(Public, TradingVenue):
  """gTrade's USDC-margined perpetuals on Arbitrum, for one trader."""

  @classmethod
  def new(
    cls,
    *,
    address: str | None = None,
    agent_private_key: str | None = None,
    api_key: str | None = None,
    rpc_url: str | None = None,
    max_fee_per_gas: int = MAX_FEE_PER_GAS,
    max_order_usd: Decimal | None = None,
    max_leverage: Decimal | None = None,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a venue for one trader.

    Nothing: market data. The address alone adds the trader's public history. An API
    key adds the other account reads; an agent key reads too, and trades.

    Args:
      address: The trader's address.
      agent_private_key: The key of an agent the trader delegated to; its wallet pays
        the gas.
      api_key: A read-only API key.
      rpc_url: URL of an Arbitrum node, which orders are read and sent through. By
        default, Arbitrum's public one.
      max_fee_per_gas: The cap on the gas price a transaction pays, in wei.
      max_order_usd: The largest order that may open a position, in USD.
      max_leverage: The highest leverage an order may open at.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.
    """
    return cls(
      shared=Shared.new(
        address=address,
        agent_private_key=agent_private_key,
        api_key=api_key,
        rpc_url=rpc_url,
        max_fee_per_gas=max_fee_per_gas,
        max_order_usd=max_order_usd,
        max_leverage=max_leverage,
        validate=validate,
        account_id=account_id,
      )
    )

  @cached_property
  def perp(self) -> GTradePerpExchange:
    """The perpetual exchange."""
    return GTradePerpExchange(shared=self.shared)

  async def exchanges(self) -> Sequence[TradingVenue.ExchangeDescription]:
    """The perpetual exchange."""
    return [{'id': EXCHANGE_ID, 'type': 'perp', 'name': 'USDC on Arbitrum'}]

  async def exchange(self, exchange_id: str, /) -> GTradePerpExchange:
    """An exchange by id: only `arbitrum-usdc`."""
    return await self.perp_exchange(exchange_id)

  async def perp_exchange(self, exchange_id: str, /) -> GTradePerpExchange:
    """The perpetual exchange."""
    if exchange_id != EXCHANGE_ID:
      raise ValueError(f'Unknown gTrade exchange: {exchange_id!r}')
    return self.perp
