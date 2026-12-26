"""Pacifica's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.pacifica import Pacifica

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: Pacifica, id: str) -> 'TradingVenue':
  """Build Pacifica's spot and perpetual Market surface: an address reads the account, a private
  key also trades, and neither (public) serves market data only."""
  try:
    from tribulnation.pacifica import PacificaMarket
  except ImportError as e:
    raise ImportError(
      'pacifica market is not installed. Please install it with `pip install tribulnation-pacifica`.'
    ) from e
  return PacificaMarket.new(
    address=account.resolved_address,
    private_key=account.resolved_private_key,
    api_key=account.resolved_api_key,
    network='mainnet' if account.venue == 'pacifica' else 'testnet',
    validate=account.validate,
    account_id=id,
  )


def report(account: Pacifica, id: str) -> 'Report':
  """Build Pacifica's snapshots of one account; its address is enough (Pacifica's
  account reads are public)."""
  try:
    from tribulnation.pacifica import Report as PacificaReport
  except ImportError as e:
    raise ImportError(
      'pacifica sdk is not installed. Please install it with `pip install tribulnation-pacifica`.'
    ) from e
  account.verify_env_vars()
  address = account.resolved_address
  private_key = None if address else account.resolved_private_key
  if address is None and private_key is None:
    raise ValueError(f'Account {id} has no Pacifica address.')
  return PacificaReport.new(
    address=address,
    private_key=private_key,
    api_key=account.resolved_api_key,
    network='mainnet' if account.venue == 'pacifica' else 'testnet',
    validate=account.validate,
    account_id=id,
  )
