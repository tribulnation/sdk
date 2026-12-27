"""What is sent for each order, and what the answer means."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_gate.core.envelope import error as gate_error
from tribulnation.sdk.core import ApiError, MissingData
from tribulnation.sdk.market import Order, PerpMarket, SpotMarket
from tribulnation.gate import GateMarket

from .fakes import ORDER, REDUCE, Answers, Api, sent


async def test_a_spot_order(spot: SpotMarket, spot_orders: Answers):
  """Every field that is sent, and no other. The account's futures modes do not matter."""
  assert (await spot.place_order(ORDER)).id == '7'
  assert sent(spot_orders) == {
    'currency_pair': 'BTC_USDT',
    'type': 'limit',
    'side': 'buy',
    'amount': Decimal('0.05'),
    'price': Decimal(50000),
    'time_in_force': 'gtc',
    'text': 't-mine',
  }
  assert set(spot_orders.calls[0]) == {'args', 'x_gate_exptime'}


async def test_a_spot_sale(spot: SpotMarket, spot_orders: Answers):
  """The side has the sign, not the amount."""
  await spot.place_order({**ORDER, 'qty': '-0.05'})
  order = sent(spot_orders)
  assert (order['side'], order['amount']) == ('sell', Decimal('0.05'))


@pytest.mark.parametrize('sign', [1, -1])
async def test_a_perp_order(perp: PerpMarket, perp_orders: Answers, sign: int):
  """In contracts of 0.01 BTC, negative for a sale."""
  assert (await perp.place_order({**ORDER, 'qty': sign * Decimal('0.05')})).id == '7'
  assert sent(perp_orders) == {
    'contract': 'BTC_USDT',
    'size': Decimal(5 * sign),
    'price': Decimal(50000),
    'tif': 'gtc',
    'text': 't-mine',
  }
  assert set(perp_orders.calls[0]) == {'args', 'settle', 'x_gate_exptime'}
  assert perp_orders.calls[0]['settle'] == 'usdt'


async def test_the_deadline(
  spot: SpotMarket, perp: PerpMarket, spot_orders: Answers, perp_orders: Answers
):
  """5 seconds from the moment it is sent."""
  before = datetime.now(timezone.utc)
  await spot.place_order(ORDER)
  await perp.place_order(ORDER)
  after = datetime.now(timezone.utc)
  for orders in (spot_orders, perp_orders):
    sent_at = orders.calls[0]['x_gate_exptime'] - timedelta(seconds=5)
    assert before <= sent_at <= after


async def test_post_only(
  spot: SpotMarket, perp: PerpMarket, spot_orders: Answers, perp_orders: Answers
):
  """Gate calls it `poc`."""
  await spot.place_order({**ORDER, 'type': 'POST_ONLY'})
  await perp.place_order({**ORDER, 'type': 'POST_ONLY'})
  assert sent(spot_orders)['time_in_force'] == 'poc'
  assert sent(perp_orders)['tif'] == 'poc'


@pytest.mark.parametrize(('qty', 'price'), [('0.05', '50000.1'), ('-0.05', '50000.2')])
async def test_a_market_order(
  spot: SpotMarket,
  perp: PerpMarket,
  spot_orders: Answers,
  perp_orders: Answers,
  qty: str,
  price: str,
):
  """An immediate limit at the caller's price, on the tick that is no worse."""
  order: Order = {'type': 'MARKET', 'qty': qty, 'price': '50000.15'}
  await spot.place_order(order)
  await perp.place_order(order)
  pair, contract = sent(spot_orders), sent(perp_orders)
  assert (pair['type'], pair['time_in_force']) == ('limit', 'ioc')
  assert contract['tif'] == 'ioc'
  assert pair['price'] == contract['price'] == Decimal(price)


async def test_a_price_below_one_tick(perp: PerpMarket, perp_orders: Answers):
  """Rounded to 0, it would be a market order without a bound."""
  with pytest.raises(ValueError, match='below one tick'):
    await perp.place_order({'type': 'MARKET', 'qty': '0.05', 'price': '0.05'})
  assert perp_orders.calls == []


