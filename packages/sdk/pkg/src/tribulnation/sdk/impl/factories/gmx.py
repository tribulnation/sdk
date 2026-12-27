"""GMX's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.gmx import GMX

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: GMX, id: str) -> 'TradingVenue':
  """Build GMX's perpetual Market surface for one wallet: its address reads the account,
  its private key also trades, and neither (public) serves market data."""
  try:
    from tribulnation.gmx import GMXMarket
  except ImportError as e:
    raise ImportError(
      'gmx market is not installed. Please install it with `pip install tribulnation-gmx`.'
    ) from e
  return GMXMarket.new(
    venue=account.venue,
    address=account.resolved_address,
    private_key=account.resolved_private_key,
    rpc_url=account.resolved_rpc_url,
    max_order_fee=account.max_order_fee,
    validate=account.validate,
    account_id=id,
  )


def report(account: GMX, id: str) -> 'Report':
  """Build GMX's snapshots of one wallet; the address is enough."""
  try:
    from tribulnation.gmx import Report as GMXReport
  except ImportError as e:
    raise ImportError(
      'gmx sdk is not installed. Please install it with `pip install tribulnation-gmx`.'
    ) from e
  address, private_key = account.resolved_address, account.resolved_private_key
  if address is None and private_key is None:
    raise ValueError(f'Account {id} has no GMX address.')
  return GMXReport.new(
    venue=account.venue,
    address=address,
    private_key=private_key,
    rpc_url=account.resolved_rpc_url,
    validate=account.validate,
    account_id=id,
  )
