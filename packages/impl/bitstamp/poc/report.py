# %% [markdown]
# # bitstamp `report` PoC
#
# Maps `typed_bitstamp` onto the SDK `report` surface: the balances and positions of the account that the key belongs to, and its history. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# **Nothing here has run.** Every cell needs a signed client, so each mapping follows Bitstamp's documentation and waits for a live reply. Coverage says what each one has to settle.

# %%
# not executed: no signed call allowed yet
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from dotenv import load_dotenv
from typed_bitstamp import Bitstamp
from typed_bitstamp.schemas import DerivativesTrade, PositionSettlement, UserTransaction
from typed_core import PaginatedResponse
from typing_extensions import (
  Any,
  AsyncIterator,
  Callable,
  Hashable,
  Mapping,
  Sequence,
  TypeVar,
)

from tribulnation.sdk.reporting import (
  Bonus,
  Conversion,
  ConversionLeg,
  CryptoDeposit,
  CryptoWithdrawal,
  FeeLeg,
  FiatDeposit,
  FiatWithdrawal,
  Funding,
  FutureTrade,
  HistoryRecord,
  Observation,
  Position,
  RealizedPnl,
  Snapshot,
  SnapshotRecord,
  SubaccountSnapshot,
  TradeLeg,
  Transfer,
  UnknownObservation,
  Yield,
)

T = TypeVar('T')

load_dotenv()

client = Bitstamp.new()

end = datetime.now(timezone.utc)
start = end - timedelta(days=7)

# %% [markdown]
# ## Surface
#
# The endpoints the mapping below uses.

# %%
# not executed: no signed call allowed yet
from sdk_dev.surface import surface

print(
  surface(
    'typed_bitstamp',
    'Bitstamp',
    grep=r'^market\.(markets|currencies)$|^account\.(balances\.account_balances|transactions\.user_transactions_paged)$|^derivatives\.(open_positions|market_trade_history|position_history_paged|position_settlement_transactions_paged)$|^earn\.subscriptions$',
  )
)

# %% [markdown]
# ## `snapshot`
#
# `account.balances.account_balances` (`total`: available plus reserved) and `derivatives.open_positions`, in one compartment, since spot and perpetuals share the account.
#
# - Raises on an isolated position: whether its collateral is still in `total` is not documented.
# - Raises on funds in Earn (`earn.subscriptions`), for the same reason.
# - `entry_price` and `total` are Bitstamp's own figures. A regular settlement may move profit into the balance without changing the entry price, so equity should not be computed from the two.
#
# To confirm: the case of the codes, what `earn.subscriptions` answers without Earn and, with an open position, the unit and sign of `size`.


# %%
# not executed: no signed call allowed yet
async def snapshot() -> SnapshotRecord:
  """The account's balances and positions."""
  if any(row['amount'] for row in await client.earn.subscriptions()):
    raise NotImplementedError('Bitstamp Earn holdings are not supported')
  balances = {
    row['currency'].upper(): row['total']
    for row in await client.account.balances.account_balances()
    if row['total']
  }
  positions: dict[str, Position] = {}
  for row in await client.derivatives.open_positions():
    if row['margin_mode'] == 'ISOLATED':
      raise NotImplementedError('Isolated Bitstamp positions are not supported')
    if row['size'] < 0:
      raise ValueError(f'Negative Bitstamp position size in {row["market"]}')
    positions[row['market']] = Position(
      size=row['size'] if row['side'] == 'LONG' else -row['size'],
      avg_price=row['entry_price'],
    )
  result = Snapshot(
    subaccounts=[SubaccountSnapshot(balances=balances, positions=positions)]
  )
  return SnapshotRecord(
    snapshot=result,
    provenance={
      'source': 'api',
      'service': 'bitstamp',
      'id': result.time.isoformat(),
    },
  )


await snapshot()

# %% [markdown]
# ## `history`: reading a ledger row
#
# `account.transactions.user_transactions_paged` is the only source that moves balances. Its amounts are fields named after currencies (`btc`, `usd`), already signed, and a trade's price is one named after the market (`btc_usd`). A field that is neither raises: skipping it could lose money, and taking it for a currency could invent some.
#
# Known codes are those of `market.currencies` and `market.markets`, and nine that Bitstamp only names in its withdrawal types (`wallet.withdrawals.withdrawal_requests`) and no longer lists.


# %%
# not executed: no signed call allowed yet
listed = {row['name']: row for row in await client.market.markets()}
asset_types = {row['currency']: row['type'] for row in await client.market.currencies()}

CODES = {
  *asset_types,
  *(row['base_currency'] for row in listed.values()),
  *(row['counter_currency'] for row in listed.values()),
  *('ALPHA', 'CEL', 'DYDX', 'EURT', 'FTT', 'OMG', 'PAX', 'SLP', 'SXP'),
}


