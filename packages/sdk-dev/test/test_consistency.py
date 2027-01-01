"""Deterministic local consistency coverage and offline evidence rejection."""

from decimal import Decimal
from pathlib import Path
import shutil
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from typing_extensions import cast
from tribulnation.catalogue import Catalogue
from tribulnation.sdk import ApiError, MissingData
from tribulnation.sdk.impl.market import MarketSDK
from tribulnation.sdk.market import (
  Book,
  MarginExchange,
  PerpExchange,
  PerpStats,
  Ticker,
)

from sdk_dev import consistency
from sdk_dev.consistency import Payload, check_id, collect, verify_payload
from sdk_dev.repo import CONTRACT_DIR, repo_root


@pytest.fixture
def catalogue() -> Catalogue:
  """One active instrument with exact translation identities."""
  return Catalogue(
    assets={
      'bitcoin': {'id': 'bitcoin', 'display_name': 'Bitcoin', 'symbol': 'BTC'},
      'dollar': {'id': 'dollar', 'display_name': 'Dollar', 'symbol': 'USD'},
    },
    platforms={},
    platforms_order=[],
    network_translations={},
    asset_translations={'fixture': {'BTC': 'bitcoin', 'USD': 'dollar'}},
    spot_instruments={
      'fixture': {'BTC/USD': {'exchange': '', 'base': 'bitcoin', 'quote': 'dollar'}}
    },
    perpetual_instruments={},
    debt_instruments={},
    pools={},
    spam={},
  )


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
  """An explicit venue policy excludes only undeclared methods."""
  contracts = tmp_path / CONTRACT_DIR
  contracts.mkdir(parents=True)
  shutil.copy(repo_root() / CONTRACT_DIR / 'market.yml', contracts)
  directory = tmp_path / 'packages' / 'impl' / 'fixture'
  directory.mkdir(parents=True)
  (directory / 'impl.toml').write_text(
    '[support.market]\nsupport="partial"\nauth=false\n'
    'methods=["rules","tickers","depth"]\n'
  )
  monkeypatch.setattr(consistency, 'repo_root', lambda: tmp_path)
  return tmp_path


@pytest.fixture
def sdk() -> MarketSDK:
  """A duck-typed public read harness; no credentials or trading methods exist."""
  market = SimpleNamespace(
    venue_id='fixture',
    exchange_id='',
    market_id='BTC/USD',
    rules=AsyncMock(return_value=SimpleNamespace(base='BTC', quote='USD')),
    depth=AsyncMock(
      return_value=Book(
        bids=[Book.Entry(Decimal(99), Decimal(1))],
        asks=[Book.Entry(Decimal(101), Decimal(1))],
      )
    ),
  )

  async def tickers(markets: list[str] | None = None) -> dict[str, Ticker]:
    """Honor exact selections and keep last unrelated to top-of-book comparisons."""
    keys = ['BTC/USD'] if markets is None else markets
    return {
      key: Ticker(bid=Decimal(99), ask=Decimal(101), last=Decimal(1000)) for key in keys
    }

  exchange = SimpleNamespace(
    exchange_id='',
    venue_id='fixture',
    markets=AsyncMock(return_value=['BTC/USD']),
    market=AsyncMock(return_value=market),
    tickers=AsyncMock(side_effect=tickers),
  )
  owner = SimpleNamespace(
    venue_id='fixture',
    exchange=AsyncMock(return_value=exchange),
    exchanges=AsyncMock(return_value=[{'id': '', 'type': 'spot', 'name': 'Fixture'}]),
  )
  return cast(
    MarketSDK,
    SimpleNamespace(
      accounts={'local': SimpleNamespace(venue='fixture')},
      venue=AsyncMock(return_value=owner),
    ),
  )


async def payload(sdk: MarketSDK, catalogue: Catalogue) -> dict[str, object]:
  """Exercise the production collector, not a handcrafted passing report."""
  return await collect(sdk, 'local', 'fixture', catalogue)


