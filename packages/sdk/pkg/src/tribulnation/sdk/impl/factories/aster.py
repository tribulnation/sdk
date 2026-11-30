"""Aster's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.aster import Aster

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: Aster, id: str) -> 'TradingVenue':
  """Build Aster's market surface."""
  try:
    from tribulnation.aster import AsterMarket
  except ImportError as e:
    raise ImportError(
      'aster market is not installed. Please install it with `pip install tribulnation-aster`.'
    ) from e
  user, signer = account.resolved_user, account.resolved_signer
  return AsterMarket.new(
    user=user,
    signer=signer,
    public=account.public and user is None and signer is None,
    mainnet=account.venue == 'aster',
    validate=account.validate,
    account_id=id,
    **account.resolved_urls,
  )


def report(account: Aster, id: str) -> 'Report':
  """Build Aster's snapshots, signed by the account's trading agent."""
  try:
    from tribulnation.aster import Report as AsterReport
  except ImportError as e:
    raise ImportError(
      'aster sdk is not installed. Please install it with `pip install tribulnation-aster`.'
    ) from e
  return AsterReport.new(
    user=account.resolved_user,
    signer=account.resolved_signer,
    mainnet=account.venue == 'aster',
    validate=account.validate,
  )
