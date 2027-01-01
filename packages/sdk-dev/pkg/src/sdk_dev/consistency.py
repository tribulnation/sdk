"""Read-only, venue-local market consistency checks with exhaustive offline coverage."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Collection
from decimal import Decimal, InvalidOperation
from pathlib import Path
from time import monotonic

from pydantic import BaseModel, ConfigDict, Field
from typing_extensions import Literal, TypeVar, cast
from tribulnation.catalogue import Catalogue
from tribulnation.sdk import MissingData
from tribulnation.sdk.impl.market import MarketSDK
from tribulnation.sdk.market import Exchange, Market, MarginExchange, PerpExchange

from .failure_log import failures
from .integration.market.support import CASES
from .repo import CONTRACT_DIR, repo_root
from .support import is_testnet, load_impl_files, load_method_kinds

VERSION = 6
REQUEST_TIMEOUT = 120
BRACKET_SECONDS = 15
TOLERANCE = Decimal('0.005')
RETRIES = 3
T = TypeVar('T')
Kind = Literal['spot', 'margin', 'perp']
Status = Literal['pass', 'fail', 'unavailable', 'excluded', 'deferred', 'limitation']

# Reviewed native ticker quote limitations, by venue and exchange: Bit2Me spot's stale
# or zero tickers (ADRs 0014/0022), Extended's indicative RFQ tickers (ADR 0048),
# RISEx's, Pacifica's, gTrade's, Phoenix's, GMX's and Backpack's tickers without a top of
# book (ADRs 0067/0085/0087/0092/0093/0094), margin.trade's ticker sides its `l2Book`
# omits (ADR 0077) and Gate's tickers quoting inside the book's spread (ADR 0095).
NATIVE_TICKER_SCOPES = frozenset(
  {
    ('bit2me', 'spot'),
    ('extended', 'perp'),
    ('margin-trade', 'perp'),
    ('risex', 'perp'),
    ('pacifica', 'spot'),
    ('pacifica', 'perp'),
    ('backpack', 'spot'),
    ('backpack', 'perp'),
    ('gtrade', 'arbitrum-usdc'),
    ('gmx', 'arbitrum-usdc'),
    ('gate', 'spot'),
    ('gate', 'perp'),
    ('phoenix', 'perp'),
  }
)
RFQ_VENUES = frozenset({'extended'})
"""Venues whose native ticker limitation covers RFQ markets only, read from
`rules().details['is_rfq']` (ADR 0048)."""
QUOTELESS_TICKER_VENUES = frozenset(
  {'risex', 'pacifica', 'backpack', 'gtrade', 'gmx', 'phoenix'}
)
"""Venues whose native ticker limitation covers missing ticker sides only: their
tickers publish no best bid or ask (ADRs 0067/0085/0087/0092/0093/0094)."""
HIDDEN_LEVEL_VENUES = frozenset({'margin-trade'})
"""Venues whose native ticker limitation covers only ticker sides the book omits: every
side the book shows must match the ticker (ADR 0077)."""
INSIDE_SPREAD_VENUES = frozenset({'gate'})
"""Venues whose native ticker limitation covers only tickers that quote better prices than
the book: a side worse than the book's must still match it (ADR 0095)."""