def read_amounts(row: UserTransaction) -> tuple[dict[str, Decimal], str | None]:
  """The amounts a row moved, by asset, and the pair its price is named after."""
  amounts: dict[str, Decimal] = {}
  pair: str | None = None
  for name, value in row.items():
    if name not in UserTransaction.__annotations__:
      codes = name.upper().split('_')
      if len(codes) > 2 or not CODES.issuperset(codes):
        raise ValueError(f'Unknown field {name!r} in Bitstamp transaction {row["id"]}')
      if len(codes) == 2:
        pair = '/'.join(codes)
      elif amount := Decimal(str(value)):
        amounts[codes[0]] = amount
  return amounts, pair


async def newest_first(
  pages: PaginatedResponse[T, int],
  *,
  key: Callable[[T], Hashable],
  time: Callable[[T], datetime],
  start: datetime | None = None,
) -> list[T]:
  """The rows of a newest-first walk by offset, back to `start` or to the first one.

  New rows shift the walk, so repeated ones are dropped. Bitstamp's offset ends at
  200,000: reaching it raises, since the rest would be missing.
  """
  rows: dict[Hashable, T] = {}
  read = 0
  async for page in pages:
    rows.update((key(row), row) for row in page)
    read += len(page)
    if start is not None and time(page[-1]) < start:
      break
    if read > 200_000:
      raise ValueError('Bitstamp serves no rows past offset 200,000')
  return [row for row in rows.values() if start is None or start <= time(row)]


ledger = await newest_first(
  client.account.transactions.user_transactions_paged(limit=1000),
  key=lambda row: row['id'],
  time=lambda row: row['datetime'],
  start=start,
)
[(row['type'], *read_amounts(row)) for row in ledger]

# %% [markdown]
# ## `history`: ledger types
#
# | type | observation |
# |---|---|
# | `0`, `1` | deposit or withdrawal, fiat or crypto by the currency's type |
# | `2` | spot: one `TradeLeg` per currency, which keeps both exact amounts |
# | `14`, `35` | `Transfer`; the other account is not named |
# | `27` | `Yield` |
# | `32` | `Bonus` |
# | `36`, `53`, `55` | `Conversion`, when several currencies move |
# | `58` | see the next cell |
# | any other | one `UnknownObservation` per currency, never dropped |
#
# A sign that contradicts the type is unknown too. A fee raises: no field names its currency, or says whether the amounts already include it. The network and hash of deposits and withdrawals are left out until it is confirmed that their own lists use the same IDs.


# %%
# not executed: no signed call allowed yet
def unknown(row: UserTransaction, amounts: Mapping[str, Decimal]) -> list[Observation]:
  """The signed amounts of a row, unclassified."""
  return [
    UnknownObservation(
      id=f'{row["id"]}:{asset}', time=row['datetime'], asset=asset, amount=amount
    )
    for asset, amount in amounts.items()
  ]


def single(row: UserTransaction, asset: str, amount: Decimal) -> list[Observation]:
  """A row that moved one currency."""
  common: dict[str, Any] = {
    'id': f'{row["id"]}:{asset}',
    'time': row['datetime'],
    'asset': asset,
    'amount': amount,
  }
  match row['type'], asset_types.get(asset):
    case '0', 'fiat' if amount > 0:
      return [FiatDeposit(**common)]
    case '0', 'crypto' if amount > 0:
      return [CryptoDeposit(**common)]
    case '1', 'fiat' if amount < 0:
      return [FiatWithdrawal(**common)]
    case '1', 'crypto' if amount < 0:
      return [CryptoWithdrawal(**common)]
    case '14' | '35', _:
      return [Transfer(**common)]
    case '27', _:
      return [Yield(**common)]
    case '32', _:
      return [Bonus(**common, category='referral')]
    case _:
      return unknown(row, {asset: amount})


def spot_trade(
  row: UserTransaction, amounts: Mapping[str, Decimal], pair: str
) -> list[Observation]:
  """Both legs of a spot fill."""
  if row.get('self_trade'):
    raise NotImplementedError(f'Bitstamp fill {row["id"]} against oneself')
  if len(amounts) != 2 or min(amounts.values()) > 0 or max(amounts.values()) < 0:
    raise ValueError(f'Bitstamp trade {row["id"]} does not exchange two currencies')
  order_id = row.get('order_id')
  return [
    TradeLeg(
      id=f'{row["id"]}:{asset}',
      time=row['datetime'],
      asset=asset,
      amount=amount,
      pair=pair,
      order_id=str(order_id) if order_id else None,
      trade_id=str(row['id']),
      event_type='spot_trade',
    )
    for asset, amount in amounts.items()
  ]


