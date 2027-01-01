"""Tickers, perpetual stats, predicted funding and open-interest room, from the
`*market_stats` snapshots."""

import asyncio
from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import Collection, Literal, Mapping
from typed_lighter.schemas import MarketSelector, MarketStats, SpotMarketStats
from tribulnation.sdk.core import ApiError, MissingData
from tribulnation.sdk.market import (
  NextFunding,
  PerpStats,
  RemainingPositionLimit,
  Ticker,
)

from .. import streams
from ..core import FUNDING_INTERVAL, Shared, percent


UNCAPPED_OPEN_INTEREST = Decimal(2**56)
"""`open_interest_limit` of a market without an open-interest cap (BTC, ETH)."""
OPEN_INTEREST_LIMIT_UNIT = Decimal('0.000001')
"""USDC per unit of `market_stats`' `open_interest_limit`, a raw 6-decimal amount.

Typed-lighter documents it in USDC, but mainnet sent round raw amounts (`1e14` on SPY,
`5e13` on USDCAD; 2026-11-17), and `orderBookDetails` gave the same caps in base units:
SPY's `1e14` was 136,623 at a 731.94 mark, $100M."""


def open_interest_room(s: MarketStats) -> RemainingPositionLimit:
  """What the market's open-interest cap still lets anyone open, in USDC, for both
  directions: a new position on either side can raise open interest. `None` both
  ways for an uncapped market.

  `open_interest` is one side's notional in USDC: SPY's `11,873,351.69` was half of
  `orderBookDetails`' `open_interest_usd`, and its base `open_interest` at the mark.
  """
  limit = s['open_interest_limit']
  if limit >= UNCAPPED_OPEN_INTEREST:
    return RemainingPositionLimit()
  else:
    room = max(limit * OPEN_INTEREST_LIMIT_UNIT - s['open_interest'], Decimal(0))
    return RemainingPositionLimit(long=room, short=room)


async def shared_perp_snapshot(
  shared: Shared, selector: MarketSelector, *, ttl: timedelta | None
) -> dict[int, MarketStats]:
  """The perp snapshot of `selector`, from one retried subscription shared for `ttl`."""
  return await shared.reads.read(
    ('market_stats', selector),
    lambda: shared.call(lambda: read_perp_snapshot(shared, selector)),
    ttl=ttl,
  )


async def perp_row(
  shared: Shared, market_id: int, *, ttl: timedelta | None
) -> MarketStats:
  """A market's row of the all-market `market_stats` snapshot, shared for `ttl`. `None`
  subscribes after the call, once any subscription in flight has ended.

  Raises:
    MissingData: The snapshot omits the market.
  """
  stats = await shared_perp_snapshot(shared, 'all', ttl=ttl)
  if (row := stats.get(market_id)) is not None:
    return row
  else:
    raise MissingData(
      'Lighter market_stats omits the market',
      market_id=str(market_id),
      field='open_interest_limit',
    )


async def remaining_position_limit(
  shared: Shared, market_id: int, *, ttl: timedelta | None
) -> RemainingPositionLimit:
  """The market's open-interest room (`open_interest_room`), from the all-market
  `market_stats` snapshot every market shares for `ttl` (ADR 0069). Lighter publishes
  no per-account position cap.

  Raises:
    MissingData: The snapshot omits the market.
  """
  return open_interest_room(await perp_row(shared, market_id, ttl=single_flight(ttl)))


def price_or_none(value: Decimal | Literal['']) -> Decimal | None:
  """A stats price, or `None` where the venue sends `""` (no such side)."""
  return None if value == '' else value


async def read_perp_snapshot(
  shared: Shared, selector: MarketSelector
) -> dict[int, MarketStats]:
  """The `market_stats` subscribe snapshot: every perp's live stats, or one market's."""
  manager = shared.client.streams.market_stats(selector)
  async with (
    shared.snapshots.setdefault(selector, asyncio.Lock()),
    streams.channel(shared.client, f'market_stats/{selector}', manager) as stream,
  ):
    async for frame in stream:
      stats = frame['market_stats']
      # One market's frame is its stats; `all`'s maps market ids to stats.
      rows = [stats] if 'market_id' in stats else stats.values()
      return {s['market_id']: s for s in rows}  # type: ignore[union-attr]
  raise ApiError('Lighter market_stats stream closed before its snapshot')


async def read_spot_snapshot(shared: Shared) -> dict[int, SpotMarketStats]:
  """The `spot_market_stats:all` subscribe snapshot."""
  manager = shared.client.streams.spot_market_stats('all')
  async with streams.channel(shared.client, 'spot_market_stats/all', manager) as stream:
    async for frame in stream:
      stats = frame['spot_market_stats']
      # One market's frame is its stats; `all`'s maps market ids to stats.
      rows = [stats] if 'market_id' in stats else stats.values()
      return {s['market_id']: s for s in rows}  # type: ignore[union-attr]
  raise ApiError('Lighter spot_market_stats stream closed before its snapshot')


