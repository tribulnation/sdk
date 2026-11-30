"""Nado's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.nado import Nado

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: Nado, id: str) -> 'TradingVenue':
  """Build Nado's spot and perpetual Market surface: an address reads the
  subaccount, the private key also trades, and neither (public) serves market data
  only."""
  try:
    from tribulnation.nado import NadoMarket
  except ImportError as e:
    raise ImportError(
      'nado market is not installed. Please install it with `pip install tribulnation-nado`.'
    ) from e
  private_key = account.resolved_private_key
  return NadoMarket.new(
    network='mainnet' if account.venue == 'nado' else 'testnet',
    private_key=private_key,
    address=account.resolved_address,
    subaccount=account.resolved_subaccount,
    validate=account.validate,
    account_id=id,
  )


def report(account: Nado, id: str) -> 'Report':
  """Build Nado's snapshots of every cross subaccount of the wallet; its address is
  enough (Nado's reads are public)."""
  try:
    from tribulnation.nado import Report as NadoReport
  except ImportError as e:
    raise ImportError(
      'nado sdk is not installed. Please install it with `pip install tribulnation-nado`.'
    ) from e
  address = account.resolved_address
  private_key = None if address else account.resolved_private_key
  if address is None and private_key is None:
    raise ValueError(f'Account {id} has no Nado address.')
  return NadoReport.new(
    address=address,
    private_key=private_key,
    subaccount=account.resolved_subaccount,
    network='mainnet' if account.venue == 'nado' else 'testnet',
    validate=account.validate,
  )
