"""KuCoin's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.kucoin import Kucoin

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue
  from tribulnation.sdk.earn import Earn
  from tribulnation.sdk.wallet import Wallet
  from tribulnation.sdk.reporting import Report


def market(account: Kucoin, id: str) -> 'TradingVenue':
  """Build KuCoin's spot and linear perpetual Market surface: public data with a
  `public` account, account reads and trading with the API key, on a Classic account
  or a Unified Trading Account (`account.mode`, detected when unset), sending orders
  over `account.order_transport`, to the account's dedicated `hosts` where set."""
  try:
    from tribulnation.kucoin import KucoinMarket
  except ImportError as e:
    raise ImportError('Install tribulnation-kucoin to use this venue.') from e
  if account.public:
    return KucoinMarket.new(
      validate=account.validate, account_id=id, public=True, hosts=account.hosts
    )
  else:
    return KucoinMarket.new(
      account.resolved_api_key,
      account.resolved_api_secret,
      account.resolved_api_passphrase,
      public=False,
      validate=account.validate,
      account_id=id,
      mode=account.mode,
      order_transport=account.order_transport,
      hosts=account.hosts,
    )


def earn(account: Kucoin) -> 'Earn':
  """Build Kucoin's earn surface with the account credentials."""
  try:
    from tribulnation.kucoin import Earn as KucoinEarn
  except ImportError as exception:
    raise ImportError('Install tribulnation-kucoin to use this venue.') from exception
  return KucoinEarn.new(
    account.resolved_api_key,
    account.resolved_api_secret,
    account.resolved_api_passphrase,
    public=account.public,
    validate=account.validate,
    hosts=account.hosts,
  )


def wallet(account: Kucoin) -> 'Wallet':
  """Build Kucoin's wallet surface with the account credentials."""
  try:
    from tribulnation.kucoin import Wallet as KucoinWallet
  except ImportError as exception:
    raise ImportError('Install tribulnation-kucoin to use this venue.') from exception
  return KucoinWallet.new(
    account.resolved_api_key,
    account.resolved_api_secret,
    account.resolved_api_passphrase,
    public=account.public,
    validate=account.validate,
    hosts=account.hosts,
  )


def report(account: Kucoin, id: str) -> 'Report':
  """Build Kucoin's report surface with the account credentials."""
  try:
    from tribulnation.kucoin import Report as KucoinReport
  except ImportError as exception:
    raise ImportError('Install tribulnation-kucoin to use this venue.') from exception
  return KucoinReport.new(
    account.resolved_api_key,
    account.resolved_api_secret,
    account.resolved_api_passphrase,
    public=account.public,
    validate=account.validate,
    hosts=account.hosts,
  )
