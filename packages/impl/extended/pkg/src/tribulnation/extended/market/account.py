"""Positions, the sub-account's one cross-margin bucket, and position limits.

Extended margins at account level only: every perpetual of a sub-account shares its
balance, so every market's collateral is the same bucket.
"""

from decimal import Decimal

from typed_extended.account.balance import Balance
from typed_extended.account.schemas import Order as OrderRow, Position as PositionRow
from typed_extended.info.markets import Market as MarketRow
from tribulnation.sdk.core import NotSupported
from tribulnation.sdk.market import PerpCollateral, PerpPosition, RemainingPositionLimit


MARGIN_CALL = Decimal('0.66')
"""Margin ratio above which the venue only takes reduce-only orders."""


def bucket(balance: Balance | None) -> PerpCollateral:
  """The sub-account's cross bucket; `None` is the venue's zero balance.

  Equity is `balance + spot equity + unrealised PnL`, free collateral
  `availableForTrade` (equity less the margin perps and spot buy orders reserve). The
  venue publishes no maintenance-margin figure, only `marginRatio`, documented as the
  sum of maintenance requirements over equity, so the requirement is
  `marginRatio x equity`. Leverage is the venue's `exposure / equity`.
  """
  if balance is None:
    zero = Decimal(0)
    return PerpCollateral(
      equity=zero,
      free_collateral=zero,
      initial_margin=zero,
      maintenance_margin=zero,
      leverage=zero,
      margin_mode='cross',
    )
  return PerpCollateral(
    equity=balance['equity'],
    free_collateral=balance['availableForTrade'],
    initial_margin=balance['initialMargin'],
    maintenance_margin=balance['marginRatio'] * balance['equity'],
    leverage=balance['leverage'],
    margin_mode='cross',
  )


def perp_position(rows: list[PositionRow], market: str) -> PerpPosition:
  """The signed position and entry price; no row is flat (`size` is unsigned beside
  `side`)."""
  for p in rows:
    if p['market'] == market:
      sign = -1 if p['side'] == 'SHORT' else 1
      return PerpPosition(size=p['size'] * sign, entry_price=p['openPrice'])
  return PerpPosition()


def leverage_cap(market: MarketRow, *, leverage: Decimal) -> Decimal:
  """The largest position value the margin schedule allows at `leverage`.

  A bracket allows leverage up to `1 / riskFactor`, up to its `upperBound` of position
  value, so the cap is the highest bound of a bracket open to users that still allows
  `leverage`, never above `maxPositionValue`. Extended validates an increasing order
  as `|position + order + triggered orders| <= max position value for the leverage`.
  """
  config = market['tradingConfig']
  bounds = [
    t['upperBound']
    for t in config['riskFactorConfig']
    if t.get('isAvailableForUsers', True) and t['riskFactor'] * leverage <= 1
  ]
  return min(max(bounds, default=Decimal(0)), config['maxPositionValue'])


def open_interest_room(market: MarketRow) -> Decimal | None:
  """What the market's open-interest limit still lets anyone open, in USD; `None`
  when unlimited (`openInterestLimit` absent or `0`).

  Both figures are USD notional: `openInterest` is `openInterestBase` (one side) at
  the mark price, and the limit was always a round USD amount (twice
  `maxPositionValue`) on mainnet, 2026-11-17. At the limit the market turns
  reduce-only.
  """
  limit = market['tradingConfig'].get('openInterestLimit')
  if limit:
    return max(limit - market['marketStats']['openInterest'], Decimal(0))


def remaining_position_limit(
  market: MarketRow, rows: list[PositionRow], *, leverage: Decimal
) -> RemainingPositionLimit:
  """The room left per direction under the leverage's position-value cap, less the
  position held in that direction (`value`, at the mark), and under the market's
  open-interest limit, which bounds both directions."""
  value = Decimal(0)
  for p in rows:
    if p['market'] == market['name']:
      value = -p['value'] if p['side'] == 'SHORT' else p['value']
  return RemainingPositionLimit.capped(
    max_notional=leverage_cap(market, leverage=leverage),
    position=value,
    remaining=open_interest_room(market),
  )


def refusal(market: MarketRow, balance: Balance | None) -> str | None:
  """Why the venue may refuse even an order that closes, unless it is reduce-only; `None`
  when it takes orders as usual."""
  if market['status'] != 'ACTIVE' or market.get('isOffHours', False):
    return 'the market does not take every order now'
  elif market['marketStats']['markPrice'] <= 0:
    return 'the market has no mark price'
  elif balance is not None and balance['availableForTrade'] < 0:
    return 'the available balance is negative, so only reduce-only orders are taken'
  elif balance is not None and balance['marginRatio'] > MARGIN_CALL:
    return 'the account is in margin call, so only reduce-only orders are taken'


def order_room(
  market: MarketRow,
  rows: list[PositionRow],
  orders: list[OrderRow],
  limits: RemainingPositionLimit,
) -> RemainingPositionLimit:
  """How much one more order may open per direction, for `margin()`.

  Open orders count against the position limits, so each side's are taken off its room:
  conditional and TP/SL ones too, which is more than the venue counts. One order is worth at
  most the smaller of `maxMarketOrderValue` and `maxLimitOrderValue`, of which an order that
  turns the position around uses a part to close it, at up to the highest price a buy may
  have (`limitPriceCap` above the mark).

  Raises:
    NotSupported: The position is worth more than one order may be.
  """
  name, config = market['name'], market['tradingConfig']
  mark = market['marketStats']['markPrice']
  cap = min(config['maxMarketOrderValue'], config['maxLimitOrderValue'])
  held = {'LONG': Decimal(0), 'SHORT': Decimal(0)}
  for p in rows:
    if p['market'] == name:
      held[p['side']] = p['value'] * (1 + config['limitPriceCap'])
  resting = {'BUY': Decimal(0), 'SELL': Decimal(0)}
  for o in orders:
    if o['market'] == name:
      left = o['qty'] - (o.get('filledQty') or 0)
      resting[o['side']] += left * max(o.get('price') or mark, mark)

  def room(limit: Decimal | None, *, ordered: Decimal, closing: Decimal) -> Decimal:
    """What one order may open in a direction."""
    left = cap - closing if limit is None else min(limit - ordered, cap - closing)
    return max(left, Decimal(0))

  if max(held.values()) > cap:
    raise NotSupported(
      f'No Extended margin snapshot of {name}: one order cannot close the position'
    )
  return RemainingPositionLimit(
    long=room(limits.long, ordered=resting['BUY'], closing=held['SHORT']),
    short=room(limits.short, ordered=resting['SELL'], closing=held['LONG']),
  )