# Bitget UTA coin is an explicitly deferred product, and Coinbase INTX perpetuals were
# dropped ahead of their Advanced Trade retirement (ADR 0031). gTrade and GMX serve
# USDC on Arbitrum only: every other chain and collateral is a separate exchange. GMX's
# `perp` is left out too: its rows are indexes, not markets, and each pool of an index has
# its own ID.
# Keep their Catalogue rows visible as exclusions; never infer scope from discovery
# failures or automatically exclude other unrecognized exchange IDs.
CATALOGUE_EXCLUSIONS = frozenset(
  {
    ('bitget', 'perp', 'coin'),
    ('coinbase', 'perp', 'intx'),
    ('gmx', 'perp', 'arbitrum-arb'),
    ('gmx', 'perp', 'arbitrum-btc'),
    ('gmx', 'perp', 'arbitrum-gmx'),
    ('gmx', 'perp', 'arbitrum-sol'),
    ('gmx', 'perp', 'arbitrum-tbtc'),
    ('gmx', 'perp', 'arbitrum-usde'),
    ('gmx', 'perp', 'arbitrum-usdg'),
    ('gmx', 'perp', 'arbitrum-weth'),
    ('gmx', 'perp', 'avalanche-btc'),
    ('gmx', 'perp', 'avalanche-eth'),
    ('gmx', 'perp', 'avalanche-usdc'),
    ('gmx', 'perp', 'avalanche-usdt'),
    ('gmx', 'perp', 'avalanche-wavax'),
    ('gmx', 'perp', 'avalanche-xaut0'),
    ('gmx', 'perp', 'megaeth-usdm'),
    ('gmx', 'perp', 'perp'),
    ('gtrade', 'perp', 'arbitrum-dai'),
    ('gtrade', 'perp', 'arbitrum-gns'),
    ('gtrade', 'perp', 'arbitrum-weth'),
    ('gtrade', 'perp', 'base-btcusd'),
    ('gtrade', 'perp', 'base-usdc'),
    ('gtrade', 'perp', 'megaeth-usdm'),
    ('gtrade', 'perp', 'polygon-dai'),
    ('gtrade', 'perp', 'polygon-usdc'),
    ('gtrade', 'perp', 'polygon-weth'),
  }
)
CATALOGUE_MARKET_EXCLUSIONS = frozenset(
  {
    ('gtrade', 'perp', 'arbitrum-usdc:EUR/AUD'),
    ('gtrade', 'perp', 'arbitrum-usdc:GBP/CAD'),
    ('gtrade', 'perp', 'arbitrum-usdc:GBP/JPY'),
    ('gtrade', 'perp', 'arbitrum-usdc:USD/CAD'),
    ('gtrade', 'perp', 'arbitrum-usdc:USD/CNH'),
    ('gtrade', 'perp', 'arbitrum-usdc:USD/JPY'),
    ('gtrade', 'perp', 'arbitrum-usdc:USD/SGD'),
  }
)
"""Markets left out of an exchange the SDK serves, each by name so that a new one still
fails: gTrade sizes pairs not quoted in USD in USD notional, so the adapter omits them."""


class StrictModel(BaseModel):
  """Reject coercions and undeclared fields in saved evidence."""

  model_config = ConfigDict(extra='forbid', strict=True)


class Discovery(StrictModel):
  """Public exchange identity and its complete discovered market inventory."""

  exchange: str
  kind: Kind
  markets: list[str]


class QuoteObservation(StrictModel):
  """One public quote bracket, retaining enough information to recompute its result."""

  attempt: int = Field(ge=1, le=RETRIES)
  elapsed_seconds: float = Field(ge=0, allow_inf_nan=False)
  ticker_ids_match: bool
  bid: str | None = None
  ask: str | None = None
  before_bid: str | None = None
  before_ask: str | None = None
  after_bid: str | None = None
  after_ask: str | None = None


class MissingDataObservation(StrictModel):
  """An approved unavailable field and the exact IDs returned by the remaining read."""

  market_id: str
  field: str
  returned_market_ids: list[str]


class Check(StrictModel):
  """A sanitized outcome: no exception text or account API payloads."""

  id: str
  status: Status
  code: Literal[
    'ok',
    'mismatch',
    'request_failed',
    'unavailable',
    'empty_book',
    'unsupported',
    'dependency_failed',
    'coverage_deferred',
    'delisted',
    'native_ticker_quotes',
    'missing_index',
  ]
  quotes: list[QuoteObservation] = Field(default_factory=list[QuoteObservation])
  missing_data: MissingDataObservation | None = None
  rfq: bool | None = None
  """An `RFQ_VENUES` quote check's market trades by RFQ (`rules().details['is_rfq']`);
  `None` everywhere else."""


class Payload(StrictModel):
  """One mainnet venue's discovery and deterministic check inventory."""

  version: Literal[6] = VERSION
  venue: str
  account_id: str
  discovery: list[Discovery]
  checks: list[Check]


def check_id(*parts: str) -> str:
  """Encode opaque IDs without ambiguities from colons or empty exchange IDs."""
  return json.dumps(parts, ensure_ascii=True, separators=(',', ':'))


def methods(root: Path, venue: str) -> set[str]:
  """Resolve supported read methods only from the committed implementation policy."""
  entry = load_impl_files(root / 'packages' / 'impl').get(venue)
  support = entry.support.get('market') if entry is not None else None
  if support is None or support.support == 'none' or is_testnet(venue):
    raise ValueError('Venue has no mainnet market consistency scope')
  kinds = load_method_kinds(root / CONTRACT_DIR / 'market.yml')
  reads = {'rules', 'depth', 'tickers', 'perp_stats', *(support.methods or ())}
  return {method for method in reads if support.declares(method, kinds.get(method))}


