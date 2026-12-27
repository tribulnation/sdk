"""Backpack's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.backpack import Backpack

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: Backpack, id: str) -> 'TradingVenue':
  """Build Backpack's spot and perpetual Market surface."""
  try:
    from tribulnation.backpack import BackpackMarket
  except ImportError as e:
    raise ImportError(
      'backpack market is not installed. Please install it with `pip install tribulnation-backpack`.'
    ) from e
  return BackpackMarket.new(
    account.resolved_api_secret,
    region=account.region,
    validate=account.validate,
    account_id=id,
  )


def report(account: Backpack, id: str) -> 'Report':
  """Build Backpack's snapshots of one account."""
  try:
    from tribulnation.backpack import Report as BackpackReport
  except ImportError as e:
    raise ImportError(
      'backpack sdk is not installed. Please install it with `pip install tribulnation-backpack`.'
    ) from e
  secret = account.resolved_api_secret
  if secret is None:
    raise ValueError(f'Account {id} is public: a report needs its api_secret.')
  return BackpackReport.new(
    secret,
    region=account.region,
    validate=account.validate,
    account_id=id,
  )
