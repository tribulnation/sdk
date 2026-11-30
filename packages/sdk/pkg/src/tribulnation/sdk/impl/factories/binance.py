"""Binance's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.binance import Binance

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.earn import Earn
  from tribulnation.sdk.wallet import Wallet
  from tribulnation.sdk.reporting import Report


def market(account: Binance, id: str) -> 'TradingVenue':
  """Build Binance's market surface."""
  try:
    from tribulnation.binance import BinanceMarket
  except ImportError as e:
    raise ImportError(
      'binance market is not installed. Please install it with `pip install tribulnation-binance`.'
    ) from e
  api_key, secret_key = account.resolved_api_key, account.resolved_secret_key
  return BinanceMarket.new(
    api_key=api_key,
    secret_key=secret_key,
    public=account.public and api_key is None and secret_key is None,
    validate=account.validate,
    account_id=id,
    **account.resolved_urls,
  )


def earn(account: Binance) -> 'Earn':
  """Build Binance's earn surface."""
  try:
    from tribulnation.binance import Binance as BinanceClient
  except ImportError as e:
    raise ImportError(
      'binance sdk is not installed. Please install it with `pip install tribulnation-binance`.'
    ) from e
  return BinanceClient.new(
    api_key=account.resolved_api_key,
    secret_key=account.resolved_secret_key,
    validate=account.validate,
  ).earn


def wallet(account: Binance) -> 'Wallet':
  """Build Binance's wallet surface."""
  try:
    from tribulnation.binance import Binance as BinanceClient
  except ImportError as e:
    raise ImportError(
      'binance sdk is not installed. Please install it with `pip install tribulnation-binance`.'
    ) from e
  return BinanceClient.new(
    api_key=account.resolved_api_key,
    secret_key=account.resolved_secret_key,
    validate=account.validate,
  ).wallet


def report(account: Binance, id: str) -> 'Report':
  """Build Binance's report surface."""
  try:
    from tribulnation.binance import Reporting as BinanceReport
  except ImportError as e:
    raise ImportError(
      'binance sdk is not installed. Please install it with `pip install tribulnation-binance`.'
    ) from e
  return BinanceReport.new(
    account.resolved_api_key,
    account.resolved_secret_key,
    validate=account.validate,
  )