def catalogue_rows(catalogue: Catalogue, venue: str):
  """Yield every active in-scope instrument without normalizing its opaque ID."""
  for kind, table in (
    ('spot', catalogue.spot_instruments),
    ('perp', catalogue.perpetual_instruments),
  ):
    for market_id, row in sorted(table.get(venue, {}).items()):
      if not row.get('delisted', False):
        yield kind, market_id, row


SAMPLE_MARKETS = {
  ('gtrade', 'arbitrum-usdc'): (
    'arbitrum-usdc:1000BONK/USD',
    'arbitrum-usdc:AAVE/USD',
    'arbitrum-usdc:ETH/USD',
  )
}
"""Named samples instead of an exchange's first three markets: gTrade's stocks and forex
have no price while their session is closed, so these crypto markets trade around the clock."""


def samples(venue: str, item: Discovery) -> list[str]:
  """Select deterministic coverage plus all established reference markets."""
  selected = set(SAMPLE_MARKETS.get((venue, item.exchange), sorted(item.markets)[:3]))
  for case in CASES.get(venue, []):
    exchange, market = case.market_id.split(':', 1)
    if exchange == item.exchange:
      selected.add(market)
  return sorted(selected)


NAMESPACE_IDS: dict[tuple[str, str], Callable[[str], bool]] = {
  ('bitget', 'coin'): lambda m: (
    m.endswith('USD_CM') and m.removesuffix('_CM').isalnum()
  ),
  ('bitget', 'usdt'): lambda m: m.isalnum() and m.endswith('USDT'),
  ('bitget', 'usdc'): lambda m: m.isalnum() and m.endswith('PERP'),
  ('bitget', 'coin-classic'): lambda m: m.isalnum() and m.endswith('USD'),
  ('coinbase', 'intx'): lambda m: m.endswith('-PERP-INTX'),
  ('gtrade', 'arbitrum-usdc'): lambda m: bool(
    re.fullmatch(r'arbitrum-usdc:[^:/]+/USD', m)
  ),
  ('gmx', 'arbitrum-usdc'): lambda m: bool(
    re.fullmatch(r'arbitrum-usdc:0x[0-9a-fA-F]{40}', m)
  ),
  ('mexc', 'perp'): lambda m: bool(re.fullmatch(r'[^_:]+_[^_:]+', m)),
}
"""Native ID conventions of known product namespaces, by venue and exchange: they tell
apart API namespaces a venue shares one symbol space across, not asset identity."""
VENUE_IDS: dict[str, Callable[[str], bool]] = {
  'bitget': str.isalnum,
  'dydx': lambda m: m.endswith('-USD'),
}
"""Native ID conventions of a venue's exchanges without a namespace convention."""


def valid_market_id(
  venue: str, exchange: str, market: str, *, exchanges: Collection[str]
) -> bool:
  """Check native ID conventions without asserting that an instrument is listed.

  The exchange must be one the venue reports in `exchanges()` (the discovered
  inventory): any of them is accepted, whatever its kind, with no list of exchanges
  per venue. Known namespaces keep their conventions (`NAMESPACE_IDS`), and other
  exchanges of a venue follow its convention (`VENUE_IDS`), if any. Other venues retain
  opaque IDs, including the significant colons of Hyperliquid, gTrade and GMX.

  Args:
    venue: Venue slug.
    exchange: Exchange ID the market is listed under.
    market: Native market ID.
    exchanges: Exchange IDs the venue reported.
  """
  if exchange not in exchanges or not market or any(c.isspace() for c in market):
    return False
  if market.startswith(f'{venue}:') or (exchange and market.startswith(f'{exchange}:')):
    # Part of the market ID, not SDK qualification: Hyperliquid's HIP-3 symbols, and
    # gTrade's and GMX's markets, which each chain and collateral lists again.
    if venue not in ('hyperliquid', 'gtrade', 'gmx'):
      return False
  if (rule := NAMESPACE_IDS.get((venue, exchange))) is not None:
    return rule(market)
  elif (rule := VENUE_IDS.get(venue)) is not None:
    return rule(market)
  else:
    return True


def coverage_missing(report: Payload, exchange: str | None, market: str) -> bool:
  """Defer only absence from a successfully identified exchange's market list."""
  return any(
    item.exchange == exchange and market not in item.markets
    for item in report.discovery
  )


def catalogue_excluded(
  venue: str, kind: str, exchange: str | None, market: str | None = None
) -> bool:
  """Only previously agreed product deferrals are out of qualification scope."""
  return (venue, kind, exchange) in CATALOGUE_EXCLUSIONS or (
    venue,
    kind,
    market,
  ) in CATALOGUE_MARKET_EXCLUSIONS


