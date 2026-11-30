"""Kraken's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.kraken import Kraken

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.earn import Earn
  from tribulnation.sdk.wallet import Wallet
  from tribulnation.sdk.reporting import Report


def market(account: Kraken, id: str) -> 'TradingVenue':
  """Build Kraken's Spot and perpetual Market surface: Spot with the Spot keys, the
  perpetuals with the Futures keys (public data without them)."""
  try:
    from tribulnation.kraken import KrakenMarket
  except ImportError as e:
    raise ImportError(
      'kraken market is not installed. Please install it with `pip install tribulnation-kraken`.'
    ) from e
  api_key, private_key = account.resolved_api_key, account.resolved_private_key
  return KrakenMarket.new(
    api_key,
    private_key,
    futures_api_key=account.resolved_futures_api_key,
    futures_private_key=account.resolved_futures_private_key,
    venue=account.venue,
    margin_schedule=account.margin_schedule,
    public=account.public or api_key is None or private_key is None,
    validate=account.validate,
    account_id=id,
  )


def earn(account: Kraken) -> 'Earn':
  """Build Kraken's earn surface."""
  try:
    from tribulnation.kraken import Earn as KrakenEarn
  except ImportError as e:
    raise ImportError(
      'kraken sdk is not installed. Please install it with `pip install tribulnation-kraken`.'
    ) from e
  return KrakenEarn.new(
    account.resolved_api_key,
    account.resolved_private_key,
    public=account.public,
    validate=account.validate,
  )


def wallet(account: Kraken) -> 'Wallet':
  """Build Kraken's wallet surface."""
  try:
    from tribulnation.kraken import Wallet as KrakenWallet
  except ImportError as e:
    raise ImportError(
      'kraken sdk is not installed. Please install it with `pip install tribulnation-kraken`.'
    ) from e
  return KrakenWallet.new(
    account.resolved_api_key,
    account.resolved_private_key,
    public=account.public,
    validate=account.validate,
  )


def report(account: Kraken, id: str) -> 'Report':
  """Build Kraken's report surface."""
  try:
    from tribulnation.kraken import Report as KrakenReport
  except ImportError as e:
    raise ImportError(
      'kraken sdk is not installed. Please install it with `pip install tribulnation-kraken`.'
    ) from e
  return KrakenReport.new(
    account.resolved_api_key,
    account.resolved_private_key,
    validate=account.validate,
  )
