"""The base of Bitstamp's venue, exchange and market objects, and the rules of a spot
market."""

from dataclasses import dataclass
from decimal import Decimal

from typing_extensions import AsyncContextManager, Iterable, Literal
from typed_bitstamp.market.markets import MarketInfo
from tribulnation.sdk import SDK, AuthError
from tribulnation.sdk.market import SpotRules

from ..core import Shared


def spot_rules(row: MarketInfo) -> SpotRules:
  """The steps, minimum order value and assets of a spot market.

  Bitstamp does not document the currency of its fees. On a real account they were
  charged in the counter currency, on buys and sales; every market seen was quoted in
  USD. The market list has no rates, so `fees` is `None`.
  """
  return SpotRules(
    base=row['base_currency'],
    quote=row['counter_currency'],
    fee_asset=row['counter_currency'],
    tick_size=row.get('tick_size') or Decimal(1).scaleb(-row['counter_decimals']),
    step_size=Decimal(1).scaleb(-row['base_decimals']),
    min_value=row['minimum_order_value'],
    api=row['trading'] == 'Enabled' and row['matching'] == 'Enabled',
    details=row,
  )


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> Literal['bitstamp']:
    """Always `'bitstamp'`."""
    return 'bitstamp'

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.venue_id

  @property
  def private(self) -> Shared:
    """The shared owner, for account data and orders.

    Raises:
      AuthError: The client is public.
    """
    if self.shared.client.client.credentials is None:
      raise AuthError(
        'Bitstamp account data and orders need an API key: configure `api_key` and '
        '`api_secret`'
      )
    return self.shared

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared
