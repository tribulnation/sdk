"""The trader's fills, from the venue's public history and event stream."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime, timedelta
from decimal import Decimal
import asyncio

from typing_extensions import AsyncIterable, Awaitable, Callable, Sequence
from typed_gtrade.backend.streams.new_trade_history import BackendTradeHistoryFrame
from typed_gtrade.backend_global.schemas import PersonalTrade
from tribulnation.sdk.core import ApiError, NetworkError, OverflowPolicy, Subscription
from tribulnation.sdk.market import ExchangeTrade, Trade

from ..core import CHAIN_ID, COLLATERAL, Shared
from .common import is_fill, market_id, signed

HISTORY_PAGE = 1000
"""Rows per history page, the venue's maximum."""
ROW_WAIT = timedelta(milliseconds=500)
"""How long to wait before asking again for the history row of an event."""
ROW_TRIES = 20
"""How often to ask for it: the row was there on the first read whenever measured."""


async def fill_rows(
  shared: Shared, symbol: str | None, *, start: datetime | None, end: datetime
) -> AsyncIterable[PersonalTrade]:
  """The trader's fills in `[start, end]`, newest first."""
  pages = shared.client.backend_global.traders.history_paged(
    address=shared.require_address(),
    chain_id=CHAIN_ID,
    limit=HISTORY_PAGE,
    start_date=start,
    end_date=end,
    pair=symbol,
  ).via(shared.call)
  async for page in pages:
    for row in page:
      if is_fill(row):
        yield row


async def closed_rows(
  shared: Shared, symbol: str | None, *, start: datetime, end: datetime
) -> Sequence[PersonalTrade]:
  """The trader's fills in `[start, end]`, newest first, then the older ones of each
  trade closed in it, back to its opening: a close does not always say its size.

  Raises:
    ApiError: The history lacks the opening of a closed trade.
  """
  rows: list[PersonalTrade] = []
  unopened: set[int] = set()

  def add(row: PersonalTrade):
    """Keep a row, and note whether its trade's opening is still to come."""
    rows.append(row)
    if row['action'].startswith('TradeClosed'):
      unopened.add(row['tradeIndex'])
    elif row['action'].startswith('TradeOpened'):
      unopened.discard(row['tradeIndex'])

  async for row in fill_rows(shared, symbol, start=start, end=end):
    add(row)
  if unopened:
    # Both walks include the rows at `start`. Ids tell them, but do not follow time.
    known = {row['id'] for row in rows}
    async for row in fill_rows(shared, symbol, start=None, end=start):
      if row['tradeIndex'] in unopened and row['id'] not in known:
        add(row)
        if not unopened:
          break
  if unopened:
    raise ApiError(f'gTrade history lacks the opening of trades {sorted(unopened)}')
  return rows


def filled_size(row: PersonalTrade) -> Decimal:
  """The base units an opening or a resize traded.

  A triggered opening carries no size: it is the notional over the price, which is how
  the venue sizes every trade.

  Raises:
    ApiError: A resize carries no size.
  """
  impact = row['meta'].get('priceImpact')
  if impact is not None:
    return impact['positionSizeToken']
  elif row['action'].startswith('TradeOpened'):
    return row['size'] * row['leverage'] / row['price']
  else:
    raise ApiError(f'gTrade history row {row["id"]} has no size')


def fill_fee(row: PersonalTrade) -> Trade.Fee | None:
  """What the fill itself paid in trading fees; `None` where the row does not say."""
  meta = row['meta']
  if row['action'].startswith('TradeOpened'):
    realized = meta.get('uiRealizedPnlData')
    paid = None if realized is None else realized['realizedTradingFeesCollateral']
  elif row['action'] == 'TradePosSizeIncrease':
    paid = meta.get('openingFeesCollateral')
  elif row['action'] == 'TradePosSizeDecrease':
    paid = meta.get('closingFeeCollateral')
  else:
    paid = meta.get('closingTradingFeesCollateral')
  if paid is not None:
    return Trade.Fee(amount=paid, asset=COLLATERAL)


