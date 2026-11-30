"""Bit2Me's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.bit2me import Bit2Me

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.earn import Earn
  from tribulnation.sdk.wallet import Wallet
  from tribulnation.sdk.reporting import Report


def market(account: Bit2Me, id: str) -> 'TradingVenue':
  """Build Bit2Me's market surface."""
  try:
    from tribulnation.bit2me import Bit2MeMarket
  except ImportError as e:
    raise ImportError(
      'bit2me market is not installed. Please install it with `pip install tribulnation-bit2me`.'
    ) from e
  return Bit2MeMarket.new(
    account.resolved_api_key,
    account.resolved_api_secret,
    public=account.public,
    validate=account.validate,
    account_id=id,
  )


def earn(account: Bit2Me) -> 'Earn':
  """Build Bit2Me's earn surface."""
  try:
    from tribulnation.bit2me.earn import Earn as Bit2MeEarn
  except ImportError as e:
    raise ImportError(
      'bit2me sdk is not installed. Please install it with `pip install tribulnation-bit2me`.'
    ) from e
  return Bit2MeEarn.new(
    api_key=account.resolved_api_key,
    api_secret=account.resolved_api_secret,
    validate=account.validate,
  )


def wallet(account: Bit2Me) -> 'Wallet':
  """Build Bit2Me's wallet surface."""
  try:
    from tribulnation.bit2me import Wallet as Bit2MeWallet
  except ImportError as e:
    raise ImportError(
      'bit2me sdk is not installed. Please install it with `pip install tribulnation-bit2me`.'
    ) from e
  return Bit2MeWallet.new(
    account.resolved_api_key,
    account.resolved_api_secret,
    validate=account.validate,
  )


def report(account: Bit2Me, id: str) -> 'Report':
  """Build Bit2Me's report surface."""
  try:
    from tribulnation.bit2me.report import Report as Bit2MeReport
  except ImportError as e:
    raise ImportError(
      'bit2me sdk is not installed. Please install it with `pip install tribulnation-bit2me`.'
    ) from e
  return Bit2MeReport.new(
    account.resolved_api_key,
    account.resolved_api_secret,
    validate=account.validate,
  )
