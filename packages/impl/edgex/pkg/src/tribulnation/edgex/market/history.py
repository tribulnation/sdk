"""Candles, funding rates and payments, personal fills and the account's fills stream."""

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta

from typing_extensions import (
  AsyncIterable,
  AsyncIterator,
  Literal,
  Mapping,
  Sequence,
)
from typed_edgex.schemas import Kline, OrderFill, PositionTransaction
from typed_edgex.streams.account import AccountMessage
from tribulnation.sdk.core import (
  NetworkError,
  OverflowPolicy,
  Subscription,
  exception_wrapper,
)
from tribulnation.sdk.market import (
  Candle,
  CandleInterval,
  ExchangeFundingPayment,
  ExchangeTrade,
  FundingPayment,
  FundingRate,
  Trade,
)

from ..core import Shared
from .common import SNAPSHOT_TIMEOUT, parse_trade

log = logging.getLogger(__name__)

INTERVALS: Mapping[
  CandleInterval,
  Literal['MINUTE_1', 'MINUTE_5', 'MINUTE_15', 'HOUR_1', 'HOUR_4', 'DAY_1'],
] = {
  '1m': 'MINUTE_1',
  '5m': 'MINUTE_5',
  '15m': 'MINUTE_15',
  '1h': 'HOUR_1',
  '4h': 'HOUR_4',
  '1d': 'DAY_1',
}
"""edgeX's interval for each contract interval."""
CANDLE_INTERVALS = frozenset(INTERVALS)
PAGE = 1000
"""Rows per request, the most edgeX serves."""
ACCOUNT_PAGE = 100
"""Fills or funding payments per request, the most edgeX serves."""
FAILED = frozenset({'CENSOR_FAILURE', 'L2_REJECT', 'L2_REJECT_APPROVED'})
"""Statuses of what edgeX matched or charged but failed to settle."""
REMEMBERED_FILLS = 10_000
"""Streamed fills remembered, to yield each once."""
FILLS = 'fills'
"""The one key of `Shared.fills`: the account has one stream."""
MILLISECOND = timedelta(milliseconds=1)
"""edgeX's time resolution. Range ends are exclusive and cut to it, so requests ask for one
more and drop what falls outside."""


def parse_candle(row: Kline) -> Candle:
  """A trade candle, stamped with its open time."""
  return Candle(
    time=row['klineTime'],
    open=row['open'],
    high=row['high'],
    low=row['low'],
    close=row['close'],
    volume=row['size'],
    quote_volume=row['value'],
    trades=row['trades'],
  )


async def candles(
  shared: Shared,
  market: str,
  interval: CandleInterval,
  start: datetime,
  end: datetime,
) -> AsyncIterable[Sequence[Candle]]:
  """Closed trade candles opening in `[start, end)`, newest first."""
  contract = await shared.contract(market)
  pages = shared.client.quote.kline_paged(
    contract_id=contract['contractId'],
    kline_type=INTERVALS[interval],
    price_type='LAST_PRICE',
    filter_begin_kline_time_inclusive=start,
    filter_end_kline_time_exclusive=end + MILLISECOND,
    size=PAGE,
  ).via(shared.call)
  async for page in pages:
    if rows := [parse_candle(row) for row in page if start <= row['klineTime'] < end]:
      yield rows


async def funding_rates(
  shared: Shared, market: str, start: datetime | None, end: datetime | None
) -> AsyncIterable[Sequence[FundingRate]]:
  """Settled rates with `start <= time <= end`, newest first; positive when longs pay."""
  contract = await shared.contract(market)
  pages = shared.client.funding.history_paged(
    contract_id=contract['contractId'],
    filter_settlement_funding_rate=True,
    filter_begin_time_inclusive=start,
    filter_end_time_exclusive=None if end is None else end + MILLISECOND,
    size=PAGE,
  ).via(shared.call)
  async for page in pages:
    rows = [
      FundingRate(rate=row['fundingRate'], time=row['fundingTime'])
      for row in page
      if (start is None or start <= row['fundingTime'])
      and (end is None or row['fundingTime'] <= end)
    ]
    if rows:
      yield rows


def failed(row: OrderFill | PositionTransaction) -> bool:
  """Whether edgeX failed to settle the row."""
  return row.get('censorStatus') in FAILED


def settled(row: OrderFill | PositionTransaction) -> bool:
  """Whether to report the row; one that failed to settle is logged and left out."""
  if failed(row):
    log.warning(
      'edgeX contract %s: left out %s, which failed to settle (%s)',
      row['contractId'],
      row['id'],
      row.get('censorStatus'),
    )
  return not failed(row)


async def contract_filter(shared: Shared, market: str | None) -> list[str] | None:
  """The contract ids to ask account rows of; `None` asks for every contract's."""
  if market is not None:
    return [(await shared.contract(market))['contractId']]


