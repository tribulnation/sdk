"""Trading a USDC-margined perpetual: the `USDC-FUTURES` category on every request, on the
unified pool the USDT line uses. The order lifecycle itself is `test_perp_trading.py`'s."""

from typing_extensions import TYPE_CHECKING, Any, AsyncIterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tribulnation.sdk.core import LeverageNotSet, MissingData
from tribulnation.sdk.market import Fees, FundingPayment
from tribulnation.bitget.market import BitgetMarket
from tribulnation.bitget.market.perp_market import PerpMarket

if TYPE_CHECKING:
  from conftest import FakeBitget

END = datetime(2026, 12, 29, tzinfo=timezone.utc)
START = END - timedelta(days=40)


async def test_an_order_is_placed_listed_replaced_and_cancelled(
  usdc_fake: 'FakeBitget', enaperp: PerpMarket
):
  """The fake refuses any order or read sent under another category or symbol."""
  placed = await enaperp.place_order(
    {'type': 'POST_ONLY', 'qty': Decimal(2500), 'price': Decimal('0.0020')}
  )
  [listed] = await enaperp.open_orders()
  assert listed.id == placed.id
  moved = await enaperp.replace_order(
    placed.id, {'type': 'POST_ONLY', 'qty': Decimal(2500), 'price': Decimal('0.0021')}
  )
  [listed] = await enaperp.open_orders()
  assert (listed.id, listed.price) == (moved.id, Decimal('0.0021'))
  await enaperp.cancel_order(moved.id)
  await enaperp.cancel_open_orders()
  sent = {e: p['category'] for m, e, p in usdc_fake.requests if m == 'POST'}
  assert sent == dict.fromkeys(
    (
      'trade/place-order',
      'trade/modify-order',
      'trade/cancel-order',
      'trade/cancel-symbol-order',
    ),
    'USDC-FUTURES',
  )


async def test_a_reduce_only_ioc_closes_the_position(
  usdc_fake: 'FakeBitget', enaperp: PerpMarket
):
  """A fill moves the USDC contract's position, and `reduce_only` is sent."""
  await enaperp.place_order(
    {'type': 'MARKET', 'qty': Decimal(2500), 'price': Decimal('0.0025')}
  )
  assert (await enaperp.perp_position()).size == 2500
  closed = await enaperp.place_order(
    {'type': 'MARKET', 'qty': Decimal(-2500), 'price': Decimal('0.0024')},
    settings={'bitget': {'reduce_only': True}},
  )
  assert closed.filled_qty == 2500
  assert usdc_fake.requests[-2][2]['reduceOnly'] == 'yes'
  assert (await enaperp.perp_position()).size == 0


async def test_leverage_is_the_usdc_contracts_own(
  usdc_fake: 'FakeBitget', enaperp: PerpMarket
):
  """A row of the same symbol under `USDT-FUTURES` is not this market's."""
  usdc_fake.symbol_configs.append(
    {
      'category': 'USDT-FUTURES',
      'symbol': 'ENAPERP',
      'marginMode': 'crossed',
      'leverage': '7',
    }
  )
  with pytest.raises(LeverageNotSet):
    await enaperp.leverage()
  await enaperp.set_leverage(Decimal(3))
  assert await enaperp.leverage() == 3


async def test_the_collateral_is_the_usdt_lines_pool(enaperp: PerpMarket):
  """Both lines name one pool, so a caller reserving on both counts it once."""
  assert await enaperp.collateral_id() == 'bg:usdt'
  assert (await enaperp.perp_collateral()).free_collateral == 800
  venue = BitgetMarket(account=enaperp.account, cache=enaperp.cache)
  assert (await venue.collateral('usdc')).free_collateral == 800


async def test_the_fill_stream_keeps_this_contracts_fills(
  enaperp: PerpMarket, monkeypatch: pytest.MonkeyPatch
):
  """One account-wide channel carries every line; only USDC `ENAPERP` is delivered."""

  def fill(category: str, symbol: str) -> dict[str, Any]:
    return {
      'category': category,
      'symbol': symbol,
      'execId': f'{category}:{symbol}',
      'orderId': '1',
      'clientOid': '',
      'execPrice': Decimal('0.2'),
      'execQty': Decimal(10),
      'side': 'buy',
      'tradeScope': 'maker',
      'execTime': END,
      'feeDetail': [{'feeCoin': 'USDC', 'fee': Decimal('0.0004')}],
    }

  async def pushes() -> AsyncIterator[dict[str, Any]]:
    yield {
      'data': [
        fill('usdt-futures', 'ENAUSDT'),
        fill('usdt-futures', 'ENAPERP'),
        fill('usdc-futures', 'ENAPERP'),
      ]
    }

  stream = SimpleNamespace(stream=pushes(), unsubscribe=AsyncMock())
  monkeypatch.setattr(
    type(enaperp.client.uta_streams), 'fill', AsyncMock(return_value=stream)
  )
  async with enaperp.trades_stream() as trades:
    trade = await anext(aiter(trades))
  assert trade.id == 'usdc-futures:ENAPERP'
  assert trade.qty == 10 and trade.fee is not None and trade.fee.asset == 'USDC'


