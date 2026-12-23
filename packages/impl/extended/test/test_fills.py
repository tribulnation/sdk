"""The client order id on the account's fills, from history and from the stream."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from typing_extensions import Any, AsyncIterator

import pytest
from typed_core import PaginatedResponse

from tribulnation.extended import ExtendedMarket
from tribulnation.extended.market.exchanges import ExtendedPerpExchange

T0 = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
CLIENT_ID = '0123456789abcdef0123456789abcdef'


def fill(id: int, *, external_id: str) -> dict[str, Any]:
  """A buy fill of order `100 + id`."""
  return {
    'id': id,
    'accountId': 1,
    'market': 'OP-USD',
    'orderId': 100 + id,
    'externalOrderId': external_id,
    'side': 'BUY',
    'price': Decimal('0.12'),
    'qty': Decimal('10'),
    'value': Decimal('1.2'),
    'fee': Decimal('0.0003'),
    'tradeType': 'TRADE',
    'createdTime': T0,
    'isTaker': True,
  }


FILLS = [fill(1, external_id=CLIENT_ID), fill(2, external_id='102')]
"""A fill carrying the client's id, and an RFQ one repeating the order id instead."""


class AccountStream:
  """The account stream, pushing `FILLS` in one frame."""

  async def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
    """One `TRADE` frame."""
    yield {'type': 'TRADE', 'data': {'trades': FILLS}}

  async def unsubscribe(self):
    """Nothing to release."""


@pytest.fixture
async def exchange():
  """The perpetual exchange, with the venue's fills served locally."""
  async with ExtendedMarket.new(public=True) as venue:

    async def markets() -> list[Any]:
      """One RFQ market."""
      return [
        {
          'name': 'OP-USD',
          'type': 'PERPETUAL',
          'isRfq': True,
          'collateralAssetName': 'USD',
        }
      ]

    async def fetch(state: int) -> tuple[list[dict[str, Any]], None]:
      """The only page of fills."""
      return FILLS, None

    async def account() -> AccountStream:
      """Connect."""
      return AccountStream()

    client = venue.shared.client
    client.info.markets = markets  # type: ignore[method-assign]
    client.account.trades_paged = lambda *a, **kw: PaginatedResponse(0, fetch)  # type: ignore[method-assign]
    client.streams.account = account  # type: ignore[method-assign]
    yield await venue.perp_exchange('perp')


async def test_history_drops_an_order_id_sent_as_the_client_id(
  exchange: ExtendedPerpExchange,
):
  """An RFQ fill's `externalOrderId` is the order id, not a client order id."""
  market = await exchange.market('OP-USD')
  hour = timedelta(hours=1)
  fills = [t async for p in market.trades_history(T0 - hour, T0 + hour) for t in p]
  assert [(t.order_id, t.client_order_id) for t in fills] == [
    ('101', CLIENT_ID),
    ('102', None),
  ]


async def test_stream_drops_an_order_id_sent_as_the_client_id(
  exchange: ExtendedPerpExchange,
):
  """The stream reports the same ids as the history."""
  market = await exchange.market('OP-USD')
  async with market.trades_stream() as stream:
    updates = aiter(stream)
    fills = [await anext(updates), await anext(updates)]
  assert [(t.order_id, t.client_order_id) for t in fills] == [
    ('101', CLIENT_ID),
    ('102', None),
  ]
