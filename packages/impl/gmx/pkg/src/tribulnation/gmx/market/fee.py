"""What GMX charges to send and execute an order, quoted by GMX and checked here."""

from dataclasses import dataclass, replace

from typing_extensions import Mapping, TypedDict
from typed_core.validation import validator
from typed_gmx.api.markets.tickers import MarketTicker
from typed_gmx.core.message import RelayFee
from typed_gmx.schemas import PreparedClassic, PreparedExpress, PriceRange
from tribulnation.sdk.core import ApiError, OrderRejected

from ..core import Shared, wrap_exceptions
from ..network import COLLATERAL_DECIMALS, USD_DECIMALS, scaled

SAMPLE_SIZE = 10 * 10**USD_DECIMALS
"""USD of the order a fee is quoted for: the fee does not depend on it."""
SAMPLE_PAY = 5 * 10**COLLATERAL_DECIMALS
"""USDC of its collateral."""


class QuotedOracle(TypedDict):
  """The tokens whose prices the swap of the fee needs."""

  tokens: list[str]


class QuotedRelay(TypedDict):
  """The part of a quote that an order takes."""

  fee: RelayFee
  oracleParams: QuotedOracle


RELAY = validator(QuotedRelay)
"""Checks that part, which the client passes on as it came."""


@dataclass(frozen=True, kw_only=True)
class OrderFee:
  """The fee of one order."""

  amount: int
  """USDC in smallest units: for sending the order and for `execution`."""
  execution: int
  """Wei of it, for the keeper that executes the order; 0 for a cancel."""
  pool: str
  """The market the USDC becomes WETH in."""

  def for_close(self) -> 'OrderFee':
    """Half as much again: a close can swap its profit to USDC, whose gas a quote for an
    open leaves out. What is not used comes back."""
    return replace(
      self, amount=-(-self.amount * 3 // 2), execution=-(-self.execution * 3 // 2)
    )

  def signed(self, shared: Shared) -> RelayFee:
    """The fee as it is signed."""
    return {
      'feeToken': shared.network.collateral_address,
      'feeAmount': self.amount,
      'feeSwapPath': [self.pool],
    }


async def quote_fee(shared: Shared, tickers: Mapping[str, MarketTicker]) -> OrderFee:
  """What an open costs now. GMX prices one on the market with the most room: it answers
  nothing for a full one, which must not keep a position on it from being closed, and the
  fee is the same on each.

  Raises:
    ApiError: No market has room, or GMX asks for another kind of fee.
  """
  owner, network = shared.require_key(), shared.network
  listings = await shared.markets()
  room = {
    address: ticker['capacityLong']['availableLiquidity']
    for address, ticker in tickers.items()
    if address in listings and listings[address].listed
  }
  if not room:
    raise ApiError('GMX quotes no fee now: it lists no market. Nothing was sent')
  roomiest = listings[max(room, key=lambda address: room[address])]
  prepare = shared.client.api.orders.txns.prepare
  quote = await shared.call(
    lambda: prepare(
      {
        'mode': 'express',
        'from': owner,
        'symbol': roomiest.market['symbol'],
        'kind': 'increase',
        'orderType': 'market',
        'direction': 'long',
        'size': SAMPLE_SIZE,
        'collateralToPay': {'token': network.collateral, 'amount': SAMPLE_PAY},
        'collateralToken': network.collateral,
      }
    )
  )
  fee = await fee_of(shared, quote)
  if not fee.execution:
    raise ApiError('GMX quoted no execution fee. Nothing was sent')
  return fee


@wrap_exceptions
async def fee_of(shared: Shared, quote: PreparedExpress | PreparedClassic) -> OrderFee:
  """The fee in a quote, once it is known to be of the only kind that is signed here: USDC,
  turned into WETH in one of GMX's own pools of the two.

  Raises:
    ApiError: It is another kind.
    ValidationError: It is malformed.
  """
  network = shared.network
  usdc, weth = network.collateral_address, network.weth
  if quote['mode'] != 'express':
    raise ApiError('GMX quoted another kind of order. Nothing was sent')
  payload = quote['payload']
  relay = RELAY.python(payload['relayParams'])
  fee = relay['fee']
  if fee['feeToken'] != usdc:
    raise ApiError(
      f'GMX asks for its fee in token {fee["feeToken"]}, not {network.collateral}. '
      'Nothing was sent'
    )
  pools = await shared.pools()
  path = fee['feeSwapPath']
  if len(path) != 1 or pools.get(path[0].lower()) != (weth, usdc):
    raise ApiError(
      f'GMX asks to swap its fee through {path}, not one pool of {network.collateral} '
      'and WETH. Nothing was sent'
    )
  if sorted(relay['oracleParams']['tokens']) != sorted([usdc, weth]):
    raise ApiError(
      f'GMX asks for the prices of {relay["oracleParams"]["tokens"]} to swap its fee, '
      f'not of {network.collateral} and WETH. Nothing was sent'
    )
  return OrderFee(
    amount=fee['feeAmount'],
    execution=payload.get('executionFeeAmount', 0),
    pool=path[0],
  )


def check_fee(shared: Shared, fee: OrderFee, *, order: str, weth: PriceRange | None):
  """Bound a fee before it is signed. `order` names what it pays for, in the errors, and the
  price of `weth` is only needed for an execution fee.

  Raises:
    OrderRejected: It is over `max_order_fee`.
    ApiError: It would not cover the execution it includes.
  """
  usdc = scaled(fee.amount, COLLATERAL_DECIMALS)
  if usdc > shared.max_order_fee:
    raise OrderRejected(
      f'GMX asks for {usdc} USDC to send and execute {order}, over the max_order_fee of '
      f'{shared.max_order_fee}. Nothing was sent'
    )
  if fee.execution:
    if weth is None:
      raise ApiError('GMX has no price for WETH now. Nothing was sent')
    execution = scaled(fee.execution * weth['max'], USD_DECIMALS)
    if execution > usdc:
      raise ApiError(
        f'GMX quoted an execution fee worth {execution} USD, over the {usdc} USDC that '
        'would pay for it. Nothing was sent'
      )
