"""Placing market orders: what is signed, what is refused before, and what an order that was
sent turns out to be."""

import asyncio
import time
from datetime import timedelta
from decimal import Decimal

import pytest
from tribulnation.gmx.market.markets import GMXPerpMarket
from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  BadRequest,
  Error,
  LeverageNotSet,
  NetworkError,
  OpenInterestCapped,
  OrderNotFound,
  OrderRejected,
  RateLimited,
)
from tribulnation.sdk.market import Order, Settings

from .conftest import ETH, PEPE, Venue, eth_row
from .wallet import (
  CAPPED,
  ETH_MARKET,
  IMPACT,
  KEY,
  OWNER,
  PRICE,
  UNMET,
  USD,
  USDC,
  WETH,
  PendingOrder,
  Position,
  Wallet,
  key_of,
)

SUBMIT = 'POST /v2/orders/txns/submit'
STATUS = 'POST /v2/orders/txns/status'
SOON = timedelta(seconds=2)


def order(qty: str, price: str | None = None, *, id: str | None = None) -> Order:
  """A market order, 1% from the oracle's 1600 unless it names a price."""
  limit = Decimal(price or ('1584' if qty.startswith('-') else '1616'))
  placed: Order = {'type': 'MARKET', 'qty': Decimal(qty), 'price': limit}
  if id is not None:
    placed['client_order_id'] = id
  return placed


def held(*, usd: int = 80, is_long: bool = True) -> Position:
  """A position of `usd` at 1600, with an uneven number of tokens."""
  return Position(is_long=is_long, usd=usd * USD + 7, tokens=usd * 625 * 10**12 + 3)


async def test_an_open(trader: GMXPerpMarket, wallet: Wallet):
  """Everything signed is ours but the execution fee. The collateral is a fifth of the
  size, and the position fee."""
  response = await trader.place_order(order('0.05'), confirm=SOON)
  assert (response.id, response.filled_qty) == (key_of(1), Decimal('0.05'))
  signed, relay = wallet.signed, wallet.relay
  assert signed['orderType'] == 2 and signed['isLong']
  assert signed['decreasePositionSwapType'] == 0
  assert signed['numbers'] == {
    'sizeDeltaUsd': str(80 * USD),
    'initialCollateralDeltaAmount': '16048000',
    'acceptablePrice': str(1616 * 10**12),
    'executionFee': '110000000000000',
    'triggerPrice': '0',
    'callbackGasLimit': '0',
    'minOutputAmount': '0',
    'validFromTime': '0',
  }
  addresses = signed['addresses']
  assert (addresses['receiver'], addresses['market']) == (OWNER, ETH_MARKET)
  assert (addresses['initialCollateralToken'], addresses['swapPath']) == (USDC, [])
  assert relay['fee'] == {
    'feeToken': USDC,
    'feeAmount': '280000',
    'feeSwapPath': [ETH_MARKET],
  }
  assert relay['oracleParams']['tokens'] == [USDC, WETH]
  state = await trader.query_order(response.id)
  assert state is not None and not state.active
  assert (state.qty, state.filled_qty) == (Decimal('0.05'), Decimal('0.05'))


@pytest.mark.parametrize(
  ('market', 'qty', 'price', 'signed'),
  [
    (ETH, '0.05', '1616.1234567890123', 1616123456789012),
    (ETH, '-0.05', '1584.1234567890123', 1584123456789013),
    (PEPE, '10000000', '0.0000041234567', 4123456),
    (PEPE, '-10000000', '0.0000038765432', 3876544),
  ],
)
async def test_the_callers_price_is_signed(
  venue: Venue, wallet: Wallet, market: str, qty: str, price: str, signed: int
):
  """Rounded in the caller's favour: a buy never pays more, a sell never gets less."""
  wallet.read_error = {'code': -32000, 'message': 'no answer'}
  async with venue.market(private_key=KEY) as gmx:
    on = await gmx.perp.market(market)
    await on.set_leverage(Decimal(5))
    await on.place_order(order(qty, price))
  assert int(wallet.signed['numbers']['acceptablePrice']) == signed
  assert on.market_id == market
  assert market == f'arbitrum-usdc:{wallet.signed["addresses"]["market"]}'


async def test_without_confirm_it_does_not_wait_for_the_fill(
  trader: GMXPerpMarket, wallet: Wallet
):
  """It returns once the order is on the chain."""
  wallet.keeper = 'waits'
  assert (await trader.place_order(order('0.05', id='mine'))).filled_qty is None
  again = await trader.place_order(
    order('0.05', id='mine'), confirm=timedelta(milliseconds=20)
  )
  assert (again.id, again.filled_qty) == (key_of(1), None)


async def test_an_exact_whole_close(trader: GMXPerpMarket, wallet: Wallet):
  """All the USD there is, to the last unit, with half as much again for the fees."""
  position = held()
  wallet.positions = [position]
  size = await trader.perp_position()
  usd = position.usd
  await trader.place_order(order(str(-size.size)), confirm=SOON)
  signed = wallet.signed
  assert (signed['orderType'], signed['isLong']) == (4, True)
  assert signed['decreasePositionSwapType'] == 1
  assert signed['numbers']['sizeDeltaUsd'] == str(usd)
  assert signed['numbers']['initialCollateralDeltaAmount'] == '0'
  assert signed['numbers']['executionFee'] == '165000000000000'
  assert wallet.relay['fee']['feeAmount'] == '420000'
  assert wallet.positions == []


