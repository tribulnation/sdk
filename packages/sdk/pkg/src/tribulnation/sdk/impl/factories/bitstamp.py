"""Bitstamp's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.bitstamp import Bitstamp

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue


def market(account: Bitstamp, id: str) -> 'TradingVenue':
  """Build Bitstamp's Market surface: public data of its spot and perpetual markets."""
  try:
    from tribulnation.bitstamp import BitstampMarket
  except ImportError as e:
    raise ImportError(
      'bitstamp market is not installed. Please install it with `pip install tribulnation-bitstamp`.'
    ) from e
  return BitstampMarket.new(account_id=id)
