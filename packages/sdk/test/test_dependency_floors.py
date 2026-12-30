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
  'edgex': '0.1.0',
  'pacifica': '0.1.0',
  'backpack': '0.2.0',
  'evedex': '0.4.0',
  'okx': '0.2.0',
  'bingx': '0.2.0',
  'ondo-perps': '0.1.0',
  'gtrade': '0.1.0',
  'bitstamp': '0.2.0',
  'gate': '0.2.0',
  'gmx': '0.1.0',
  'phoenix': '0.1.0',
}

NEW_SINCE_SDK_5_1 = {'okx', 'bingx', 'pacifica', 'edgex', 'gtrade', 'backpack', 'phoenix'}


def dependencies(path: Path) -> list[str]:
  """Read a package's declared runtime dependencies without importing its code."""
  return cast(list[str], tomllib.loads(path.read_text())['project']['dependencies'])


def test_sdk_requires_fixed_transport_core():
  """Fresh SDK installations must include the cancellation/join fixes."""
  assert 'typed-core>=0.8.1' in dependencies(ROOT / 'packages/sdk/pkg/pyproject.toml')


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


def test_adapters_require_sdk_5():
  """SDK 5.0 makes `confirm` a parameter of the abstract `place_order` that every market
  takes, and removes the confirm helpers adapters released before it call (ADR 0083),
  so none may resolve against SDK 4. The venues new since 5.1 need its accounts and settings."""
  for manifest in sorted((ROOT / 'packages/impl').glob('*/pkg/pyproject.toml')):
    if manifest.parents[1].name.startswith('.'):
      continue
    requirement = next(
      Requirement(value)
      for value in dependencies(manifest)
      if Requirement(value).name == 'tribulnation-sdk'
    )
    assert Version('4.99.0') not in requirement.specifier, manifest
    new_since_5_1 = manifest.parents[1].name in NEW_SINCE_SDK_5_1
    assert (Version('5.0.0') in requirement.specifier) is not new_since_5_1, manifest
    assert Version('5.1.0') in requirement.specifier, manifest
    assert Version('6.0.0') not in requirement.specifier, manifest


def test_risex_requires_empty_funding_rates():
  """typed-risex 0.1.0 rejects unsettled funding rows' empty `funding_rate_8h`."""
  assert 'typed-risex>=0.1.1' in dependencies(
    ROOT / 'packages/impl/risex/pkg/pyproject.toml',
  )
