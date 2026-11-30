"""MEXC's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.mexc import Mexc

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.earn import Earn
  from tribulnation.sdk.wallet import Wallet
  from tribulnation.sdk.reporting import Report


def market(account: Mexc, id: str) -> 'TradingVenue':
  """Build MEXC's market surface."""
  try:
    from tribulnation.mexc import MexcMarket
  except ImportError as e:
    raise ImportError(
      'mexc market is not installed. Please install it with `pip install tribulnation-mexc`.'
    ) from e
  api_key, api_secret = account.resolved_api_key, account.resolved_api_secret
  if account.public and api_key is None and api_secret is None:
    return MexcMarket.public(validate=account.validate, account_id=id)
  return MexcMarket.new(
    api_key=api_key,
    api_secret=api_secret,
    validate=account.validate,
    account_id=id,
  )


def earn(account: Mexc) -> 'Earn':
  """Build MEXC's earn surface."""
  try:
    from tribulnation.mexc.earn import Earn as MexcEarn
  except ImportError as e:
    raise ImportError(
      'mexc sdk is not installed. Please install it with `pip install tribulnation-mexc`.'
    ) from e
  return MexcEarn()


def wallet(account: Mexc) -> 'Wallet':
  """Build MEXC's wallet surface."""
  try:
    from tribulnation.mexc import MEXC
  except ImportError as e:
    raise ImportError(
      'mexc sdk is not installed. Please install it with `pip install tribulnation-mexc`.'
    ) from e
  return MEXC.new(
    api_key=account.resolved_api_key,
    api_secret=account.resolved_api_secret,
    settings={'validate': account.validate},
  ).wallet


def report(account: Mexc, id: str) -> 'Report':
  """Build MEXC's report surface."""
  try:
    from tribulnation.mexc.reporting import Report as MexcReport
  except ImportError as e:
    raise ImportError(
      'mexc sdk is not installed. Please install it with `pip install tribulnation-mexc`.'
    ) from e
  return MexcReport.new(
    account.resolved_api_key,
    account.resolved_api_secret,
    settings={'validate': account.validate},
  )
