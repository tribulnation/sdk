"""OKX's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.okx import Okx

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: Okx, id: str) -> 'TradingVenue':
  """Build OKX's Market surface: account reads and trading with an API key, market data
  only for a `public` account."""
  try:
    from tribulnation.okx import OkxMarket
  except ImportError as e:
    raise ImportError(
      'okx market is not installed. Please install it with `pip install tribulnation-okx`.'
    ) from e
  return OkxMarket.new(
    account.resolved_api_key,
    account.resolved_api_secret,
    account.resolved_passphrase,
    public=account.public,
    site=account.site,
    demo=account.venue == 'okx_testnet',
    validate=account.validate,
    account_id=id,
  )


def report(account: Okx, id: str) -> 'Report':
  """Build OKX's Report surface, which needs an API key."""
  if account.public:
    raise ValueError(f'Account {id} is public, and an OKX report needs an API key')
  try:
    from tribulnation.okx import Report as OkxReport
  except ImportError as e:
    raise ImportError(
      'okx sdk is not installed. Please install it with `pip install tribulnation-okx`.'
    ) from e
  return OkxReport.new(
    account.resolved_api_key,
    account.resolved_api_secret,
    account.resolved_passphrase,
    site=account.site,
    demo=account.venue == 'okx_testnet',
    validate=account.validate,
  )
