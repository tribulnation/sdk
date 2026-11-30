"""margin.trade's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.margin_trade import MarginTrade

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: MarginTrade, id: str) -> 'TradingVenue':
  """Build margin.trade's spot and perpetual Market surface, signed by the master's
  or an approved agent's key, or public (account reads from `address`)."""
  try:
    from tribulnation.margin_trade import MarginTradeMarket
  except ImportError as e:
    raise ImportError(
      'margin.trade market is not installed. Please install it with `pip install tribulnation-margin-trade`.'
    ) from e
  return MarginTradeMarket.new(
    address=account.resolved_address,
    private_key=account.resolved_private_key,
    mainnet=account.venue == 'margin-trade',
    validate=account.validate,
    account_id=id,
  )


def report(account: MarginTrade, id: str) -> 'Report':
  """Build margin.trade's snapshots and history; every read is by address and
  unsigned, so the configured or key-derived master address is enough."""
  try:
    from tribulnation.margin_trade import Report as MarginTradeReport
  except ImportError as e:
    raise ImportError(
      'margin.trade sdk is not installed. Please install it with `pip install tribulnation-margin-trade`.'
    ) from e
  return MarginTradeReport.new(
    address=account.resolved_address,
    private_key=account.resolved_private_key,
    mainnet=account.venue == 'margin-trade',
    validate=account.validate,
    account_id=id,
  )
