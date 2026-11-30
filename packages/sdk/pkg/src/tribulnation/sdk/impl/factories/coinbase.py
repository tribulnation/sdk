"""Coinbase's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.coinbase import Coinbase

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.earn import Earn
  from tribulnation.sdk.reporting import Report


def market(account: Coinbase, id: str) -> 'TradingVenue':
  """Build Coinbase's market surface."""
  try:
    from tribulnation.coinbase import CoinbaseMarket
  except ImportError as e:
    raise ImportError(
      'coinbase market is not installed. Please install it with `pip install tribulnation-coinbase`.'
    ) from e
  key_name, private_key = account.resolved_key_name, account.resolved_private_key
  return CoinbaseMarket.new(
    key_name,
    private_key,
    public=account.public and key_name is None and private_key is None,
    account_id=id,
  )


def earn(account: Coinbase) -> 'Earn':
  """Build Coinbase's earn surface."""
  try:
    from tribulnation.coinbase import Earn as CoinbaseEarn
  except ImportError as e:
    raise ImportError(
      'coinbase sdk is not installed. Please install it with `pip install tribulnation-coinbase`.'
    ) from e
  return CoinbaseEarn.new(account.resolved_key_name, account.resolved_private_key)


def report(account: Coinbase, id: str) -> 'Report':
  """Build Coinbase's report surface."""
  try:
    from tribulnation.coinbase import Report as CoinbaseReport
  except ImportError as e:
    raise ImportError(
      'coinbase sdk is not installed. Please install it with `pip install tribulnation-coinbase`.'
    ) from e
  return CoinbaseReport.new(account.resolved_key_name, account.resolved_private_key)
