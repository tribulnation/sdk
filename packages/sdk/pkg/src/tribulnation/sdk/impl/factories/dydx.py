"""dYdX's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.dydx import Dydx

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report
  from tribulnation.sdk.reporting.config import ProvidersConfig
  from tribulnation.sdk.impl.report import Config


def market(account: Dydx, id: str) -> 'TradingVenue':
  """Build dYdX's market surface."""
  try:
    from tribulnation.dydx import DydxMarket
  except ImportError as e:
    raise ImportError(
      'dydx market is not installed. Please install it with `pip install tribulnation-dydx`.'
    ) from e
  return DydxMarket.new(
    **account.resolved_creds,
    public=account.public,
    address=account.resolved_address,
    mainnet=account.venue == 'dydx',
    parent_subaccount=account.parent_subaccount,
    account_id=id,
    full_node_grpc=account.resolved_full_node_grpc,
    full_node_rpc=account.resolved_full_node_rpc,
    **account.resolved_fills,
    **account.resolved_urls,
  )


def report(
  account: Dydx, id: str, *, providers: 'ProvidersConfig | None', config: 'Config'
) -> 'Report':
  """Build dYdX's report surface."""
  try:
    from tribulnation.dydx import Report as DydxReport
  except ImportError as e:
    raise ImportError(
      'dydx sdk is not installed. Please install it with `pip install tribulnation-dydx`.'
    ) from e
  if (address := account.resolved_address) is None:
    raise ValueError(f'Account {id} does not have a resolved address.')
  return DydxReport.new(
    address,
    providers=providers,
    config={**(config.get('dydx') or {}), 'mainnet': account.venue == 'dydx'},
  )