def catalogue_delisted(
  catalogue: Catalogue, venue: str, item: Discovery, market: str
) -> bool:
  """Use reviewed, fingerprinted lifecycle data, never infer delisting from a book."""
  table = (
    catalogue.spot_instruments
    if item.kind != 'perp'
    else catalogue.perpetual_instruments
  )
  row = table.get(venue, {}).get(market)
  return (
    row is not None
    and row.get('exchange') == item.exchange
    and row.get('delisted', False)
  )


def inventory(payload: Payload, catalogue: Catalogue) -> dict[str, str | None]:
  """Recompute required IDs and method applicability independently of reported checks."""
  expected: dict[str, str | None] = {
    check_id('setup'): None,
    check_id('discovery'): None,
  }
  for item in payload.discovery:
    for name in ('exchange_identity', 'market_identity'):
      expected[check_id(name, item.exchange)] = None
    for method in ('tickers', 'perp_stats') if item.kind == 'perp' else ('tickers',):
      for selection in ('bulk', 'selected', 'empty'):
        expected[check_id(method, item.exchange, selection)] = method
    for market in samples(payload.venue, item):
      expected[check_id('ticker_depth', item.exchange, market)] = (
        'delisted'
        if catalogue_delisted(catalogue, payload.venue, item, market)
        else 'depth+tickers'
      )
  for kind, market, row in catalogue_rows(catalogue, payload.venue):
    excluded = catalogue_excluded(payload.venue, kind, row.get('exchange'), market)
    expected[check_id('catalogue_identity', kind, market)] = (
      'out_of_scope' if excluded else None
    )
    expected[check_id('catalogue_coverage', kind, market)] = (
      'out_of_scope' if excluded else None
    )
  return expected


def enabled(method: str | None, supported: set[str]) -> bool:
  """Multi-method comparisons require each underlying method to be declared."""
  return method != 'out_of_scope' and (
    method is None or set(method.split('+')) <= supported
  )


def verify_payload(
  payload: dict[str, object], *, catalogue: Catalogue, root: Path
) -> None:
  """Reject nonpassing, duplicate, vacuous or incomplete results against current scope."""
  report = Payload.model_validate(payload)
  supported = methods(root, report.venue)
  if (
    not report.account_id
    or not report.discovery
    or not any(item.markets for item in report.discovery)
  ):
    raise ValueError('Consistency evidence is empty')
  if len({item.exchange for item in report.discovery}) != len(report.discovery):
    raise ValueError('Duplicate discovered exchange IDs')
  discovered = {item.exchange for item in report.discovery}
  for item in report.discovery:
    if len(set(item.markets)) != len(item.markets) or any(
      not valid_market_id(report.venue, item.exchange, market, exchanges=discovered)
      for market in item.markets
    ):
      raise ValueError('Invalid discovered market inventory')
  expected = inventory(report, catalogue)
  actual = {check.id: check for check in report.checks}
  if len(actual) != len(report.checks) or set(actual) != set(expected):
    raise ValueError('Consistency check inventory is incomplete or duplicated')
  deferred = {
    check_id('catalogue_coverage', kind, market)
    for kind, market, row in catalogue_rows(catalogue, report.venue)
    if not catalogue_excluded(report.venue, kind, row.get('exchange'), market)
    and coverage_missing(report, row.get('exchange'), market)
  }
  for id, method in expected.items():
    check = actual[id]
    if check.rfq is not None and (
      report.venue not in RFQ_VENUES or method != 'depth+tickers'
    ):
      raise ValueError("Only RFQ venues' quote checks record an RFQ flag")
    if check.missing_data is not None or check.code == 'missing_index':
      if not enabled(method, supported) or not missing_index_exclusion(report, check):
        raise ValueError('Invalid missing-index exclusion')
      continue
    if method == 'delisted':
      if check.status != 'excluded' or check.code != 'delisted' or check.quotes:
        raise ValueError('Delisted quote checks must remain explicit exclusions')
      continue
    if id in deferred:
      if check.status != 'deferred' or check.code != 'coverage_deferred':
        raise ValueError(
          'Missing Catalogue markets must remain explicit coverage findings'
        )
      continue
    if enabled(method, supported):
      if (
        method == 'depth+tickers'
        and check.status == 'limitation'
        and check.code == 'native_ticker_quotes'
        and native_ticker_limitation(report.venue, check)
      ):
        continue
      if (
        method == 'depth+tickers'
        and check.status == 'unavailable'
        and check.code == 'empty_book'
        and empty_book_observations(check.quotes)
      ):
        continue
      if check.status != 'pass' or check.code != 'ok':
        raise ValueError('Required consistency check did not pass')
      if method == 'depth+tickers':
        if (
          not check.quotes
          or len(check.quotes) > RETRIES
          or [row.attempt for row in check.quotes]
          != list(range(1, len(check.quotes) + 1))
          or bracket_result(check.quotes[-1]) is not True
        ):
          raise ValueError('Passing quote comparison lacks valid bracket observations')
    elif check.status != 'excluded' or check.code != 'unsupported':
      raise ValueError('Unsupported checks must be explicit exclusions')
  for kind, market, row in catalogue_rows(catalogue, report.venue):
    if catalogue_excluded(report.venue, kind, row.get('exchange'), market):
      continue
    item = next(
      (item for item in report.discovery if item.exchange == row.get('exchange')), None
    )
    if (
      item is None
      or item.kind != kind
      or not valid_market_id(report.venue, item.exchange, market, exchanges=discovered)
    ):
      raise ValueError('Catalogue identity contradicts discovery')


