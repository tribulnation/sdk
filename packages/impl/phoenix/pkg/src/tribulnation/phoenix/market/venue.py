"""The Phoenix trading venue: one exchange of perpetuals, for one wallet."""

from dataclasses import dataclass
from decimal import Decimal
from functools import cached_property

from typing_extensions import Sequence
from tribulnation.sdk.market import TradingVenue

from ..core import Shared
from ..sender import PRIORITY_FEE
from .common import Public
from .exchanges import PhoenixPerpExchange


@dataclass(frozen=True, kw_only=True)
class PhoenixMarket(Public, TradingVenue):
  """Phoenix's perpetuals on Solana, margined in USDC."""

  @classmethod
  def new(
    cls,
    *,
    address: str | None = None,
    private_key: str | None = None,
    rpc_url: str | None = None,
    priority_fee: Decimal = PRIORITY_FEE,
    account_id: str | None = None,
  ):
    """Build a venue for one wallet; the environment is never read.

    An address alone serves every account read, since Phoenix's are public. Neither an
    address nor a key: market data only.

    Args:
      address: The wallet that owns the account. The key's own by default, so it is
        required with a position authority's key.
      private_key: The key that signs orders: a position authority's, which can trade and
        not withdraw (turn off its swaps, or it can take the collateral), or the wallet's
        own.
      rpc_url: URL of the Solana node that orders are sent through. Required with a key.
      priority_fee: SOL that each transaction pays to land sooner, unless its settings say
        otherwise.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.

    Raises:
      ValueError: There is a key and no node.
    """
    return cls(
      shared=Shared.new(
        address=address,
        private_key=private_key,
        rpc_url=rpc_url,
        priority_fee=priority_fee,
        account_id=account_id,
      )
    )

  @cached_property
  def perp(self) -> PhoenixPerpExchange:
    """The perpetual exchange."""
    return PhoenixPerpExchange(shared=self.shared)

  async def exchanges(self) -> Sequence[TradingVenue.ExchangeDescription]:
    """The one exchange."""
    return [{'id': 'perp', 'type': 'perp', 'name': 'Perpetuals'}]

  async def exchange(self, exchange_id: str, /) -> PhoenixPerpExchange:
    """The exchange `perp`.

    Raises:
      ValueError: The venue has no such exchange.
    """
    if exchange_id != 'perp':
      raise ValueError(f'Unknown Phoenix exchange: {exchange_id!r}')
    return self.perp