async def fills(
  shared: Shared, symbol: str | None, *, start: datetime, end: datetime
) -> Sequence[tuple[PersonalTrade, Trade]]:
  """The trader's fills in `[start, end]`, newest first, each with its row. A close
  trades what is left of its trade."""
  held: dict[int, Decimal] = {}
  found: list[tuple[PersonalTrade, Trade]] = []
  for row in reversed(await closed_rows(shared, symbol, start=start, end=end)):
    index, action = row['tradeIndex'], row['action']
    grows = action.startswith('TradeOpened') or action == 'TradePosSizeIncrease'
    if action.startswith('TradeClosed'):
      size = held.pop(index)
    else:
      size = filled_size(row)
      held[index] = held.get(index, Decimal(0)) + (size if grows else -size)
    if row['date'] >= start:
      trade = Trade(
        id=str(row['id']),
        price=row['price'],
        qty=signed('long' if grows == bool(row['long']) else 'short', size),
        time=row['date'],
        maker=False,
        fee=fill_fee(row),
        details=row,
      )
      found.append((row, trade))
  return found[::-1]


async def trades_history(
  shared: Shared, symbol: str | None, start: datetime, end: datetime
) -> AsyncIterable[Sequence[Trade]]:
  """The trader's USDC fills in `[start, end]`, on one market, or on every market as
  `ExchangeTrade` when `symbol` is `None`.

  They come newest first, in one page: a close needs its trade's earlier fills, which
  may be on any later page. The history names no order, so `order_id` is `None`;
  `details` is the venue's row, with the trade's realized funding and borrowing so far.

  Fills do not add up to the P&L: a liquidation takes all the trade's collateral, more
  than its price and fee show (`details['pnl_net']` has the net result), and the fees of
  leverage updates are in no fill.

  Raises:
    AuthError: No address is configured.
    ApiError: The history lacks the opening of a closed trade, or a fill's size.
  """
  rows = await fills(shared, symbol, start=start, end=end)
  if symbol is None:
    yield [
      ExchangeTrade(**vars(trade), market_id=market_id(row['pair']))
      for row, trade in rows
    ]
  else:
    yield [trade for _, trade in rows]


async def event_fill(shared: Shared, event: BackendTradeHistoryFrame) -> Trade:
  """The fill an event announces, read from the history: the event has no size or fee.

  Raises:
    NetworkError: The history does not show it.
  """
  for _ in range(ROW_TRIES):
    rows = await fills(shared, event['pair'], start=event['date'], end=event['date'])
    for row, trade in rows:
      if (row['tx'], row['tradeIndex']) == (event['tx'], event.get('tradeIndex')):
        return trade
    await asyncio.sleep(ROW_WAIT.total_seconds())
  raise NetworkError(f'gTrade history does not show the fill of {event["tx"]}')


@asynccontextmanager
async def trades_stream(
  shared: Shared, symbol: str, *, queue_size: int, overflow: OverflowPolicy
) -> AsyncIterator[AsyncIterable[Trade]]:
  """The trader's new USDC fills on a market. It fails rather than drop one.

  Raises:
    AuthError: No address is configured.
    NetworkError: The connection dropped, or the history does not show a fill the
      stream announced: read `trades_history` for what was missed.
  """

  async def connect() -> tuple[AsyncIterable[Trade], Callable[[], Awaitable[object]]]:
    """Join the shared upstream."""
    stack = AsyncExitStack()
    stream = await stack.enter_async_context(shared.trade_events.subscribe())

    async def trades() -> AsyncIterator[Trade]:
      """Each fill on this market, from its history row."""
      async for event in stream:
        if event['pair'] == symbol and is_fill(event):
          yield await event_fill(shared, event)

    return trades(), stack.aclose

  async with (
    Subscription[Trade]
    .of(connect)
    .subscribe(queue_size=queue_size, overflow=overflow) as stream
  ):
    yield stream