async def trades_history(
  shared: Shared, market: str | None, start: datetime, end: datetime
) -> AsyncIterable[Sequence[Trade]]:
  """Fills created with `start <= time <= end`, of one contract, or of every one as
  `ExchangeTrade`s. Fills that failed to settle are left out."""
  pages = shared.client.order.fills_paged(
    filter_contract_id_list=await contract_filter(shared, market),
    filter_start_created_time_inclusive=start,
    filter_end_created_time_exclusive=end + MILLISECOND,
    size=ACCOUNT_PAGE,
  ).via(shared.call)
  async for page in pages:
    trades: list[Trade] = []
    for row in page:
      if start <= row['createdTime'] <= end and settled(row):
        name = await shared.name_of(row['contractId'])
        trade = parse_trade(row)
        trades.append(
          trade if market is not None else ExchangeTrade(**vars(trade), market_id=name)
        )
    if trades:
      yield trades


async def funding_payments(
  shared: Shared, market: str | None, start: datetime, end: datetime
) -> AsyncIterable[Sequence[FundingPayment]]:
  """Funding settled with `start <= time <= end`, of one contract, or of every one as
  `ExchangeFundingPayment`s. Settlements that failed are left out."""
  pages = shared.client.account.position_transactions_paged(
    filter_contract_id_list=await contract_filter(shared, market),
    filter_type_list=['SETTLE_FUNDING_FEE'],
    filter_start_created_time_inclusive=start,
    filter_end_created_time_exclusive=end + MILLISECOND,
    size=ACCOUNT_PAGE,
  ).via(shared.call)
  async for page in pages:
    payments: list[FundingPayment] = []
    for row in page:
      if start <= row['createdTime'] <= end and settled(row):
        name = await shared.name_of(row['contractId'])
        amount, time = row['deltaFundingFee'], row['createdTime']
        payments.append(
          FundingPayment(amount=amount, time=time)
          if market is not None
          else ExchangeFundingPayment(amount=amount, time=time, market_id=name)
        )
    if payments:
      yield payments


async def await_snapshot(messages: AsyncIterator[AccountMessage]):
  """Read up to the account stream's first snapshot.

  Raises:
    NetworkError: The stream ended without one.
  """
  async for message in messages:
    if message['event'] == 'Snapshot':
      return
  raise NetworkError('edgeX account stream ended before its snapshot')


def fills_subscription(shared: Shared) -> Subscription[ExchangeTrade]:
  """The account's one stream, of every contract's new fills; edgeX's client opens only
  one per account."""
  if FILLS not in shared.fills:
    seen: dict[str, None] = {}
    """Ids of the fills yielded, oldest first, kept across connections."""

    @exception_wrapper()
    async def connect() -> Subscription.Context[ExchangeTrade]:
      """Connect, returning once the first snapshot shows the stream is live."""
      stream = await shared.client.streams.account()
      messages = aiter(stream)
      try:
        await asyncio.wait_for(await_snapshot(messages), SNAPSHOT_TIMEOUT)
      except BaseException as exc:
        with suppress(Exception):
          await stream.unsubscribe()
        if isinstance(exc, asyncio.TimeoutError):
          raise NetworkError('edgeX account stream sent no snapshot') from exc
        raise

      @exception_wrapper()
      async def fills() -> AsyncIterator[ExchangeTrade]:
        """Each new fill, once: edgeX can send one again as its status changes."""
        async for message in messages:
          # A snapshot is the account's state, not something that happened.
          if message['event'] != 'Snapshot':
            data = message['data']
            client_ids = {o['id']: o['clientOrderId'] for o in data.get('order', [])}
            for row in data.get('orderFillTransaction', []):
              if row['id'] in seen:
                if failed(row):
                  log.warning(
                    'edgeX fill %s, already streamed, failed to settle', row['id']
                  )
              elif settled(row):
                name = await shared.name_of(row['contractId'])
                trade = parse_trade(
                  row, client_order_id=client_ids.get(row['orderId']) or None
                )
                seen[row['id']] = None
                if len(seen) > REMEMBERED_FILLS:
                  del seen[next(iter(seen))]
                yield ExchangeTrade(**vars(trade), market_id=name)

      return Subscription.Context(fills(), exception_wrapper()(stream.unsubscribe))

    shared.fills[FILLS] = Subscription(connect)
  return shared.fills[FILLS]


@asynccontextmanager
async def trades_stream(
  shared: Shared, market: str, *, queue_size: int, overflow: OverflowPolicy
):
  """Fan out the account's new fills, filtered to one contract. The queue holds every
  contract's, since they share one stream."""

  async def fills(stream: AsyncIterable[ExchangeTrade]) -> AsyncIterator[Trade]:
    """The contract's fills."""
    async for trade in stream:
      if trade.market_id == market:
        yield trade

  source = fills_subscription(shared)
  async with source.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield fills(stream)
