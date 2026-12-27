"""What must hold for no order to be doubled, or placed other than asked."""

from datetime import datetime, timedelta, timezone

import pytest
from typing_extensions import Any
from typed_core import exceptions as typed
from typed_okx.core.envelope import error as okx_error
from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  BadRequest,
  Context,
  Error,
  NetworkError,
  OrderRejected,
  RateLimited,
  ValidationError,
)
from tribulnation.sdk.market import Market, Order, PerpMarket, SpotMarket
from tribulnation.okx.market.impl.errors import (
  BUSY,
  ID_USED,
  LATE,
  REFUSED,
  SIZE_LIMITS,
)

from .trading_fakes import Trading, codes, refused_whole

ORDER: Order = {
  'type': 'LIMIT',
  'qty': '0.01',
  'price': '50000',
  'client_order_id': 'mine1',
}
OTHER: Order = {**ORDER, 'client_order_id': 'mine2'}
UNLISTED = '51999'
"""A code that no list has, as a new one of OKX's would be."""
UNKNOWN_OUTCOME = {'50001', '50004', '50026', '51054', '51149', '52912', '64007'}
"""OKX timed out or failed: the order may exist."""
IN_DOUBT = sorted(
  {*UNKNOWN_OUTCOME, *ID_USED, *LATE, *SIZE_LIMITS, BUSY, UNLISTED, '404'}
)


def assert_in_doubt(exc: object, id: str, *, after: datetime):
  """It is not a refusal, and it tells which order to look for and when."""
  assert isinstance(exc, Error) and not isinstance(exc, OrderRejected)
  text = str(exc)
  assert f'client order id {id}' in text and 'may exist' in text
  assert 'open_orders() and trades_history()' in text
  deadline = after + timedelta(seconds=5)
  assert f'{deadline:%Y-%m-%d %H:%M}' in text


async def failure(market: Market, order: Order = ORDER, **kwargs: Any) -> Error:
  """The error that placing the order raises."""
  with pytest.raises(Error) as caught:
    await market.place_order(order, **kwargs)
  return caught.value


@pytest.mark.parametrize('code', IN_DOUBT)
async def test_codes_that_do_not_prove_a_refusal(
  swap: PerpMarket, trading: Trading, code: str
):
  """The order may exist, whether OKX says it of the order, of the request or in a batch."""
  now = datetime.now(timezone.utc)
  trading.replies = [codes(code), refused_whole(code)]
  assert_in_doubt(await failure(swap), 'mine1', after=now)
  assert_in_doubt(await failure(swap), 'mine1', after=now)
  trading.replies = [codes(code, '0'), codes(code, '51020'), refused_whole(code)]
  first, placed = await swap.place_orders([ORDER, OTHER])
  assert_in_doubt(first, 'mine1', after=now)
  assert not isinstance(placed, Exception) and placed.id == 'id-mine2'
  first, rejected = await swap.place_orders([ORDER, OTHER])
  assert_in_doubt(first, 'mine1', after=now)
  assert isinstance(rejected, OrderRejected)
  first, second = await swap.place_orders([ORDER, OTHER])
  assert_in_doubt(first, 'mine1', after=now)
  assert_in_doubt(second, 'mine2', after=now)


@pytest.mark.parametrize(('status', 'expected'), [(401, AuthError), (429, RateLimited)])
async def test_the_http_status_proves_nothing(
  swap: PerpMarket, trading: Trading, status: int, expected: type[Error]
):
  """It gives an unlisted code its class, but only the code tells about the order."""
  now = datetime.now(timezone.utc)
  for code in (UNLISTED, '51008', *LATE, *SIZE_LIMITS):
    trading.replies = [okx_error(code, 'why', status=status)]
    error = await failure(swap)
    assert type(error) is expected
    assert_in_doubt(error, 'mine1', after=now)
  for code in REFUSED:
    trading.replies = [okx_error(code, 'why', status=status)]
    assert type(await failure(swap)) is OrderRejected


