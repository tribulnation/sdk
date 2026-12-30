"""Shared base object, order ids and the row parsers the market objects share."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re

from typing_extensions import AsyncContextManager, Iterable
from typed_phoenix.schemas import ExchangeMarket, LatestMarketStats
from tribulnation.sdk import SDK
from tribulnation.sdk.market import NextFunding

from ..core import Shared, VenueId

BOOK = 2**64 - 1
"""The highest sequence number. The book counts down from it for bids."""
RESTING = re.compile(r'([0-9]+(?:\.[0-9]+)?):([0-9]{1,20})')
SIGNATURE = re.compile(r'[1-9A-HJ-NP-Za-km-z]{64,88}')


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> VenueId:
    """The venue ID, `'phoenix'`."""
    return self.shared.venue_id

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.shared.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared


def order_id(price: Decimal, sequence: int) -> str:
  """The id of an order that rests or rested: what cancels it on Phoenix, its price and the
  book's sequence number."""
  return f'{price.normalize():f}:{sequence}'


def book_sequence(number: int, *, buy: bool) -> int:
  """The book's sequence number, from the one the histories give: they turn a bid's
  round."""
  return BOOK - number if buy else number


def parse_id(id: str) -> tuple[Decimal, int] | None:
  """The price and sequence number of a resting order's id; `None` for the signature of a
  transaction, the id of an order that never rested.

  Raises:
    ValueError: The id is neither, exactly as this package writes them.
  """
  if match := RESTING.fullmatch(id):
    price, sequence = Decimal(match[1]), int(match[2])
    if price > 0 and 0 < sequence <= BOOK and order_id(price, sequence) == id:
      return price, sequence
  elif SIGNATURE.fullmatch(id):
    return None
  raise ValueError(f'{id!r} is not a Phoenix order id')


def step_size(row: ExchangeMarket) -> Decimal:
  """The size step, one base lot, in units of the asset."""
  return Decimal(1).scaleb(-row['baseLotsDecimals'])


def tick_size(row: ExchangeMarket) -> Decimal:
  """The price step: Phoenix gives it in millionths of a USDC per base lot."""
  return Decimal(row['tickSize']).scaleb(row['baseLotsDecimals'] - 6)


def parse_next_funding(row: LatestMarketStats, market: ExchangeMarket) -> NextFunding:
  """The estimate for the interval under way, paid at its end. Phoenix gives it in
  percent."""
  interval = timedelta(seconds=market['fundingIntervalSeconds'])
  time = row['timestamp_ms']
  elapsed = (time - datetime.fromtimestamp(0, timezone.utc)) % interval
  return NextFunding(
    rate=row['current_funding_rate'] / 100,
    time=time - elapsed + interval,
    interval=interval,
  )