def observations(row: UserTransaction) -> list[Observation]:
  """What a ledger row means, settlements and perpetual fills aside."""
  amounts, pair = read_amounts(row)
  if row['fee']:
    raise NotImplementedError(f'Currency of the fee of transaction {row["id"]}')
  if row['type'] == '2':
    if pair is None:
      raise ValueError(f'Bitstamp trade {row["id"]} without a price')
    return spot_trade(row, amounts, pair)
  elif row['type'] in ('36', '53', '55') and len(amounts) > 1:
    legs = [ConversionLeg(asset=a, amount=n) for a, n in amounts.items()]
    return [Conversion(id=str(row['id']), time=row['datetime'], legs=legs)]
  elif len(amounts) == 1:
    return [o for a, n in amounts.items() for o in single(row, a, n)]
  else:
    return unknown(row, amounts)


# %% [markdown]
# ## `history`: settlements
#
# A ledger row of type `58` is split into profit, funding and fees with `derivatives.position_settlement_transactions_paged`, when its `transaction_id` is the ledger's `id`, the currency is the same, and every sum agrees. Otherwise the row stays unknown, with its right amount. Its settlements are never reported by themselves, which would count the money twice.
#
# To confirm, with a position held through a settlement: that the IDs are the same, the sign of each part, and that the parts add up.


# %%
# not executed: no signed call allowed yet
def adds_up(row: PositionSettlement) -> bool:
  """Whether the parts of a settlement explain its total, with fees as a cost."""
  fees = row['pnl_component_fees']
  parts = (
    row['pnl_component_price']
    + row['pnl_component_funding']
    + row['pnl_component_socialized_loss']
    + fees
  )
  charged = row['fees_component_trading'] + row['fees_component_liquidation']
  return parts == row['pnl_settled'] and fees <= 0 and abs(charged) == -fees


def split(row: PositionSettlement, time: datetime) -> list[Observation]:
  """The parts of one position's settlement, zeros left out."""
  id = f'settlement:{row["transaction_id"]}:{row["position_id"]}'
  asset = row['pnl_currency'].upper()
  position: dict[str, Any] = {
    'time': time,
    'asset': asset,
    'instrument': row['market'],
    'position_id': row['position_id'],
  }
  parts: list[Observation] = []
  if amount := row['pnl_component_price']:
    parts.append(RealizedPnl(id=f'{id}:price', amount=amount, **position))
  if amount := row['pnl_component_funding']:
    parts.append(Funding(id=f'{id}:funding', amount=amount, **position))
  if amount := row['pnl_component_socialized_loss']:
    parts.append(RealizedPnl(id=f'{id}:socialized_loss', amount=amount, **position))
  for name, fee in (
    ('trading_fee', row['fees_component_trading']),
    ('liquidation_fee', row['fees_component_liquidation']),
  ):
    if fee:
      parts.append(
        FeeLeg(
          id=f'{id}:{name}',
          time=time,
          asset=asset,
          amount=fee,
          event_type='realized_pnl',
          event_id=f'{id}:price' if row['pnl_component_price'] else None,
        )
      )
  return parts


def settlement(
  row: UserTransaction, settled: Sequence[PositionSettlement]
) -> list[Observation]:
  """A ledger settlement in parts, or unknown when they do not explain it."""
  if row['fee']:
    raise NotImplementedError(f'Fee on Bitstamp settlement {row["id"]}')
  amounts, _ = read_amounts(row)
  totals: dict[str, Decimal] = defaultdict(Decimal)
  for part in settled:
    totals[part['pnl_currency'].upper()] += part['pnl_settled']
  moved = {asset: total for asset, total in totals.items() if total}
  if settled and moved == amounts and all(adds_up(part) for part in settled):
    return [o for part in settled for o in split(part, row['datetime'])]
  else:
    return unknown(row, amounts)


# %% [markdown]
# ## `history`: perpetual fills
#
# `derivatives.market_trade_history`, for every market of a past or open position or of a settlement: without a market or an order, `derivatives.trade_history` documents an error. A market that Bitstamp no longer lists raises, because its symbol is unknown.
#
# - `fee` stays empty and the figures go in the details: the settlement already charges the same fee.
# - A fill against oneself (`SELF`) raises: it does not say which order bought.
#
# To confirm: whether these fills also appear in the ledger, and whether the fee leaves the balance at the fill or at the settlement.


# %%
# not executed: no signed call allowed yet
async def perp_fills(
  market_id: str, start: datetime, end: datetime
) -> list[DerivativesTrade]:
  """The fills of one perpetual, oldest first."""
  symbol = listed[market_id]['market_symbol']
  rows: dict[str, DerivativesTrade] = {}
  page = await client.derivatives.market_trade_history(
    market_symbol=symbol, since_timestamp=start, sort='asc', limit=1000
  )
  while new := {row['trade_id']: row for row in page if row['trade_id'] not in rows}:
    rows.update(new)
    page = await client.derivatives.market_trade_history(
      market_symbol=symbol, after_id=page[-1]['trade_id'], sort='asc', limit=1000
    )
  return [row for row in rows.values() if start <= row['datetime'] <= end]


