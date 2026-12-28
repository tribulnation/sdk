"""The rules of Gate's pairs and contracts."""

from decimal import Decimal

from typed_gate.futures.schemas import Contract
from typed_gate.spot.schemas import CurrencyPair
from tribulnation.sdk.market import Rules, SpotRules


def spot_rules(row: CurrencyPair) -> SpotRules:
  """A pair's rules. Fees are paid in the asset that each fill delivers."""
  return SpotRules(
    base=row['base'],
    quote=row['quote'],
    fee_asset=None,
    tick_size=Decimal(1).scaleb(-row['precision']),
    step_size=Decimal(1).scaleb(-row['amount_precision']),
    fixed_min_qty=row['min_base_amount'],
    min_value=row['min_quote_amount'],
    max_qty=row.get('max_base_amount'),
    api=row['trade_status'] == 'tradable',
    details=row,
  )


def contract_size(row: Contract) -> Decimal:
  """Base units per contract.

  Raises:
    ValueError: Gate gives none, so its sizes are not an amount of the base asset.
  """
  if (size := row['quanto_multiplier']) <= 0:
    raise ValueError(f'Gate contract {row["name"]} has no size in the base asset')
  return size


def perp_rules(row: Contract) -> Rules:
  """A contract's rules, in base units.

  The fee rates in Gate's row, a rebate for every maker, are left out: Gate does not say
  which accounts have them.

  Raises:
    ValueError: Its sizes are not an amount of the base asset.
  """
  size, deviation = contract_size(row), row['order_price_deviate']
  step = row['order_size_min'] if row['enable_decimal'] else Decimal(1)
  return Rules(
    fee_asset='USDT',
    tick_size=row['order_price_round'],
    step_size=step * size,
    fixed_min_qty=row['order_size_min'] * size,
    max_qty=row['order_size_max'] * size,
    rel_min_price=1 - deviation,
    rel_max_price=1 + deviation,
    api=row['status'] == 'trading' and not row['in_delisting'],
    details=row,
  )