@pytest.mark.parametrize(
  ('raised', 'expected'),
  [
    (typed.NetworkError('lost', sent=True), NetworkError),
    (typed.NetworkError('lost'), NetworkError),
    (typed.ValidationError('not what was expected'), ValidationError),
    (typed.ApiError('HTTP 502 without an OKX envelope'), ApiError),
    (typed.AuthError('HTTP 401 without an OKX envelope'), AuthError),
    (typed.RateLimited('HTTP 429 without an OKX envelope'), RateLimited),
    (typed.BadRequest('Invalid request, not sent'), BadRequest),
  ],
)
async def test_errors_without_a_code(
  spot: SpotMarket, trading: Trading, raised: Exception, expected: type[Error]
):
  """They keep their class, and nothing in them proves a refusal."""
  now = datetime.now(timezone.utc)
  trading.replies = [raised, raised]
  error = await failure(spot)
  assert type(error) is expected
  assert_in_doubt(error, 'mine1', after=now)
  for id, result in zip(
    ('mine1', 'mine2'), await spot.place_orders([ORDER, OTHER]), strict=True
  ):
    assert type(result) is expected
    assert_in_doubt(result, id, after=now)


async def test_the_classes_of_the_codes_in_doubt(swap: PerpMarket, trading: Trading):
  """A timeout and a used ID are an `ApiError`, and a busy system a `RateLimited`."""
  for code in (*UNKNOWN_OUTCOME, *ID_USED):
    trading.replies = [codes(code)]
    assert type(await failure(swap)) is ApiError
  trading.replies = [codes(BUSY)]
  assert type(await failure(swap)) is RateLimited


@pytest.mark.parametrize('code', sorted(REFUSED))
async def test_codes_that_prove_a_refusal(
  swap: PerpMarket, trading: Trading, code: str
):
  """Only these are `OrderRejected`."""
  trading.replies = [codes(code), refused_whole(code), codes('0', code)]
  assert type(await failure(swap)) is OrderRejected
  assert type(await failure(swap)) is OrderRejected
  placed, rejected = await swap.place_orders([ORDER, OTHER])
  assert not isinstance(placed, Exception)
  assert type(rejected) is OrderRejected


def test_no_code_is_both():
  """A code in doubt is never in the list of refusals."""
  assert not REFUSED & {*IN_DOUBT}
  assert '50036' not in REFUSED and '51008' not in REFUSED


@pytest.mark.parametrize(
  ('code', 'expected'),
  [('50011', RateLimited), ('50061', RateLimited), ('50111', AuthError)],
)
async def test_limits_and_keys_are_plain(
  swap: PerpMarket, trading: Trading, code: str, expected: type[Error]
):
  """OKX applies them before it reads the order."""
  trading.replies = [refused_whole(code)]
  error = await failure(swap)
  assert type(error) is expected
  assert 'may exist' not in str(error)


async def test_an_order_that_never_left(swap: PerpMarket, trading: Trading):
  """The error names it, and does not send the caller to look for it."""
  trading.replies = [typed.NetworkError('no connection', sent=False)]
  text = str(await failure(swap))
  assert 'client order id mine1: the order was not sent' in text
  assert 'may exist' not in text


@pytest.mark.parametrize('code', sorted(LATE))
async def test_a_late_order_points_at_the_clock(
  swap: PerpMarket, trading: Trading, code: str
):
  """A clock that is behind has every order refused."""
  trading.replies = [codes(code)]
  assert 'clock' in str(await failure(swap))


async def test_a_generated_id_is_named_too(swap: PerpMarket, trading: Trading):
  """The caller never saw it otherwise."""
  trading.replies = [typed.NetworkError('lost', sent=True)]
  text = str(await failure(swap, {'type': 'LIMIT', 'qty': 1, 'price': 50000}))
  [[order]] = trading.placed
  assert len(order['clOrdId']) == 32 and order['clOrdId'].isalnum()
  assert order['clOrdId'] in text


