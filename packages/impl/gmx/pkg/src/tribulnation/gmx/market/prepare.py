"""An SDK order as the GMX order to sign: its size, collateral and price, and the checks
before it costs anything."""

import logging
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from math import ceil, floor

from typing_extensions import Literal, Mapping
from typed_gmx.core import ApiError as ClientApiError
from typed_gmx.api.markets.tickers import MarketTicker
from typed_gmx.schemas import (
  ContractPosition,
  CreateOrderParams,
  MarketPrices,
  PriceRange,
)
from tribulnation.sdk.core import ApiError, Error, OpenInterestCapped, OrderRejected

from ..core import Shared
from ..network import COLLATERAL_DECIMALS, USD_DECIMALS, Listing, Pool, scaled
from ..sent import Placement
from .account import leverage, max_leverage, taker_fee
from .fee import OrderFee

log = logging.getLogger(__name__)

ZERO_ADDRESS = '0x' + '0' * 40
NO_REFERRAL = '0x' + '0' * 64
INCREASE: Literal[2] = 2
"""The order type that opens or adds."""
DECREASE: Literal[4] = 4
"""The order type that reduces or closes."""
DUST = 10**USD_DECIMALS
"""The smallest position GMX leaves open, 1 USD on every market."""
MAX_PRICE_GAP = Decimal('0.02')
"""How far apart, as a part of the second, the oracle's price that sizes an open in USD and
the ticker's mark price may be, and its price of USDC and 1 USD. On 2026-12-27, over 70
seconds and all 123 markets, the first two were at most 0.21% apart when read together, and
0.44% when read 10 seconds apart."""


@dataclass(frozen=True, kw_only=True)
class Change:
  """What an order does to the position, in the contracts' units."""

  type: Literal[2, 4]
  is_long: bool
  """The side of the position, not of the order."""
  usd: int
  """Size to add or to take off."""
  pay: int
  """USDC to add to the collateral; 0 for a close, which takes none out either."""


def acceptable_price(pool: Pool, price: Decimal, *, buys: bool) -> int:
  """The caller's price in the contracts' format, rounded so that it never gets worse."""
  exact = Fraction(price) * 10 ** (USD_DECIMALS - pool.decimals)
  return floor(exact) if buys else ceil(exact)


def market_prices(
  shared: Shared, pool: Pool, prices: Mapping[str, PriceRange]
) -> MarketPrices:
  """The oracle's prices of a market's tokens.

  Raises:
    MissingData: One has none now.
  """
  index, long, short = pool.index_token, pool.long_token, pool.short_token
  if not {index, long, short} <= prices.keys():
    raise shared.missing(pool.address, field='price')
  return {
    'indexTokenPrice': prices[index],
    'longTokenPrice': prices[long],
    'shortTokenPrice': prices[short],
  }


def close(pool: Pool, position: ContractPosition, placement: Placement) -> Change:
  """Take the order's size off a position, or all of it: when the order covers it, or would
  leave at most 1% and less than the smallest position.

  Raises:
    OrderRejected: The order is under the smallest unit.
  """
  held = position['numbers']
  tokens = floor(abs(Fraction(placement.qty)) * 10**pool.decimals)
  usd = held['sizeInUsd'] * tokens // held['sizeInTokens']
  left = held['sizeInUsd'] - usd
  dust = left < DUST and left * 100 <= held['sizeInUsd']
  if tokens >= held['sizeInTokens'] or dust:
    usd = held['sizeInUsd']
  if usd == 0:
    raise OrderRejected(f'{placement.qty} is under the smallest size. Nothing was sent')
  return Change(type=DECREASE, is_long=position['flags']['isLong'], usd=usd, pay=0)