@pytest.mark.parametrize(
  'change',
  [
    {'qty': 0},
    {'qty': 'NaN'},
    {'qty': '0.055'},
    {'qty': '0.005'},
    {'qty': '10.01'},
    {'price': 0},
    {'price': -1},
    {'price': 'Infinity'},
    {'price': '50000.05'},
    {'price': '50000.05', 'type': 'POST_ONLY'},
  ],
)
async def test_invalid_perp_orders(
  perp: PerpMarket, perp_orders: Answers, change: dict[str, Any]
):
  """Off the step or the tick, or out of bounds, in base units: not rounded, not sent."""
  order: Any = {**ORDER, **change}
  with pytest.raises(ValueError):
    await perp.place_order(order)
  assert perp_orders.calls == []


@pytest.mark.parametrize(
  'change',
  [
    {'qty': '0.0500001'},
    {'qty': '0.000009'},
    {'qty': '0.00001'},
    {'qty': '100.1'},
    {'price': '50000.05'},
  ],
)
async def test_invalid_spot_orders(
  spot: SpotMarket, spot_orders: Answers, change: dict[str, Any]
):
  """The last sizes are worth less than 3 USDT, and more than 5 million."""
  order: Any = {**ORDER, **change}
  with pytest.raises(ValueError):
    await spot.place_order(order)
  assert spot_orders.calls == []


@pytest.mark.parametrize(
  'id', ['', 'mine', 't-', 't-a b', 't-ñ', 't-' + 'a' * 29, 't-a\n']
)
async def test_invalid_client_order_ids(
  spot: SpotMarket,
  perp: PerpMarket,
  spot_orders: Answers,
  perp_orders: Answers,
  id: str,
):
  """They are neither changed nor left out: the caller would not find the order."""
  for market in (spot, perp):
    with pytest.raises(ValueError, match='client order IDs'):
      await market.place_order({**ORDER, 'client_order_id': id})
  assert spot_orders.calls == perp_orders.calls == []


async def test_the_longest_client_order_id(spot: SpotMarket, spot_orders: Answers):
  """28 characters after the prefix, as the random ones have."""
  id = 't-' + 'aZ9_.-' * 4 + 'abcd'
  await spot.place_order({**ORDER, 'client_order_id': id})
  assert sent(spot_orders)['text'] == id
  random = spot.random_client_order_id()
  assert random is not None and random != spot.random_client_order_id()
  assert len(random) == 30 and random.startswith('t-')


@pytest.mark.parametrize('order', [{}, {'client_order_id': None}])
async def test_an_order_without_an_id_gets_one(
  perp: PerpMarket, perp_orders: Answers, order: Any
):
  """So that it can be found if the answer is lost."""
  anonymous: Any = {'type': 'LIMIT', 'qty': '0.05', 'price': 50000, **order}
  await perp.place_order(anonymous)
  assert len(sent(perp_orders)['text']) == 30


async def test_reduce_only(perp: PerpMarket, perp_orders: Answers):
  """Sent only when asked."""
  await perp.place_order(ORDER, settings=REDUCE)
  assert sent(perp_orders)['reduce_only'] is True
  await perp.place_order(ORDER, settings={'gate': {'reduce_only': False}})
  assert 'reduce_only' not in perp_orders.calls[1]['args'][0]


@pytest.mark.parametrize(
  'settings',
  [{'reduce_only': 'yes'}, {'reduce_only': 1}, {'reduceOnly': True}, True, None],
)
async def test_invalid_settings(perp: PerpMarket, perp_orders: Answers, settings: Any):
  """Dropping one could open a position that the caller meant to close."""
  invalid: Any = {'gate': settings}
  with pytest.raises(ValueError):
    await perp.place_order(ORDER, settings=invalid)
  assert perp_orders.calls == []


@pytest.mark.parametrize('value', [True, False])
async def test_spot_takes_no_settings(
  spot: SpotMarket, spot_orders: Answers, value: bool
):
  """There is no position to reduce."""
  with pytest.raises(ValueError, match='spot order settings'):
    await spot.place_order(ORDER, settings={'gate': {'reduce_only': value}})
  assert spot_orders.calls == []


async def test_closing_a_position_in_a_contract_that_closes(
  venue: GateMarket,
  contract: dict[str, Any],
  contracts: Answers,
  gone: Answers,
  perp_orders: Answers,
):
  """Gate decides, as it still takes orders that reduce."""
  contracts.rows = []
  gone.rows = [{**contract, 'status': 'delisting', 'in_delisting': True}]
  perp = await venue.perp_market('perp:BTC_USDT')
  await perp.place_order(ORDER, settings=REDUCE)
  assert sent(perp_orders)['reduce_only'] is True


