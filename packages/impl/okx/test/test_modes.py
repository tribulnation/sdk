"""What each account mode serves."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import asyncio

import pytest
from typing_extensions import Any, Awaitable, Callable
from typed_okx import OKX
from tribulnation.sdk.core import Error
from tribulnation.sdk.market import Market, Order, PerpMarket, SpotMarket
from tribulnation.okx import OkxMarket

from .trading_fakes import Trading, codes

ORDER: Order = {'type': 'LIMIT', 'qty': '0.01', 'price': '50000'}
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
Call = Callable[[], Awaitable[object]]


def order_calls(market: Market) -> list[Call]:
  """Every way to place an order."""
  return [
    lambda: market.place_order(ORDER),
    lambda: market.place_orders([ORDER]),
    lambda: market.replace_order('1', ORDER),
    lambda: market.replace_orders([('1', ORDER)]),
  ]


@pytest.mark.parametrize('borrows', [False, True])
@pytest.mark.parametrize('positions', ['net_mode', 'long_short_mode'])
@pytest.mark.parametrize('mode', ['1', '2', '3', '4'])
async def test_where_orders_are_served(
  spot: SpotMarket,
  swap: PerpMarket,
  trading: Trading,
  mode: str,
  positions: str,
  borrows: bool,
):
  """Spot in modes 1, unless it borrows, and 2; perpetuals in mode 2 with net positions."""
  trading.config = {'acctLv': mode, 'posMode': positions, 'enableSpotBorrow': borrows}
  served = {
    'spot': mode == '2' or (mode == '1' and not borrows),
    'perp': mode == '2' and positions == 'net_mode',
  }
  for market in (spot, swap):
    for call in order_calls(market):
      trading.placed.clear()
      trading.canceled.clear()
      if served[market.exchange_id]:
        await call()
        assert len(trading.placed) == 1
      else:
        with pytest.raises(NotImplementedError) as caught:
          await call()
        assert trading.placed == [] and trading.canceled == []
        if mode in ('3', '4'):
          assert f'account mode {mode}' in str(caught.value)


def perp_money(market: PerpMarket) -> list[Call]:
  """What needs one margin pool per currency."""
  return [
    market.perp_collateral,
    market.collateral,
    market.collateral_id,
    market.available_notional,
    lambda: market.hold(qty=Decimal('0.01'), price=Decimal(50000)),
    market.remaining_position_limit,
    lambda: market.set_leverage(Decimal(3)),
  ]


@pytest.mark.parametrize('mode', ['1', '3', '4'])
async def test_perp_money_in_other_modes(
  swap: PerpMarket, xperp: PerpMarket, trading: Trading, mode: str
):
  """It raises and names the mode, before any other request."""
  trading.config['acctLv'] = mode
  for market in (swap, xperp):
    for call in perp_money(market):
      with pytest.raises(NotImplementedError, match=f'account mode {mode}'):
        await call()


async def test_xperp_collateral(xperp: PerpMarket, trading: Trading):
  """In futures mode too, no rule says which balance margins them."""
  for call in perp_money(xperp)[:5]:
    with pytest.raises(NotImplementedError, match='X-Perps'):
      await call()


@pytest.mark.parametrize('mode', ['3', '4'])
async def test_spot_fills_in_other_modes(
  venue: OkxMarket, spot: SpotMarket, trading: Trading, mode: str
):
  """OKX does not say under which type it files them."""
  trading.config['acctLv'] = mode
  exchange = await venue.spot_exchange('spot')
  for pages in (
    spot.trades_history(NOW, NOW),
    exchange.trades_history(None, NOW, NOW),
  ):
    with pytest.raises(NotImplementedError, match=f'account mode {mode}'):
      await pages


@pytest.mark.parametrize('mode', ['3', '4'])
async def test_what_every_mode_serves(
  client: OKX,
  monkeypatch: pytest.MonkeyPatch,
  spot: SpotMarket,
  swap: PerpMarket,
  trading: Trading,
  mode: str,
):
  """Cancels, balances, positions and open orders."""
  trading.config['acctLv'] = mode
  opened: list[Any] = []

  async def nothing(*args: Any, **kwargs: Any) -> list[Any]:
    """No position and no order."""
    return opened

  async def balance() -> list[Any]:
    """An empty account."""
    return [{'details': []}]

  monkeypatch.setattr(client.account, 'positions', nothing)
  monkeypatch.setattr(client.account, 'balance', balance)
  monkeypatch.setattr(client.trade, 'orders_pending', nothing)
  assert (await spot.balances()).base.total == 0
  assert (await swap.perp_position()).size == 0
  for market in (spot, swap):
    assert await market.open_orders() == []
    await market.cancel_order('1')
    await market.cancel_orders(['1'])
    assert await market.cancel_open_orders() == []


@pytest.mark.parametrize('code', ['51000', '51010'])
async def test_a_changed_mode_is_read_again(
  spot: SpotMarket, trading: Trading, monkeypatch: pytest.MonkeyPatch, code: str
):
  """The modes are shared for 5 minutes, or until OKX refuses an order because of them."""
  await spot.place_order(ORDER)
  await spot.place_order(ORDER)
  assert trading.config_reads == 1
  trading.replies = [codes(code)]
  with pytest.raises(Error):
    await spot.place_order(ORDER)
  trading.config['acctLv'] = '3'
  with pytest.raises(NotImplementedError):
    await spot.place_order(ORDER)
  assert trading.config_reads == 2
  loop = asyncio.get_running_loop()
  later = loop.time() + 301
  monkeypatch.setattr(loop, 'time', lambda: later)
  trading.config['acctLv'] = '2'
  await spot.place_order(ORDER)
  assert trading.config_reads == 3


async def test_leverage_is_forgotten_after_its_refusal(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket, trading: Trading
):
  """OKX's code 51186 says that the leverage is above the maximum."""
  reads: list[Any] = []

  async def leverage_info(**kwargs: Any) -> list[Any]:
    """Cross leverage of 5."""
    reads.append(kwargs)
    return [{'lever': Decimal(5)}]

  monkeypatch.setattr(client.account, 'leverage_info', leverage_info)
  shared = timedelta(hours=1)
  await swap.leverage(ttl=shared)
  assert await swap.leverage(ttl=shared) == 5
  assert len(reads) == 1
  trading.replies = [codes('51186')]
  assert isinstance((await swap.place_orders([ORDER]))[0], Exception)
  await swap.leverage(ttl=shared)
  assert reads == [{'inst_id': 'BTC-USDT-SWAP', 'mgn_mode': 'cross'}] * 2