def future_trade(row: DerivativesTrade, settle: str | None) -> FutureTrade:
  """One perpetual fill."""
  if row['side'] == 'SELF':
    raise NotImplementedError(f'Bitstamp self trade {row["trade_id"]}')
  market = listed[row['market']]
  return FutureTrade(
    id=row['trade_id'],
    time=row['datetime'],
    instrument=row['market'],
    base=market['base_currency'],
    quote=market['counter_currency'],
    settle=settle,
    position_id=row.get('position_id'),
    size=row['amount'] if row['side'] == 'BUY' else -row['amount'],
    price=row['price'],
    order_id=row['order_id'],
  )


# %% [markdown]
# ## `history`
#
# Settlements and positions are read to the end, since their times may differ from the ledger's. A ledger trade that belongs to a perpetual order, or whose price is not that of a listed spot market, is a perpetual fill: it adds nothing, and raises if it moved money.


# %%
# not executed: no signed call allowed yet
def record(id: str, details: object, observed: Sequence[Observation]) -> HistoryRecord:
  """One source row and what it means."""
  return HistoryRecord(
    observations=observed,
    provenance={
      'source': 'api',
      'service': 'bitstamp',
      'id': id,
      'details': details,
    },
  )


async def history(start: datetime, end: datetime) -> AsyncIterator[HistoryRecord]:
  """Perpetual fills, then the ledger, with both bounds inclusive."""
  settled: dict[str, list[PositionSettlement]] = defaultdict(list)
  settle: dict[str, str] = {}
  markets: set[str] = set()
  for row in await newest_first(
    client.derivatives.position_settlement_transactions_paged(limit=1000),
    key=lambda row: (row['transaction_id'], row['position_id']),
    time=lambda row: row['settlement_time'],
  ):
    settled[row['transaction_id']].append(row)
    settle[row['position_id']] = row['pnl_currency'].upper()
    markets.add(row['market'])
  for row in await newest_first(
    client.derivatives.position_history_paged(limit=1000),
    key=lambda row: row['id'],
    time=lambda row: row['time_closed'],
  ):
    settle[row['id']] = row['pnl_currency'].upper()
    markets.add(row['market'])
  for row in await client.derivatives.open_positions():
    settle[row['id']] = row['settlement_currency'].upper()
    markets.add(row['market'])

  perp_orders: set[str] = set()
  for market_id in sorted(markets):
    for row in await perp_fills(market_id, start, end):
      perp_orders.add(row['order_id'])
      trade = future_trade(row, settle.get(row.get('position_id', '')))
      yield record(f'fill:{row["trade_id"]}', row, [trade])

  spot = {name for name, row in listed.items() if row['market_type'] == 'SPOT'}
  for row in await newest_first(
    client.account.transactions.user_transactions_paged(limit=1000),
    key=lambda row: row['id'],
    time=lambda row: row['datetime'],
    start=start,
  ):
    if row['datetime'] <= end:
      amounts, pair = read_amounts(row)
      observed: Sequence[Observation] = []
      if row['type'] == '58':
        observed = settlement(row, settled.get(str(row['id']), []))
      elif row['type'] != '2' or (
        pair in spot and str(row.get('order_id')) not in perp_orders
      ):
        observed = observations(row)
      elif amounts or row['fee']:
        raise NotImplementedError(f'Perpetual fill {row["id"]} moved a balance')
      yield record(f'transaction:{row["id"]}', row, observed)


[row async for row in history(start, end)]

# %% [markdown]
# ## Coverage
#
# Status is one of `verified` (executed live, real data), `empty` (executed live, nothing to show on this account), `blocked` (a typed-client issue in `typed-client-issues.md`), `not supported` (the venue has no such data) or `not attempted`.
#
# | method | status | note |
# |---|---|---|
# | `snapshot` | not attempted | no signed call yet; case of the codes, Earn in `total`, and `size` of an open position |
# | `history` | not attempted | no signed call yet; currency of the fee, perpetual fills in the ledger, and the IDs, signs and sums of settlements |

# %% [markdown]
# ## Catalogue
#
# Every ID the snapshot returned, minus what the catalogue translates for this platform. Anything listed is a catalogue addition to make, not something to rename here: the SDK emits venue-native IDs and the catalogue maps them.

# %%
# not executed: no signed call allowed yet
from sdk_dev.catalogue import Ids, gap, load_catalogue

current = (await snapshot()).snapshot
ids = Ids(assets=set(current.balances), positions=set(current.positions))
gap('bitstamp', ids, load_catalogue())