def past_fill(category: str, symbol: str) -> dict[str, Any]:
  """One row of the fill history, a day before `END`."""
  time = str(int((END - timedelta(days=1)).timestamp() * 1000))
  return {
    'execId': f'{category}:{symbol}',
    'orderId': '1',
    'category': category,
    'symbol': symbol,
    'orderType': 'limit',
    'side': 'sell',
    'execPrice': '0.2',
    'execQty': '10',
    'execValue': '2',
    'tradeScope': 'maker',
    'feeDetail': [{'feeCoin': 'USDC', 'fee': '0.0004'}],
    'createdTime': time,
    'updatedTime': time,
    'clientOid': '',
    'posSide': '',
    'execLinkId': '2',
    'isRPI': 'NO',
  }


async def test_trades_history_keeps_this_contracts_fills(
  usdc_fake: 'FakeBitget', enaperp: PerpMarket
):
  """Bitget filters by category only, so other contracts of the line are dropped here."""
  usdc_fake.fills = [
    past_fill('USDT-FUTURES', 'ENAPERP'),
    past_fill('USDC-FUTURES', 'BTCPERP'),
    past_fill('USDC-FUTURES', 'ENAPERP'),
  ]
  [trade] = await enaperp.trades_history(START, END)
  assert trade.id == 'USDC-FUTURES:ENAPERP'
  assert trade.qty == -10 and trade.fee is not None and trade.fee.asset == 'USDC'


async def test_fees_are_the_usdc_lines(usdc_fake: 'FakeBitget', enaperp: PerpMarket):
  """The same symbol under `USDT-FUTURES` has other rates."""

  def rates(maker: str, taker: str) -> list[dict[str, str]]:
    return [{'symbol': 'ENAPERP', 'makerFeeRate': maker, 'takerFeeRate': taker}]

  usdc_fake.fee_rates = {
    'USDT-FUTURES': rates('0.01', '0.02'),
    'USDC-FUTURES': rates('0.0002', '0.0006'),
  }
  assert await enaperp.fees() == Fees.symmetric(
    maker=Decimal('0.0002'), taker=Decimal('0.0006')
  )


def settlement(type: str, amount: str, days: int, symbol: str = 'ENAPERP'):
  """One funding row of the ledger, `days` before `END`."""
  return {
    'category': 'USDC-FUTURES',
    'id': f'{type}{days}{symbol}',
    'symbol': symbol,
    'coin': 'USDC',
    'type': type,
    'amount': amount,
    'fee': '0',
    'balance': '100',
    'ts': str(int((END - timedelta(days=days)).timestamp() * 1000)),
  }


@pytest.mark.parametrize('sent', ['0.5', '-0.5'])
async def test_funding_payments_are_signed_by_their_ledger_type(
  usdc_fake: 'FakeBitget', enaperp: PerpMarket, sent: str
):
  """Received positive and paid negative, however Bitget signs `amount`, over more than
  one 30-day window and without the other contracts' rows."""
  usdc_fake.ledger = [
    settlement('CONTRACT_MAIN_SETTLE_FEE_USER_IN', '0.7', 1),
    settlement('CONTRACT_MAIN_SETTLE_FEE_USER_IN', '9', 1, 'BTCPERP'),
    settlement('CONTRACT_MAIN_SETTLE_FEE_USER_OUT', sent, 35),
    settlement('MARGIN_SETTLE_FEE_USER_OUT', sent, 36),
  ]
  payments = await enaperp.funding_payments(START, END)
  assert sorted(payments, key=lambda p: p.time) == [
    FundingPayment(amount=Decimal('-0.5'), time=END - timedelta(days=36)),
    FundingPayment(amount=Decimal('-0.5'), time=END - timedelta(days=35)),
    FundingPayment(amount=Decimal('0.7'), time=END - timedelta(days=1)),
  ]


async def test_a_funding_payment_without_a_contract_is_not_dropped(
  usdc_fake: 'FakeBitget', enaperp: PerpMarket
):
  """It may be this market's, so the total would be silently short."""
  usdc_fake.ledger = [settlement('CONTRACT_MAIN_SETTLE_FEE_USER_IN', '0.7', 1, '')]
  with pytest.raises(MissingData):
    await enaperp.funding_payments(START, END)


async def test_a_classic_account_is_refused_before_any_request(
  usdc_fake: 'FakeBitget', classic_enaperp: PerpMarket
):
  """Classic keeps USDC futures in a wallet this adapter does not read."""
  market = classic_enaperp
  for method in (
    market.fees,
    market.open_orders,
    market.perp_position,
    market.available_notional,
    market.perp_collateral,
    market.leverage,
    lambda: market.trades_history(START, END),
    lambda: market.funding_payments(START, END),
    lambda: market.place_order(
      {'type': 'LIMIT', 'qty': Decimal(1), 'price': Decimal(1)}
    ),
  ):
    with pytest.raises(NotImplementedError):
      await method()
  with pytest.raises(NotImplementedError):
    async with market.trades_stream():
      pass
  assert usdc_fake.requests == []
