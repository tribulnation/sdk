"""Positions, the account's one cross-margin pool, leverage, position limits and fees,
all read from the one answer that describes the account."""

from decimal import Decimal

from typed_edgex.account.asset import AccountAsset, PositionAsset
from typed_edgex.meta.metadata import Contract
from typed_edgex.schemas import Position, TradeSetting
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import (
  Fees,
  PerpCollateral,
  PerpPosition,
  RemainingPositionLimit,
)

from ..core import COLLATERAL_ID


def held(
  asset: AccountAsset, contract: Contract
) -> tuple[Position, PositionAsset] | None:
  """The contract's open position and its value row; `None` when flat.

  Raises:
    MissingData: edgeX sent a position without its value row.
  """
  id, name = contract['contractId'], contract['contractName']
  for position in asset['positionList']:
    if position['contractId'] == id and position['openSize']:
      for value in asset['positionAssetList']:
        if value['contractId'] == id:
          return position, value
      raise MissingData(
        f'edgeX sent no value for the {name} position',
        market_id=name,
        field='positionAssetList',
      )


def isolated(asset: AccountAsset, contract_id: str) -> bool:
  """Whether the account margins the contract apart from its cross pool; one edgeX lists
  no margin mode for is cross.

  Raises:
    MissingData: edgeX sent no margin modes at all.
  """
  modes = asset['account'].get('contractIdToMarginMode')
  if modes is None:
    raise MissingData(
      'edgeX sent no margin modes', market_id='perp', field='contractIdToMarginMode'
    )
  return modes.get(contract_id) == '1'


def perp_position(asset: AccountAsset, contract: Contract) -> PerpPosition:
  """The position, negative when short; a liquidation price of 0 is edgeX's "none"."""
  if (found := held(asset, contract)) is None:
    return PerpPosition()
  else:
    position, value = found
    price = value['liquidatePrice']
    return PerpPosition(
      size=position['openSize'],
      entry_price=value['avgEntryPrice'],
      liquidation_price=price if price > 0 else None,
    )


def perp_collateral(asset: AccountAsset, contract: Contract | None) -> PerpCollateral:
  """The account's cross pool, backing `contract`, or every one.

  Raises:
    NotImplementedError: The contract, or any open position, is isolated: edgeX does
      not say what backs it, nor whether the pool's totals include it.
    MissingData: edgeX sent no margin modes, or no USDC row.
  """
  ids = [p['contractId'] for p in asset['positionList'] if p['openSize']]
  if contract is not None:
    ids.append(contract['contractId'])
  if any(isolated(asset, id) for id in ids):
    raise NotImplementedError('edgeX collateral is not supported with isolated margin')
  for row in asset['collateralAssetModelList']:
    if row['coinId'] == COLLATERAL_ID:
      equity = row['totalEquity']
      return PerpCollateral(
        equity=equity,
        free_collateral=row['availableAmount'],
        initial_margin=row['initialMarginRequirement'],
        maintenance_margin=row['riskValue'],
        leverage=row['totalPositionValueAbs'] / equity if equity > 0 else Decimal(0),
        margin_mode='cross',
      )
  raise MissingData(
    'edgeX sent no USDC collateral',
    market_id='perp' if contract is None else contract['contractName'],
    field='collateralAssetModelList',
  )


def trade_settings(asset: AccountAsset, contract: Contract) -> list[TradeSetting]:
  """The account's settings for the contract, its own before the account's default."""
  account = asset['account']
  own = account['contractIdToTradeSetting'].get(contract['contractId'])
  default = account['defaultTradeSetting']
  return [default] if own is None else [own, default]


def leverage(asset: AccountAsset, contract: Contract) -> Decimal:
  """The leverage set for the contract, else for the account, else the contract's
  default, within the contract's and the account's maximums.

  Raises:
    MissingData: edgeX flags a leverage as set but sends none.
  """
  value = contract['defaultLeverage']
  for setting in trade_settings(asset, contract):
    if setting['isSetMaxLeverage']:
      if not setting['maxLeverage']:
        raise MissingData(
          'edgeX sent no value for the leverage set',
          market_id=contract['contractName'],
          field='maxLeverage',
        )
      value = setting['maxLeverage']
      break
  value = min(value, contract['riskTierList'][0]['maxLeverage'])
  limit = asset['account']['maxLeverageLimit']
  return min(value, limit) if limit else value


def remaining_position_limit(
  asset: AccountAsset, contract: Contract, *, mark: Decimal
) -> RemainingPositionLimit:
  """The room left under the largest position value the risk tiers allow at the
  account's leverage, and under the contract's maximum size at `mark`."""
  current = leverage(asset, contract)
  tier = max(
    t['positionValueUpperBound']
    for t in contract['riskTierList']
    if t['maxLeverage'] >= current
  )
  if (found := held(asset, contract)) is None:
    value = Decimal(0)
  else:
    position, row = found
    value = row['positionValue'].copy_sign(position['openSize'])
  return RemainingPositionLimit.capped(
    max_notional=min(tier, contract['maxPositionSize'] * mark), position=value
  )


def fees(asset: AccountAsset, contract: Contract) -> Fees:
  """The rates set for the contract, else for the account, else the contract's standard
  ones.

  Raises:
    NotImplementedError: A discount is set: edgeX does not say how it applies.
    MissingData: edgeX flags rates as set but sends none.
  """
  settings = trade_settings(asset, contract)
  if any(setting['isSetFeeDiscount'] for setting in settings):
    raise NotImplementedError('edgeX fee discounts are not supported')
  for setting in settings:
    if setting['isSetFeeRate']:
      maker, taker = setting['makerFeeRate'], setting['takerFeeRate']
      if maker == '' or taker == '':
        raise MissingData(
          'edgeX sent no fee rates for the account',
          market_id=contract['contractName'],
          field='takerFeeRate',
        )
      return Fees.symmetric(maker=maker, taker=taker)
  return Fees.symmetric(
    maker=contract['defaultMakerFeeRate'], taker=contract['defaultTakerFeeRate']
  )
