"""GRVT's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.grvt import Grvt

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: Grvt, id: str) -> 'TradingVenue':
  """Build GRVT's perpetual Market surface: an API key reads the account, its
  private key also places orders, and neither (public) serves market data only."""
  try:
    from tribulnation.grvt import GrvtMarket
  except ImportError as e:
    raise ImportError(
      'grvt market is not installed. Please install it with `pip install tribulnation-grvt`.'
    ) from e
  api_key = account.resolved_api_key
  return GrvtMarket.new(
    env='prod' if account.venue == 'grvt' else 'testnet',
    api_key=api_key,
    private_key=account.resolved_private_key if api_key else None,
    trading_account_id=account.resolved_trading_account_id if api_key else None,
    validate=account.validate,
    account_id=id,
  )


def report(account: Grvt, id: str) -> 'Report':
  """Build GRVT's snapshots of the funding wallet and every trading sub-account the
  API key can read; a read-only key is enough."""
  try:
    from tribulnation.grvt import Report as GrvtReport
  except ImportError as e:
    raise ImportError(
      'grvt sdk is not installed. Please install it with `pip install tribulnation-grvt`.'
    ) from e
  api_key = account.resolved_api_key
  if api_key is None:
    raise ValueError(f'Account {id} has no GRVT API key.')
  return GrvtReport.new(
    api_key=api_key,
    env='prod' if account.venue == 'grvt' else 'testnet',
    trading_account_id=account.resolved_trading_account_id,
    validate=account.validate,
  )