async def test_a_pair_paid_in_several_currencies(
  spot: SpotMarket, pair: dict[str, Any], spot_orders: Answers, api: Api
):
  """Gate does not say which one it takes. A replacement leaves the old order too."""
  cancels = api('spot.cancel_order', Answers({}))
  pair['trade_quotes'] = ['USD', 'USDC']
  with pytest.raises(NotImplementedError, match='USD, USDC'):
    await spot.place_order(ORDER)
  with pytest.raises(NotImplementedError):
    await spot.replace_order('1', ORDER)
  assert spot_orders.calls == cancels.calls == []
  pair['trade_quotes'] = None
  await spot.place_order(ORDER)
  assert len(spot_orders.calls) == 1


async def test_settings_of_other_venues(spot: SpotMarket, spot_orders: Answers):
  """They are ignored, as the same call can serve several venues."""
  await spot.place_order(ORDER, settings={'okx': {'reduce_only': True}})
  assert len(spot_orders.calls) == 1


@pytest.mark.parametrize(
  ('account', 'text'),
  [
    ({'margin_mode': 1, 'position_mode': 'single'}, 'multi-currency margin'),
    ({'margin_mode': 2, 'position_mode': 'single'}, 'portfolio margin'),
    ({'margin_mode': 3, 'position_mode': 'single'}, 'single-currency margin'),
    ({'margin_mode': 0, 'position_mode': 'single', 'enable_credit': True}, 'unified'),
    ({'margin_mode': 0, 'position_mode': 'dual'}, 'position mode dual'),
    ({'margin_mode': 0, 'position_mode': 'dual_plus'}, 'position mode dual_plus'),
  ],
)
async def test_modes_that_do_not_serve_orders(
  perp: PerpMarket, api: Api, perp_orders: Answers, account: Any, text: str
):
  """The error names the mode. A replacement does not cancel the old order either."""
  api('futures.accounts', Answers(account))
  cancels = api('futures.cancel_order', Answers({}))
  with pytest.raises(NotImplementedError, match=text):
    await perp.place_order(ORDER)
  with pytest.raises(NotImplementedError, match='use'):
    await perp.replace_order('1', ORDER)
  assert perp_orders.calls == cancels.calls == []


@pytest.mark.parametrize(
  ('account', 'field'),
  [({'position_mode': 'single'}, 'margin_mode'), ({'margin_mode': 0}, 'position_mode')],
)
async def test_unknown_modes(
  perp: PerpMarket, api: Api, perp_orders: Answers, account: Any, field: str
):
  """A mode that Gate leaves out is not taken for the right one."""
  api('futures.accounts', Answers(account))
  with pytest.raises(MissingData) as caught:
    await perp.place_order(ORDER)
  assert caught.value.field == field and perp_orders.calls == []


async def test_no_futures_account(perp: PerpMarket, api: Api, perp_orders: Answers):
  """Nothing is sent, and the first deposit is noticed at once."""
  accounts = api('futures.accounts', Answers(gate_error('USER_NOT_FOUND', status=400)))
  with pytest.raises(ApiError, match='transfer USDT'):
    await perp.place_order(ORDER)
  assert perp_orders.calls == []
  accounts.rows = {'margin_mode': 0, 'position_mode': 'single'}
  await perp.place_order(ORDER)
  assert len(perp_orders.calls) == 1


async def test_modes_are_read_once(perp: PerpMarket, api: Api, perp_orders: Answers):
  """Several orders in a minute share the answer."""
  accounts = api(
    'futures.accounts', Answers({'margin_mode': 0, 'position_mode': 'single'})
  )
  await perp.place_orders([ORDER, ORDER, ORDER])
  await perp.place_order(ORDER)
  assert len(accounts.calls) == 1 and len(perp_orders.calls) == 4


async def test_an_invalid_order_among_several(spot: SpotMarket, spot_orders: Answers):
  """The others are sent."""
  good, bad = await spot.place_orders([ORDER, {**ORDER, 'qty': 0}])
  assert not isinstance(good, Exception) and isinstance(bad, ValueError)
  assert len(spot_orders.calls) == 1


async def test_a_contract_that_changed_its_size(
  perp: PerpMarket, perp_orders: Answers, contract: dict[str, Any]
):
  """The open market would read its position in the old size: it must be opened again."""
  contract['quanto_multiplier'] = Decimal('0.1')
  with pytest.raises(ValueError, match='open the market again'):
    await perp.rules(refetch=True)
  with pytest.raises(ValueError, match='open the market again'):
    await perp.place_order(ORDER)
  assert not perp_orders.calls
