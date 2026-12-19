"""Release dependencies retain the SDK contract and transport cleanup fixes."""

from pathlib import Path
from packaging.requirements import Requirement
from packaging.version import Version
import tomllib
from typing_extensions import cast

ROOT = Path(__file__).resolve().parents[3]
COMPATIBLE_IMPLEMENTATIONS = {
  'aster': '0.20.0',
  'binance': '0.11.0',
  'bit2me': '0.12.0',
  'bitget': '0.17.0',
  'bybit': '0.12.0',
  'coinbase': '0.8.0',
  'deribit': '0.8.0',
  'dydx': '0.25.0',
  'ethereum': '0.7.0',
  'extended': '0.7.0',
  'grvt': '0.7.0',
  'hyperliquid': '0.25.0',
  'kraken': '0.13.0',
  'kucoin': '0.15.0',
  'lighter': '0.18.0',
  'margin-trade': '0.6.0',
  'mexc': '3.2.0',
  'nado': '0.5.0',
  'risex': '0.4.0',
  'evedex': '0.4.0',
}
SDK_4_1_ADAPTERS = tuple(
  venue
  for venue in COMPATIBLE_IMPLEMENTATIONS
  if venue not in ('binance', 'deribit', 'ethereum', 'kucoin')
)
"""Adapters released with SDK 4.1, which require it."""
SDK_4_2_ADAPTERS = ()
"""Adapters released with SDK 4.2, which require it."""
SDK_4_3_ADAPTERS = ()
"""Adapters released with SDK 4.3, which require it."""
SDK_4_6_ADAPTERS = (
  'aster',
  'bit2me',
  'bitget',
  'coinbase',
  'extended',
  'grvt',
  'hyperliquid',
  'lighter',
  'nado',
  'risex',
)
"""Adapters released with SDK 4.6, which require it."""


def dependencies(path: Path) -> list[str]:
  """Read a package's declared runtime dependencies without importing its code."""
  return cast(list[str], tomllib.loads(path.read_text())['project']['dependencies'])


def test_sdk_requires_fixed_transport_core():
  """Fresh SDK installations must include the cancellation/join fixes."""
  assert 'typed-core>=0.8.1' in dependencies(ROOT / 'packages/sdk/pkg/pyproject.toml')


def test_implementations_require_the_current_sdk_contract():
  """Every packaged implementation excludes pre-SDK-2 base contracts."""
  for manifest in sorted((ROOT / 'packages/impl').glob('*/pkg/pyproject.toml')):
    if manifest.parents[1].name.startswith('.'):
      continue
    requirements = [Requirement(value) for value in dependencies(manifest)]
    sdk = next(value for value in requirements if value.name == 'tribulnation-sdk')
    floors = [
      Version(value.version) for value in sdk.specifier if value.operator == '>='
    ]
    assert floors and max(floors) >= Version('2.0.0'), manifest


def test_sdk_extras_exclude_pre_migration_implementations():
  """SDK extras must not resolve to older, incompatible venue packages."""
  project = tomllib.loads((ROOT / 'packages/sdk/pkg/pyproject.toml').read_text())
  extras = project['project']['optional-dependencies']
  for venue, version in COMPATIBLE_IMPLEMENTATIONS.items():
    requirement = next(
      Requirement(value)
      for value in extras[venue]
      if Requirement(value).name == f'tribulnation-{venue}'
    )
    floors = [
      Version(value.version)
      for value in requirement.specifier
      if value.operator == '>='
    ]
    assert floors and max(floors) >= Version(version), venue


def test_ethereum_requires_the_renamed_typed_namespace():
  """The published 0.1.x Ethereum client cannot satisfy typed_ethereum imports."""
  assert 'typed-ethereum>=0.2.0' in dependencies(
    ROOT / 'packages/impl/ethereum/pkg/pyproject.toml',
  )


def test_evedex_requires_full_instrument_records():
  """typed-evedex 0.3.0 and earlier trimmed every instrument to the summary shape
  when one row missed the full one, so `rules()` raised KeyError on its step."""
  requirement = next(
    Requirement(value)
    for value in dependencies(ROOT / 'packages/impl/evedex/pkg/pyproject.toml')
    if Requirement(value).name == 'typed-evedex'
  )
  assert Version('0.3.0') not in requirement.specifier
  assert Version('0.4.0') in requirement.specifier


