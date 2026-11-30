"""Hyperliquid's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.hyperliquid import Hyperliquid

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report
  from tribulnation.sdk.impl.report import Config


def market(account: Hyperliquid, id: str) -> 'TradingVenue':
  """Build Hyperliquid's market surface."""
  try:
    from tribulnation.hyperliquid import HyperliquidMarket
  except ImportError as e:
    raise ImportError(
      'hyperliquid market is not installed. Please install it with `pip install tribulnation-hyperliquid`.'
    ) from e
  return HyperliquidMarket.http(
    account.resolved_address,
    wallet=account.resolved_private_key,
    mainnet=account.venue == 'hyperliquid',
    account_id=id,
    **account.resolved_urls,
  )


def report(account: Hyperliquid, id: str, *, config: 'Config') -> 'Report':
  """Build Hyperliquid's report surface."""
  try:
    from tribulnation.hyperliquid import Report as HyperliquidReport
  except ImportError as e:
    raise ImportError(
      'hyperliquid sdk is not installed. Please install it with `pip install tribulnation-hyperliquid`.'
    ) from e
  if (address := account.resolved_address) is None:
    raise ValueError(f'Account {id} does not have a resolved address.')
  return HyperliquidReport.new(
    address,
    config={
      **(config.get('hyperliquid') or {}),
      'mainnet': account.venue == 'hyperliquid',
    },
  )
