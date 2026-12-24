"""gTrade's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.gtrade import GTrade

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: GTrade, id: str) -> 'TradingVenue':
  """Build gTrade's perpetual Market surface for one trader: an API key reads the
  account, an agent key also trades, and neither (public) serves market data."""
  try:
    from tribulnation.gtrade import GTradeMarket
  except ImportError as e:
    raise ImportError(
      'gtrade market is not installed. Please install it with `pip install tribulnation-gtrade`.'
    ) from e
  return GTradeMarket.new(
    address=account.resolved_address,
    agent_private_key=account.resolved_agent_private_key,
    api_key=account.resolved_api_key,
    rpc_url=account.resolved_rpc_url,
    max_fee_per_gas=account.max_fee_per_gas,
    max_order_usd=account.max_order_usd,
    max_leverage=account.max_leverage,
    validate=account.validate,
    account_id=id,
  )


def report(account: GTrade, id: str) -> 'Report':
  """Build gTrade's snapshots of one trader; the address is enough."""
  try:
    from tribulnation.gtrade import Report as GTradeReport
  except ImportError as e:
    raise ImportError(
      'gtrade sdk is not installed. Please install it with `pip install tribulnation-gtrade`.'
    ) from e
  address = account.resolved_address
  if address is None:
    raise ValueError(f'Account {id} has no gTrade address.')
  return GTradeReport.new(address=address, validate=account.validate, account_id=id)
