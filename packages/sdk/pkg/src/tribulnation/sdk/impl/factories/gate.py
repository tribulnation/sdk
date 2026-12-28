"""Gate's SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.gate import Gate

if TYPE_CHECKING:
  from tribulnation.sdk.market import TradingVenue


def market(account: Gate, id: str) -> 'TradingVenue':
  """Build Gate's Market surface."""
  try:
    from tribulnation.gate import GateMarket
  except ImportError as e:
    raise ImportError(
      'gate market is not installed. Please install it with `pip install tribulnation-gate`.'
    ) from e
  return GateMarket.new(
    account.resolved_api_key,
    account.resolved_api_secret,
    public=account.public,
    testnet=account.venue == 'gate_testnet',
    validate=account.validate,
    account_id=id,
  )
