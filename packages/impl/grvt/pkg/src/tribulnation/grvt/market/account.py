"""Account fees, positions, the cross and isolated collateral buckets, leverage, position
limits and the spot wallet, of the client's trading sub-account."""

from datetime import timedelta
from decimal import Decimal

from typing_extensions import Literal

from typed_grvt.schemas import (
  ClientTier,
  InstrumentDisplay,
  Order,
  Position,
  SpotBalance,
)
from typed_grvt.trading.account_summary import SubAccount
from typed_grvt.trading.all_initial_leverage import InitialLeverageResult
from tribulnation.sdk.core import ApiError, MissingData
from tribulnation.sdk.market import (
  Balance,
  Fees,
  PerpCollateral,
  PerpPosition,
  RemainingPositionLimit,
)

from ..core import FEE_UNIT, Shared
from .common import scope


async def fees(shared: Shared) -> Fees:
  """The account tier's futures maker and taker rates, the same for every perpetual and
  both sides (`ClientTier`, in millionths of notional)."""
  tier = await client_tier(shared)
  return Fees.symmetric(
    maker=tier['futures_maker_fee'] * FEE_UNIT,
    taker=tier['futures_taker_fee'] * FEE_UNIT,
  )


async def spot_fees(shared: Shared) -> Fees:
  """The account tier's spot maker and taker rates, the same for every spot instrument
  and both sides (`ClientTier`, in millionths of notional like the futures rates)."""
  tier = await client_tier(shared)
  return Fees.symmetric(
    maker=tier['spot_maker_fee'] * FEE_UNIT, taker=tier['spot_taker_fee'] * FEE_UNIT
  )


async def client_tier(shared: Shared) -> ClientTier:
  """The account's fee tier, from the funding account summary."""
  shared.require_session()
  summary = await shared.call(shared.client.trading.funding_account_summary)
  return summary['tier']


async def spot_wallet(
  shared: Shared, *, ttl: timedelta | None = None
) -> list[SpotBalance]:
  """The trading sub-account's spot wallet: one row per currency it has held.

  This is `spot_account_summary`, not `account_summary`'s `spot_balances` (the
  futures wallet's cash). Spot fills settle here: GRVT's exchange contract moves a
  spot trade's base and quote in the sub-account's spot wallet and refuses one that
  would leave either negative, so it holds no borrow. One answer serves every market,
  shared for the caller's `ttl`.
  """
  shared.require_session()
  summary = await shared.reads.read(
    ('spot_account_summary',),
    lambda: shared.call(shared.client.trading.spot_account_summary),
    ttl=ttl,
  )
  return summary['spot_balances']


def spot_balance(rows: list[SpotBalance], asset: str) -> Balance:
  """One currency's spot balance, zero when the wallet lists none.

  `total` is the venue's `balance`; `free` its `available_to_transfer`, what can
  leave the wallet. Whether that excludes what open spot orders hold is unverified:
  no account read had an open spot order.
  """
  for b in rows:
    if b['currency'] == asset:
      return Balance(total=b['balance'], free=b['available_to_transfer'])
  return Balance(total=Decimal(0), free=Decimal(0))


async def spot_funds(
  shared: Shared, *, ttl: timedelta | None
) -> tuple[list[Order], list[SpotBalance]]:
  """The open spot orders, then the spot wallet, as one answer shared for `ttl`.

  In this order, an order that fills in between is counted in both, never in neither.
  """
  shared.require_session()

  async def fetch() -> tuple[list[Order], list[SpotBalance]]:
    """One request, then the other."""
    orders = await shared.call(
      lambda: shared.client.trading.open_orders(kind=['SPOT_SWAP'])
    )
    return orders, await spot_wallet(shared)

  return await shared.reads.read(('spot_funds',), fetch, ttl=ttl)


async def spot_held(shared: Shared, orders: list[Order], asset: str) -> Decimal:
  """What the open spot orders still spend of one currency: the quote at the limit price
  for a buy, the base for a sell.

  Raises:
    MissingData: A buy has no limit price.
  """
  held = Decimal(0)
  for order in orders:
    state = order.get('state')
    traded = None if state is None else state['traded_size']
    for i, leg in enumerate(order['legs']):
      name = leg['instrument']
      row = await shared.instrument(name, kind='SPOT_SWAP')
      left = leg['size'] - (traded[i] if traded else 0)
      if not leg['is_buying_asset']:
        if row['base'] == asset:
          held += left
      elif row['quote'] == asset:
        if not (price := leg.get('limit_price')):
          raise MissingData(
            'GRVT omitted the limit price of an open spot order',
            market_id=name,
            field='limit_price',
          )
        held += left * price
  return held