async def test_an_order_is_sent_once(swap: PerpMarket, trading: Trading):
  """A caller's retries, active inside `place_order`, repeat reads but never the order."""
  inside: Any = type(swap).place_order
  batch: Any = type(swap).place_orders
  trading.replies = [typed.NetworkError('lost', sent=True)] * 2
  with Context().retried(NetworkError, max_retries=3, base_delay=0).use():
    with pytest.raises(NetworkError):
      await inside.__wrapped__(swap, ORDER)
    assert len(trading.placed) == 1
    [result] = await batch.__wrapped__(swap, [ORDER])
  assert isinstance(result, NetworkError)
  assert len(trading.placed) == 2


async def test_every_order_has_a_deadline(spot: SpotMarket, trading: Trading):
  """5 seconds from the moment it is sent, for each request."""
  before = datetime.now(timezone.utc)
  await spot.place_order(ORDER)
  await spot.place_orders([ORDER] * 21)
  await spot.replace_order('1', ORDER)
  after = datetime.now(timezone.utc)
  assert len(trading.deadlines) == 4
  for deadline in trading.deadlines:
    assert deadline is not None
    assert before <= deadline - timedelta(seconds=5) <= after


REDUCE: Any = {'okx': {'reduce_only': True}}


async def refuses(
  market: Market, trading: Trading, settings: Any, kind: type[Exception]
):
  """Every way to place an order raises, and nothing is sent, not even a cancel."""
  with pytest.raises(kind):
    await market.place_order(ORDER, settings=settings)
  with pytest.raises(kind):
    await market.place_orders([ORDER, OTHER], settings=settings)
  with pytest.raises(kind):
    await market.replace_order('1', ORDER, settings=settings)
  with pytest.raises(kind):
    await market.replace_orders([('1', ORDER)], settings=settings)
  assert trading.placed == [] and trading.canceled == []


async def test_reduce_only_is_sent(swap: PerpMarket, trading: Trading):
  """In futures mode with net positions; and only when asked."""
  await swap.place_order(ORDER, settings=REDUCE)
  await swap.place_orders([ORDER, OTHER], settings=REDUCE)
  await swap.replace_order('1', ORDER, settings=REDUCE)
  await swap.replace_orders([('1', ORDER)], settings=REDUCE)
  sent = [order for request in trading.placed for order in request]
  assert len(sent) == 5 and all(order['reduceOnly'] is True for order in sent)
  trading.placed.clear()
  await swap.place_order(ORDER)
  await swap.place_order(ORDER, settings={'okx': {'reduce_only': False}})
  assert all('reduceOnly' not in order for [order] in trading.placed)


@pytest.mark.parametrize('mode', ['1', '3', '4'])
async def test_reduce_only_in_another_mode(
  swap: PerpMarket, trading: Trading, mode: str
):
  """OKX would refuse or ignore it."""
  trading.config['acctLv'] = mode
  await refuses(swap, trading, REDUCE, NotImplementedError)


async def test_reduce_only_with_two_sides(swap: PerpMarket, trading: Trading):
  """OKX ignores the flag in long/short mode."""
  trading.config['posMode'] = 'long_short_mode'
  await refuses(swap, trading, REDUCE, NotImplementedError)


@pytest.mark.parametrize(
  'entry',
  [
    {'reduceOnly': True},
    {'time_in_force': 'IOC'},
    {'reduce_only': 1},
    {'reduce_only': None},
    'yes',
  ],
)
async def test_settings_that_are_not_understood(
  swap: PerpMarket, trading: Trading, entry: Any
):
  """An unknown key or another type is never ignored."""
  await refuses(swap, trading, {'okx': entry}, ValueError)


@pytest.mark.parametrize('entry', [{'reduce_only': True}, {'reduce_only': False}])
async def test_spot_takes_no_settings(spot: SpotMarket, trading: Trading, entry: Any):
  """There is no position to reduce."""
  await refuses(spot, trading, {'okx': entry}, ValueError)


async def test_settings_of_other_venues(spot: SpotMarket, trading: Trading):
  """One dictionary can serve several venues."""
  await spot.place_order(ORDER, settings={'kucoin': {'reduce_only': True}})
  assert len(trading.placed) == 1
