"""The edgeX trading venue: one perpetual exchange, on one account."""

from dataclasses import dataclass
from functools import cached_property

from typing_extensions import Sequence
from tribulnation.sdk.market import TradingVenue

from ..core import Shared
from .common import Public
from .exchanges import EdgexPerpExchange


@dataclass(frozen=True, kw_only=True)
class EdgexMarket(Public, TradingVenue):
  """edgeX's perpetuals, on the account an API key belongs to.

  Market ids are contract names (`BTCUSDC`); the collateral, fee and funding asset is
  `USDC`.
  """

  @classmethod
  def new(
    cls,
    *,
    trading_account_id: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    passphrase: str | None = None,
    signer_private_key: str | None = None,
    public: bool = False,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a venue for one account. With `public`, market data only. Unset
    credentials fall back to `EDGEX_*`, the signer key only when `api_key` does too.

    Args:
      trading_account_id: The edgeX account the API key belongs to
        (`EDGEX_ACCOUNT_ID`).
      api_key: The API key.
      api_secret: Its secret.
      passphrase: Its passphrase.
      signer_private_key: The key that signs orders. With an `api_key` and without this,
        the venue places no orders.
      public: Skip credentials.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.
    """
    return cls(
      shared=Shared.new(
        trading_account_id=trading_account_id,
        api_key=api_key,
        api_secret=api_secret,
        passphrase=passphrase,
        signer_private_key=signer_private_key,
        public=public,
        validate=validate,
        account_id=account_id,
      )
    )

  @cached_property
  def perp(self) -> EdgexPerpExchange:
    """The perpetual exchange."""
    return EdgexPerpExchange(shared=self.shared)

  async def exchanges(self) -> Sequence[TradingVenue.ExchangeDescription]:
    """The perpetual exchange."""
    return [{'id': 'perp', 'type': 'perp', 'name': 'Perpetuals'}]

  async def exchange(self, exchange_id: str, /) -> EdgexPerpExchange:
    """An exchange by id: only `perp`."""
    return await self.perp_exchange(exchange_id)

  async def perp_exchange(self, exchange_id: str, /) -> EdgexPerpExchange:
    """The perpetual exchange."""
    if exchange_id != 'perp':
      raise ValueError(f'Unknown edgeX exchange: {exchange_id!r}')
    return self.perp