async def perp_position(shared: Shared, instrument: str) -> PerpPosition:
  """The signed position, average entry and estimated liquidation price; flat when the
  venue lists none (see `parse_position`)."""
  shared.require_session()
  kind, base, quote = scope(await shared.instrument(instrument))
  rows = await shared.call(
    lambda: shared.client.trading.positions(kind=kind, base=base, quote=quote)
  )
  return parse_position(rows, instrument)


async def perp_positions(shared: Shared, *, ttl: timedelta | None) -> list[Position]:
  """Every perpetual position of the sub-account, from one request shared by all
  instruments for `ttl`."""
  shared.require_session()
  return await shared.reads.read(
    ('positions', 'PERPETUAL'),
    lambda: shared.call(lambda: shared.client.trading.positions(kind=['PERPETUAL'])),
    ttl=ttl,
  )


def parse_position(rows: list[Position], instrument: str) -> PerpPosition:
  """The instrument's row of a `positions` answer; flat when it lists none.

  `est_liquidation_price` is `0.0` wherever the venue names no price, which the SDK
  reports as `None`: recorded on a cross long its collateral covered, while isolated
  positions carried a price.
  """
  for p in rows:
    if p['instrument'] == instrument:
      liquidation = p['est_liquidation_price']
      return PerpPosition(
        size=p['size'],
        entry_price=p['entry_price'],
        liquidation_price=liquidation if liquidation > 0 else None,
      )
  return PerpPosition()


async def summary(shared: Shared) -> SubAccount:
  """The trading sub-account's summary: equity, margins, balances and positions."""
  shared.require_session()
  return await shared.call(shared.client.trading.account_summary)


def cross_bucket(s: SubAccount) -> PerpCollateral:
  """The cross bucket, in the settlement currency (USDT).

  Equity is `total_cross_equity`: `total_equity` less every isolated position's own
  balance and unrealized PnL. `initial_margin` and `maintenance_margin` are the cross
  positions' alone (an isolated position's are its `isolated_im`/`isolated_mm`).

  Free collateral is `margin_balance` (the cross equity at each asset's collateral
  value ratio, 99.8% for USDT in multi-asset mode) less `initial_margin`, floored at
  zero: on testnet it equalled `position_margin_limits`' `max_addable_amount`, the
  margin the venue lets a position draw from the pool, with and without cross
  positions. Leverage is the cross positions' notional over equity.
  """
  equity = s['total_cross_equity']
  notional = sum(
    (abs(p['notional']) for p in s['positions'] if p['margin_type'] == 'CROSS'),
    Decimal(0),
  )
  return PerpCollateral(
    equity=equity,
    free_collateral=max(s['margin_balance'] - s['initial_margin'], Decimal(0)),
    initial_margin=s['initial_margin'],
    maintenance_margin=s['maintenance_margin'],
    leverage=notional / equity if notional and equity > 0 else Decimal(0),
    margin_mode='cross',
  )


def isolated_figure(
  p: Position, field: Literal['isolated_balance', 'isolated_im', 'isolated_mm']
) -> Decimal:
  """One of an isolated position's own figures, which the venue sends only for isolated
  positions.

  Raises:
    MissingData: The venue omitted it.
  """
  value = p.get(field)
  if value is None:
    raise MissingData(
      'GRVT omitted an isolated position figure', market_id=p['instrument'], field=field
    )
  return value


def isolated_bucket(p: Position) -> PerpCollateral:
  """An isolated position's own bucket, in its quote currency (USDT).

  Equity is the position's `isolated_balance` (the wallet balance moved out of the
  cross pool into it) plus its unrealized PnL; the margins are `isolated_im` and
  `isolated_mm`. Free collateral is equity above the initial margin, floored at zero,
  which matched `position_margin_limits`' `max_removable_amount` on testnet. Leverage is
  the position's notional over equity.

  Raises:
    MissingData: The venue omitted an isolated figure from an isolated position.
  """
  balance = isolated_figure(p, 'isolated_balance')
  initial = isolated_figure(p, 'isolated_im')
  maintenance = isolated_figure(p, 'isolated_mm')
  equity = balance + p['unrealized_pnl']
  return PerpCollateral(
    equity=equity,
    free_collateral=max(equity - initial, Decimal(0)),
    initial_margin=initial,
    maintenance_margin=maintenance,
    leverage=abs(p['notional']) / equity if equity > 0 else Decimal(0),
    margin_mode='isolated',
  )


