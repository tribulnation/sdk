"""OKX's instruments: which ones each exchange lists, their units and their rules."""

from dataclasses import dataclass
from decimal import Decimal

from typing_extensions import Iterable, Literal, Mapping
from typed_okx.public.instruments import Instrument as Row
from tribulnation.sdk.market import Rules, SpotRules

from tribulnation.okx.core import number, present

ExchangeId = Literal['spot', 'perp']
"""The exchanges that list markets."""


@dataclass(frozen=True, kw_only=True)
class Instrument:
  """One listed instrument, with what converts its sizes."""

  row: Row
  """OKX's own row."""
  size: Decimal
  """Base units per unit of OKX's sizes: `1` on spot, the size of a contract otherwise."""
  base: str
  """The base asset."""
  quote: str
  """The asset of its prices."""

  @property
  def id(self) -> str:
    """OKX's instrument ID, which is the market ID."""
    return self.row['instId']

  @property
  def kind(self) -> ExchangeId:
    """The exchange that lists it."""
    return 'spot' if self.row['instType'] == 'SPOT' else 'perp'


@dataclass(frozen=True, kw_only=True)
class Listing:
  """The instruments of one exchange."""

  instruments: Mapping[str, Instrument]
  """The markets it lists, by ID."""
  excluded: Mapping[str, str]
  """Why each of OKX's other instruments of the same types is not a market, by ID."""

  def get(self, id: str) -> Instrument:
    """The instrument of a market.

    Raises:
      ValueError: OKX has no such instrument, or it is not supported.
    """
    if id in self.instruments:
      return self.instruments[id]
    elif id in self.excluded:
      raise ValueError(f'OKX market {id} is not supported: {self.excluded[id]}')
    else:
      raise ValueError(f'Unknown OKX market: {id}')


def spot(row: Row) -> Instrument:
  """A spot pair, whose sizes are in base units."""
  return Instrument(
    row=row, size=Decimal(1), base=row['baseCcy'], quote=row['quoteCcy']
  )


def contract(row: Row) -> Instrument:
  """A linear contract, whose sizes are in contracts.

  Raises:
    MissingData: OKX sends no contract size.
  """
  id = row['instId']
  return Instrument(
    row=row,
    size=present(row['ctVal'], id, 'ctVal') * present(row['ctMult'], id, 'ctMult'),
    base=row['ctValCcy'],
    quote=row['uly'].partition('-')[2],
  )


def exclusion(row: Row) -> str | None:
  """Why a contract is not a market of `perp`, or `None` when it is one."""
  if row['ctType'] != 'linear':
    return 'an inverse contract has no fixed size in the base asset'
  elif row['ruleType'] == 'pre_market' and row['instType'] == 'FUTURES':
    return 'an X-Perp in pre-market trading'
  elif row['ruleType'] != 'xperp' and row['instType'] == 'FUTURES':
    return 'a future with a delivery date pays no funding'
  elif row['ctVal'] == '' or row['ctMult'] == '':
    return 'OKX sends no contract size for it yet'


def spot_listing(rows: Iterable[Row]) -> Listing:
  """Every spot pair."""
  return Listing(instruments={row['instId']: spot(row) for row in rows}, excluded={})


def perp_listing(rows: Iterable[Row]) -> Listing:
  """The linear swaps and the X-Perps, among OKX's swaps and futures."""
  instruments: dict[str, Instrument] = {}
  excluded: dict[str, str] = {}
  for row in rows:
    if (reason := exclusion(row)) is None:
      instruments[row['instId']] = contract(row)
    else:
      excluded[row['instId']] = reason
  return Listing(instruments=instruments, excluded=excluded)


def scaled(value: Decimal | Literal[''], size: Decimal) -> Decimal | None:
  """A size in base units, or `None` when OKX sends none."""
  if (qty := number(value)) is not None:
    return qty * size


def perp_rules(instrument: Instrument) -> Rules:
  """A contract's rules, in base units. The fee asset of an X-Perp is unknown: OKX says USD,
  and the account chooses between USD, USDC and USDG.

  Raises:
    MissingData: OKX sends no tick or no step.
  """
  row, size = instrument.row, instrument.size
  return Rules(
    fee_asset=row['settleCcy'] if row['instType'] == 'SWAP' else None,
    tick_size=present(row['tickSz'], instrument.id, 'tickSz'),
    step_size=present(row['lotSz'], instrument.id, 'lotSz') * size,
    fixed_min_qty=scaled(row['minSz'], size),
    max_qty=scaled(row['maxLmtSz'], size),
    api=row['state'] == 'live',
    details=row,
  )


def spot_rules(instrument: Instrument) -> SpotRules:
  """A pair's rules. The fee asset depends on the fill and on an account setting.

  Raises:
    MissingData: OKX sends no tick or no step.
  """
  row = instrument.row
  return SpotRules(
    base=instrument.base,
    quote=instrument.quote,
    fee_asset=None,
    tick_size=present(row['tickSz'], instrument.id, 'tickSz'),
    step_size=present(row['lotSz'], instrument.id, 'lotSz'),
    fixed_min_qty=number(row['minSz']),
    max_qty=number(row['maxLmtSz']),
    api=row['state'] == 'live',
    details=row,
  )
