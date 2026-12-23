"""Personal fills and funding payments, from history and from the account stream."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from typing_extensions import Any

import pytest

from tribulnation.edgex.market import history
from tribulnation.edgex.market.exchanges import EdgexPerpExchange
from tribulnation.sdk.core import ApiError, AuthError, NetworkError, ValidationError
from tribulnation.sdk.market import ExchangeFundingPayment, ExchangeTrade, Trade

from .conftest import SAMPLES, FakeEdgex, contract, millis, paged

END = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
START = END - timedelta(hours=1)
MS = timedelta(milliseconds=1)


def fill(id: str = '1', time: datetime = END, **overrides: Any) -> dict[str, Any]:
  """A fill created at `time`."""
  row: dict[str, Any] = {
    **SAMPLES['fill'],
    'id': id,
    'orderId': '7',
    'createdTime': millis(time),
  }
  return {**row, **overrides}


def funding(id: str, time: datetime, **overrides: Any) -> dict[str, Any]:
  """A funding settlement of 0.25 USDC paid."""
  row: dict[str, Any] = {
    **SAMPLES['position_transaction'],
    'id': id,
    'type': 'SETTLE_FUNDING_FEE',
  }
  return {**row, 'deltaFundingFee': '-0.25', 'createdTime': millis(time), **overrides}


def ids(trades: Any) -> list[str]:
  """The trades' ids."""
  return [t.id for t in trades]


async def test_trades_history(edgex: FakeEdgex, account: EdgexPerpExchange):
  """A fee paid is positive, and a sell negative; fills have their created time."""
  rows = [fill(), fill('2', START, orderSide='SELL', direction='TAKER')]
  paged(edgex, 'getHistoryOrderFillTransactionPage', [rows])
  buy, sell = await account.trades_history('BTCUSDC', START, END)
  assert type(buy) is Trade
  assert (buy.id, buy.order_id, buy.client_order_id) == ('1', '7', None)
  assert (buy.price, buy.qty, buy.time) == (D('97444.5'), D('0.001'), END)
  assert buy.maker and buy.fee == Trade.Fee(amount=D('0.017540'), asset='USDC')
  assert (sell.qty, sell.maker) == (D('-0.001'), False)
  assert edgex.asked('getHistoryOrderFillTransactionPage') == [
    {
      'accountId': '42',
      'filterContractIdList': '30000001',
      'filterStartCreatedTimeInclusive': millis(START),
      'filterEndCreatedTimeExclusive': millis(END + MS),
      'size': '100',
    }
  ]


async def test_trade_bounds_are_inclusive(edgex: FakeEdgex, account: EdgexPerpExchange):
  """Adjoining windows neither lose nor repeat a fill."""
  rows = [fill('4', END + MS), fill('3', END), fill('2', START), fill('1', START - MS)]
  paged(edgex, 'getHistoryOrderFillTransactionPage', [rows])
  assert ids(await account.trades_history('BTCUSDC', START, END)) == ['3', '2']
  assert ids(await account.trades_history('BTCUSDC', END + MS, END + 2 * MS)) == ['4']


@pytest.mark.parametrize(
  'status', ['CENSOR_FAILURE', 'L2_REJECT', 'L2_REJECT_APPROVED']
)
async def test_failed_rows_are_left_out_of_history(
  edgex: FakeEdgex,
  account: EdgexPerpExchange,
  caplog: pytest.LogCaptureFixture,
  status: str,
):
  """They changed nothing; a warning names each."""
  paged(
    edgex,
    'getHistoryOrderFillTransactionPage',
    [[fill('55501', censorStatus=status), fill('2', censorStatus='INIT')]],
  )
  paged(
    edgex, 'getPositionTransactionPage', [[funding('55502', END, censorStatus=status)]]
  )
  with caplog.at_level(logging.WARNING):
    assert ids(await account.trades_history('BTCUSDC', START, END)) == ['2']
    assert await account.funding_payments('BTCUSDC', START, END) == []
  assert '55501' in caplog.text and '55502' in caplog.text