def open_change(
  shared: Shared,
  listing: Listing,
  prices: Mapping[str, PriceRange],
  ticker: MarketTicker | None,
  placement: Placement,
) -> Change:
  """Open or add the order's size, with the collateral that puts it at the leverage set
  once its fee is paid.

  Raises:
    LeverageNotSet: No leverage was set.
    MissingData: GMX has no price, or no ticker that it calls fresh.
    ApiError: The price is not close to the ticker's, or that of USDC to 1 USD.
    OrderRejected: GMX would not take the order.
    OpenInterestCapped: The market has less room than its size.
  """
  multiple = leverage(shared, listing.address)
  id = shared.market_id(listing.address)
  if multiple > max_leverage(listing):
    raise OrderRejected(
      f'{id} now takes a leverage up to {max_leverage(listing):.2f}, not {multiple}. '
      'Nothing was sent'
    )
  if not listing.listed:
    raise OrderRejected(f'{id} takes no new positions. Nothing was sent')
  buys = placement.qty > 0
  market = listing.market
  side = 'capacityLong' if buys else 'capacityShort'
  if ticker is None or ticker[side]['marketDataStatus'] == 'stale':
    raise shared.missing(listing.address, field='ticker')
  oracle = market_prices(shared, listing, prices)
  index = oracle['indexTokenPrice']['max' if buys else 'min']
  price, mark = listing.price(index), scaled(ticker['markPrice'], USD_DECIMALS)
  if abs(price - mark) > MAX_PRICE_GAP * mark:
    raise ApiError(
      f'GMX gives two prices for {id}, {price} and {mark}, and the size in USD depends on '
      'which is right. Nothing was sent'
    )
  usdc = oracle['shortTokenPrice']['min']
  dollars = scaled(usdc, USD_DECIMALS - COLLATERAL_DECIMALS)
  if abs(dollars - 1) > MAX_PRICE_GAP:
    raise ApiError(
      f'GMX gives a price of {dollars} USD for {shared.network.collateral}, too far from 1 '
      'to size the collateral by. Nothing was sent'
    )
  tokens = floor(abs(Fraction(placement.qty)) * 10**listing.decimals)
  usd = tokens * index
  margin = Fraction(usd) / Fraction(multiple)
  fee = Fraction(usd * taker_fee(listing), 10**USD_DECIMALS)
  smallest, least = market['minPositionSizeUsd'], market['minCollateralUsd']
  if usd < smallest:
    raise OrderRejected(
      f'{id} takes orders from {scaled(smallest, USD_DECIMALS)} USD, not '
      f'{scaled(usd, USD_DECIMALS):.4f}. Nothing was sent'
    )
  if margin < least:
    raise OrderRejected(
      f'{id} takes orders with at least {scaled(least, USD_DECIMALS)} USD of collateral, '
      f'not {scaled(floor(margin), USD_DECIMALS):.4f}: use a larger size or a lower '
      'leverage. Nothing was sent'
    )
  room = ticker[side]['availableLiquidity']
  if usd > room:
    raise OpenInterestCapped(
      f'{id} has room for {scaled(room, USD_DECIMALS):.2f} USD on this side, not '
      f'{scaled(usd, USD_DECIMALS):.2f}. Nothing was sent'
    )
  pay = ceil((margin + fee) / usdc)
  return Change(type=INCREASE, is_long=buys, usd=usd, pay=pay)


async def check_session(shared: Shared, pool: Pool, *, closes: bool):
  """Check that the market's session is not closed: a keeper would have no price for the
  order. A close goes on when that cannot be read.

  Raises:
    OrderRejected: It is closed.
    Error: The order opens, and the sessions were not read.
  """
  id = shared.market_id(pool.address)
  try:
    closed = await shared.closed_markets(ttl=None)
  except Error as error:
    if not closes:
      raise
    log.warning('%s: the session was not read, going on: %s', id, error)
  else:
    if pool.address in closed:
      raise OrderRejected(f'The session of {id} is closed. Nothing was sent')


