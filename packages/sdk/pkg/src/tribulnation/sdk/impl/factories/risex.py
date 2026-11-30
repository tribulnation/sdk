"""RISEx's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.risex import Risex

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: Risex, id: str) -> 'TradingVenue':
  """Build RISEx's perpetual Market surface on one account: an address reads it, a
  registered signer key also trades, and neither (public) serves market data only."""
  try:
    from tribulnation.risex import RisexMarket
  except ImportError as e:
    raise ImportError(
      'risex market is not installed. Please install it with `pip install tribulnation-risex`.'
    ) from e
  return RisexMarket.new(
    network='mainnet' if account.venue == 'risex' else 'testnet',
    account_key=account.resolved_account_key,
    signer_key=account.resolved_signer_key,
    address=account.resolved_address,
    validate=account.validate,
    account_id=id,
  )


def report(account: Risex, id: str) -> 'Report':
  """Build RISEx's snapshots of one account; its address is enough (RISEx's account
  reads are public)."""
  try:
    from tribulnation.risex import Report as RisexReport
  except ImportError as e:
    raise ImportError(
      'risex sdk is not installed. Please install it with `pip install tribulnation-risex`.'
    ) from e
  address = account.resolved_address
  account_key = None if address else account.resolved_account_key
  if address is None and account_key is None:
    raise ValueError(f'Account {id} has no RISEx address.')
  return RisexReport.new(
    address=address,
    account_key=account_key,
    network='mainnet' if account.venue == 'risex' else 'testnet',
    validate=account.validate,
  )