def missing_index_exclusion(report: Payload, check: Check) -> bool:
  """Accept only the documented MEXC bulk case with every other market observed."""
  observation = check.missing_data
  item = next((item for item in report.discovery if item.exchange == 'perp'), None)
  if (
    report.venue != 'mexc'
    or check.id != check_id('perp_stats', 'perp', 'bulk')
    or check.status != 'excluded'
    or check.code != 'missing_index'
    or check.quotes
    or observation is None
    or observation.market_id != 'KOKUSAISTOCK_USDT'
    or observation.field != 'index'
    or item is None
    or item.kind != 'perp'
    or observation.market_id not in item.markets
  ):
    return False
  returned = observation.returned_market_ids
  return (
    bool(returned)
    and len(returned) == len(set(returned))
    and set(returned) == set(item.markets) - {observation.market_id}
  )


async def request(awaitable: Awaitable[T]) -> T:
  """Bound each read without exposing upstream exception payloads."""
  return await asyncio.wait_for(awaitable, timeout=REQUEST_TIMEOUT)


async def rfq_market(market: Market | None) -> bool | None:
  """Whether a market trades by RFQ, from its `rules().details['is_rfq']`; `None`
  when unreadable, which never qualifies the RFQ limitation (ADR 0048)."""
  if market is None:
    return None
  try:
    rules = await request(market.rules())
  except Exception:
    return None
  details: object = rules.details
  if not isinstance(details, dict):
    return None
  flag = cast(dict[str, object], details).get('is_rfq')
  return flag if isinstance(flag, bool) else None


def native_ticker_limitation(venue: str, check: Check) -> bool:
  """Recognize only reviewed native quote discrepancies against valid live books.

  ADRs 0014/0022 permit Bit2Me spot's stale, zero or missing native ticker sides,
  ADR 0048 Extended's indicative tickers on RFQ markets (whose book is the RFQ
  quotes), ADRs 0067/0085/0087/0092/0093/0094 RISEx's, Pacifica's, gTrade's,
  Phoenix's, GMX's and Backpack's missing ticker sides, ADR 0077 margin.trade perpetual
  ticker sides its book omits and ADR 0095 Gate's tickers inside the book's spread,
  against stable nonempty book sides: not wrong IDs, failed requests, slow brackets,
  malformed/negative prices, Extended order-book markets, RISEx, Pacifica, gTrade,
  Phoenix, GMX or Backpack ticker prices, margin.trade sides the book shows or Gate
  ticker sides worse than the book's.
  """
  parts: list[object] = json.loads(check.id)
  if (
    not isinstance(parts, list)
    or len(parts) != 3
    or parts[0] != 'ticker_depth'
    or (venue, parts[1]) not in NATIVE_TICKER_SCOPES
    or len(check.quotes) != RETRIES
    or (venue in RFQ_VENUES and check.rfq is not True)
  ):
    return False
  sides = (
    check.quotes[0].before_bid is not None,
    check.quotes[0].before_ask is not None,
  )
  if not any(sides):
    return False
  for attempt, row in enumerate(check.quotes, start=1):
    if (
      row.attempt != attempt
      or not row.ticker_ids_match
      or row.elapsed_seconds > BRACKET_SECONDS
      or bracket_result(row) is not False
      or (venue in QUOTELESS_TICKER_VENUES and (row.bid, row.ask) != (None, None))
      or (venue in HIDDEN_LEVEL_VENUES and not hidden_book_sides(row))
      or (venue in INSIDE_SPREAD_VENUES and not inside_spread(row))
    ):
      return False
    try:
      for bid, ask in (
        (row.before_bid, row.before_ask),
        (row.after_bid, row.after_ask),
      ):
        if (bid is not None, ask is not None) != sides:
          return False
        for value in (bid, ask):
          if value is not None:
            price = Decimal(value)
            if not price.is_finite() or price <= 0:
              return False
        if bid is not None and ask is not None and Decimal(bid) > Decimal(ask):
          return False
      for value in (row.bid, row.ask):
        if value is not None:
          price = Decimal(value)
          if not price.is_finite() or price < 0:
            return False
    except InvalidOperation:
      return False
  return True


