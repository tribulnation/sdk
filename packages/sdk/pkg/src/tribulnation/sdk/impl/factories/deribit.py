"""Deribit's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.deribit import Deribit

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.earn import Earn
  from tribulnation.sdk.wallet import Wallet
  from tribulnation.sdk.reporting import Report


def market(account: Deribit, id: str) -> 'TradingVenue':
  """Build Deribit's credential-free mainnet public Market surface."""
  if account.venue != 'deribit':
    raise ValueError('Deribit Market is qualified on mainnet only')
  try:
    from tribulnation.deribit import DeribitMarket
  except ImportError as e:
    raise ImportError('Install tribulnation-deribit to use this venue.') from e
  return DeribitMarket.new(validate=account.validate, account_id=id)


def earn(account: Deribit) -> 'Earn':
  """Build Deribit's earn surface in the explicitly selected environment."""
  try:
    from tribulnation.deribit import Earn as DeribitEarn
  except ImportError as exception:
    raise ImportError('Install tribulnation-deribit to use this venue.') from exception
  return DeribitEarn.new(
    account.resolved_client_id,
    account.resolved_client_secret,
    public=account.public,
    validate=account.validate,
    testnet=account.venue == 'deribit_testnet',
  )


def wallet(account: Deribit) -> 'Wallet':
  """Build Deribit's wallet surface in the explicitly selected environment."""
  try:
    from tribulnation.deribit import Wallet as DeribitWallet
  except ImportError as exception:
    raise ImportError('Install tribulnation-deribit to use this venue.') from exception
  return DeribitWallet.new(
    account.resolved_client_id,
    account.resolved_client_secret,
    public=account.public,
    validate=account.validate,
    testnet=account.venue == 'deribit_testnet',
  )


def report(account: Deribit, id: str) -> 'Report':
  """Build Deribit's report surface in the explicitly selected environment."""
  try:
    from tribulnation.deribit import Report as DeribitReport
  except ImportError as exception:
    raise ImportError('Install tribulnation-deribit to use this venue.') from exception
  return DeribitReport.new(
    account.resolved_client_id,
    account.resolved_client_secret,
    public=account.public,
    validate=account.validate,
    testnet=account.venue == 'deribit_testnet',
  )
