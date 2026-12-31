"""The account in SDK terms: its modes, balances, positions, collateral and leverage. No
I/O."""

from decimal import Decimal

from typing_extensions import Literal, Mapping, Sequence
from typed_okx.account.config import AccountConfig
from typed_okx.account.leverage_info import LeverageInfo
from typed_okx.account.positions import Position
from typed_okx.account.trade_fee import TradeFee
from typed_okx.schemas import AccountBalance, CurrencyBalance
from tribulnation.sdk.core import ApiError, MissingData, NotSupported
from tribulnation.sdk.market import Balance, Fees, PerpCollateral, PerpPosition

from tribulnation.okx.core import number, present
from .instruments import ExchangeId, Instrument

ZERO = Decimal(0)
MODES: Mapping[Literal['1', '2', '3', '4'], str] = {
  '1': 'spot',
  '2': 'futures',
  '3': 'multi-currency margin',
  '4': 'portfolio margin',
}
"""OKX's account modes, by `acctLv`."""


def unsupported_mode(config: AccountConfig, what: str, *, instead: str) -> NotSupported:
  """The error of something that the account's mode does not serve.

  Args:
    what: What was asked, such as `orders`.
    instead: The modes that serve it.
  """
  mode = config['acctLv']
  return NotSupported(
    f'OKX account mode {mode} ({MODES[mode]}) is not supported for {what}; '
    f'use {instead} mode'
  )


def check_orders(config: AccountConfig, kind: ExchangeId):
  """Refuse to trade under settings that would change what an order means.

  Raises:
    NotSupported: The account mode does not serve such orders, spot mode borrows
      automatically, or perpetuals keep long and short positions apart.
  """
  mode = config['acctLv']
  if kind == 'spot':
    if mode not in ('1', '2'):
      raise unsupported_mode(config, 'orders', instead='spot or futures')
    if mode == '1' and config['enableSpotBorrow']:
      raise NotSupported(
        'OKX spot orders are not supported while the account borrows in spot mode '
        '(enableSpotBorrow): one could sell more than the balance'
      )
  else:
    if mode != '2':
      raise unsupported_mode(config, 'perpetual orders', instead='futures')
    if config['posMode'] != 'net_mode':
      raise NotSupported(
        'OKX perpetual orders are not supported in the position mode long_short_mode: '
        'an order does not say whether it opens or closes; use net_mode'
      )


def check_perp_money(config: AccountConfig):
  """Refuse the modes without one margin pool per currency.

  Raises:
    NotSupported: The account is not in futures mode.
  """
  if config['acctLv'] != '2':
    raise unsupported_mode(
      config, 'perpetual collateral, leverage changes and limits', instead='futures'
    )


def check_spot_fills(config: AccountConfig):
  """Refuse the modes where OKX does not say under which type it files spot orders.

  Raises:
    NotSupported: The account is in multi-currency or portfolio margin mode.
  """
  if config['acctLv'] not in ('1', '2'):
    raise unsupported_mode(
      config, 'the history of spot fills', instead='spot or futures'
    )


def check_copy_trading(row: CurrencyBalance | None):
  """Refuse a currency that copy trading holds a part of: OKX does not say whether what
  is free counts it.

  Raises:
    NotSupported: Part of the balance belongs to copy trading.
  """
  if row is not None and any(
    number(row[field]) for field in ('spotIsoBal', 'smtSyncEq', 'spotCopyTradingEq')
  ):
    raise NotSupported(
      f'OKX does not say how much {row["ccy"]} copy trading leaves free for orders'
    )


def check_spot_margin(
  config: AccountConfig, account: AccountBalance, assets: Sequence[str]
):
  """Refuse an account where a balance may be more than what spot orders can spend.

  Raises:
    NotSupported: Its settings do not serve spot orders, it owes a currency, or OKX does
      not say what its positions, a trading bonus or copy trading leave of one of
      `assets`.
  """
  check_orders(config, 'spot')
  if any(number(row['liab']) for row in account['details']):
    raise NotSupported(
      'A margin snapshot of an OKX account that owes a currency is not supported'
    )
  for asset in assets:
    row = currency_row(account, asset)
    if config['acctLv'] == '2' and row is not None and row['availEq'] == '':
      raise NotSupported(
        f'OKX does not say how much {asset} positions leave free (availEq)'
      )
    if row is not None and number(row['rewardBal']):
      raise NotSupported(
        f'The {asset} balance has a trading bonus, which spot orders cannot spend: OKX '
        'does not say whether it counts as free'
      )
    check_copy_trading(row)


def check_perp_margin(
  config: AccountConfig,
  account: AccountBalance,
  rows: Sequence[Position],
  instrument: Instrument,
):
  """Refuse an account or a contract whose cross pool does not fund the next order.

  Raises:
    NotSupported: The account's modes do not serve perpetual orders, the contract settles
      in another currency than its quote, its position is isolated, OKX takes no more of
      the currency as margin, or copy trading holds a part of it.
  """
  check_orders(config, 'perp')
  currency = settlement(instrument)
  if currency != instrument.quote:
    raise NotSupported(
      f'A margin snapshot of {instrument.id} is not supported: it is priced in '
      f'{instrument.quote} and margined in {currency}'
    )
  if any(
    row['instId'] == instrument.id and row['mgnMode'] == 'isolated' and row['pos'] != 0
    for row in rows
  ):
    raise NotSupported(
      f'A margin snapshot of an isolated position is not supported: {instrument.id}'
    )
  balance = currency_row(account, currency)
  if balance is not None and balance['colRes'] == '2':
    raise NotSupported(f'OKX takes no more {currency} as the margin of new orders')
  check_copy_trading(balance)


