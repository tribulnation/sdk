"""BingX's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.bingx import Bingx

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue


def market(account: Bingx, id: str) -> 'TradingVenue':
  """Build BingX's Market surface: account reads and trading with an API key, market data
  only for a `public` account."""
  try:
    from tribulnation.bingx import BingXMarket
  except ImportError as e:
    raise ImportError(
      'bingx market is not installed. Please install it with `pip install tribulnation-bingx`.'
    ) from e
  return BingXMarket.new(
    api_key=account.resolved_api_key,
    api_secret=account.resolved_api_secret,
    public=account.public,
    demo=account.venue == 'bingx_testnet',
    validate=account.validate,
    account_id=id,
  )
