"""Bitstamp's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.bitstamp import Bitstamp

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue


def market(account: Bitstamp, id: str) -> 'TradingVenue':
  """Build Bitstamp's spot and perpetual Market surface, with the API key's account on
  spot. A public account never uses a key, not even one that is set: it cannot trade."""
  try:
    from tribulnation.bitstamp import BitstampMarket
  except ImportError as e:
    raise ImportError(
      'bitstamp market is not installed. Please install it with `pip install tribulnation-bitstamp`.'
    ) from e
  return BitstampMarket.new(
    api_key=None if account.public else account.resolved_api_key,
    api_secret=None if account.public else account.resolved_api_secret,
    account_id=id,
  )