async def test_complete_local_run_verifies(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """Empty exchange IDs and a far-away last price are both legitimate."""
  result = await payload(sdk, catalogue)
  verify_payload(result, catalogue=catalogue, root=root)
  report = Payload.model_validate(result)
  assert len(report.checks) == 10
  assert {check.status for check in report.checks} == {'pass'}


@pytest.mark.parametrize('field', ['unknown', 'version'])
async def test_schema_rejects_extra_or_coerced_fields(
  field: str, root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """The saved JSON contract accepts neither unknown fields nor string versions."""
  result = await payload(sdk, catalogue)
  result[field] = '1'
  with pytest.raises(ValueError):
    verify_payload(result, catalogue=catalogue, root=root)


async def test_missing_duplicate_and_vacuous_results_fail(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """A report cannot remove failed checks or present an empty discovery as passing."""
  good = Payload.model_validate(await payload(sdk, catalogue))
  for report in (
    good.model_copy(update={'checks': good.checks[:-1]}),
    good.model_copy(update={'checks': [*good.checks, good.checks[0]]}),
    good.model_copy(update={'discovery': []}),
  ):
    with pytest.raises(ValueError):
      verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


async def test_catalogue_growth_requires_new_checks(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """Expected coverage is reconstructed from the actual supplied Catalogue."""
  result = await payload(sdk, catalogue)
  catalogue.spot_instruments['fixture']['NEW/USD'] = {
    'exchange': '',
    'base': 'bitcoin',
    'quote': 'dollar',
  }
  with pytest.raises(ValueError, match='inventory'):
    verify_payload(result, catalogue=catalogue, root=root)


async def test_missing_exchange_does_not_default_to_empty(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """An explicitly empty exchange ID is valid; an omitted field is not."""
  catalogue.spot_instruments['fixture']['BTC/USD'].pop('exchange')
  result = await payload(sdk, catalogue)
  with pytest.raises(ValueError, match='did not pass'):
    verify_payload(result, catalogue=catalogue, root=root)


async def test_catalogue_prefix_is_not_stripped(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """An opaque colon-containing ID is never silently matched to a different key."""
  row = catalogue.spot_instruments['fixture'].pop('BTC/USD')
  catalogue.spot_instruments['fixture']['spot:BTC/USD'] = row
  result = await payload(sdk, catalogue)
  verify_payload(result, catalogue=catalogue, root=root)
  report = Payload.model_validate(result)
  check = next(
    check
    for check in report.checks
    if check.id == check_id('catalogue_coverage', 'spot', 'spot:BTC/USD')
  )
  assert check.status == 'deferred'


async def test_absent_catalogue_market_is_visible_but_not_a_release_gate(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """Exact coverage is deferred; identity and coverage remain separate."""
  catalogue.spot_instruments['fixture']['MISSING/USD'] = {
    'exchange': '',
    'base': 'bitcoin',
    'quote': 'dollar',
  }
  result = await payload(sdk, catalogue)
  verify_payload(result, catalogue=catalogue, root=root)
  report = Payload.model_validate(result)
  deferred = next(check for check in report.checks if check.status == 'deferred')
  assert deferred.id == check_id('catalogue_coverage', 'spot', 'MISSING/USD')
  deferred.status = 'pass'
  deferred.code = 'ok'
  with pytest.raises(ValueError, match='coverage findings'):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


@pytest.mark.parametrize(
  'venue,exchange,good,bad',
  [
    ('bitget', 'coin-classic', 'BTCUSD', 'BTCUSD_CM'),
    ('bitget', 'coin', 'BTCUSD_CM', 'BTCUSD'),
    ('bitget', 'usdt', '龙虾USDT', '龙虾USDT_UMCBL'),
    ('bitget', 'usdc', 'BTCPERP', 'BTCUSDT'),
    ('coinbase', 'intx', 'BTC-PERP-INTX', 'BTC-PERP'),
    ('gtrade', 'arbitrum-usdc', 'arbitrum-usdc:BTC/USD', 'BTC/USD'),
    (
      'gmx',
      'arbitrum-usdc',
      'arbitrum-usdc:0x47c031236e19d024b42f8AE6780E44A573170703',
      'arbitrum-usdc:BTC/USD [BTC-USDC]',
    ),
    (
      'gmx',
      'arbitrum-usdc',
      'arbitrum-usdc:0x47c031236e19d024b42f8AE6780E44A573170703',
      '0x47c031236e19d024b42f8AE6780E44A573170703',
    ),
    ('mexc', 'perp', 'BTC_USDT', 'BTCUSDT'),
    ('dydx', 'perp', 'BTC-USD', 'BTC-USDC'),
  ],
)
def test_native_id_conventions_do_not_assert_market_existence(
  venue: str, exchange: str, good: str, bad: str
):
  """Known product namespace mismatches remain blocking independently of listings."""
  assert consistency.valid_market_id(venue, exchange, good, exchanges={exchange})
  assert not consistency.valid_market_id(venue, exchange, bad, exchanges={exchange})


@pytest.mark.parametrize('venue', ['bitget', 'fixture'])
def test_every_reported_exchange_is_accepted(venue: str):
  """Spot, margin and perpetual exchanges a venue reports are all accepted, with no
  list of exchanges per venue: a margin exchange uses its venue's convention."""
  exchanges = {'spot', 'margin', 'usdt'}
  for exchange in exchanges:
    assert consistency.valid_market_id(venue, exchange, 'BTCUSDT', exchanges=exchanges)


def kinds_sdk(exchanges: dict[str, type | None]) -> MarketSDK:
  """A venue reporting one exchange per kind, each listing the same `BTCUSDT` market:
  `None` builds a spot exchange, a class an exchange of that class."""

  async def tickers(markets: list[str] | None = None) -> dict[str, Ticker]:
    """Quote the one market for every selection."""
    keys = ['BTCUSDT'] if markets is None else markets
    return {key: Ticker(bid=Decimal(99), ask=Decimal(101)) for key in keys}

  def exchange(id: str, cls: type | None) -> object:
    """Build the exchange `id` and its market."""
    market = SimpleNamespace(
      venue_id='fixture',
      exchange_id=id,
      market_id='BTCUSDT',
      depth=AsyncMock(
        return_value=Book(
          bids=[Book.Entry(Decimal(99), Decimal(1))],
          asks=[Book.Entry(Decimal(101), Decimal(1))],
        )
      ),
    )
    value = SimpleNamespace() if cls is None else Mock(spec=cls)
    value.exchange_id = id
    value.venue_id = 'fixture'
    value.markets = AsyncMock(return_value=['BTCUSDT'])
    value.market = AsyncMock(return_value=market)
    value.tickers = AsyncMock(side_effect=tickers)
    return value

  built = {id: exchange(id, cls) for id, cls in exchanges.items()}
  kinds: dict[type | None, str] = {
    None: 'spot',
    MarginExchange: 'margin',
    PerpExchange: 'perp',
  }
  owner = SimpleNamespace(
    venue_id='fixture',
    exchange=AsyncMock(side_effect=built.__getitem__),
    exchanges=AsyncMock(
      return_value=[
        {'id': id, 'type': kinds[cls], 'name': id} for id, cls in exchanges.items()
      ]
    ),
  )
  return cast(
    MarketSDK,
    SimpleNamespace(
      accounts={'local': SimpleNamespace(venue='fixture')},
      venue=AsyncMock(return_value=owner),
    ),
  )


async def test_spot_margin_and_perp_venue_verifies(root: Path, catalogue: Catalogue):
  """A venue reporting spot, margin and perpetual exchanges records and verifies, the
  margin exchange's markets included, with no venue-specific exchange list."""
  catalogue.spot_instruments['fixture'] = {}
  sdk = kinds_sdk({'spot': None, 'margin': MarginExchange, 'usdt': PerpExchange})
  result = await collect(sdk, 'local', 'fixture', catalogue)
  verify_payload(result, catalogue=catalogue, root=root)
  report = Payload.model_validate(result)
  assert [(item.exchange, item.kind) for item in report.discovery] == [
    ('spot', 'spot'),
    ('margin', 'margin'),
    ('usdt', 'perp'),
  ]
  assert (
    next(
      check
      for check in report.checks
      if check.id == check_id('market_identity', 'margin')
    ).status
    == 'pass'
  )


async def test_market_of_unreported_exchange_is_rejected(
  root: Path, catalogue: Catalogue
):
  """A Catalogue row on an exchange the venue did not report contradicts discovery."""
  catalogue.spot_instruments['fixture'] = {
    'BTCUSDT': {'exchange': 'margin', 'base': 'bitcoin', 'quote': 'dollar'}
  }
  sdk = kinds_sdk({'spot': None, 'usdt': PerpExchange})
  result = await collect(sdk, 'local', 'fixture', catalogue)
  with pytest.raises(ValueError):
    verify_payload(result, catalogue=catalogue, root=root)


def test_unreported_exchange_is_rejected():
  """An exchange the venue did not report is not accepted, whatever the market ID."""
  assert not consistency.valid_market_id(
    'fixture', 'margin', 'BTCUSDT', exchanges={'spot', 'usdt'}
  )


async def test_asset_translation_checks_are_retired(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """Identity evidence does not claim to verify Catalogue asset semantics."""
  catalogue.asset_translations['fixture']['BTC'] = 'dollar'
  result = await payload(sdk, catalogue)
  verify_payload(result, catalogue=catalogue, root=root)
  market = await (await (await sdk.venue('local')).exchange('')).market('BTC/USD')
  cast(AsyncMock, market.rules).assert_not_called()
  assert not any(
    'catalogue_rules' in check.id for check in Payload.model_validate(result).checks
  )


async def test_legacy_asset_evidence_is_rejected(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """Old schemas and invented asset observations cannot masquerade as new evidence."""
  result = await payload(sdk, catalogue)
  result['version'] = 1
  with pytest.raises(ValueError):
    verify_payload(result, catalogue=catalogue, root=root)
  report = Payload.model_validate(await payload(sdk, catalogue))
  raw = report.model_dump(mode='json')
  raw['checks'][0]['assets'] = {}
  with pytest.raises(ValueError):
    verify_payload(raw, catalogue=catalogue, root=root)


async def test_delisted_and_sdk_only_markets_are_not_coverage_errors(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """Catalogue expansion is a later concern; delisted rows are out of scope."""
  catalogue.spot_instruments['fixture']['DELISTED'] = {
    'delisted': True,
    'base': 'bitcoin',
    'quote': 'dollar',
  }
  catalogue.spot_instruments['fixture'].pop('BTC/USD')
  verify_payload(await payload(sdk, catalogue), catalogue=catalogue, root=root)


async def test_product_exclusions_are_explicit_not_inferred_from_missing_discovery(
  root: Path, sdk: MarketSDK, catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch
):
  """Only the declared deferred product is excluded; other unknown exchanges fail."""
  assert not consistency.catalogue_excluded('kraken', 'perp', 'perp')
  assert not consistency.catalogue_excluded('kraken', 'spot', 'perp')
  assert consistency.catalogue_excluded('bitget', 'perp', 'coin')
  assert not consistency.catalogue_excluded('bitget', 'perp', 'coin-classic')
  assert not consistency.catalogue_excluded('bitget', 'spot', 'coin')
  assert consistency.catalogue_excluded('coinbase', 'perp', 'intx')
  assert not consistency.catalogue_excluded('coinbase', 'spot', 'intx')
  assert consistency.catalogue_excluded('gtrade', 'perp', 'base-usdc')
  assert not consistency.catalogue_excluded('gtrade', 'perp', 'arbitrum-usdc')
  assert consistency.catalogue_excluded('gmx', 'perp', 'perp')
  assert not consistency.catalogue_excluded('gmx', 'perp', 'arbitrum-usdc')
  monkeypatch.setattr(
    consistency, 'CATALOGUE_EXCLUSIONS', frozenset({('fixture', 'perp', 'future')})
  )
  catalogue.perpetual_instruments['fixture'] = {
    'BTC/USD': {
      'exchange': 'future',
      'base': 'bitcoin',
      'quote': 'dollar',
      'settlement': 'dollar',
    },
  }
  result = await payload(sdk, catalogue)
  verify_payload(result, catalogue=catalogue, root=root)
  assert (
    sum(check.status == 'excluded' for check in Payload.model_validate(result).checks)
    == 2
  )
  catalogue.perpetual_instruments['fixture']['BTC/USD']['exchange'] = 'typo'
  with pytest.raises(ValueError):
    verify_payload(await payload(sdk, catalogue), catalogue=catalogue, root=root)


async def test_empty_selection_must_not_fetch_every_market(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """An empty selection differs from None even when the venue has only one market."""
  exchange = await (await sdk.venue('local')).exchange('')
  cast(AsyncMock, exchange.tickers).side_effect = None
  cast(AsyncMock, exchange.tickers).return_value = {
    'BTC/USD': Ticker(bid=Decimal(99), ask=Decimal(101))
  }
  with pytest.raises(ValueError):
    verify_payload(await payload(sdk, catalogue), catalogue=catalogue, root=root)


async def test_depth_mismatch_retries_and_missing_quotes_block(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """Persistent price or missing-side mismatches fail after three fresh attempts."""
  exchange = await (await sdk.venue('local')).exchange('')
  market = await exchange.market('BTC/USD')
  depth = cast(AsyncMock, market.depth)
  depth.return_value = Book(
    bids=[Book.Entry(Decimal(50), Decimal(1))],
    asks=[Book.Entry(Decimal(51), Decimal(1))],
  )
  result = Payload.model_validate(await payload(sdk, catalogue))
  quote = next(
    check
    for check in result.checks
    if check.id == check_id('ticker_depth', '', 'BTC/USD')
  )
  assert quote.status == 'fail'
  assert depth.await_count == 6
  depth.return_value = Book()
  result = Payload.model_validate(await payload(sdk, catalogue))
  quote = next(
    check
    for check in result.checks
    if check.id == check_id('ticker_depth', '', 'BTC/USD')
  )
  assert quote.status == 'fail'
  with pytest.raises(ValueError):
    verify_payload(result.model_dump(mode='json'), catalogue=catalogue, root=root)


@pytest.fixture
async def bit2me_sdk(
  root: Path, sdk: MarketSDK, catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch
) -> MarketSDK:
  """Exercise the actual approved venue and exchange without widening policy."""
  directory = root / 'packages/impl/bit2me'
  directory.mkdir()
  (directory / 'impl.toml').write_text(
    (root / 'packages/impl/fixture/impl.toml').read_text()
  )
  monkeypatch.setitem(consistency.CASES, 'bit2me', [])
  monkeypatch.setattr(sdk.accounts['local'], 'venue', 'bit2me')
  owner = await sdk.venue('local')
  exchange = await owner.exchange('')
  market = await exchange.market('BTC/USD')
  for obj in (owner, exchange, market):
    monkeypatch.setattr(obj, 'venue_id', 'bit2me')
  for obj in (exchange, market):
    monkeypatch.setattr(obj, 'exchange_id', 'spot')
  cast(AsyncMock, owner.exchanges).return_value = [
    {'id': 'spot', 'type': 'spot', 'name': 'Bit2Me'}
  ]
  catalogue.spot_instruments['bit2me'] = catalogue.spot_instruments.pop('fixture')
  catalogue.spot_instruments['bit2me']['BTC/USD']['exchange'] = 'spot'
  cast(AsyncMock, market.depth).return_value = Book(
    bids=[Book.Entry(Decimal(50), Decimal(1))],
    asks=[Book.Entry(Decimal(51), Decimal(1))],
  )
  return sdk


@pytest.mark.parametrize('sides', ['both', 'bid', 'ask'])
@pytest.mark.parametrize('price', [Decimal(99), Decimal(0), None])
async def test_bit2me_native_discrepancy_is_visible_not_passing(
  sides: str,
  price: Decimal | None,
  root: Path,
  bit2me_sdk: MarketSDK,
  catalogue: Catalogue,
):
  """Native stale, zero and absent quotes retain three failed comparison brackets."""
  exchange = await (await bit2me_sdk.venue('local')).exchange('spot')
  market = await exchange.market('BTC/USD')
  cast(AsyncMock, market.depth).return_value = Book(
    bids=[Book.Entry(Decimal(50), Decimal(1))] if sides != 'ask' else [],
    asks=[Book.Entry(Decimal(51), Decimal(1))] if sides != 'bid' else [],
  )

  async def tickers(markets: list[str] | None = None) -> dict[str, Ticker]:
    """Preserve upstream quote values and exact selection semantics."""
    return {
      key: Ticker(bid=price, ask=price)
      for key in (['BTC/USD'] if markets is None else markets)
    }

  cast(AsyncMock, exchange.tickers).side_effect = tickers
  report = Payload.model_validate(
    await collect(bit2me_sdk, 'local', 'bit2me', catalogue)
  )
  quote = next(check for check in report.checks if check.quotes)
  assert (quote.status, quote.code) == ('limitation', 'native_ticker_quotes')
  assert len(quote.quotes) == 3
  assert all(consistency.bracket_result(row) is False for row in quote.quotes)
  verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
  quote.status, quote.code = 'pass', 'ok'
  with pytest.raises(ValueError, match='bracket'):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


async def test_bit2me_limitation_cannot_hide_other_failures(
  root: Path, bit2me_sdk: MarketSDK, catalogue: Catalogue
):
  """Offline policy independently rejects corrupted or out-of-scope waivers."""
  report = Payload.model_validate(
    await collect(bit2me_sdk, 'local', 'bit2me', catalogue)
  )
  quote = next(check for check in report.checks if check.quotes)
  assert not consistency.native_ticker_limitation(
    'bit2me',
    quote.model_copy(update={'id': check_id('ticker_depth', 'other', 'BTC/USD')}),
  )
  for field, value in (
    ('ticker_ids_match', False),
    ('elapsed_seconds', 16.0),
    ('before_bid', None),
    ('before_bid', '0'),
    ('after_ask', 'NaN'),
    ('before_bid', '999'),
    ('bid', '-1'),
    ('ask', 'not-a-price'),
    ('ask', 'Infinity'),
    ('attempt', 2),
  ):
    original = quote.quotes[0]
    quote.quotes[0] = original.model_copy(update={field: value})
    with pytest.raises(ValueError):
      verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
    quote.quotes[0] = original
  for code in ('request_failed', 'dependency_failed'):
    invalid = report.model_copy(deep=True)
    row = next(check for check in invalid.checks if check.quotes)
    row.status = 'fail'
    row.code = code
    with pytest.raises(ValueError):
      verify_payload(invalid.model_dump(mode='json'), catalogue=catalogue, root=root)
  for other in (check for check in report.checks if not check.quotes):
    original_status, original_code = other.status, other.code
    other.status, other.code = 'limitation', 'native_ticker_quotes'
    with pytest.raises(ValueError):
      verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
    other.status, other.code = original_status, original_code
  quote.quotes.pop()
  with pytest.raises(ValueError):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


@pytest.mark.parametrize('side', ['bid', 'ask'])
async def test_bit2me_one_sided_limitation_rejects_invalid_books(
  side: str, root: Path, bit2me_sdk: MarketSDK, catalogue: Catalogue
):
  """Every bracket must retain the same valid, nonempty book-side inventory."""
  report = Payload.model_validate(
    await collect(bit2me_sdk, 'local', 'bit2me', catalogue)
  )
  quote = next(check for check in report.checks if check.quotes)
  absent = 'ask' if side == 'bid' else 'bid'
  for row in quote.quotes:
    setattr(row, f'before_{absent}', None)
    setattr(row, f'after_{absent}', None)
  verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
  for prefix in ('before', 'after'):
    for value in (None, '0', '-1', 'NaN', 'Infinity', 'bad'):
      invalid = report.model_copy(deep=True)
      check = next(item for item in invalid.checks if item.quotes)
      setattr(check.quotes[1], f'{prefix}_{side}', value)
      with pytest.raises(ValueError):
        verify_payload(invalid.model_dump(mode='json'), catalogue=catalogue, root=root)
  for replacement in ('both', 'opposite', 'empty'):
    invalid = report.model_copy(deep=True)
    check = next(item for item in invalid.checks if item.quotes)
    for row in check.quotes[1:]:
      for prefix in ('before', 'after'):
        setattr(
          row,
          f'{prefix}_{side}',
          ('50' if side == 'bid' else '51') if replacement == 'both' else None,
        )
        setattr(
          row,
          f'{prefix}_{absent}',
          None if replacement == 'empty' else ('51' if side == 'bid' else '50'),
        )
    with pytest.raises(ValueError):
      verify_payload(invalid.model_dump(mode='json'), catalogue=catalogue, root=root)
  for row in quote.quotes:
    row.before_bid = row.before_ask = row.after_bid = row.after_ask = None
  with pytest.raises(ValueError):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


async def test_previous_bit2me_policy_requires_fresh_evidence(
  root: Path, bit2me_sdk: MarketSDK, catalogue: Catalogue
):
  """Version four cannot attest the newly accepted one-sided observation shape."""
  report = await collect(bit2me_sdk, 'local', 'bit2me', catalogue)
  report['version'] = 4
  with pytest.raises(ValueError):
    verify_payload(report, catalogue=catalogue, root=root)


async def test_other_venues_cannot_claim_bit2me_limitation(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """A limitation label does not waive comparison policy for another venue."""
  report = Payload.model_validate(await payload(sdk, catalogue))
  quote = next(check for check in report.checks if check.quotes)
  quote.status, quote.code = 'limitation', 'native_ticker_quotes'
  with pytest.raises(ValueError):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


async def test_unexpected_unsupported_is_failure_not_exclusion(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """Only impl.toml policy, never a thrown exception, determines exclusions."""
  exchange = await (await sdk.venue('local')).exchange('')
  market = await exchange.market('BTC/USD')
  cast(AsyncMock, market.depth).side_effect = NotImplementedError(
    'sensitive upstream payload'
  )
  result = await payload(sdk, catalogue)
  assert 'sensitive' not in str(result)
  with pytest.raises(ValueError):
    verify_payload(result, catalogue=catalogue, root=root)


async def test_empty_book_diagnostics_do_not_invent_price_coverage(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """An empty exchange can be consistent without claiming any price evidence."""
  exchange = await (await sdk.venue('local')).exchange('')
  market = await exchange.market('BTC/USD')
  cast(AsyncMock, market.depth).return_value = Book()

  async def empty_tickers(markets: list[str] | None = None) -> dict[str, Ticker]:
    """Return exact requested IDs with no invented quotes."""
    return {key: Ticker() for key in (['BTC/USD'] if markets is None else markets)}

  cast(AsyncMock, exchange.tickers).side_effect = empty_tickers
  report = Payload.model_validate(await payload(sdk, catalogue))
  quote = next(check for check in report.checks if check.quotes)
  assert quote.status == 'unavailable'
  assert quote.code == 'empty_book'
  assert consistency.empty_book_observations(quote.quotes)
  verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


async def test_empty_sample_requires_complete_matching_observations(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """Empty-book exceptions require complete, timely, matching observations."""
  report = Payload.model_validate(await payload(sdk, catalogue))
  report.discovery[0].markets.append('EMPTY/USD')
  empty = consistency.Check(
    id=check_id('ticker_depth', '', 'EMPTY/USD'),
    status='unavailable',
    code='empty_book',
    quotes=[
      consistency.QuoteObservation(
        attempt=attempt, elapsed_seconds=1.0, ticker_ids_match=True
      )
      for attempt in range(1, consistency.RETRIES + 1)
    ],
  )
  report.checks.append(empty)
  verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
  for field, value in (
    ('ticker_ids_match', False),
    ('elapsed_seconds', 16.0),
    ('before_bid', '99'),
    ('ask', '101'),
    ('attempt', 2),
  ):
    original = empty.quotes[0]
    empty.quotes[0] = original.model_copy(update={field: value})
    with pytest.raises(ValueError):
      verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
    empty.quotes[0] = original
  empty.quotes.pop()
  with pytest.raises(ValueError):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


async def test_setup_failures_are_sanitized_diagnostics(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """A credential or setup failure does not leak an exception into saved evidence."""
  cast(AsyncMock, sdk.venue).side_effect = RuntimeError('secret-key=DO-NOT-LOG')
  result = await payload(sdk, catalogue)
  assert 'DO-NOT-LOG' not in str(result)
  with pytest.raises(ValueError):
    verify_payload(result, catalogue=catalogue, root=root)


async def test_quote_observations_are_verified(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """A saved pass label cannot override contradictory public observations."""
  report = Payload.model_validate(await payload(sdk, catalogue))
  quote = next(check for check in report.checks if check.quotes)
  assert quote.quotes[0].bid == '99'
  assert quote.quotes[0].before_ask == '101'
  quote.quotes[0].bid = '500'
  with pytest.raises(ValueError, match='bracket'):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


async def test_slow_brackets_are_unavailable(
  root: Path, sdk: MarketSDK, catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch
):
  """A price coincidence after a slow request does not pass the fixed time budget."""
  ticks = iter([0.0, 16.0, 20.0, 36.0, 40.0, 56.0])
  monkeypatch.setattr(consistency, 'monotonic', lambda: next(ticks))
  report = Payload.model_validate(await payload(sdk, catalogue))
  quote = next(check for check in report.checks if check.quotes)
  assert quote.status == 'unavailable'
  assert [row.elapsed_seconds for row in quote.quotes] == [16.0] * 3
  with pytest.raises(ValueError):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


@pytest.mark.parametrize('side', ['bid', 'ask'])
async def test_one_sided_books_compare_only_the_existing_side(
  side: str, root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """A sole one-sided sample qualifies without fabricating its absent side."""
  exchange = await (await sdk.venue('local')).exchange('')
  market = await exchange.market('BTC/USD')
  cast(AsyncMock, market.depth).return_value = Book(
    bids=[Book.Entry(Decimal(99), Decimal(1))] if side == 'bid' else [],
    asks=[Book.Entry(Decimal(101), Decimal(1))] if side == 'ask' else [],
  )

  async def tickers(markets: list[str] | None = None) -> dict[str, Ticker]:
    """Return precisely the observed side and exact selection IDs."""
    return {
      key: Ticker(
        bid=Decimal(99) if side == 'bid' else None,
        ask=Decimal(101) if side == 'ask' else None,
      )
      for key in (['BTC/USD'] if markets is None else markets)
    }

  cast(AsyncMock, exchange.tickers).side_effect = tickers
  report = Payload.model_validate(await payload(sdk, catalogue))
  verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
  quote = next(check for check in report.checks if check.quotes)
  assert quote.status == 'pass'
  setattr(quote.quotes[-1], side, '500')
  with pytest.raises(ValueError, match='bracket'):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


@pytest.mark.parametrize('value', ['0', '-1', 'NaN', 'Infinity', 'not-a-price'])
def test_invalid_existing_side_never_counts_as_empty(value: str):
  """Malformed prices fail even when the opposite side is consistently missing."""
  row = consistency.QuoteObservation(
    attempt=1,
    elapsed_seconds=1.0,
    ticker_ids_match=True,
    bid=value,
    before_bid='99',
    after_bid='99',
  )
  assert consistency.bracket_result(row) is False


async def test_delisted_quote_exclusions_keep_identity_and_verify_lifecycle(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """Only an explicit exact Catalogue lifecycle flag permits a quote exclusion."""
  catalogue.spot_instruments['fixture']['BTC/USD']['delisted'] = True
  report = Payload.model_validate(await payload(sdk, catalogue))
  quote = next(check for check in report.checks if 'ticker_depth' in check.id)
  assert (quote.status, quote.code, quote.quotes) == ('excluded', 'delisted', [])
  assert (
    next(check for check in report.checks if 'market_identity' in check.id).status
    == 'pass'
  )
  exchange = await (await sdk.venue('local')).exchange('')
  market = await exchange.market('BTC/USD')
  cast(AsyncMock, market.depth).assert_not_awaited()
  verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
  quote.code = 'unsupported'
  with pytest.raises(ValueError, match='Delisted'):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
  quote.code = 'delisted'
  catalogue.spot_instruments['fixture']['BTC/USD']['exchange'] = 'different'
  with pytest.raises(ValueError):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


async def test_two_sided_policy_reports_require_fresh_qualification(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """Payload version 2 cannot be relabeled as the new liquidity-independent policy."""
  result = await payload(sdk, catalogue)
  result['version'] = 2
  with pytest.raises(ValueError):
    verify_payload(result, catalogue=catalogue, root=root)


async def test_policy_exclusions_are_explicit_and_rechecked(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """A later policy change invalidates evidence that excluded the newly required read."""
  path = root / 'packages' / 'impl' / 'fixture' / 'impl.toml'
  path.write_text(
    '[support.market]\nsupport="partial"\nauth=false\nmethods=["rules"]\n'
  )
  result = await payload(sdk, catalogue)
  report = Payload.model_validate(result)
  excluded = next(check for check in report.checks if check.status == 'excluded')
  assert excluded.id in {
    check_id('tickers', '', selection) for selection in ('bulk', 'selected', 'empty')
  } | {check_id('ticker_depth', '', 'BTC/USD')}
  verify_payload(result, catalogue=catalogue, root=root)
  path.write_text('[support.market]\nsupport="full"\nauth=false\n')
  with pytest.raises(ValueError):
    verify_payload(result, catalogue=catalogue, root=root)


async def test_wrong_account_venue_is_not_mainnet_evidence(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """An account alias may be arbitrary, but its configured venue must match exactly."""
  cast(SimpleNamespace, sdk.accounts['local']).venue = 'fixture_testnet'
  with pytest.raises(ValueError):
    verify_payload(await payload(sdk, catalogue), catalogue=catalogue, root=root)


async def test_perp_stats_checks_exact_requested_ids(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """Perpetual bulk, selected and empty stats are independently required checks."""
  owner = await sdk.venue('local')
  spot = await owner.exchange('')
  perp = Mock(spec=PerpExchange)
  perp.venue_id = 'fixture'
  perp.exchange_id = ''
  perp.market = spot.market
  perp.markets = spot.markets
  perp.tickers = spot.tickers

  async def stats(markets: list[str] | None = None) -> dict[str, PerpStats]:
    """Return a deterministic public stats row for each exact requested key."""
    return {
      key: PerpStats(index=Decimal(100))
      for key in (['BTC/USD'] if markets is None else markets)
    }

  perp.perp_stats = AsyncMock(side_effect=stats)
  cast(AsyncMock, owner.exchange).return_value = perp
  cast(AsyncMock, owner.exchanges).return_value = [
    {'id': '', 'type': 'perp', 'name': 'Perp'}
  ]
  catalogue.spot_instruments = {}
  path = root / 'packages' / 'impl' / 'fixture' / 'impl.toml'
  path.write_text('[support.market]\nsupport="full"\nauth=false\n')
  result = await payload(sdk, catalogue)
  verify_payload(result, catalogue=catalogue, root=root)
  report = Payload.model_validate(result)
  assert {check.id for check in report.checks if 'perp_stats' in check.id} == {
    check_id('perp_stats', '', selection) for selection in ('bulk', 'selected', 'empty')
  }
  perp.perp_stats.side_effect = None
  perp.perp_stats.return_value = {'UNRELATED': PerpStats(index=Decimal(100))}
  with pytest.raises(ValueError):
    verify_payload(await payload(sdk, catalogue), catalogue=catalogue, root=root)


async def test_retired_exchange_requires_explicit_catalogue_delisting(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """Missing retired exchanges only leave qualification after reviewed delisting."""
  catalogue.perpetual_instruments['fixture'] = {
    'BTCUSD': {
      'exchange': 'coin-classic',
      'base': 'bitcoin',
      'quote': 'dollar',
      'settlement': 'bitcoin',
    },
  }
  with pytest.raises(ValueError):
    verify_payload(await payload(sdk, catalogue), catalogue=catalogue, root=root)
  catalogue.perpetual_instruments['fixture']['BTCUSD']['delisted'] = True
  verify_payload(await payload(sdk, catalogue), catalogue=catalogue, root=root)


@pytest.fixture
async def mexc_missing_sdk(
  root: Path, sdk: MarketSDK, catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch
) -> MarketSDK:
  """A missing index on one discovered instrument leaves other markets readable."""
  directory = root / 'packages/impl/mexc'
  directory.mkdir()
  (directory / 'impl.toml').write_text('[support.market]\nsupport="full"\nauth=false\n')
  monkeypatch.setattr(sdk.accounts['local'], 'venue', 'mexc')
  owner = await sdk.venue('local')
  monkeypatch.setattr(owner, 'venue_id', 'mexc')
  symbols = ['AAA_USDT', 'BBB_USDT', 'CCC_USDT', 'BTC_USDT', 'KOKUSAISTOCK_USDT']
  perp = Mock(spec=PerpExchange)
  perp.venue_id, perp.exchange_id = 'mexc', 'perp'
  perp.markets = AsyncMock(return_value=symbols)

  async def market(symbol: str):
    """Supply exact public identities and matching books for sampled markets."""
    return SimpleNamespace(
      venue_id='mexc',
      exchange_id='perp',
      market_id=symbol,
      depth=AsyncMock(
        return_value=Book(
          bids=[Book.Entry(Decimal(99), Decimal(1))],
          asks=[Book.Entry(Decimal(101), Decimal(1))],
        )
      ),
    )

  async def tickers(markets: list[str] | None = None) -> dict[str, Ticker]:
    """Missing index data does not prevent ticker reads."""
    return {
      key: Ticker(bid=Decimal(99), ask=Decimal(101))
      for key in (symbols if markets is None else markets)
    }

  async def stats(markets: list[str] | None = None) -> dict[str, PerpStats]:
    """Raise the structured error only when the unavailable market is requested."""
    selected = symbols if markets is None else markets
    if 'KOKUSAISTOCK_USDT' in selected:
      raise MissingData(
        'Index unavailable', market_id='KOKUSAISTOCK_USDT', field='index'
      )
    return {key: PerpStats(index=Decimal(100)) for key in selected}

  perp.market = AsyncMock(side_effect=market)
  perp.tickers = AsyncMock(side_effect=tickers)
  perp.perp_stats = AsyncMock(side_effect=stats)
  cast(AsyncMock, owner.exchange).return_value = perp
  cast(AsyncMock, owner.exchanges).return_value = [
    {'id': 'perp', 'type': 'perp', 'name': 'Perpetuals'}
  ]
  catalogue.spot_instruments = {}
  return sdk


async def test_mexc_missing_index_exclusion_checks_remaining_markets(
  root: Path, mexc_missing_sdk: MarketSDK, catalogue: Catalogue
):
  """The known failure qualifies only with an exact read of every remaining market."""
  result = await collect(mexc_missing_sdk, 'local', 'mexc', catalogue)
  verify_payload(result, catalogue=catalogue, root=root)
  report = Payload.model_validate(result)
  bulk = next(
    check
    for check in report.checks
    if check.id == check_id('perp_stats', 'perp', 'bulk')
  )
  assert (bulk.status, bulk.code) == ('excluded', 'missing_index')
  assert bulk.missing_data is not None
  assert set(bulk.missing_data.returned_market_ids) == {
    'AAA_USDT',
    'BBB_USDT',
    'CCC_USDT',
    'BTC_USDT',
  }
  for mutation in (
    'field',
    'market',
    'coverage',
    'status',
    'selection',
    'venue',
    'version',
  ):
    altered = report.model_copy(deep=True)
    check = next(check for check in altered.checks if check.id == bulk.id)
    assert check.missing_data is not None
    if mutation == 'field':
      check.missing_data.field = 'funding'
    elif mutation == 'market':
      check.missing_data.market_id = 'BTC_USDT'
    elif mutation == 'coverage':
      check.missing_data.returned_market_ids.pop()
    elif mutation == 'status':
      check.status = 'pass'
    elif mutation == 'selection':
      check.id = check_id('perp_stats', 'perp', 'selected')
    elif mutation == 'venue':
      altered.venue = 'fixture'
    payload = altered.model_dump(mode='json')
    if mutation == 'version':
      payload['version'] = 5
    with pytest.raises(ValueError):
      verify_payload(payload, catalogue=catalogue, root=root)


@pytest.mark.parametrize('failure', ['api', 'field', 'market', 'remaining'])
async def test_missing_data_cannot_waive_unrelated_failures(
  failure: str, root: Path, mexc_missing_sdk: MarketSDK, catalogue: Catalogue
):
  """General API failures, other omissions and failed follow-up reads remain blocking."""
  owner = await mexc_missing_sdk.venue('local')
  exchange = await owner.exchange('perp')
  assert isinstance(exchange, PerpExchange)
  stats = cast(AsyncMock, exchange.perp_stats)
  if failure == 'api':
    stats.side_effect = ApiError('Unavailable')
  elif failure == 'field':
    stats.side_effect = MissingData(
      'Unavailable', market_id='KOKUSAISTOCK_USDT', field='funding'
    )
  elif failure == 'market':
    stats.side_effect = MissingData('Unavailable', market_id='BTC_USDT', field='index')
  else:
    stats.side_effect = [
      MissingData('Unavailable', market_id='KOKUSAISTOCK_USDT', field='index'),
      ApiError('Follow-up failed'),
      {'BTC_USDT': PerpStats(index=Decimal(100))},
      {},
    ]
  result = await collect(mexc_missing_sdk, 'local', 'mexc', catalogue)
  with pytest.raises(ValueError):
    verify_payload(result, catalogue=catalogue, root=root)


@pytest.fixture
async def extended_sdk(
  root: Path, sdk: MarketSDK, catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch
) -> MarketSDK:
  """Exercise Extended's approved exchange, with an RFQ market whose indicative
  ticker sits inside its wider RFQ quotes."""
  directory = root / 'packages/impl/extended'
  directory.mkdir()
  (directory / 'impl.toml').write_text(
    (root / 'packages/impl/fixture/impl.toml').read_text()
  )
  monkeypatch.setitem(consistency.CASES, 'extended', [])
  monkeypatch.setattr(sdk.accounts['local'], 'venue', 'extended')
  owner = await sdk.venue('local')
  exchange = await owner.exchange('')
  market = await exchange.market('BTC/USD')
  for obj in (owner, exchange, market):
    monkeypatch.setattr(obj, 'venue_id', 'extended')
  for obj in (exchange, market):
    monkeypatch.setattr(obj, 'exchange_id', 'perp')
  cast(AsyncMock, owner.exchanges).return_value = [
    {'id': 'perp', 'type': 'spot', 'name': 'Extended'}
  ]
  catalogue.spot_instruments['extended'] = catalogue.spot_instruments.pop('fixture')
  catalogue.spot_instruments['extended']['BTC/USD']['exchange'] = 'perp'
  cast(AsyncMock, market.depth).return_value = Book(
    bids=[Book.Entry(Decimal(90), Decimal(1))],
    asks=[Book.Entry(Decimal(110), Decimal(1))],
  )
  cast(AsyncMock, market.rules).return_value = SimpleNamespace(details={'is_rfq': True})
  return sdk


async def extended_report(sdk: MarketSDK, catalogue: Catalogue) -> Payload:
  """Collect the Extended fixture."""
  return Payload.model_validate(await collect(sdk, 'local', 'extended', catalogue))


async def test_extended_rfq_ticker_is_a_visible_limitation(
  root: Path, extended_sdk: MarketSDK, catalogue: Catalogue
):
  """An RFQ market's indicative ticker against its quotes is a limitation, recorded
  with the RFQ flag the offline verifier requires (ADR 0048)."""
  report = await extended_report(extended_sdk, catalogue)
  quote = next(check for check in report.checks if check.quotes)
  assert (quote.status, quote.code, quote.rfq) == (
    'limitation',
    'native_ticker_quotes',
    True,
  )
  assert all(consistency.bracket_result(row) is False for row in quote.quotes)
  verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
  for rfq in (False, None):
    quote.rfq = rfq
    with pytest.raises(ValueError):
      verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


@pytest.mark.parametrize('rules', [{'is_rfq': False}, {}, ApiError('down')])
async def test_extended_order_book_markets_must_match(
  rules: object, root: Path, extended_sdk: MarketSDK, catalogue: Catalogue
):
  """A mismatch on an order-book market, or one whose RFQ flag cannot be read, fails."""
  exchange = await (await extended_sdk.venue('local')).exchange('perp')
  market = await exchange.market('BTC/USD')
  if isinstance(rules, Exception):
    cast(AsyncMock, market.rules).side_effect = rules
  else:
    cast(AsyncMock, market.rules).return_value = SimpleNamespace(details=rules)
  report = await extended_report(extended_sdk, catalogue)
  quote = next(check for check in report.checks if check.quotes)
  assert (quote.status, quote.code) == ('fail', 'mismatch')
  with pytest.raises(ValueError):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


async def test_only_rfq_venues_record_an_rfq_flag(
  root: Path, sdk: MarketSDK, catalogue: Catalogue
):
  """Another venue's check carrying the flag is rejected, not ignored."""
  report = Payload.model_validate(await payload(sdk, catalogue))
  quote = next(check for check in report.checks if check.quotes)
  quote.rfq = True
  with pytest.raises(ValueError, match='RFQ'):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


@pytest.fixture(params=['risex', 'pacifica', 'backpack', 'phoenix'])
def quoteless(request: pytest.FixtureRequest) -> str:
  """A venue whose tickers carry no best bid or ask."""
  return request.param


@pytest.fixture
async def quoteless_sdk(
  quoteless: str,
  root: Path,
  sdk: MarketSDK,
  catalogue: Catalogue,
  monkeypatch: pytest.MonkeyPatch,
) -> MarketSDK:
  """Exercise the venue's approved exchange with its tickers without a quote."""
  directory = root / 'packages/impl' / quoteless
  directory.mkdir()
  (directory / 'impl.toml').write_text(
    (root / 'packages/impl/fixture/impl.toml').read_text()
  )
  monkeypatch.setitem(consistency.CASES, quoteless, [])
  monkeypatch.setattr(sdk.accounts['local'], 'venue', quoteless)
  owner = await sdk.venue('local')
  exchange = await owner.exchange('')
  market = await exchange.market('BTC/USD')
  for obj in (owner, exchange, market):
    monkeypatch.setattr(obj, 'venue_id', quoteless)
  for obj in (exchange, market):
    monkeypatch.setattr(obj, 'exchange_id', 'perp')
  cast(AsyncMock, owner.exchanges).return_value = [
    {'id': 'perp', 'type': 'spot', 'name': quoteless}
  ]
  catalogue.spot_instruments[quoteless] = catalogue.spot_instruments.pop('fixture')
  catalogue.spot_instruments[quoteless]['BTC/USD']['exchange'] = 'perp'

  async def tickers(markets: list[str] | None = None) -> dict[str, Ticker]:
    """No bid or ask, as the venue's market data publishes."""
    keys = ['BTC/USD'] if markets is None else markets
    return {key: Ticker(last=Decimal(100)) for key in keys}

  cast(AsyncMock, exchange.tickers).side_effect = tickers
  return sdk


async def test_quoteless_ticker_is_a_visible_limitation(
  root: Path, quoteless: str, quoteless_sdk: MarketSDK, catalogue: Catalogue
):
  """A ticker without bid and ask against a live book is a limitation (ADRs
  0067/0085/0092)."""
  report = Payload.model_validate(
    await collect(quoteless_sdk, 'local', quoteless, catalogue)
  )
  quote = next(check for check in report.checks if check.quotes)
  assert (quote.status, quote.code, quote.rfq) == (
    'limitation',
    'native_ticker_quotes',
    None,
  )
  assert all(consistency.bracket_result(row) is False for row in quote.quotes)
  verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
  for field in ('bid', 'ask'):
    original = quote.quotes[1]
    quote.quotes[1] = original.model_copy(update={field: '99'})
    with pytest.raises(ValueError):
      verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
    quote.quotes[1] = original
  spot = quote.model_copy(update={'id': check_id('ticker_depth', 'spot', 'BTC/USD')})
  assert consistency.native_ticker_limitation(quoteless, spot) == (
    quoteless in ('pacifica', 'backpack')
  )


async def test_quoteless_venue_ticker_prices_must_match(
  root: Path, quoteless: str, quoteless_sdk: MarketSDK, catalogue: Catalogue
):
  """A ticker that does quote a side is compared like any other venue's."""
  exchange = await (await quoteless_sdk.venue('local')).exchange('perp')

  async def tickers(markets: list[str] | None = None) -> dict[str, Ticker]:
    """A quoted ticker far from the book."""
    keys = ['BTC/USD'] if markets is None else markets
    return {key: Ticker(bid=Decimal(10), ask=Decimal(20)) for key in keys}

  cast(AsyncMock, exchange.tickers).side_effect = tickers
  report = Payload.model_validate(
    await collect(quoteless_sdk, 'local', quoteless, catalogue)
  )
  quote = next(check for check in report.checks if check.quotes)
  assert (quote.status, quote.code) == ('fail', 'mismatch')
  with pytest.raises(ValueError):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)


@pytest.mark.parametrize('venue', ['gtrade', 'gmx'])
def test_quoteless_ticker_limitation_is_narrow(venue: str):
  """gTrade and GMX tickers without a bid and ask qualify on the served exchange only
  (ADRs 0087/0093)."""
  book = {
    'before_bid': '99',
    'before_ask': '101',
    'after_bid': '99',
    'after_ask': '101',
  }
  check = consistency.Check(
    id=check_id('ticker_depth', 'arbitrum-usdc', 'arbitrum-usdc:BTC/USD'),
    status='fail',
    code='mismatch',
    quotes=[
      consistency.QuoteObservation(
        attempt=attempt, elapsed_seconds=1.0, ticker_ids_match=True, **book
      )
      for attempt in (1, 2, 3)
    ],
  )
  assert consistency.native_ticker_limitation(venue, check)
  assert not consistency.native_ticker_limitation('kraken', check)
  quoted = check.quotes[1].model_copy(update={'bid': '50', 'ask': '51'})
  assert not consistency.native_ticker_limitation(
    venue,
    check.model_copy(update={'quotes': [check.quotes[0], quoted, check.quotes[2]]}),
  )
  other = check_id('ticker_depth', 'base-usdc', 'base-usdc:BTC/USD')
  assert not consistency.native_ticker_limitation(
    venue, check.model_copy(update={'id': other})
  )


GATE_TICKERS: dict[str, tuple[str | None, str | None, bool]] = {
  'inside': ('99.8', '100.2', True),
  'one side equal': ('98', '100', True),
  'worse within the tolerance': ('97.6', '100', True),
  'bid below': ('97.4', '100', False),
  'ask above': ('100', '102.6', False),
  'crossed': ('100.1', '100', False),
  'locked': ('100', '100', False),
  'no bid': (None, '100', False),
  'no ask': ('100', None, False),
  'zero bid': ('0', '100', False),
  'not a number': ('NaN', '100', False),
}
"""Ticker bid and ask against a book of 98 and 102, and whether ADR 0095 covers them."""


def gate_check(
  exchange: str, *quotes: tuple[str | None, str | None]
) -> consistency.Check:
  """A failed Gate quote check, with one ticker per bracket against a book of 98 and 102."""
  return consistency.Check(
    id=check_id('ticker_depth', exchange, 'BTC_USDT'),
    status='fail',
    code='mismatch',
    quotes=[
      consistency.QuoteObservation(
        attempt=attempt,
        elapsed_seconds=1.0,
        ticker_ids_match=True,
        bid=bid,
        ask=ask,
        before_bid='98',
        before_ask='102',
        after_bid='98',
        after_ask='102',
      )
      for attempt, (bid, ask) in enumerate(quotes, start=1)
    ],
  )


@pytest.mark.parametrize('exchange', ['spot', 'perp'])
@pytest.mark.parametrize(
  ('bid', 'ask', 'covered'), GATE_TICKERS.values(), ids=GATE_TICKERS
)
def test_gate_tickers_may_only_beat_the_book(
  exchange: str, bid: str | None, ask: str | None, covered: bool
):
  """A Gate ticker inside the book's spread is a limitation; one side worse than the book,
  in any bracket, still blocks (ADR 0095)."""
  inside = ('99.8', '100.2')
  check = gate_check(exchange, inside, (bid, ask), inside)
  assert consistency.native_ticker_limitation('gate', check) is covered
  assert not consistency.native_ticker_limitation('kraken', check)


def test_gate_limitation_needs_a_failed_two_sided_comparison():
  """A ticker equal to the book passes on its own, and a one-sided book has no spread."""
  inside = ('99.8', '100.2')
  equal = gate_check('spot', inside, ('98', '102'), inside)
  assert consistency.bracket_result(equal.quotes[1]) is True
  assert not consistency.native_ticker_limitation('gate', equal)
  one_sided = gate_check('spot', inside, inside, inside)
  one_sided.quotes = [
    row.model_copy(update={'before_ask': None, 'after_ask': None})
    for row in one_sided.quotes
  ]
  assert not consistency.native_ticker_limitation('gate', one_sided)
  assert not consistency.native_ticker_limitation(
    'gate', gate_check('delivery', inside, inside, inside)
  )


def test_market_exclusions_name_each_market():
  """A new gTrade pair not quoted in USD is not excluded."""
  excluded = consistency.catalogue_excluded
  assert excluded('gtrade', 'perp', 'arbitrum-usdc', 'arbitrum-usdc:USD/JPY')
  assert not excluded('gtrade', 'perp', 'arbitrum-usdc', 'arbitrum-usdc:EUR/CHF')
  assert not excluded('gtrade', 'perp', 'arbitrum-usdc', 'arbitrum-usdc:BTC/USD')
  assert not excluded('kraken', 'perp', 'arbitrum-usdc', 'arbitrum-usdc:USD/JPY')


def test_gtrade_samples_markets_that_never_close():
  """The named samples stay required even when discovery lacks them; no other venue has any."""
  markets = ['arbitrum-usdc:AAPL/USD', 'arbitrum-usdc:BTC/USD', 'x', 'y', 'z']
  item = consistency.Discovery(exchange='arbitrum-usdc', kind='perp', markets=markets)
  assert consistency.samples('gtrade', item) == [
    'arbitrum-usdc:1000BONK/USD',
    'arbitrum-usdc:AAVE/USD',
    'arbitrum-usdc:BTC/USD',
    'arbitrum-usdc:ETH/USD',
  ]
  assert consistency.samples('fixture', item) == sorted(markets)[:3]
  assert {venue for venue, _ in consistency.SAMPLE_MARKETS} == {'gtrade'}


@pytest.fixture
async def margin_trade_sdk(
  root: Path, sdk: MarketSDK, catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch
) -> MarketSDK:
  """margin.trade perp: a ticker bid at 1 that `l2Book` omits, a matching ask."""
  directory = root / 'packages/impl/margin-trade'
  directory.mkdir()
  (directory / 'impl.toml').write_text(
    (root / 'packages/impl/fixture/impl.toml').read_text()
  )
  monkeypatch.setitem(consistency.CASES, 'margin-trade', [])
  monkeypatch.setattr(sdk.accounts['local'], 'venue', 'margin-trade')
  owner = await sdk.venue('local')
  exchange = await owner.exchange('')
  market = await exchange.market('BTC/USD')
  for obj in (owner, exchange, market):
    monkeypatch.setattr(obj, 'venue_id', 'margin-trade')
  for obj in (exchange, market):
    monkeypatch.setattr(obj, 'exchange_id', 'perp')
  cast(AsyncMock, owner.exchanges).return_value = [
    {'id': 'perp', 'type': 'spot', 'name': 'margin.trade'}
  ]
  catalogue.spot_instruments['margin-trade'] = catalogue.spot_instruments.pop('fixture')
  catalogue.spot_instruments['margin-trade']['BTC/USD']['exchange'] = 'perp'
  cast(AsyncMock, market.depth).return_value = Book(
    bids=[], asks=[Book.Entry(Decimal(100000), Decimal('0.00001'))]
  )

  async def tickers(markets: list[str] | None = None) -> dict[str, Ticker]:
    """The CoinGecko feed's top of book, with the bid `l2Book` leaves out."""
    keys = ['BTC/USD'] if markets is None else markets
    return {key: Ticker(bid=Decimal(1), ask=Decimal(100000)) for key in keys}

  cast(AsyncMock, exchange.tickers).side_effect = tickers
  return sdk


async def test_margin_trade_hidden_book_side_is_a_visible_limitation(
  root: Path, margin_trade_sdk: MarketSDK, catalogue: Catalogue
):
  """A ticker side the book omits, the shown side matching, is a limitation (ADR 0077)."""
  report = Payload.model_validate(
    await collect(margin_trade_sdk, 'local', 'margin-trade', catalogue)
  )
  quote = next(check for check in report.checks if check.quotes)
  assert (quote.status, quote.code) == ('limitation', 'native_ticker_quotes')
  assert all(consistency.bracket_result(row) is False for row in quote.quotes)
  verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
  for field, value in (
    ('ask', '90000'),
    ('ask', None),
    ('bid', None),
    ('bid', '100001'),
    ('bid', 'NaN'),
    ('bid', '-1'),
    ('bid', '0'),
    ('bid', 'Infinity'),
  ):
    original = quote.quotes[1]
    quote.quotes[1] = original.model_copy(update={field: value})
    with pytest.raises(ValueError):
      verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
    quote.quotes[1] = original
  assert not consistency.native_ticker_limitation(
    'margin-trade',
    quote.model_copy(update={'id': check_id('ticker_depth', 'spot', 'BTC/USD')}),
  )


async def test_margin_trade_shown_book_sides_must_match(
  root: Path, margin_trade_sdk: MarketSDK, catalogue: Catalogue
):
  """With both book sides shown, a margin.trade ticker mismatch still blocks."""
  exchange = await (await margin_trade_sdk.venue('local')).exchange('perp')
  market = await exchange.market('BTC/USD')
  cast(AsyncMock, market.depth).return_value = Book(
    bids=[Book.Entry(Decimal(50), Decimal(1))],
    asks=[Book.Entry(Decimal(51), Decimal(1))],
  )
  report = Payload.model_validate(
    await collect(margin_trade_sdk, 'local', 'margin-trade', catalogue)
  )
  quote = next(check for check in report.checks if check.quotes)
  assert (quote.status, quote.code) == ('fail', 'mismatch')
  with pytest.raises(ValueError):
    verify_payload(report.model_dump(mode='json'), catalogue=catalogue, root=root)
