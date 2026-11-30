"""EVM chain (`tribulnation-ethereum`)'s SDK factories; release evidence scopes this module to its venue."""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.impl.accounts.ethereum import Evm

if TYPE_CHECKING:
  from tribulnation.sdk.reporting import Report
  from tribulnation.sdk.reporting.config import ProvidersConfig
  from tribulnation.sdk.impl.report import Config


def report(
  account: Evm, id: str, *, providers: 'ProvidersConfig | None', config: 'Config'
) -> 'Report':
  """Build EVM chain (`tribulnation-ethereum`)'s report surface."""
  try:
    from tribulnation.ethereum.reporting import EthereumReport
  except ImportError as e:
    raise ImportError(
      'ethereum sdk is not installed. Please install it with `pip install tribulnation-ethereum`.'
    ) from e
  if (address := account.resolved_address) is None:
    raise ValueError(f'Account {id} does not have a resolved address.')
  return EthereumReport.new(
    address,
    network=account.venue,
    providers=providers,
    config=config.get('evm'),
  )