def currency_row(account: AccountBalance, asset: str) -> CurrencyBalance | None:
  """The row of one currency, `None` when the account holds none."""
  for row in account['details']:
    if row['ccy'] == asset:
      return row


def balance(account: AccountBalance, asset: str) -> Balance:
  """One currency's cash. A loss on open positions lowers `free`, not `total`."""
  if (row := currency_row(account, asset)) is not None:
    equity = number(row['availEq'])
    free = row['availBal'] if equity is None else min(row['availBal'], equity)
    return Balance(total=row['cashBal'], free=max(free, ZERO))
  else:
    return Balance(total=ZERO, free=ZERO)


def settlement(instrument: Instrument) -> str:
  """The currency whose balance margins a contract in futures mode.

  Raises:
    NotSupported: The contract is an X-Perp, margined by a choice of assets.
  """
  if instrument.row['instType'] == 'FUTURES':
    raise NotSupported(
      f'The collateral of X-Perps is not supported ({instrument.id}): OKX does not '
      'document which balances margin them'
    )
  return instrument.row['settleCcy']


def collateral(account: AccountBalance, instrument: Instrument) -> PerpCollateral:
  """The cross pool of a swap's settlement currency, from OKX's own figures.

  `eq` also counts isolated positions and trading bots, which back nothing in the pool. OKX
  documents the margins and the leverage only for an account with a cross position, and
  leaves them empty otherwise: they are 0 then.

  Raises:
    NotSupported: The contract is an X-Perp.
    MissingData: OKX sends no value for the equity or what is free.
  """
  row = currency_row(account, settlement(instrument))

  def figure(field: Literal['eq', 'isoEq', 'stgyEq', 'availEq']) -> Decimal:
    """One figure of the row, zero without a row."""
    return ZERO if row is None else present(row[field], instrument.id, field)

  def used(field: Literal['imr', 'mmr', 'notionalLever']) -> Decimal:
    """One figure of the cross positions, zero without any."""
    return ZERO if row is None else number(row[field]) or ZERO

  return PerpCollateral(
    equity=figure('eq') - figure('isoEq') - figure('stgyEq'),
    free_collateral=max(figure('availEq'), ZERO),
    initial_margin=used('imr'),
    maintenance_margin=used('mmr'),
    leverage=used('notionalLever'),
    margin_mode='cross',
  )


def leverage(rows: Sequence[LeverageInfo], id: str) -> Decimal:
  """The one leverage of a contract in cross margin.

  Raises:
    ApiError: The two sides have different values.
    MissingData: OKX sends none.
  """
  values = {value for row in rows if (value := number(row['lever'])) is not None}
  if len(values) > 1:
    raise ApiError(
      f'OKX has several leverages for {id} in cross margin: '
      f'{", ".join(str(value) for value in sorted(values))}'
    )
  if not values:
    raise MissingData(f'OKX sends no leverage for {id}', market_id=id, field='lever')
  return values.pop()


def contracts(row: Position) -> Decimal:
  """A position's contracts, negative when short."""
  if row['posSide'] == 'net':
    return row['pos']
  else:
    return abs(row['pos']) if row['posSide'] == 'long' else -abs(row['pos'])


def entry_price(row: Position) -> Decimal:
  """A position's average entry price, which a daily settlement does not move.

  Raises:
    MissingData: OKX sends none.
  """
  price = number(row.get('nonSettleAvgPx', ''))
  return present(row['avgPx'], row['instId'], 'avgPx') if price is None else price


def position(rows: Sequence[Position], instrument: Instrument) -> PerpPosition:
  """A contract's position, cross and isolated, long and short, added up.

  Several rows have no liquidation price in common; their entry price is the average of
  the side that is left.

  Raises:
    MissingData: OKX sends no entry price.
  """
  held = [row for row in rows if row['instId'] == instrument.id and row['pos'] != 0]
  net = sum((contracts(row) for row in held), ZERO)
  if net == 0:
    return PerpPosition()
  side = [row for row in held if contracts(row) * net > 0]
  liquidation = number(held[0].get('liqPx', '')) if len(held) == 1 else None
  return PerpPosition(
    size=net * instrument.size,
    entry_price=sum((contracts(row) * entry_price(row) for row in side), ZERO)
    / sum((contracts(row) for row in side), ZERO)
    if len(side) > 1
    else entry_price(side[0]),
    liquidation_price=liquidation
    if liquidation is not None and liquidation > 0
    else None,
  )


def fees(answer: TradeFee, id: str) -> Fees:
  """The account's rates on one market. OKX's are negative when charged.

  Raises:
    MissingData: OKX does not send one maker and one taker rate.
  """
  if len(answer['feeGroup']) == 1:
    group = answer['feeGroup'][0]
    maker, taker = number(group['maker']), number(group['taker'])
    if maker is not None and taker is not None:
      return Fees.symmetric(maker=-maker, taker=-taker)
  raise MissingData(
    f'OKX does not send one fee rate for {id}', market_id=id, field='feeGroup'
  )