def test_evedex_requires_delegate_credentials():
  """Delegate keys and the ownerless stream session first ship in typed-evedex 0.4.0."""
  requirement = next(
    Requirement(value)
    for value in dependencies(ROOT / 'packages/impl/evedex/pkg/pyproject.toml')
    if Requirement(value).name == 'typed-evedex'
  )
  assert Version('0.3.1') not in requirement.specifier


def test_funding_adapters_require_received_positive_sdk():
  """Do not install the cash-flow adapters against the old paid-positive contract."""
  for venue in ('hyperliquid', 'dydx', 'bybit', 'aster', 'lighter'):
    manifest = ROOT / f'packages/impl/{venue}/pkg/pyproject.toml'
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('2.9.0') not in requirement.specifier, venue


def test_market_adapters_require_account_scoped_sdk():
  """Adapters passing `account_id` and depth `settings` need SDK 2.12."""
  for manifest in sorted((ROOT / 'packages/impl').glob('*/pkg/pyproject.toml')):
    venue = manifest.parents[1].name
    if venue.startswith('.') or venue == 'ethereum':
      continue
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('2.11.0') not in requirement.specifier, venue


def test_leverage_adapters_require_leverage_sdk():
  """Adapters implementing `leverage()` rely on SDK 2.13 `available_notional` defaults."""
  for venue in ('aster', 'dydx', 'hyperliquid', 'lighter'):
    manifest = ROOT / f'packages/impl/{venue}/pkg/pyproject.toml'
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('2.12.0') not in requirement.specifier, venue


def test_lighter_requires_credential_modes_sdk():
  """MarketSDK passes Lighter's `auth_token` and `address`, which SDK 2.14 introduces."""
  manifest = ROOT / 'packages/impl/lighter/pkg/pyproject.toml'
  requirement = next(
    Requirement(value)
    for value in dependencies(manifest)
    if Requirement(value).name == 'tribulnation-sdk'
  )
  assert Version('2.13.1') not in requirement.specifier


def test_order_rejected_adapters_require_order_rejected_sdk():
  """Adapters importing `OrderRejected` need SDK 2.15, which introduces it."""
  for venue in ('aster', 'hyperliquid', 'lighter'):
    manifest = ROOT / f'packages/impl/{venue}/pkg/pyproject.toml'
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('2.14.0') not in requirement.specifier, venue


def test_market_adapters_require_trades_stream_settings_sdk():
  """Adapters overriding `trades_stream(settings=...)` follow SDK 2.16's `Market` contract."""
  for manifest in sorted((ROOT / 'packages/impl').glob('*/pkg/pyproject.toml')):
    venue = manifest.parents[1].name
    if venue.startswith('.') or venue == 'ethereum':
      continue
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('2.15.0') not in requirement.specifier, venue


def test_adapters_released_with_sdk_2_17_require_it():
  """Adapters built on SDK 2.17 (`OrderResponse.filled_qty`, optional `Trade.time`, the
  `aster` settings key) and released with it exclude SDK 2.16."""
  for venue in ('aster', 'dydx', 'hyperliquid', 'kraken', 'lighter'):
    manifest = ROOT / f'packages/impl/{venue}/pkg/pyproject.toml'
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('2.16.0') not in requirement.specifier, venue


def test_keep_latest_adapters_require_sdk_2_18():
  """Adapters conflating snapshot feeds import `latest_only` and `SkippingView`, which
  SDK 2.18 introduces, and are released with it."""
  for venue in ('aster', 'binance', 'hyperliquid'):
    manifest = ROOT / f'packages/impl/{venue}/pkg/pyproject.toml'
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('2.17.0') not in requirement.specifier, venue


