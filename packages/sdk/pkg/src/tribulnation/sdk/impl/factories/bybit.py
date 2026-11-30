"""Bybit's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.bybit import Bybit

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.earn import Earn
  from tribulnation.sdk.wallet import Wallet
  from tribulnation.sdk.reporting import Report


def market(account: Bybit, id: str) -> 'TradingVenue':
  """Build Bybit's market surface."""
  try:
    from tribulnation.bybit import BybitMarket
  except ImportError as e:
    raise ImportError(
      'bybit market is not installed. Please install it with `pip install tribulnation-bybit`.'
    ) from e
  api_key, api_secret = account.resolved_api_key, account.resolved_api_secret
  return BybitMarket.new(
    api_key,
    api_secret,
    public=account.public and api_key is None and api_secret is None,
    settings={'validate': account.validate},
    account_id=id,
  )


def earn(account: Bybit) -> 'Earn':
  """Build Bybit's earn surface."""
  try:
    from tribulnation.bybit import Earn as BybitEarn
  except ImportError as e:
    raise ImportError(
      'bybit sdk is not installed. Please install it with `pip install tribulnation-bybit`.'
    ) from e
  return BybitEarn.new(
    account.resolved_api_key,
    account.resolved_api_secret,
    settings={'validate': account.validate},
  )


def wallet(account: Bybit) -> 'Wallet':
  """Build Bybit's wallet surface."""
  try:
    from tribulnation.bybit import Wallet as BybitWallet
  except ImportError as e:
    raise ImportError(
      'bybit sdk is not installed. Please install it with `pip install tribulnation-bybit`.'
    ) from e
  return BybitWallet.new(
    account.resolved_api_key,
    account.resolved_api_secret,
    settings={'validate': account.validate},
  )


def report(account: Bybit, id: str) -> 'Report':
  """Build Bybit's report surface."""
  try:
    from tribulnation.bybit import Report as BybitReport
  except ImportError as e:
    raise ImportError(
      'bybit sdk is not installed. Please install it with `pip install tribulnation-bybit`.'
    ) from e
  return BybitReport.new(
    account.resolved_api_key,
    account.resolved_api_secret,
    settings={'validate': account.validate},
  )
