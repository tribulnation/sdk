"""edgeX's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.edgex import Edgex

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: Edgex, id: str) -> 'TradingVenue':
  """Build edgeX's perpetual Market surface on the API key's account, or public market
  data."""
  try:
    from tribulnation.edgex import EdgexMarket
  except ImportError as e:
    raise ImportError(
      'edgex market is not installed. Please install it with `pip install tribulnation-edgex`.'
    ) from e
  return EdgexMarket.new(
    trading_account_id=account.resolved_trading_account_id,
    api_key=account.resolved_api_key,
    api_secret=account.resolved_api_secret,
    passphrase=account.resolved_passphrase,
    signer_private_key=account.resolved_signer_private_key,
    public=account.public,
    validate=account.validate,
    account_id=id,
  )


def report(account: Edgex, id: str) -> 'Report':
  """Build edgeX's snapshots of the API key's account.

  Raises:
    ValueError: The account is public.
  """
  try:
    from tribulnation.edgex import Report as EdgexReport
  except ImportError as e:
    raise ImportError(
      'edgex sdk is not installed. Please install it with `pip install tribulnation-edgex`.'
    ) from e
  if account.public:
    raise ValueError(f'Account {id} is public: an edgeX report needs an API key.')
  return EdgexReport.new(
    trading_account_id=account.resolved_trading_account_id,
    api_key=account.resolved_api_key,
    api_secret=account.resolved_api_secret,
    passphrase=account.resolved_passphrase,
    validate=account.validate,
    account_id=id,
  )
