"""Ondo Perps' SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.ondo_perps import OndoPerps

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue


def market(account: OndoPerps, id: str) -> 'TradingVenue':
  """Build Ondo Perps' perpetual and spot Market surface: market data, and the fees and
  leverage of an account with an API key."""
  try:
    from tribulnation.ondo_perps import OndoPerpsMarket
  except ImportError as e:
    raise ImportError(
      'ondo-perps market is not installed. Please install it with `pip install tribulnation-ondo-perps`.'
    ) from e
  return OndoPerpsMarket.new(
    api_key=account.resolved_api_key,
    api_secret=account.resolved_api_secret,
    public=account.public,
    sandbox=account.venue == 'ondo-perps-testnet',
    validate=account.validate,
    account_id=id,
  )