@pytest.mark.parametrize('is_long', [True, False])
async def test_an_oversize_close_does_not_flip(
  trader: GMXPerpMarket, wallet: Wallet, is_long: bool
):
  """What exceeds the position stays unfilled."""
  wallet.positions = [held(is_long=is_long)]
  response = await trader.place_order(
    order('-1' if is_long else '1', id='big'), confirm=SOON
  )
  assert response.filled_qty == Decimal('0.050000000000000003')
  assert wallet.signed['orderType'] == 4 and wallet.positions == []


@pytest.mark.parametrize(
  ('qty', 'usd'),
  [('-0.025', 40 * USD), ('-0.0495', None), ('-0.049', 78400 * USD // 1000)],
)
async def test_a_partial_close(
  trader: GMXPerpMarket, wallet: Wallet, qty: str, usd: int | None
):
  """In proportion, unless less than 1 USD and 1% would be left."""
  wallet.positions = [Position(usd=80 * USD, tokens=5 * 10**16)]
  await trader.place_order(order(qty), confirm=SOON)
  assert int(wallet.signed['numbers']['sizeDeltaUsd']) == (usd or 80 * USD)


async def test_an_add_goes_on_the_same_side(trader: GMXPerpMarket, wallet: Wallet):
  """Two buys are one position."""
  wallet.positions = [held()]
  await trader.place_order(order('0.05'), confirm=SOON)
  assert [position.is_long for position in wallet.positions] == [True]
  assert wallet.positions[0].usd == 160 * USD + 7


@pytest.mark.parametrize('qty', ['0.05', '-0.05'])
async def test_reduce_only_with_nothing_to_reduce(
  trader: GMXPerpMarket, wallet: Wallet, qty: str
):
  """No position, or one on the same side."""
  wallet.positions = [] if qty.startswith('-') else [held()]
  with pytest.raises(OrderRejected, match='no position to reduce'):
    await trader.place_order(order(qty), settings={'gmx': {'reduce_only': True}})
  assert wallet.submissions == []


REST = {
  'baseAvailableLiquidity': '0',
  'jitAvailableLiquidity': '0',
  'limitingFactor': 'reserve',
  'jitDataStatus': 'available',
  'marketDataStatus': 'fresh',
}
"""The other fields of a market's capacity."""


REFUSALS: dict[str, tuple[dict[str, object], type[Error], str]] = {
  'close over the cap': (
    {'fee_amount': 1_333_334},
    OrderRejected,
    'execute a close, over',
  ),
  'fee under the execution': ({'fee_amount': 170_000}, ApiError, 'execution fee worth'),
  'fee token': ({'fee_token': WETH}, ApiError, 'asks for its fee in token'),
  'malformed fee': ({'fee_token': None}, ApiError, 'feeToken'),
  'fee path': ({'fee_path': []}, ApiError, 'swap its fee through'),
  'fee pool': ({'fee_path': [USDC]}, ApiError, 'swap its fee through'),
  'oracle tokens': ({'oracle_tokens': [USDC]}, ApiError, 'asks for the prices of'),
  'balance': (
    {'usdc': 16_747_999},
    OrderRejected,
    'fee of the later close, and the wal',
  ),
  'allowance': ({'allowance': 16_747_999}, OrderRejected, 'approved to take 16.747999'),
}


@pytest.mark.parametrize('case', REFUSALS)
async def test_refused_before_signing(trader: GMXPerpMarket, wallet: Wallet, case: str):
  """The open needs 16.048 USDC of collateral, 0.28 for its fee and 0.42 for the close's."""
  changes, kind, reason = REFUSALS[case]
  for name, value in changes.items():
    setattr(wallet, name, value)
  with pytest.raises(kind, match=reason) as caught:
    await trader.place_order(order('0.05'))
  assert 'Nothing was sent' in str(caught.value)
  assert wallet.submissions == [] and trader.shared.sent == {}


async def test_just_enough_for_the_closing_fee(trader: GMXPerpMarket, wallet: Wallet):
  """The figures of the refusals above are the exact ones."""
  wallet.usdc = wallet.allowance = 16_748_000
  await trader.place_order(order('0.05'), confirm=SOON)


async def test_what_opens_under_the_cap_also_closes(
  trader: GMXPerpMarket, wallet: Wallet
):
  """The highest quote taken: the close asks for exactly `max_order_fee`."""
  wallet.fee_amount = 1_333_333
  await trader.place_order(order('0.05'), confirm=SOON)
  await trader.place_order(order('-0.05'), confirm=SOON)
  assert wallet.relay['fee']['feeAmount'] == '2000000' and wallet.positions == []


async def test_a_close_needs_its_own_fee(trader: GMXPerpMarket, wallet: Wallet):
  """From the wallet, whatever the position holds."""
  wallet.positions, wallet.usdc = [held()], 419_999
  with pytest.raises(
    OrderRejected, match='0.42 USDC for the fee, and the wallet holds'
  ):
    await trader.place_order(order('-1'))
  wallet.usdc = 420_000
  await trader.place_order(order('-1'), confirm=SOON)


async def test_a_full_market_takes_closes_only(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet
):
  """The fee is quoted on a market with room, so a close does not depend on this one's."""
  eth_row(venue.answers['GET /v1/markets/tickers'])['capacityLong'] = {
    **REST,
    'availableLiquidity': str(79 * USD),
  }
  with pytest.raises(OpenInterestCapped, match='room for 79.00 USD'):
    await trader.place_order(order('0.05'))
  wallet.positions = [held(is_long=False)]
  await trader.place_order(order('1'), confirm=SOON)
  assert wallet.positions == []


@pytest.mark.parametrize('qty', ['0.05', '-0.05'])
@pytest.mark.parametrize(
  ('mark', 'apart'),
  [('1568.63', False), ('1568.62', True), ('1632.65', False), ('1632.66', True)],
)
async def test_an_open_needs_two_prices_that_agree(
  venue: Venue,
  trader: GMXPerpMarket,
  wallet: Wallet,
  *,
  qty: str,
  mark: str,
  apart: bool,
):
  """The oracle's 1600 sizes it, and may be 2% of the ticker's price away, up or down."""
  ticker = eth_row(venue.answers['GET /v1/markets/tickers'])
  ticker['markPrice'] = str(int(Decimal(mark) * USD))
  if apart:
    with pytest.raises(ApiError, match='two prices.*Nothing was sent') as caught:
      await trader.place_order(order(qty))
    assert not isinstance(caught.value, OrderRejected)
    assert wallet.submissions == [] and trader.shared.sent == {}
  else:
    await trader.place_order(order(qty), confirm=SOON)


@pytest.mark.parametrize(
  ('thousandths', 'far'),
  [(200, True), (979, True), (980, False), (1020, False), (1021, True), (2000, True)],
)
async def test_an_open_needs_a_usdc_price_near_1(
  trader: GMXPerpMarket, wallet: Wallet, thousandths: int, far: bool
):
  """Else it would take several times its collateral, or be nearer to liquidation than the
  leverage asked for. A close pays no collateral."""
  wallet.usdc_price = thousandths * 10**21
  if far:
    with pytest.raises(ApiError, match='too far from 1.*Nothing was sent') as caught:
      await trader.place_order(order('0.05'))
    assert not isinstance(caught.value, OrderRejected)
    assert wallet.submissions == [] and trader.shared.sent == {}
    wallet.positions = [held()]
    await trader.place_order(order('-1'), confirm=SOON)
    assert wallet.positions == []
  else:
    await trader.place_order(order('0.05'), confirm=SOON)


@pytest.mark.parametrize('ticker', ['none', 'stale', 'ten times lower'])
async def test_only_an_open_needs_the_ticker(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, ticker: str
):
  """A close takes its size from the position."""
  rows = venue.answers['GET /v1/markets/tickers']
  row = eth_row(rows)
  if ticker == 'none':
    rows.remove(row)
  elif ticker == 'stale':
    capacity = {**REST, 'availableLiquidity': str(10**6 * USD)}
    row['capacityLong'] = {**capacity, 'marketDataStatus': 'stale'}
  else:
    row['markPrice'] = str(160 * USD)
  with pytest.raises(ApiError, match='Nothing was sent'):
    await trader.place_order(order('0.05'))
  assert wallet.submissions == []
  wallet.positions = [held()]
  await trader.place_order(order('-1'), confirm=SOON)
  assert wallet.positions == []


async def test_a_closed_session_takes_nothing(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet
):
  """A keeper would have no price."""
  venue.answers['GET /markets/state']['markets'][0]['status'] = 'closed'
  with pytest.raises(OrderRejected, match='session'):
    await trader.place_order(order('0.05'))


async def test_only_an_open_needs_the_sessions(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet
):
  """That read only saves a fee: a close goes on without it."""
  venue.failing['GET /markets/state'] = 500
  with pytest.raises(ApiError):
    await trader.place_order(order('0.05'))
  assert wallet.submissions == []
  wallet.positions = [held()]
  await trader.place_order(order('-1'), confirm=SOON)
  assert wallet.positions == []


@pytest.mark.parametrize(
  ('qty', 'price', 'reason'),
  [
    ('0.0006', '1616', 'from 1 USD'),
    ('0.002', '1616', 'at least 1 USD of collateral'),
    ('0.05', '1599', 'would fill at 1600 now'),
    ('-0.05', '1601', 'would fill at 1600 now'),
  ],
)
async def test_an_open_gmx_would_cancel(
  trader: GMXPerpMarket, wallet: Wallet, qty: str, price: str, reason: str
):
  """Too small, or at a price it cannot fill at."""
  with pytest.raises(OrderRejected, match=reason):
    await trader.place_order(order(qty, price))
  assert wallet.submissions == []


async def test_an_open_needs_a_leverage(venue: Venue, wallet: Wallet):
  """A close does not."""
  async with venue.market(private_key=KEY) as gmx:
    eth = await gmx.perp.market(ETH)
    with pytest.raises(LeverageNotSet):
      await eth.place_order(order('0.05'))
    wallet.positions = [held()]
    await eth.place_order(order('-1'), confirm=SOON)


async def test_an_unbalanced_pool_is_refused(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet
):
  """GMX would cancel the close and keep the fee."""
  wallet.positions = [held()]
  wallet.read_error = {'code': 3, 'message': 'reverted', 'data': IMPACT}
  with pytest.raises(
    OrderRejected, match='smaller size or a looser price does not help'
  ):
    await trader.place_order(order('-1'))
  assert wallet.submissions == []
  assert wallet.priced(venue.requests('POST /rpc')) == [-wallet.positions[0].usd]


async def test_a_failed_price_read_does_not_stop_a_close(
  trader: GMXPerpMarket, wallet: Wallet
):
  """It says nothing about the order."""
  wallet.positions = [held()]
  wallet.read_error = {'code': -32000, 'message': 'header not found'}
  await trader.place_order(order('-1'), confirm=SOON)
  assert wallet.positions == []


@pytest.mark.parametrize('second', [held(is_long=False), Position(usd=1, tokens=1)])
async def test_a_market_with_two_positions_is_refused(
  trader: GMXPerpMarket, wallet: Wallet, second: Position
):
  """Both sides, or another collateral: which one to close is not ours to say."""
  if second.is_long:
    second.collateral_token = WETH
  wallet.positions = [held(), second]
  with pytest.raises(OrderRejected, match="GMX's app first"):
    await trader.place_order(order('-0.05'))
  assert wallet.submissions == []


@pytest.mark.parametrize(
  ('reason', 'kind', 'text'),
  [
    (UNMET, OrderRejected, 'OrderNotFulfillableAtAcceptablePrice'),
    (IMPACT, OrderRejected, 'smaller size or a looser price does not help'),
    (CAPPED, OpenInterestCapped, 'MaxOpenInterestExceeded'),
    ('0x', OrderRejected, 'no reason'),
  ],
)
@pytest.mark.parametrize('qty', ['0.05', '-1'])
async def test_a_cancelled_order_is_never_a_fill(
  trader: GMXPerpMarket,
  wallet: Wallet,
  *,
  qty: str,
  reason: str,
  kind: type[OrderRejected],
  text: str,
):
  """Neither an open nor a close, when it is placed and when it is placed again."""
  wallet.positions = [held()]
  wallet.keeper, wallet.reason = 'cancels', reason
  for _ in range(2):
    with pytest.raises(kind, match=text):
      await trader.place_order(order(qty, id='mine'), confirm=SOON)
  assert len(wallet.submissions) == 1
  state = await trader.query_order(key_of(1))
  assert state is not None
  assert (state.active, state.filled_qty) == (False, 0)


@pytest.mark.parametrize(
  ('status', 'kind'), [(400, OrderRejected), (401, AuthError), (429, RateLimited)]
)
async def test_the_first_refusal_is_final(
  trader: GMXPerpMarket, wallet: Wallet, status: int, kind: type[Error]
):
  """GMX did not take it, and the next order can be placed at once: with a new ID after
  `OrderRejected`, else with the same."""
  wallet.submit_status, wallet.arrives = status, False
  with pytest.raises(kind):
    await trader.place_order(order('0.05', id='mine'))
  wallet.submit_status, wallet.arrives = 200, True
  id = 'another' if kind is OrderRejected else 'mine'
  response = await trader.place_order(order('0.05', id=id), confirm=SOON)
  assert response.filled_qty == Decimal('0.05')


async def test_the_id_of_a_refused_order_is_used_up(
  trader: GMXPerpMarket, wallet: Wallet
):
  """GMX still has the refused one under it, so nothing new is sent."""
  wallet.submit_status, wallet.arrives = 400, False
  with pytest.raises(OrderRejected):
    await trader.place_order(order('0.05', id='mine'))
  wallet.submit_status, wallet.arrives = 200, True
  with pytest.raises(NetworkError, match='could not put it on the chain'):
    await trader.place_order(order('0.05', id='mine'))
  assert len(wallet.submissions) == 1


async def test_an_empty_id_is_an_id(trader: GMXPerpMarket, wallet: Wallet):
  """Placed again it is a retry, not a second order."""
  for _ in range(2):
    await trader.place_order(order('0.05', id=''), confirm=SOON)
  assert len(wallet.submissions) == 1


async def test_a_timeout_then_found(trader: GMXPerpMarket, wallet: Wallet):
  """The answer is lost and the order is there: it is found by its request ID."""
  wallet.submit_status, wallet.hidden = 503, 3
  response = await trader.place_order(order('0.05'), confirm=SOON)
  assert response.filled_qty == Decimal('0.05')
  # Sent again meanwhile, always the same bytes.
  assert len(wallet.submissions) == 4 and wallet.signed
  assert len(wallet.transactions) == 1


async def test_a_timeout_then_unknown(trader: GMXPerpMarket, wallet: Wallet):
  """The error names the ID, and the same order looks for it later."""
  wallet.submit_status, wallet.arrives = 503, False
  with pytest.raises(
    NetworkError, match='of client_order_id mine was placed is unknown'
  ):
    await trader.place_order(order('0.05', id='mine'))
  wallet.submit_status, wallet.arrives = 200, True
  response = await trader.place_order(order('0.05', id='mine'), confirm=SOON)
  assert response.filled_qty == Decimal('0.05')
  assert wallet.signed and len(wallet.transactions) == 1


async def test_a_refusal_of_a_resend_proves_nothing(
  trader: GMXPerpMarket, wallet: Wallet
):
  """The attempt before it may have arrived."""
  wallet.submit_status, wallet.arrives = 503, False
  with pytest.raises(NetworkError):
    await trader.place_order(order('0.05', id='mine'))
  wallet.submit_status = 400
  with pytest.raises(NetworkError, match='unknown'):
    await trader.place_order(order('0.05', id='mine'))


async def test_a_lookup_that_fails_is_not_a_refusal(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet
):
  """The order was sent: only `NetworkError` says that it may execute."""
  venue.failing[STATUS] = 500
  with pytest.raises(NetworkError, match='unknown'):
    await trader.place_order(order('0.05'))
  assert len(wallet.transactions) == 1


@pytest.mark.parametrize('id', [None, 'mine'])
async def test_a_read_that_fails_before_signing(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, id: str | None
):
  """Nothing was sent, and the error says so."""
  venue.failing['GET /prices/tickers'] = 0
  with pytest.raises(ApiError, match='Nothing was sent'):
    await trader.place_order(order('0.05', id=id))
  assert wallet.submissions == [] and trader.shared.sent == {}


async def test_an_order_without_an_id_has_no_earlier_call(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet
):
  """So a market list that is not read means that nothing was sent."""
  trader.shared.reads.forget('markets')
  venue.failing['GET /v1/markets'] = 0
  with pytest.raises(ApiError, match='Nothing was sent'):
    await trader.place_order(order('0.05'))
  assert wallet.submissions == []


@pytest.mark.parametrize('restarted', [False, True])
async def test_a_retry_that_cannot_look(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, restarted: bool
):
  """The first order is on the chain: `ApiError` would let a bot order again."""
  wallet.submit_status, wallet.hidden = 503, 10**6
  with pytest.raises(NetworkError):
    await trader.place_order(order('0.05', id='mine'))
  async with venue.market(private_key=KEY) as gmx:
    eth = await gmx.perp.market(ETH) if restarted else trader
    eth.shared.reads.forget('markets')
    failing = STATUS if restarted else 'GET /v1/markets'
    venue.failing[failing] = 500
    with pytest.raises(NetworkError, match='client_order_id mine is unknown'):
      await eth.place_order(order('0.05', id='mine'))
    del venue.failing[failing]
    wallet.submit_status, wallet.hidden = 200, 0
    found = await eth.place_order(order('0.05', id='mine'), confirm=SOON)
  assert (found.id, found.filled_qty) == (key_of(1), Decimal('0.05'))
  assert wallet.signed and len(wallet.transactions) == 1


async def test_an_order_the_relay_could_not_send(trader: GMXPerpMarket, wallet: Wallet):
  """Not proven dead before its deadline, and its reason is told."""
  wallet.arrives = False
  placing = order('0.05', id='mine')
  with pytest.raises(NetworkError):
    await trader.place_order(placing)
  request_id = wallet.submissions[0]['requestId']
  message = 'InsufficientExecutionFee(2,1)'
  wallet.statuses[request_id] = {
    'status': 'relay_failed',
    'error': {'code': 'INVALID_PARAMS', 'message': message},
  }
  with pytest.raises(NetworkError, match=r'InsufficientExecutionFee\(2,1\)'):
    await trader.place_order(placing)


async def test_after_the_deadline_nothing_is_sent_again(
  trader: GMXPerpMarket, wallet: Wallet
):
  """GMX cannot create the order any more, and does not prove that it did not."""
  wallet.submit_status, wallet.arrives = 503, False
  with pytest.raises(NetworkError):
    await trader.place_order(order('0.05', id='mine'))
  tried = len(wallet.submissions)
  before = trader.shared.sent['mine']
  before.deadline -= timedelta(minutes=10)
  with pytest.raises(NetworkError, match='new client_order_id'):
    await trader.place_order(order('0.05', id='mine'))
  assert len(wallet.submissions) == tried
  wallet.submit_status, wallet.arrives = 200, True
  await trader.place_order(order('0.05', id='another'), confirm=SOON)


@pytest.mark.parametrize('keeper', ['executes', 'waits'])
async def test_a_retry_after_a_restart_finds_the_order(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, keeper: str
):
  """Done, or still waiting on the chain, where GMX's status does not have to know it."""
  wallet.keeper = 'waits' if keeper == 'waits' else 'executes'
  first = await trader.place_order(order('0.05', id='mine'))
  wallet.hidden = 10**6 if keeper == 'waits' else 0
  async with venue.market(private_key=KEY) as gmx:
    eth = await gmx.perp.market(ETH)
    again = await eth.place_order(order('0.050', id='mine'))
  assert again.id == first.id
  assert again.filled_qty == (Decimal('0.05') if keeper == 'executes' else None)
  assert len(wallet.submissions) == 1


@pytest.mark.parametrize(
  'lands_at', ['POST /v2/orders/txns/prepare', 'GET /v1/allowances']
)
@pytest.mark.parametrize('qty', ['0.05', '-1'])
async def test_a_first_order_that_shows_up_during_the_retry(
  venue: Venue, wallet: Wallet, *, qty: str, lands_at: str
):
  """A new client looked before it was there. It signs no second order, which GMX would
  execute too, and does not report the first as refused when that one left nothing to
  reduce."""
  closes = qty == '-1'
  wallet.positions = [held()] if closes else []
  wallet.arrives = False
  placing, settings = order(qty, id='mine'), Settings(gmx={'reduce_only': closes})
  async with venue.market(private_key=KEY) as first:
    eth = await first.perp.market(ETH)
    await eth.set_leverage(Decimal(5))
    with pytest.raises(NetworkError):
      await eth.place_order(placing, settings=settings)
  wallet.arrives, wallet.lands_at = True, lands_at
  async with venue.market(private_key=KEY) as second:
    eth = await second.perp.market(ETH)
    await eth.set_leverage(Decimal(5))
    found = await eth.place_order(placing, settings=settings, confirm=SOON)
  assert found.id == key_of(1) and found.filled_qty
  assert wallet.signed and len(wallet.landed) == 1
  assert [position.usd for position in wallet.positions] == (
    [] if closes else [80 * USD]
  )


async def test_a_retry_that_cannot_look_again(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet
):
  """Whether the first order is there is unknown, so nothing is signed."""
  venue.failing_after[STATUS] = 1
  with pytest.raises(NetworkError, match='client_order_id mine is unknown'):
    await trader.place_order(order('0.05', id='mine'))
  assert wallet.submissions == [] and trader.shared.sent == {}


@pytest.mark.parametrize('restarted', [False, True])
@pytest.mark.parametrize(
  'other', [order('0.06', id='mine'), order('0.05', '1617', id='mine')]
)
async def test_the_same_id_with_other_terms(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, *, other: Order, restarted: bool
):
  """Another client sees it while the order waits on the chain."""
  wallet.keeper = 'waits'
  await trader.place_order(order('0.05', id='mine'))
  async with venue.market(private_key=KEY) as gmx:
    eth = await gmx.perp.market(ETH) if restarted else trader
    with pytest.raises(ValueError, match='already that of another'):
      await eth.place_order(other)
  assert len(wallet.submissions) == 1


async def test_one_id_on_two_markets_at_once(venue: Venue, wallet: Wallet):
  """One order is sent. The other would leave one of them without a trace."""
  wallet.read_error = {'code': -32000, 'message': 'no answer'}
  async with venue.market(private_key=KEY) as gmx:
    markets = [await gmx.perp.market(id) for id in (ETH, PEPE)]
    for market in markets:
      await market.set_leverage(Decimal(5))
    results = await asyncio.gather(
      markets[0].place_order(order('0.05', id='mine')),
      markets[1].place_order(order('10000000', '0.0000041', id='mine')),
      return_exceptions=True,
    )
    (refused,) = [result for result in results if isinstance(result, Exception)]
    assert isinstance(refused, ValueError) and 'already that of another' in str(refused)
    assert len(wallet.submissions) == 1 and list(gmx.shared.sent) == ['mine']


@pytest.mark.parametrize('same_client', [True, False])
async def test_a_second_order_while_the_first_waits(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet, same_client: bool
):
  """It could close the position twice, or open the other side."""
  wallet.keeper = 'waits'
  await trader.place_order(order('0.05'))
  async with venue.market(private_key=KEY) as gmx:
    eth = trader if same_client else await gmx.perp.market(ETH)
    with pytest.raises(
      ApiError, match=f'{key_of(1)}.*unresolved|unresolved.*{key_of(1)}'
    ):
      await eth.place_order(order('-0.05'))
    assert len(wallet.submissions) == 1
    wallet.keeper = 'executes'
    wallet.end(key_of(1))
    await eth.place_order(order('-0.05'), confirm=SOON)
  assert wallet.positions == []


async def test_a_second_order_while_the_first_is_unknown(
  trader: GMXPerpMarket, wallet: Wallet
):
  """Until its deadline it may still get to the chain."""
  wallet.submit_status, wallet.arrives = 503, False
  with pytest.raises(NetworkError):
    await trader.place_order(order('0.05', id='mine'))
  wallet.submit_status, wallet.arrives = 200, True
  with pytest.raises(ApiError, match='of client_order_id mine') as caught:
    await trader.place_order(order('0.05', id='another'))
  assert not isinstance(caught.value, OrderRejected)
  assert wallet.transactions == {}


async def test_a_node_behind_the_last_fill_is_waited_for(
  trader: GMXPerpMarket, wallet: Wallet
):
  """Else the close of a position just opened would open the other side."""
  await trader.place_order(order('0.05'), confirm=SOON)
  shown, wallet.positions = wallet.positions, []
  with pytest.raises(ApiError, match='last fill is not in the position'):
    await trader.place_order(order('-0.05'))
  wallet.positions = shown
  await trader.place_order(order('-0.05'), confirm=SOON)
  assert wallet.positions == []


async def test_two_orders_under_one_id_are_reported(
  trader: GMXPerpMarket, wallet: Wallet
):
  """GMX executes both when two bodies share a request ID."""
  wallet.arrives = False
  with pytest.raises(NetworkError):
    await trader.place_order(order('0.05', id='mine'))
  wallet.statuses[wallet.submissions[0]['requestId']] = {
    'status': 'executed',
    'orderKeys': [key_of(7), key_of(8)],
  }
  with pytest.raises(NetworkError, match='several orders'):
    await trader.place_order(order('0.05', id='mine'))


@pytest.mark.parametrize('kind', ['LIMIT', 'POST_ONLY'])
async def test_only_market_orders(trader: GMXPerpMarket, wallet: Wallet, kind: str):
  """And no replacing."""
  limit: Order = {'type': 'LIMIT', 'qty': 1, 'price': 1}
  post: Order = {'type': 'POST_ONLY', 'qty': 1, 'price': 1}
  asked = limit if kind == 'LIMIT' else post
  with pytest.raises(NotImplementedError, match='MARKET orders only'):
    await trader.place_order(asked)
  with pytest.raises(NotImplementedError, match='replaced'):
    await trader.replace_order('1', asked)
  with pytest.raises(NotImplementedError, match='replaced'):
    await trader.replace_orders([('1', asked)])


@pytest.mark.parametrize(
  'bad',
  [order('0'), order('NaN'), order('1', '0'), order('1', '-1'), order('1', 'NaN')],
)
async def test_malformed_orders(venue: Venue, trader: GMXPerpMarket, bad: Order):
  """Refused without asking GMX."""
  asked = len(venue.calls)
  with pytest.raises(ValueError, match='need a size and a positive price'):
    await trader.place_order(bad)
  assert len(venue.calls) == asked


async def test_orders_need_the_key(venue: Venue):
  """An address only reads."""
  async with venue.market(address=OWNER) as gmx:
    with pytest.raises(AuthError, match='private_key'):
      await (await gmx.perp.market(ETH)).place_order(order('0.05'))


def resting(number: int, *, type: int = 3, market: str = ETH_MARKET) -> PendingOrder:
  """An order made on GMX's app."""
  return PendingOrder(
    key=key_of(number), type=type, usd=8 * USD, trigger=PRICE // 2, market=market
  )


async def test_a_cancel(trader: GMXPerpMarket, wallet: Wallet):
  """It returns once the order is cancelled, and is signed under the quote's request ID."""
  wallet.orders, wallet.keeper = [resting(5)], 'cancels'
  await trader.cancel_order(key_of(5))
  (sent,) = wallet.submissions
  batch = sent['eip712Data']['batchParams']
  assert batch['cancelOrderParams'] == [{'orderKey': key_of(5)}]
  assert batch['createOrderParams'] == [] and batch.get('isDelayedOrderChange')
  assert sent['requestId'] == 'ab' * 16
  assert wallet.relay['fee']['feeAmount'] == '280000'


async def test_a_cancel_that_was_not_seen(trader: GMXPerpMarket, wallet: Wallet):
  """The order can still execute."""
  wallet.orders, wallet.keeper = [resting(5)], 'waits'
  with pytest.raises(NetworkError, match='is unknown'):
    await trader.cancel_order(key_of(5))


async def test_an_order_executed_before_its_cancel(
  trader: GMXPerpMarket, wallet: Wallet
):
  """There was nothing left to cancel."""
  wallet.orders, wallet.positions = [resting(5, type=5)], [held()]
  with pytest.raises(OrderNotFound, match='executed before'):
    await trader.cancel_order(key_of(5))


async def test_a_cancel_over_the_cap_is_not_sent(trader: GMXPerpMarket, wallet: Wallet):
  """And is no `OrderRejected`: the order is still there."""
  wallet.orders, wallet.fee_amount = [resting(5)], 2_000_001
  with pytest.raises(ApiError, match='cancel was not sent.*max_order_fee') as caught:
    await trader.cancel_order(key_of(5))
  assert not isinstance(caught.value, OrderRejected)
  assert wallet.submissions == []


async def test_a_cancel_of_an_order_just_made(trader: GMXPerpMarket, wallet: Wallet):
  """GMX does not know it yet. A `BadRequest` would say that it is a market order."""
  wallet.orders, wallet.keeper, wallet.indexed = [resting(5)], 'cancels', False
  with pytest.raises(ApiError, match='still be open') as caught:
    await trader.cancel_order(key_of(5))
  assert not isinstance(caught.value, BadRequest) and wallet.submissions == []
  wallet.indexed = True
  await trader.cancel_order(key_of(5))


async def test_a_cancel_with_a_malformed_fee(trader: GMXPerpMarket, wallet: Wallet):
  """An error of the SDK, and nothing sent."""
  wallet.orders, wallet.fee_path = [resting(5)], [None]
  with pytest.raises(Error, match='feeSwapPath'):
    await trader.cancel_order(key_of(5))
  assert wallet.submissions == []


async def test_market_orders_cannot_be_cancelled(trader: GMXPerpMarket, wallet: Wallet):
  """GMX has a delay of 300 seconds for them, and they end before."""
  wallet.keeper = 'waits'
  placed = await trader.place_order(order('0.05'))
  with pytest.raises(BadRequest, match='300 seconds'):
    await trader.cancel_order(placed.id)
  wallet.keeper = 'executes'
  wallet.end(placed.id)
  with pytest.raises(OrderNotFound):
    await trader.cancel_order(placed.id)
  assert len(wallet.submissions) == 1


async def test_cancel_open_orders(trader: GMXPerpMarket, wallet: Wallet):
  """Every resting order of this market. A market order is left alone."""
  wallet.keeper = 'cancels'
  wallet.orders = [resting(5), resting(6, type=6), resting(7, type=4)]
  wallet.orders.append(resting(8, market=WETH))
  assert len(await trader.cancel_open_orders()) == 2
  assert [order.key for order in wallet.orders] == [key_of(7), key_of(8)]


async def test_orders_of_another_market(venue: Venue, wallet: Wallet):
  """Reads and cancels only see those of the pool that the ID names."""
  wallet.orders = [resting(5)]
  wallet.event(resting(5), 'OrderCreated')
  async with venue.market(private_key=KEY) as gmx:
    eth, pepe = [await gmx.perp.market(id) for id in (ETH, PEPE)]
    assert [order.id for order in await eth.open_orders()] == [key_of(5)]
    assert await eth.query_order(key_of(5)) is not None
    assert await pepe.open_orders() == []
    assert await pepe.query_order(key_of(5)) is None
    for route in ('api', 'rpc'):
      settings: Settings = {'gmx': {'route': route}}
      with pytest.raises(OrderNotFound):
        await pepe.cancel_order(key_of(5), settings=settings)
      assert await pepe.cancel_open_orders(settings=settings) == []
  assert wallet.submissions == [] and len(wallet.orders) == 1


async def test_cancel_open_orders_tries_all(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet
):
  """And then raises."""
  wallet.keeper, wallet.orders = 'waits', [resting(5), resting(6)]
  with pytest.raises(NetworkError, match='is unknown'):
    await trader.cancel_open_orders()
  assert len(wallet.submissions) == 2


@pytest.mark.parametrize('ended', ['OrderExecuted', 'OrderCancelled'])
@pytest.mark.parametrize('at_submit', [False, True])
async def test_a_cancel_refused_because_the_order_ended(
  trader: GMXPerpMarket, wallet: Wallet, ended: str, at_submit: bool
):
  """The chain still showed it when the cancel began."""
  wallet.orders = [resting(5)]
  wallet.event(wallet.orders[0], ended)
  if at_submit:
    wallet.submit_status, wallet.arrives = 400, False
  else:
    wallet.indexed = False
  with pytest.raises(OrderNotFound, match='over before'):
    await trader.cancel_order(key_of(5))
  with pytest.raises(OrderNotFound, match='over before'):
    await trader.cancel_open_orders()


async def test_a_refused_cancel_without_the_indexer(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet
):
  """The refusal is what the caller has to know."""
  wallet.orders, wallet.indexed = [resting(5)], False
  venue.failing['POST /graphql'] = 500
  with pytest.raises(ApiError, match='refused to cancel.*may still be open'):
    await trader.cancel_order(key_of(5))


async def test_a_cancel_refused_on_submit(trader: GMXPerpMarket, wallet: Wallet):
  """The order is still there."""
  wallet.orders, wallet.submit_status, wallet.arrives = [resting(5)], 400, False
  with pytest.raises(ApiError, match='may still be open') as caught:
    await trader.cancel_order(key_of(5))
  assert not isinstance(caught.value, (BadRequest, OrderNotFound))
  assert len(wallet.submissions) == 1


async def test_a_cancel_whose_answer_was_lost(trader: GMXPerpMarket, wallet: Wallet):
  """It is followed, not sent again."""
  wallet.orders, wallet.keeper, wallet.submit_status = [resting(5)], 'cancels', 500
  await trader.cancel_order(key_of(5))
  assert len(wallet.submissions) == 1


@pytest.mark.parametrize(
  ('market', 'age', 'error'),
  [
    (ETH_MARKET, 0, 'seconds old'),
    (ETH_MARKET, 60, 'no open order'),
    (WETH, 0, 'no open order'),
  ],
)
async def test_a_cancel_of_an_order_the_node_does_not_show(
  trader: GMXPerpMarket, wallet: Wallet, market: str, age: int, error: str
):
  """The node can be behind for a new order of this market. An older one is gone."""
  wallet.event(resting(5, market=market), 'OrderCreated')
  wallet.events[0]['timestamp'] = int(time.time()) - age
  with pytest.raises(ApiError, match=error) as caught:
    await trader.cancel_order(key_of(5))
  assert isinstance(caught.value, OrderNotFound) == (error == 'no open order')
  assert wallet.submissions == []


async def test_a_cancel_with_a_malformed_request_id(
  trader: GMXPerpMarket, wallet: Wallet, monkeypatch: pytest.MonkeyPatch
):
  """An error of the SDK, and nothing sent."""
  wallet.orders = [resting(5)]
  quote: dict[str, object] = {**wallet.quote(), 'requestId': '0x' + 'ab' * 16}
  monkeypatch.setattr(wallet, 'quote', lambda: quote)
  with pytest.raises(ApiError, match='not 32 hex digits'):
    await trader.cancel_order(key_of(5))
  assert wallet.submissions == []
