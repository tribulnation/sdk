"""Lighter's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.lighter import Lighter

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.reporting import Report


def market(account: Lighter, id: str) -> 'TradingVenue':
  """Build Lighter's perpetual and spot Market surface on one account: API key,
  read-only auth token, or public (account reads from `account_index`/`address`)."""
  try:
    from tribulnation.lighter import LighterMarket
  except ImportError as e:
    raise ImportError(
      'lighter market is not installed. Please install it with `pip install tribulnation-lighter`.'
    ) from e
  api_private_key = account.resolved_api_private_key
  auth_token = account.resolved_auth_token
  return LighterMarket.new(
    account.resolved_account_index,
    account.resolved_api_key_index,
    api_private_key,
    auth_token=auth_token,
    address=account.resolved_address,
    network='mainnet' if account.venue == 'lighter' else 'testnet',
    public=account.public and api_private_key is None and auth_token is None,
    validate=account.validate,
    account_id=id,
    **account.resolved_urls,
  )


def report(account: Lighter, id: str) -> 'Report':
  """Build Lighter's credential-free snapshots of every account of the L1 address,
  given directly or resolved from the account index."""
  try:
    from tribulnation.lighter import Report as LighterReport
  except ImportError as e:
    raise ImportError(
      'lighter sdk is not installed. Please install it with `pip install tribulnation-lighter`.'
    ) from e
  owner = account.resolved_address or account.resolved_account_index
  if owner is None:
    raise ValueError(f'Account {id} has neither an address nor an account index.')
  return LighterReport.new(
    owner,
    network='mainnet' if account.venue == 'lighter' else 'testnet',
    validate=account.validate,
  )