async def test_an_unknown_direction_is_refused(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """Neither maker nor taker is guessed."""
  paged(edgex, 'getHistoryOrderFillTransactionPage', [[fill(direction='UNKNOWN')]])
  with pytest.raises(ValidationError, match='direction'):
    await account.trades_history('BTCUSDC', START, END)


async def test_the_whole_exchanges_history(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """No contract filter, and each row names its market."""
  eth: dict[str, Any] = {'contractId': '30000002'}
  paged(edgex, 'getHistoryOrderFillTransactionPage', [[fill()], [fill('2', **eth)]])
  paged(edgex, 'getPositionTransactionPage', [[funding('3', END, **eth)]])
  trades = await account.trades_history(None, START, END)
  assert [(t.id, t.market_id) for t in trades] == [('1', 'BTCUSDC'), ('2', 'ETHUSDC')]
  assert type(trades[0]) is ExchangeTrade
  assert await account.funding_payments(None, START, END) == [
    ExchangeFundingPayment(amount=D('-0.25'), time=END, market_id='ETHUSDC')
  ]
  for endpoint in ('getHistoryOrderFillTransactionPage', 'getPositionTransactionPage'):
    assert 'filterContractIdList' not in edgex.asked(endpoint)[0]


async def test_an_unknown_contract_is_looked_up_once(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """A new contract's fills show after one refetch; an unlisted one's are not skipped."""
  await account.markets()
  paged(edgex, 'getHistoryOrderFillTransactionPage', [[fill(contractId='30000009')]])
  with pytest.raises(ApiError, match='30000009'):
    await account.trades_history(None, START, END)
  assert len(edgex.asked('getMetaData')) == 2
  metadata: dict[str, Any] = {**SAMPLES['metadata']}
  metadata['contractList'] = [contract('30000009', 'NEWUSDC')]
  edgex.answers['getMetaData'] = lambda query: metadata
  [trade] = await account.trades_history(None, START, END)
  assert trade.market_id == 'NEWUSDC'


async def test_funding_payments(edgex: FakeEdgex, account: EdgexPerpExchange):
  """Only settlements are asked for; negative when paid, both bounds included."""
  rows = [funding('4', END + MS), funding('3', END), funding('2', START - MS)]
  paged(edgex, 'getPositionTransactionPage', [rows])
  [payment] = await account.funding_payments('BTCUSDC', START, END)
  assert (payment.amount, payment.time) == (D('-0.25'), END)
  [query] = edgex.asked('getPositionTransactionPage')
  assert query['filterTypeList'] == 'SETTLE_FUNDING_FEE'
  assert query['filterContractIdList'] == '30000001'


async def test_streamed_fills(edgex: FakeEdgex, account: EdgexPerpExchange):
  """Markets share one stream, each seeing its own fills; the client order id comes from
  the order in the same message. The snapshot is not a fill, whatever it carries."""
  eth = fill('2', contractId='30000002', orderId='8')
  async with (
    account.trades_stream('BTCUSDC') as btc_trades,
    account.trades_stream('ETHUSDC') as eth_trades,
  ):
    assert len(edgex.accounts) == 1
    await edgex.event('Snapshot', orderFillTransaction=[fill('0')])
    order: dict[str, Any] = {**SAMPLES['order'], 'id': '7', 'clientOrderId': '77'}
    await edgex.event('ORDER_UPDATE', order=[order], orderFillTransaction=[fill(), eth])
    btc, other = await anext(aiter(btc_trades)), await anext(aiter(eth_trades))
  assert (btc.id, btc.client_order_id, btc.qty) == ('1', '77', D('0.001'))
  assert (other.id, other.client_order_id) == ('2', None)


async def test_a_repeated_fill_is_streamed_once(
  edgex: FakeEdgex, account: EdgexPerpExchange, caplog: pytest.LogCaptureFixture
):
  """edgeX sends a fill again as its status changes, on a later connection too. One that
  failed is left out, and one that fails after being streamed is a warning."""
  with caplog.at_level(logging.WARNING):
    async with account.trades_stream('BTCUSDC') as trades:
      stream = aiter(trades)
      await edgex.event('ORDER_UPDATE', orderFillTransaction=[fill('55501')])
      await edgex.event(
        'ORDER_UPDATE',
        orderFillTransaction=[
          fill('55501', censorStatus='L2_APPROVED'),
          fill('55502', censorStatus='CENSOR_FAILURE'),
          fill('55503'),
        ],
      )
      assert [(await anext(stream)).id for _ in range(2)] == ['55501', '55503']
      assert '55502' in caplog.text and '55501' not in caplog.text
      failure = fill('55501', censorStatus='L2_REJECT')
      await edgex.event('ANYTHING', orderFillTransaction=[failure, fill('55504')])
      assert (await anext(stream)).id == '55504'
      assert '55501' in caplog.text
    async with account.trades_stream('BTCUSDC') as trades:
      await edgex.event('X', orderFillTransaction=[fill('55504'), fill('55505')])
      assert (await anext(aiter(trades))).id == '55505'


async def test_a_slow_reader_gets_an_error(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """By default a fill is never dropped silently."""
  await account.markets()
  async with account.trades_stream('BTCUSDC', queue_size=1) as trades:
    stream = aiter(trades)
    await edgex.event('X', orderFillTransaction=[fill('1'), fill('2')])
    assert (await anext(stream)).id == '1'
    with pytest.raises(NetworkError, match='fell behind'):
      await anext(stream)


async def test_remembered_fills_are_bounded(
  edgex: FakeEdgex, account: EdgexPerpExchange, monkeypatch: pytest.MonkeyPatch
):
  """The oldest id is forgotten first."""
  monkeypatch.setattr(history, 'REMEMBERED_FILLS', 2)
  async with account.trades_stream('BTCUSDC') as trades:
    stream = aiter(trades)
    for id in ('1', '2', '3', '3', '2', '1'):
      await edgex.event('X', orderFillTransaction=[fill(id)])
    assert [(await anext(stream)).id for _ in range(4)] == ['1', '2', '3', '1']


async def test_entering_waits_for_the_snapshot(
  edgex: FakeEdgex, account: EdgexPerpExchange, monkeypatch: pytest.MonkeyPatch
):
  """Without one the stream may be dead: it fails, and frees the channel for the next."""
  monkeypatch.setattr(history, 'SNAPSHOT_TIMEOUT', 0.1)
  edgex.snapshots = False
  with pytest.raises(NetworkError, match='snapshot'):
    async with account.trades_stream('BTCUSDC'):
      pass
  await asyncio.wait_for(edgex.accounts[0].wait_closed(), 5)
  edgex.snapshots = True
  async with account.trades_stream('BTCUSDC') as trades:
    await edgex.event('X', orderFillTransaction=[fill()])
    assert (await anext(aiter(trades))).id == '1'
  assert len(edgex.accounts) == 2


async def test_giving_up_on_the_snapshot_frees_the_stream(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """A caller cancelled while waiting leaves nothing open."""
  edgex.snapshots = False

  async def enter():
    """Wait for a snapshot that never comes."""
    async with account.trades_stream('BTCUSDC'):
      pass

  task = asyncio.create_task(enter())
  while not edgex.accounts:
    await asyncio.sleep(0.01)
  await asyncio.sleep(0.05)
  task.cancel()
  with pytest.raises(asyncio.CancelledError):
    await task
  await asyncio.wait_for(edgex.accounts[0].wait_closed(), 5)
  edgex.snapshots = True
  async with account.trades_stream('BTCUSDC'):
    pass


async def test_a_dropped_stream_fails_every_market(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """Nothing reconnects by itself; entering again starts a new stream."""
  async with (
    account.trades_stream('BTCUSDC') as btc,
    account.trades_stream('ETHUSDC') as eth,
  ):
    await edgex.accounts[0].close()
    for trades in (btc, eth):
      with pytest.raises(NetworkError):
        await anext(aiter(trades))
  async with account.trades_stream('BTCUSDC') as trades:
    await edgex.event('X', orderFillTransaction=[fill()])
    assert (await anext(aiter(trades))).id == '1'


async def test_a_public_client_has_no_fills(
  edgex: FakeEdgex, exchange: EdgexPerpExchange
):
  """The stream and the history need the API key."""
  with pytest.raises(AuthError):
    async with exchange.trades_stream('BTCUSDC'):
      pass
  with pytest.raises(AuthError):
    await exchange.trades_history('BTCUSDC', START, END)
  assert edgex.accounts == []