def hidden_book_sides(row: QuoteObservation) -> bool:
  """The ticker quotes every side absent from the book at a finite positive price, stays
  uncrossed, and matches every side the book shows."""
  hidden = {
    side: None
    for side, before in (('bid', row.before_bid), ('ask', row.before_ask))
    if before is None
  }
  try:
    return (
      bool(hidden)
      and all(
        (price := getattr(row, side)) is not None
        and Decimal(price).is_finite()
        and Decimal(price) > 0
        for side in hidden
      )
      and (row.bid is None or row.ask is None or Decimal(row.bid) < Decimal(row.ask))
      and bracket_result(row.model_copy(update=hidden)) is True
    )
  except InvalidOperation:
    return False


def inside_spread(row: QuoteObservation) -> bool:
  """The ticker and the book quote both sides, the ticker is uncrossed, and neither of its
  sides is worse than the book's by more than the tolerance."""
  sides = (
    row.bid,
    row.ask,
    row.before_bid,
    row.before_ask,
    row.after_bid,
    row.after_ask,
  )
  try:
    prices = [Decimal(price) for price in sides if price is not None]
  except InvalidOperation:
    return False
  if len(prices) != len(sides) or not all(price.is_finite() for price in prices):
    return False
  bid, ask, before_bid, before_ask, after_bid, after_ask = prices
  return (
    min(before_bid, after_bid) * (1 - TOLERANCE)
    <= bid
    < ask
    <= max(before_ask, after_ask) * (1 + TOLERANCE)
  )


def empty_book_observations(rows: list[QuoteObservation]) -> bool:
  """Recognize repeated, timely, consistently empty snapshots, never price coverage."""
  return len(rows) == RETRIES and all(
    row.attempt == attempt
    and row.ticker_ids_match
    and row.elapsed_seconds <= BRACKET_SECONDS
    and all(
      value is None
      for value in (
        row.bid,
        row.ask,
        row.before_bid,
        row.before_ask,
        row.after_bid,
        row.after_ask,
      )
    )
    for attempt, row in enumerate(rows, start=1)
  )


def bracket_result(row: QuoteObservation) -> bool | None:
  """Compare present sides and matching absence without requiring market liquidity."""
  if not row.ticker_ids_match:
    return False
  if row.elapsed_seconds > BRACKET_SECONDS:
    return None
  observed = False
  for current, before, after in (
    (row.bid, row.before_bid, row.after_bid),
    (row.ask, row.before_ask, row.after_ask),
  ):
    if current is None and before is None and after is None:
      continue
    if current is None or before is None or after is None:
      return False
    try:
      value, lower, upper = (Decimal(price) for price in (current, before, after))
    except InvalidOperation:
      return False
    if any(not price.is_finite() or price <= 0 for price in (value, lower, upper)):
      return False
    if (
      not min(lower, upper) * (1 - TOLERANCE)
      <= value
      <= max(lower, upper) * (1 + TOLERANCE)
    ):
      return False
    observed = True
  # A wholly empty bracket is recorded as unavailable, never as price evidence.
  return True if observed else None


