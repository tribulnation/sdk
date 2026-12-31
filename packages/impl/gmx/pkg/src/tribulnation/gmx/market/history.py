"""The wallet's fills, from GMX's list of its order events."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime

from typing_extensions import AsyncIterable, Sequence
from typed_gmx.schemas import Trade as Event
from tribulnation.sdk.core import OverflowPolicy
from tribulnation.sdk.market import ExchangeTrade, Trade

from ..core import Shared
from ..network import COLLATERAL_DECIMALS, Listing, scaled

INCREASES = (2, 3, 8)
"""The types of order that open or add: market, limit and stop. The others reduce."""


async def collateral_of(shared: Shared, event: Event) -> str:
  """The token of the position an order changed. One that opens can pay with another token,
  swapped on its way in; `swapPath` of one that closes swaps what it pays out."""
  token = event['initialCollateralTokenAddress']
  if event['orderType'] in INCREASES and event['swapPath']:
    pools = await shared.pools()
    for address in event['swapPath']:
      long, short = pools[address.lower()]
      token = short if token == long else long
  return token


def trade_of(shared: Shared, listing: Listing, event: Event) -> ExchangeTrade | None:
  """The fill of an executed order; `None` when it only moved collateral."""
  tokens, price = event.get('sizeDeltaInTokens'), event.get('executionPrice')
  if tokens and price:
    buys = event.get('isLong') == (event['orderType'] in INCREASES)
    fee = event.get('positionFeeAmount', 0) - event.get('traderDiscountAmount', 0)
    return ExchangeTrade(
      id=event['id'],
      order_id=event['orderKey'],
      client_order_id=next(
        (id for id, sent in shared.sent.items() if sent.key == event['orderKey']), None
      ),
      price=listing.price(price),
      qty=listing.qty(tokens if buys else -tokens),
      time=event['timestamp'],
      maker=False,
      fee=Trade.Fee(
        amount=scaled(fee, COLLATERAL_DECIMALS), asset=shared.network.collateral
      ),
      details=event,
      market_id=shared.market_id(listing.address),
    )


async def fills(shared: Shared, events: Sequence[Event]) -> Sequence[ExchangeTrade]:
  """The fills among executed orders, on the markets served and in USDC."""
  listings = await shared.markets()
  found: list[ExchangeTrade] = []
  for event in events:
    listing = listings.get(event.get('marketAddress', ''))
    if (
      listing is not None
      and (trade := trade_of(shared, listing, event)) is not None
      and await collateral_of(shared, event) == shared.network.collateral_address
    ):
      found.append(trade)
  return found


async def trades_history(
  shared: Shared, market_token: str | None, *, start: datetime, end: datetime
) -> AsyncIterable[Sequence[ExchangeTrade]]:
  """The wallet's fills in `[start, end]`, newest first, on one market or on every one.

  Raises:
    ValueError: GMX does not list the market, so its fills cannot be read.
  """
  if market_token is not None:
    await shared.market(market_token)
  pages = shared.executions(market_address=market_token, since=start, until=end)
  async for page in pages:
    trades = await fills(shared, page)
    yield [trade for trade in trades if trade.time is not None and trade.time >= start]


@asynccontextmanager
async def trades_stream(
  shared: Shared, market_token: str, *, queue_size: int, overflow: OverflowPolicy
) -> AsyncIterator[AsyncIterable[Trade]]:
  """The wallet's new fills on a market. The queue holds those of every market."""
  market_id = shared.market_id(market_token)
  async with shared.new_executions.subscribe(
    queue_size=queue_size, overflow=overflow
  ) as events:

    async def trades() -> AsyncIterator[Trade]:
      """The fills on this market."""
      async for event in events:
        for trade in await fills(shared, [event]):
          if trade.market_id == market_id:
            yield trade

    yield trades()