def market_bucket(s: SubAccount, instrument: str) -> PerpCollateral:
  """The bucket backing a market: its isolated position's own, else cross.

  A market without a position draws on the cross pool even when its margin type is
  set to isolated: an isolated position's margin is moved out of the cross pool when
  it opens.
  """
  for p in s['positions']:
    if p['instrument'] == instrument and p['margin_type'] == 'ISOLATED':
      return isolated_bucket(p)
  return cross_bucket(s)


LEVERAGE_READ = ('all_initial_leverage',)
"""The shared key of the account-wide `all_initial_leverage` read."""


async def initial_leverage(
  shared: Shared, instrument: str, *, ttl: timedelta | None = None
) -> InitialLeverageResult:
  """The account's leverage setting on the instrument, with its margin type and allowed
  range (`all_initial_leverage`). One account-wide answer serves every instrument,
  shared for the caller's `ttl`.

  Raises:
    ValueError: The venue reports no leverage for the instrument.
  """
  shared.require_session()
  response = await shared.reads.read(
    LEVERAGE_READ,
    lambda: shared.call(shared.client.trading.all_initial_leverage),
    ttl=ttl,
  )
  for row in response['results']:
    if row['instrument'] == instrument:
      return row
  raise ValueError(f'GRVT reports no leverage for {instrument}')


def remaining_position_limit(
  instrument: InstrumentDisplay, *, size: Decimal, mark: Decimal
) -> RemainingPositionLimit:
  """`max_position_size` (base units, per position: 1000 on mainnet BTC_USDT_Perp,
  2026-11-17) less the position held in each direction, as notional at `mark`; `None`
  both ways where the instrument publishes no cap.

  The risk brackets (`margin_rules`, a maximum leverage per notional tier) are not
  read: whether GRVT refuses an order past a bracket at the account's leverage is
  unverified. GRVT publishes no open-interest cap.
  """
  cap = instrument.get('max_position_size')
  return RemainingPositionLimit.capped(
    max_notional=None if cap is None else cap * mark, position=size * mark
  )


async def leverage(
  shared: Shared, instrument: str, *, ttl: timedelta | None = None
) -> Decimal:
  """The account's initial leverage on the instrument (`all_initial_leverage`, 10 unless
  changed). It is the instrument's setting in either margin type: an isolated position
  opens with it too.

  Raises:
    ValueError: The venue reports no leverage for the instrument.
  """
  row = await initial_leverage(shared, instrument, ttl=ttl)
  return row['leverage']


LEVERAGE_STEP = Decimal('0.000001')
"""GRVT's finest leverage: the signed value is an integer of millionths."""


async def set_leverage(shared: Shared, instrument: str, leverage: Decimal):
  """Set the account's initial leverage on the instrument (`set_position_config`).

  The endpoint sets the margin type too, so the instrument's current one is read
  afresh and sent back unchanged. The request is EIP-712 signed by the client, like
  orders. A value outside the instrument's `[min_leverage, max_leverage]` (from the
  same read) is refused before sending. The shared leverage read is dropped after, so
  the next `leverage()` asks the venue.

  Raises:
    ValueError: `leverage` is not positive with at most 6 decimals, is outside the
      instrument's allowed range, or the venue reports no leverage for it.
    AuthError: The client has no private key to sign with.
    ApiError: The venue did not acknowledge the change.
  """
  if not (leverage.is_finite() and leverage > 0 and leverage % LEVERAGE_STEP == 0):
    raise ValueError(
      f'GRVT leverage is positive with at most 6 decimals, got {leverage}'
    )
  value = Decimal(format(leverage.normalize(), 'f'))
  shared.require_signer()
  row = await initial_leverage(shared, instrument, ttl=None)
  if not row['min_leverage'] <= value <= row['max_leverage']:
    raise ValueError(
      f'GRVT allows leverage {row["min_leverage"]} to {row["max_leverage"]} on '
      f'{instrument}, got {value}'
    )
  try:
    reply = await shared.call(
      lambda: shared.client.trading.set_position_config(
        instrument=instrument, margin_type=row['margin_type'], leverage=value
      )
    )
  finally:
    shared.reads.forget(LEVERAGE_READ)
  if not reply['ack']:
    raise ApiError(f'GRVT did not acknowledge leverage {value} on {instrument}')