async def quote_match(
  exchange: Exchange,
  market: Market,
  market_id: str,
  observations: list[QuoteObservation],
) -> bool | None:
  """Compare up to three fresh depth brackets, retaining sanitized public prices."""
  failures = 0
  for attempt in range(1, RETRIES + 1):
    started = monotonic()
    row = QuoteObservation(attempt=attempt, elapsed_seconds=0.0, ticker_ids_match=False)
    observations.append(row)
    try:
      before = await request(market.depth(levels=1))
      row.before_bid = str(before.bids[0].price) if before.bids else None
      row.before_ask = str(before.asks[0].price) if before.asks else None
      selected = await request(exchange.tickers(markets=[market_id]))
      row.ticker_ids_match = set(selected) == {market_id}
      ticker = selected.get(market_id)
      row.bid = (
        str(ticker.bid) if ticker is not None and ticker.bid is not None else None
      )
      row.ask = (
        str(ticker.ask) if ticker is not None and ticker.ask is not None else None
      )
      after = await request(market.depth(levels=1))
      row.after_bid = str(after.bids[0].price) if after.bids else None
      row.after_ask = str(after.asks[0].price) if after.asks else None
    finally:
      row.elapsed_seconds = monotonic() - started
    result = bracket_result(row)
    if result is True:
      return True
    failures += result is False
  return False if failures == RETRIES else None