def single_flight(ttl: timedelta | None) -> timedelta:
  """The `ttl` a snapshot read shares with: `None` (no stored answer) still joins a
  subscription in flight.

  Each snapshot subscribes to its channel for the first frame, and a connection refuses
  a second subscription to a channel already open ("Already subscribed"), so readers of
  one selector must never subscribe concurrently, whatever their `ttl`.
  """
  return timedelta(0) if ttl is None else ttl


async def perp_snapshot(
  shared: Shared, selector: MarketSelector, *, ttl: timedelta | None
) -> dict[int, MarketStats]:
  """The perp snapshot, as one retried subscription that concurrent readers share.

  Args:
    shared: The client's shared state.
    selector: `'all'` or one market id.
    ttl: How old a stored snapshot may be; `None` reuses none, but still joins a
      subscription in flight (see `single_flight`).
  """
  return await shared_perp_snapshot(shared, selector, ttl=single_flight(ttl))


async def spot_snapshot(
  shared: Shared, *, ttl: timedelta | None
) -> dict[int, SpotMarketStats]:
  """The spot snapshot, as one retried subscription that concurrent readers share.

  Args:
    shared: The client's shared state.
    ttl: How old a stored snapshot may be; `None` reuses none, but still joins a
      subscription in flight (see `single_flight`).
  """
  return await shared.reads.read(
    ('spot_market_stats', 'all'),
    lambda: shared.call(lambda: read_spot_snapshot(shared)),
    ttl=single_flight(ttl),
  )


def selected(markets: Collection[str] | None, available: Collection[int]) -> list[int]:
  """The requested market ids present in a snapshot, or all of them."""
  if markets is None:
    return list(available)
  wanted = {int(m) for m in markets if m.isdigit()}
  return [m for m in available if m in wanted]


def ticker(s: MarketStats | SpotMarketStats) -> Ticker:
  """Last price, best bid/ask and 24h volumes; the venue sends no best-level sizes."""
  return Ticker(
    last=s['last_trade_price'],
    bid=price_or_none(s['best_bid_price']),
    ask=price_or_none(s['best_ask_price']),
    base_volume_24h=Decimal(str(s['daily_base_token_volume'])),
    quote_volume_24h=Decimal(str(s['daily_quote_token_volume'])),
  )


async def perp_tickers(
  shared: Shared, markets: Collection[str] | None, *, ttl: timedelta | None
) -> Mapping[str, Ticker]:
  """Tickers of the requested perpetuals."""
  if markets is not None and not markets:
    return {}
  stats = await perp_snapshot(shared, 'all', ttl=ttl)
  return {str(m): ticker(stats[m]) for m in selected(markets, stats)}


async def spot_tickers(
  shared: Shared, markets: Collection[str] | None, *, ttl: timedelta | None
) -> Mapping[str, Ticker]:
  """Tickers of the requested spot markets."""
  if markets is not None and not markets:
    return {}
  stats = await spot_snapshot(shared, ttl=ttl)
  return {str(m): ticker(stats[m]) for m in selected(markets, stats)}


def next_settlement(last: datetime) -> datetime:
  """The hour after the last settlement (whose stamp carries a few ms of jitter)."""
  return last.replace(minute=0, second=0, microsecond=0) + FUNDING_INTERVAL


async def perp_stats(
  shared: Shared, markets: Collection[str] | None, *, ttl: timedelta | None
) -> Mapping[str, PerpStats]:
  """Index, mark and predicted funding from `market_stats`; base-unit open interest from
  `orderBookDetails` (`market_stats` reports it in USDC)."""
  if markets is not None and not markets:
    return {}
  stats = await perp_snapshot(shared, 'all', ttl=ttl)
  await shared.load_details(refetch=True)
  return {
    str(m): PerpStats(
      index=stats[m]['index_price'],
      mark=stats[m]['mark_price'],
      funding=percent(stats[m]['current_funding_rate']),
      next_funding_time=next_settlement(stats[m]['funding_timestamp']),
      funding_interval=FUNDING_INTERVAL,
      open_interest=Decimal(str(shared.perps[m]['open_interest']))
      if m in shared.perps
      else None,
    )
    for m in selected(markets, stats)
  }


async def next_funding(
  shared: Shared, market_id: int, *, ttl: timedelta | None
) -> NextFunding:
  """The venue's estimate of the next hourly settlement's rate (percent, positive when
  longs pay), with the premium it is computed from."""
  stats = (await perp_snapshot(shared, market_id, ttl=ttl))[market_id]
  return NextFunding(
    rate=percent(stats['current_funding_rate']),
    time=next_settlement(stats['funding_timestamp']),
    interval=FUNDING_INTERVAL,
    premium=percent(stats['premium']),
  )
