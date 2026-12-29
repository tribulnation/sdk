"""Phoenix's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.phoenix import Phoenix

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: Phoenix, id: str) -> 'TradingVenue':
  """Build Phoenix's perpetual Market surface for one wallet: an address reads the account,
  a private key also trades, and neither (public) serves market data only."""
  try:
    from tribulnation.phoenix import PhoenixMarket
  except ImportError as e:
    raise ImportError(
      'phoenix market is not installed. Please install it with `pip install tribulnation-phoenix`.'
    ) from e
  return PhoenixMarket.new(
    address=account.resolved_address,
    private_key=account.resolved_private_key,
    rpc_url=account.resolved_rpc_url,
    priority_fee=account.priority_fee,
    account_id=id,
  )


def report(account: Phoenix, id: str) -> 'Report':
  """Build Phoenix's snapshots of one wallet, which needs its address and no key."""
  try:
    from tribulnation.phoenix import Report as PhoenixReport
  except ImportError as e:
    raise ImportError(
      'phoenix sdk is not installed. Please install it with `pip install tribulnation-phoenix`.'
    ) from e
  account.verify_env_vars()
  address = account.resolved_address
  if address is None:
    raise ValueError(f'Account {id} has no Phoenix address.')
  return PhoenixReport.new(address=address, account_id=id)
