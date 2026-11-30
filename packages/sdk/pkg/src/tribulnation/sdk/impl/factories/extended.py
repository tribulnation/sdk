"""Extended's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.extended import Extended

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: Extended, id: str) -> 'TradingVenue':
  """Build Extended's perpetual Market surface on the API key's sub-account: reads and
  cancels with the key, orders with its Stark key and vault, or public market data."""
  try:
    from tribulnation.extended import ExtendedMarket
  except ImportError as e:
    raise ImportError(
      'extended market is not installed. Please install it with `pip install tribulnation-extended`.'
    ) from e
  api_key = account.resolved_api_key
  return ExtendedMarket.new(
    api_key,
    account.resolved_stark_private_key,
    account.resolved_stark_public_key,
    account.resolved_vault,
    network='mainnet' if account.venue == 'extended' else 'testnet',
    public=account.public and api_key is None,
    validate=account.validate,
    account_id=id,
  )


def report(account: Extended, id: str) -> 'Report':
  """Build Extended's snapshots and history of the API key's sub-account; a read-only
  key is enough."""
  try:
    from tribulnation.extended import Report as ExtendedReport
  except ImportError as e:
    raise ImportError(
      'extended sdk is not installed. Please install it with `pip install tribulnation-extended`.'
    ) from e
  api_key = account.resolved_api_key
  if api_key is None:
    raise ValueError(f'Account {id} has no API key.')
  return ExtendedReport.new(
    api_key,
    network='mainnet' if account.venue == 'extended' else 'testnet',
    validate=account.validate,
    account_id=id,
  )
