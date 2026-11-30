"""Bitget's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.bitget import Bitget

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.earn import Earn
  from tribulnation.sdk.wallet import Wallet
  from tribulnation.sdk.reporting import Report


def market(account: Bitget, id: str) -> 'TradingVenue':
  """Build Bitget's market surface."""
  try:
    from tribulnation.bitget import BitgetMarket
  except ImportError as e:
    raise ImportError(
      'bitget market is not installed. Please install it with `pip install tribulnation-bitget`.'
    ) from e
  return BitgetMarket.new(
    account.resolved_access_key,
    account.resolved_secret_key,
    account.resolved_passphrase,
    uta=account.uta,
    public=account.public,
    validate=account.validate,
    account_id=id,
  )


def earn(account: Bitget) -> 'Earn':
  """Build Bitget's earn surface."""
  try:
    from tribulnation.bitget import Bitget as BitgetClient
  except ImportError as e:
    raise ImportError(
      'bitget sdk is not installed. Please install it with `pip install tribulnation-bitget`.'
    ) from e
  return BitgetClient.new(
    access_key=account.resolved_access_key,
    secret_key=account.resolved_secret_key,
    passphrase=account.resolved_passphrase,
    uta=account.uta,
    validate=account.validate,
  ).earn


def wallet(account: Bitget) -> 'Wallet':
  """Build Bitget's wallet surface."""
  try:
    from tribulnation.bitget import Bitget as BitgetClient
  except ImportError as e:
    raise ImportError(
      'bitget sdk is not installed. Please install it with `pip install tribulnation-bitget`.'
    ) from e
  return BitgetClient.new(
    access_key=account.resolved_access_key,
    secret_key=account.resolved_secret_key,
    passphrase=account.resolved_passphrase,
    uta=account.uta,
    validate=account.validate,
  ).wallet


def report(account: Bitget, id: str) -> 'Report':
  """Build Bitget's report surface."""
  raise NotImplementedError(
    'bitget reporting is not wired: the existing implementation targets classic '
    'accounts, which the unified trading account (UTA) does not support.'
  )
