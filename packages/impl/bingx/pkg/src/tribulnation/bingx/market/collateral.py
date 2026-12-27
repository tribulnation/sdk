"""Positions and margin of USDT-M perpetuals, from the account's rows.

BingX margins each isolated position alone. Cross positions share the pool of their
settlement coin, whose balance also holds the money inside its isolated positions.
"""

from decimal import Decimal

from typing_extensions import Mapping, Sequence
from typed_bingx.swap.account.balance import SwapBalance
from typed_bingx.swap.account.positions import SwapPosition
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import PerpCollateral, PerpPosition

ZERO = Decimal(0)


def position_row(rows: Sequence[SwapPosition], symbol: str) -> SwapPosition | None:
  """The contract's one position, `None` when it is flat.

  Raises:
    NotImplementedError: It has several: a long and a short, or separate isolated ones.
  """
  own = [row for row in rows if row['symbol'] == symbol]
  if len(own) > 1:
    raise NotImplementedError(f'BingX has several positions open on {symbol}')
  return own[0] if own else None


def isolated_row(rows: Sequence[SwapPosition], symbol: str) -> SwapPosition | None:
  """The contract's isolated position, `None` when it is cross or flat.

  Raises:
    NotImplementedError: It has several.
  """
  if any(row['isolated'] for row in rows if row['symbol'] == symbol):
    return position_row(rows, symbol)
  else:
    return None


def parse_position(row: SwapPosition | None) -> PerpPosition:
  """A position, short when negative. BingX writes a liquidation price it does not name
  as 0."""
  if row is None:
    return PerpPosition()
  else:
    size = row['positionAmt']
    return PerpPosition(
      size=-size if row['positionSide'] == 'SHORT' else size,
      entry_price=row['avgPrice'],
      liquidation_price=row['liquidationPrice'] or None,
    )


def used_leverage(notional: Decimal, equity: Decimal) -> Decimal:
  """Notional over equity; zero without positive equity."""
  return notional / equity if equity > 0 else ZERO


def isolated_collateral(row: SwapPosition) -> PerpCollateral:
  """An isolated position's own bucket. `margin` already has its unrealized profit, and
  `riskRate` is its maintenance margin, closing fee included, over `margin`."""
  equity = row['margin']
  return PerpCollateral(
    equity=equity,
    free_collateral=min(max(equity - row['initialMargin'], ZERO), equity),
    initial_margin=row['initialMargin'],
    maintenance_margin=max(row['riskRate'] * equity, ZERO),
    leverage=used_leverage(row['positionValue'], equity),
    margin_mode='isolated',
  )


def pool_collateral(
  coin: str, balances: Mapping[str, SwapBalance], positions: Sequence[SwapPosition]
) -> PerpCollateral:
  """The pool of one coin, in single-asset mode, without the money its isolated positions
  hold.

  Every cross position of the coin reports the pool's one `riskRate`: the maintenance
  margin and closing fees of all of them over the pool's equity. With open orders BingX
  divides by less, so the maintenance margin here can be too high.

  Raises:
    MissingData: BingX sent no balance of the coin.
    NotImplementedError: The cross positions report different rates.
  """
  if coin not in balances:
    raise MissingData(f'BingX sent no {coin} balance', market_id=coin, field='balance')
  balance = balances[coin]
  own = [row for row in positions if row['currency'] == coin]
  cross = [row for row in own if not row['isolated']]
  rates = {row['riskRate'] for row in cross} or {ZERO}
  if len(rates) > 1:
    raise NotImplementedError(
      f'BingX reports different risk rates for the cross positions in {coin}'
    )
  held = sum(
    (row['margin'] - row['unrealizedProfit'] for row in own if row['isolated']), ZERO
  )
  profit = sum((row['unrealizedProfit'] for row in cross), ZERO)
  equity = balance['balance'] - held + profit
  return PerpCollateral(
    equity=equity,
    free_collateral=min(balance['availableMargin'], equity),
    initial_margin=max(balance['usedMargin'] - held, ZERO) + balance['frozenMargin'],
    maintenance_margin=max(rates.pop() * equity, ZERO),
    leverage=used_leverage(sum((row['positionValue'] for row in cross), ZERO), equity),
    margin_mode='cross',
  )


def in_use(
  coin: str, balances: Mapping[str, SwapBalance], positions: Sequence[SwapPosition]
) -> bool:
  """Whether the account has money or a position in the coin."""
  row = balances.get(coin)
  return any(position['currency'] == coin for position in positions) or (
    row is not None
    and any((row['balance'], row['equity'], row['usedMargin'], row['frozenMargin']))
  )
