"""Tickers, perpetual stats, index prices and the next funding."""

from datetime import timedelta
from decimal import Decimal

from typing_extensions import Collection, Mapping
from typed_bitstamp.market.tickers import ListedTicker
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import NextFunding, PerpStats, Ticker

from ..core import Kind, Shared

FUNDING_INTERVAL = timedelta(hours=8)
"""Time between charges on every perpetual, from 00:00 UTC."""


async def selected(
  shared: Shared,
  markets: Collection[str] | None,
  *,
  kind: Kind,
  ttl: timedelta | None,
) -> dict[str, ListedTicker]:
  """Bitstamp's tickers of the named markets of one kind, or of all of them. Names that
  are not listed as that kind are left out."""
  if markets is not None and not markets:
    return {}
  listed = await shared.listed(kind)
  rows = await shared.tickers(ttl=ttl)
  return {
    name: rows[name]
    for name in listed
    if name in rows and (markets is None or name in markets)
  }


def missing_index(name: str) -> MissingData:
  """The error for a ticker without its index price."""
  return MissingData(
    f'Bitstamp sent no index price for {name}', market_id=name, field='index'
  )


async def tickers(
  shared: Shared,
  markets: Collection[str] | None,
  *,
  kind: Kind,
  ttl: timedelta | None = None,
) -> Mapping[str, Ticker]:
  """The tickers of the named markets of one kind, or of all of them.

  Bitstamp sends a bid or ask of 0 when that side of the book is empty: it becomes
  `None`. A volume of 0 is kept.
  """
  rows = await selected(shared, markets, kind=kind, ttl=ttl)
  return {
    name: Ticker(
      last=row['last'],
      bid=row['bid'] or None,
      ask=row['ask'] or None,
      base_volume_24h=row['volume'],
    )
    for name, row in rows.items()
  }


async def perp_stats(
  shared: Shared, markets: Collection[str] | None, *, ttl: timedelta | None = None
) -> Mapping[str, PerpStats]:
  """Index, mark and open interest of the named perpetuals, or of all of them. Reading
  all of them leaves out any without an index price.

  Raises:
    MissingData: A named perpetual's ticker has no index price.
  """
  stats: dict[str, PerpStats] = {}
  for name, row in (await selected(shared, markets, kind='perp', ttl=ttl)).items():
    index = row.get('index_price')
    if index is not None:
      stats[name] = PerpStats(
        index=index, mark=row.get('mark_price'), open_interest=row.get('open_interest')
      )
    elif markets is not None:
      raise missing_index(name)
  return stats


async def index(shared: Shared, name: str) -> Decimal:
  """The index price of one perpetual.

  Raises:
    MissingData: The perpetual's ticker has no index price.
  """
  symbol = (await shared.row(name))['market_symbol']
  ticker = await shared.call(lambda: shared.client.market.ticker(symbol))
  price = ticker.get('index_price')
  if price is None:
    raise missing_index(name)
  return price


async def next_funding(
  shared: Shared, name: str, *, ttl: timedelta | None = None
) -> NextFunding:
  """The current rate of one perpetual, and when it is next charged. That can be more than
  one interval away, while the market is closed. A positive rate is expected to mean that
  longs pay, which no account has confirmed."""
  symbol = (await shared.row(name))['market_symbol']
  raw = await shared.reads.read(
    ('next_funding', name),
    lambda: shared.call(lambda: shared.client.market.funding_rate(symbol)),
    ttl=ttl,
  )
  return NextFunding(
    rate=raw['funding_rate'], time=raw['next_funding_time'], interval=FUNDING_INTERVAL
  )
