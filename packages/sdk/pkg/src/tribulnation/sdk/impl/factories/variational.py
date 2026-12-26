"""Variational's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.variational import Variational

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue


def market(account: Variational, id: str) -> 'TradingVenue':
  """Build Variational's Market surface, with an API key or without one (public)."""
  try:
    from tribulnation.variational import VariationalMarket
  except ImportError as e:
    raise ImportError(
      'variational market is not installed. Please install it with `pip install tribulnation-variational`.'
    ) from e
  return VariationalMarket.new(
    account.resolved_private_key,
    environment='mainnet' if account.venue == 'variational' else 'testnet',
    public=account.public,
    validate=account.validate,
    account_id=id,
  )
