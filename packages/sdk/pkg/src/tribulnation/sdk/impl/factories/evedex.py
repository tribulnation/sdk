"""EVEDEX's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.evedex import Evedex

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: Evedex, id: str) -> 'TradingVenue':
  """Build EVEDEX's perpetual Market surface on one account: an API key reads it,
  the wallet's private key also trades, and neither (public) serves market data only."""
  if account.delegated:
    account.verify_env_vars()
  try:
    from tribulnation.evedex import EvedexMarket
  except ImportError as e:
    raise ImportError(
      'evedex market is not installed. Please install it with `pip install tribulnation-evedex`.'
    ) from e
  return EvedexMarket.new(
    private_key=account.resolved_private_key,
    api_key=account.resolved_api_key,
    delegate_private_key=account.resolved_delegate_private_key,
    owner_address=account.resolved_owner_address,
    session_file=account.session_file if account.login == 'browser' else None,
    validate=account.validate,
    account_id=id,
  )


def report(account: Evedex, id: str) -> 'Report':
  """Build EVEDEX's snapshots of one account; an API key is enough.

  In browser mode the report gets no `session_file`: it must not open the owner session
  nor take its file lease from a running gateway.
  """
  if account.delegated:
    account.verify_env_vars()
  try:
    from tribulnation.evedex import Report as EvedexReport
  except ImportError as e:
    raise ImportError(
      'evedex sdk is not installed. Please install it with `pip install tribulnation-evedex`.'
    ) from e
  private_key = account.resolved_private_key
  api_key = account.resolved_api_key
  if private_key is None and api_key is None:
    raise ValueError(f'Account {id} has no EVEDEX API key or private key.')
  return EvedexReport.new(
    private_key=private_key,
    api_key=api_key,
    validate=account.validate,
    delegate_private_key=account.resolved_delegate_private_key,
    owner_address=account.resolved_owner_address,
  )