async def collect(
  sdk: MarketSDK, account_id: str, venue: str, catalogue: Catalogue
) -> dict[str, object]:
  """Collect local public read-only checks; failures remain sanitized diagnostic rows."""
  report = Payload(venue=venue, account_id=account_id, discovery=[], checks=[])
  supported = methods(repo_root(), venue)
  exchanges: dict[str, Exchange] = {}
  markets: dict[tuple[str, str], Market] = {}

  def add(
    id: str,
    result: bool | None,
    code: Literal['mismatch', 'request_failed', 'dependency_failed'] = 'mismatch',
    quotes: list[QuoteObservation] | None = None,
  ):
    """Store only a fixed code and status, never exception messages or account data."""
    report.checks.append(
      Check(
        id=id,
        status='pass' if result else 'unavailable' if result is None else 'fail',
        code=(
          'ok'
          if result
          else 'empty_book'
          if result is None and empty_book_observations(quotes or [])
          else 'unavailable'
          if result is None
          else code
        ),
        quotes=quotes or [],
      )
    )

  async def run(
    id: str,
    fn: Callable[[], Awaitable[bool | None | Check]],
    method: str | None = None,
    quotes: list[QuoteObservation] | None = None,
  ):
    """Keep unsupported exclusions distinct from unexpected NotImplementedError."""
    if not enabled(method, supported):
      report.checks.append(Check(id=id, status='excluded', code='unsupported'))
      return
    try:
      result = await fn()
      if isinstance(result, Check):
        report.checks.append(result)
      else:
        add(id, result, quotes=quotes)
    except Exception as error:
      failures.add(id, error)
      add(id, False, 'request_failed', quotes=quotes)

  try:
    account = sdk.accounts[account_id]
    if account.venue != venue or is_testnet(venue):
      raise ValueError('Account is not the requested mainnet venue')
    owner = await request(sdk.venue(account_id))
    if owner.venue_id != venue:
      raise ValueError('Instantiated venue identity does not match')
    add(check_id('setup'), True)
    descriptions = await request(owner.exchanges())
    unique = len({item['id'] for item in descriptions}) == len(descriptions)
    add(check_id('discovery'), bool(descriptions) and unique)
    for description in descriptions:
      exchange_id = description['id']
      discovered = Discovery(exchange=exchange_id, kind=description['type'], markets=[])
      report.discovery.append(discovered)
      try:
        exchange = await request(owner.exchange(exchange_id))
        exchanges[exchange_id] = exchange
        kind = (
          'perp'
          if isinstance(exchange, PerpExchange)
          else 'margin'
          if isinstance(exchange, MarginExchange)
          else 'spot'
        )
        add(
          check_id('exchange_identity', exchange_id),
          exchange.exchange_id == exchange_id
          and exchange.venue_id == venue
          and kind == discovered.kind,
        )
        discovered.markets = list(await request(exchange.markets()))
        valid = bool(discovered.markets) and len(set(discovered.markets)) == len(
          discovered.markets
        )
        for market_id in discovered.markets:
          valid &= valid_market_id(
            venue,
            exchange_id,
            market_id,
            exchanges={item['id'] for item in descriptions},
          )
          market = await request(exchange.market(market_id))
          markets[exchange_id, market_id] = market
          valid &= (market.venue_id, market.exchange_id, market.market_id) == (
            venue,
            exchange_id,
            market_id,
          )
        add(check_id('market_identity', exchange_id), valid)
      except Exception as error:
        failures.add(f'Discovery of {exchange_id}', error)
        # Missing downstream rows are filled explicitly from the expected inventory.
        continue
  except Exception as error:
    failures.add('Setup or discovery', error)
    if not any(check.id == check_id('setup') for check in report.checks):
      add(check_id('setup'), False, 'request_failed')

  for item in report.discovery:
    exchange = exchanges.get(item.exchange)
    if exchange is None:
      continue
    selected = samples(venue, item)
    for method in ('tickers', 'perp_stats') if item.kind == 'perp' else ('tickers',):
      for selection in ('bulk', 'selected', 'empty'):

        async def check_keys(
          exchange: Exchange = exchange,
          method: str = method,
          selection: str = selection,
          item: Discovery = item,
          selected: list[str] = selected,
        ) -> bool | Check:
          """Read exact selection semantics, including the explicitly empty request."""
          requested = (
            None if selection == 'bulk' else selected if selection == 'selected' else []
          )
          if method == 'perp_stats':
            if not isinstance(exchange, PerpExchange):
              return False
            try:
              result = await request(exchange.perp_stats(markets=requested))
            except MissingData as error:
              if (
                venue != 'mexc'
                or item.exchange != 'perp'
                or selection != 'bulk'
                or error.market_id != 'KOKUSAISTOCK_USDT'
                or error.field != 'index'
                or error.market_id not in item.markets
              ):
                raise
              remaining = [id for id in item.markets if id != error.market_id]
              result = await request(exchange.perp_stats(markets=remaining))
              check = Check(
                id=check_id(method, item.exchange, selection),
                status='excluded',
                code='missing_index',
                missing_data=MissingDataObservation(
                  market_id=error.market_id,
                  field=error.field,
                  returned_market_ids=sorted(result),
                ),
              )
              if not missing_index_exclusion(report, check):
                return False
              return check
          else:
            result = await request(exchange.tickers(markets=requested))
          return (
            bool(result) and set(result) <= set(item.markets)
            if requested is None
            else set(result) == set(requested) and set(result) <= set(item.markets)
          )

        await run(check_id(method, item.exchange, selection), check_keys, method)
    for market_id in selected:
      observations: list[QuoteObservation] = []
      if catalogue_delisted(catalogue, venue, item, market_id):
        report.checks.append(
          Check(
            id=check_id('ticker_depth', item.exchange, market_id),
            status='excluded',
            code='delisted',
          )
        )
        continue

      async def check_quotes(
        exchange: Exchange = exchange,
        exchange_id: str = item.exchange,
        market_id: str = market_id,
      ) -> bool | None:
        """A missing reference market fails instead of disappearing from coverage."""
        market = markets.get((exchange_id, market_id))
        return (
          False
          if market is None
          else await quote_match(exchange, market, market_id, observations)
        )

      await run(
        check_id('ticker_depth', item.exchange, market_id),
        check_quotes,
        'depth+tickers',
        quotes=observations,
      )
      check = report.checks[-1]
      if check.status == 'fail' and check.code == 'mismatch' and venue in RFQ_VENUES:
        check.rfq = await rfq_market(markets.get((item.exchange, market_id)))
      if (
        check.status == 'fail'
        and check.code == 'mismatch'
        and native_ticker_limitation(venue, check)
      ):
        check.status = 'limitation'
        check.code = 'native_ticker_quotes'

  for kind, market_id, row in catalogue_rows(catalogue, venue):
    exchange_id = row.get('exchange')
    if catalogue_excluded(venue, kind, exchange_id, market_id):
      for name in ('catalogue_identity', 'catalogue_coverage'):
        report.checks.append(
          Check(
            id=check_id(name, kind, market_id),
            status='excluded',
            code='unsupported',
          )
        )
      continue
    item = next(
      (item for item in report.discovery if item.exchange == exchange_id), None
    )
    identity = (
      item is not None
      and item.kind == kind
      and valid_market_id(
        venue,
        item.exchange,
        market_id,
        exchanges={item.exchange for item in report.discovery},
      )
    )
    add(check_id('catalogue_identity', kind, market_id), identity)
    if identity and coverage_missing(report, exchange_id, market_id):
      report.checks.append(
        Check(
          id=check_id('catalogue_coverage', kind, market_id),
          status='deferred',
          code='coverage_deferred',
        )
      )
    else:
      add(check_id('catalogue_coverage', kind, market_id), identity)
  actual = {check.id for check in report.checks}
  for id, method in inventory(report, catalogue).items():
    if id not in actual:
      if enabled(method, supported):
        add(id, False, 'dependency_failed')
      else:
        report.checks.append(Check(id=id, status='excluded', code='unsupported'))
  report.checks.sort(key=lambda check: check.id)
  return report.model_dump(mode='json')