async def check_price(
  shared: Shared,
  pool: Pool,
  prices: Mapping[str, PriceRange],
  *,
  position: ContractPosition | None,
  change: Change,
  acceptable: int,
):
  """Ask GMX's contract what the order would fill at now. It cancels one that would fill
  worse than its price, or whose price impact is larger than its size, and keeps the fee.

  A read that fails says nothing about the order, and does not stop it.

  Raises:
    OrderRejected: GMX would cancel the order.
  """
  opens = change.type == INCREASE
  id = shared.market_id(pool.address)
  held = None if position is None else position['numbers']
  reader = shared.client.contracts.reader
  try:
    answer = await shared.call(
      lambda: reader.get_execution_price(
        pool.address,
        prices=market_prices(shared, pool, prices),
        position_size_in_usd=0 if held is None else held['sizeInUsd'],
        position_size_in_tokens=0 if held is None else held['sizeInTokens'],
        size_delta_usd=change.usd if opens else -change.usd,
        pending_impact_amount=0 if held is None else held['pendingImpactAmount'],
        is_long=change.is_long,
      )
    )
  except Error as error:
    cause = error.__cause__
    if (
      isinstance(cause, ClientApiError)
      and cause.code == 'PriceImpactLargerThanOrderSize'
    ):
      raise OrderRejected(
        f'The pool of {id} is too unbalanced now: the price impact would be larger than '
        'the order, and GMX would cancel it. A smaller size or a looser price does not '
        'help; trying later may. Nothing was sent'
      ) from error
    log.warning('%s: the fill price was not read, going on: %s', id, error)
  else:
    price, buys = answer['executionPrice'], change.is_long == opens
    worse = price > acceptable if buys else price < acceptable
    if worse:
      raise OrderRejected(
        f'{id} would fill at {pool.price(price)} now, worse than the price of '
        f'{pool.price(acceptable)}. Nothing was sent'
      )


async def check_funds(shared: Shared, *, change: Change | None, fee: OrderFee | None):
  """Check that the wallet can pay for an order, or for a cancel, which makes no `change`;
  and when the order opens, for the later close. `fee` is `None` when it is paid in ETH.

  Raises:
    OrderRejected: Its USDC, or what GMX may take of it, falls short.
  """
  need, uses = 0, 'the collateral'
  if fee is not None:
    need, uses = fee.amount, 'the fee'
  if change is not None and change.type == INCREASE:
    need += change.pay
    if fee is not None:
      need += fee.for_close().amount
      uses = 'the collateral, the fee and the fee of the later close'
  name = shared.network.collateral
  balance = (await shared.balances(ttl=None))[shared.network.collateral_address]
  allowance = await shared.allowance(ttl=None)
  for amount, what in (
    (balance, f'the wallet holds {scaled(balance, COLLATERAL_DECIMALS)}'),
    (allowance, f'GMX is approved to take {scaled(allowance, COLLATERAL_DECIMALS)}'),
  ):
    if amount < need:
      raise OrderRejected(
        f'The order needs {scaled(need, COLLATERAL_DECIMALS)} {name} for {uses}, and '
        f'{what}. Nothing was sent'
      )


def order_params(
  shared: Shared, pool: Pool, change: Change, *, acceptable: int, execution: int
) -> CreateOrderParams:
  """The order to sign. Every value is ours but the `execution` fee, which is bounded."""
  opens = change.type == INCREASE
  return {
    'addresses': {
      'receiver': shared.require_key(),
      'cancellationReceiver': ZERO_ADDRESS,
      'callbackContract': ZERO_ADDRESS,
      'uiFeeReceiver': ZERO_ADDRESS,
      'market': pool.address,
      'initialCollateralToken': shared.network.collateral_address,
      'swapPath': [],
    },
    'numbers': {
      'sizeDeltaUsd': change.usd,
      'initialCollateralDeltaAmount': change.pay,
      'triggerPrice': 0,
      'acceptablePrice': acceptable,
      'executionFee': execution,
      'callbackGasLimit': 0,
      'minOutputAmount': 0,
      'validFromTime': 0,
    },
    'orderType': change.type,
    # A close turns a long's profit into USDC. Its price has no limit of its own: the only
    # one GMX takes is on the whole payout, and would cancel the close.
    'decreasePositionSwapType': 0 if opens else 1,
    'isLong': change.is_long,
    'shouldUnwrapNativeToken': False,
    'autoCancel': False,
    'referralCode': NO_REFERRAL,
    'dataList': [],
  }