def test_margin_trade_requires_sdk_2_19():
  """margin.trade is reached through the `MarginTrade` account and the Market/Report
  routing that SDK 2.19 introduces, and is released with it."""
  manifest = ROOT / 'packages/impl/margin-trade/pkg/pyproject.toml'
  requirement = next(
    Requirement(value)
    for value in dependencies(manifest)
    if Requirement(value).name == 'tribulnation-sdk'
  )
  assert Version('2.18.0') not in requirement.specifier


def test_market_adapters_require_sdk_3():
  """Market adapters subclass SDK 3.0's spot and margin types and take `ttl` (ADR 0051,
  ADR 0054), so none may resolve against SDK 2."""
  for manifest in sorted((ROOT / 'packages/impl').glob('*/pkg/pyproject.toml')):
    venue = manifest.parents[1].name
    if venue.startswith('.') or venue == 'ethereum':
      continue
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('2.99.0') not in requirement.specifier, venue


def test_trading_adapters_require_sdk_4():
  """Adapters released with SDK 4.0 implement `replace_order(s)`, raise `OrderNotFound` and
  follow its per-order `place_orders` results (ADR 0059), so none may resolve against SDK 3."""
  for venue in ('aster', 'dydx', 'hyperliquid', 'lighter', 'margin-trade'):
    manifest = ROOT / f'packages/impl/{venue}/pkg/pyproject.toml'
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('3.99.0') not in requirement.specifier, venue


def test_adapters_released_with_sdk_4_1_require_it():
  """Adapters released with SDK 4.1 are qualified against it, and most import its
  `to_decimal`, `set_leverage`/`LeverageNotSet` or `remaining_position_limit` and
  position-limit refusals (ADR 0062, ADR 0066), so none may resolve against SDK 4.0."""
  for venue in SDK_4_1_ADAPTERS:
    manifest = ROOT / f'packages/impl/{venue}/pkg/pyproject.toml'
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('4.0.99') not in requirement.specifier, venue


def test_adapters_released_with_sdk_4_2_require_it():
  """Adapters released with SDK 4.2 import its `POSITION_LIMIT_TTL` and most fill
  `PerpPosition.liquidation_price` (ADR 0068, ADR 0069), so none may resolve against
  SDK 4.1."""
  for venue in SDK_4_2_ADAPTERS:
    manifest = ROOT / f'packages/impl/{venue}/pkg/pyproject.toml'
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('4.1.99') not in requirement.specifier, venue
    assert Version('4.2.0') in requirement.specifier, venue


def test_adapters_released_with_sdk_4_3_require_it():
  """Adapters released with SDK 4.3 subclass its `MarginExchange` and return
  `InterestPayment` (ADR 0073), so none may resolve against SDK 4.2."""
  for venue in SDK_4_3_ADAPTERS:
    manifest = ROOT / f'packages/impl/{venue}/pkg/pyproject.toml'
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('4.2.99') not in requirement.specifier, venue
    assert Version('4.3.0') in requirement.specifier, venue


def test_adapters_released_with_sdk_4_6_require_it():
  """Adapters released with SDK 4.6 accept `place_order(..., confirm=...)` (ADR 0076), so
  none may resolve against SDK 4.5. A later release may raise the floor further."""
  for venue in SDK_4_6_ADAPTERS:
    manifest = ROOT / f'packages/impl/{venue}/pkg/pyproject.toml'
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('4.5.99') not in requirement.specifier, venue


def test_adapters_require_sdk_5():
  """SDK 5.0 makes `confirm` a parameter of the abstract `place_order` that every market
  takes, and removes the confirm helpers adapters released before it call (ADR 0083),
  so none may resolve against SDK 4."""
  for manifest in sorted((ROOT / 'packages/impl').glob('*/pkg/pyproject.toml')):
    if manifest.parents[1].name.startswith('.'):
      continue
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('4.99.0') not in requirement.specifier, manifest
    assert Version('5.0.0') in requirement.specifier, manifest
    assert Version('6.0.0') not in requirement.specifier, manifest


def test_risex_requires_empty_funding_rates():
  """typed-risex 0.1.0 rejects unsettled funding rows' empty `funding_rate_8h`."""
  assert 'typed-risex>=0.1.1' in dependencies(
    ROOT / 'packages/impl/risex/pkg/pyproject.toml',
  )
