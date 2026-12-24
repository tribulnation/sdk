"""Snapshots of an OKX account."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import asyncio

from typing_extensions import AsyncIterable, Collection, Iterable, Mapping, Sequence
from typed_okx import OKX
from typed_okx.account.positions import Position as Row
from typed_okx.core import Site
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.reporting import (
  HistoryRecord,
  Position,
  Report as SDKReport,
  Snapshot,
  SnapshotRecord,
  SubaccountSnapshot,
)

from .core import Mixin, number, present, wrap_exceptions
from .market.impl.account import contracts
from .market.impl.instruments import Instrument, contract


def total(amounts: Iterable[tuple[str, Decimal]]) -> dict[str, Decimal]:
  """The sum of each currency, without those that come to zero."""
  sums: dict[str, Decimal] = {}
  for currency, amount in amounts:
    sums[currency] = sums.get(currency, Decimal(0)) + amount
  return {currency: amount for currency, amount in sums.items() if amount}


def position(row: Row, linear: Mapping[str, Instrument]) -> Position:
  """An open position, in base units.

  Raises:
    NotImplementedError: Its margin or its size in base units is not known.
    MissingData: OKX sends no entry price.
  """
  id = row['instId']
  if row['mgnMode'] == 'isolated':
    raise NotImplementedError(
      f'OKX position in {id} has isolated margin, which may not be in the balances'
    )
  if id not in linear:
    raise NotImplementedError(
      f'OKX position in {id} is not of a linear contract that OKX still lists'
    )
  return Position(
    size=contracts(row) * linear[id].size, avg_price=present(row['avgPx'], id, 'avgPx')
  )


@dataclass(frozen=True, kw_only=True)
class Report(Mixin, SDKReport):
  """Snapshots of the key's own account."""

  site: Site = 'global'
  """Where the account was registered."""

  @classmethod
  @wrap_exceptions
  def new(
    cls,
    api_key: str | None = None,
    api_secret: str | None = None,
    passphrase: str | None = None,
    *,
    site: Site = 'global',
    demo: bool = False,
    validate: bool = True,
  ):
    """Create a report over a new client, which needs a key.

    Args:
      api_key: API key; read from `OKX_API_KEY` when omitted.
      api_secret: The key's secret; read from `OKX_API_SECRET` when omitted.
      passphrase: The key's passphrase; read from `OKX_PASSPHRASE` when omitted.
      site: Where the account was registered. A key only works on its own site.
      demo: Use demo trading, which needs its own key.
      validate: Validate responses.

    Raises:
      AuthError: A credential is missing.
    """
    client = OKX.new(
      api_key=api_key,
      api_secret=api_secret,
      passphrase=passphrase,
      site=site,
      demo=demo,
      validate=validate,
    )
    return cls(client=client, site=site, demo=demo)

  async def snapshot(self, assets: Collection[str] | None = None) -> SnapshotRecord:
    """The balances of the `trading`, `funding` and `earn` accounts, and the open positions
    by instrument ID.

    Balances leave out unrealized profit and loss. The long and the short side of one
    instrument are netted. `earn` is Simple Earn and on-chain earn, which OKX documents
    for live accounts of the global and EEA sites only; elsewhere it is absent. The
    Türkiye site documents no positions, so none are read there.

    Not included: OKX sub-accounts, trading bots, dual investment, loan collateral and
    staking redemptions in progress. A debt may be missing on an account that borrows. The
    accounts are read at the same time, not as one: a transfer between them meanwhile can
    be missed or counted twice.

    Args:
      assets: Ignored: OKX lists every balance.

    Raises:
      NotImplementedError: A position has isolated margin, or is not of a linear contract
        that OKX still lists. That includes every margin position on a pair, whose asset
        and debt are not in the balances in futures mode.
      MissingData: OKX sends no entry price for a position.
    """
    reads = [self.trading(), self.funding()]
    if self.site in ('global', 'eea') and not self.demo:
      reads.append(self.earn())
    snapshot = Snapshot(subaccounts=await asyncio.gather(*reads))
    return SnapshotRecord(
      snapshot=snapshot,
      provenance={
        'source': 'api',
        'service': self.venue_id,
        'id': snapshot.time.isoformat(),
      },
    )

  async def trading(self) -> SubaccountSnapshot:
    """The trading account: cash balances and positions."""
    account = self.client.account
    balance, positions = await asyncio.gather(
      self.only_row(account.balance), self.positions()
    )
    return SubaccountSnapshot(
      subaccount='trading',
      balances=total((row['ccy'], row['cashBal']) for row in balance['details']),
      positions=positions,
    )

  async def positions(self) -> dict[str, Position]:
    """The open positions, netted by instrument."""
    if self.site == 'tr':
      return {}
    rows = await self.call_okx(self.client.account.positions)
    rows = [row for row in rows if row['pos'] != 0]
    linear = await self.linear_contracts(rows)
    parts: dict[str, list[Position]] = {}
    for row in rows:
      parts.setdefault(row['instId'], []).append(position(row, linear))
    merged = {id: Position.merge(positions) for id, positions in parts.items()}
    return {id: position for id, position in merged.items() if position.size}

  async def linear_contracts(self, rows: Sequence[Row]) -> dict[str, Instrument]:
    """The linear contracts among the instruments of some positions."""
    ids = {row['instId'] for row in rows}
    public = self.client.public
    contracts: dict[str, Instrument] = {}
    for type in ('SWAP', 'FUTURES'):
      if any(row['instType'] == type for row in rows):
        for row in await self.call_okx(lambda type=type: public.instruments(type)):
          if row['instId'] in ids and row['ctType'] == 'linear':
            contracts[row['instId']] = contract(row)
    return contracts

  async def funding(self) -> SubaccountSnapshot:
    """The funding account, what is frozen included."""
    rows = await self.call_okx(self.client.funding.balances)
    return SubaccountSnapshot(
      subaccount='funding', balances=total((row['ccy'], row['bal']) for row in rows)
    )

  async def earn(self) -> SubaccountSnapshot:
    """What is in Simple Earn and on-chain earn, which is in neither other account.

    Raises:
      ApiError: OKX sends no amount.
    """
    finance = self.client.finance
    savings, orders = await asyncio.gather(
      self.call_okx(finance.simple_earn.balance),
      self.call_okx(finance.on_chain_earn.orders_active),
    )
    amounts = [
      (row['ccy'], row['amt']) for order in orders for row in order['investData']
    ]
    for row in savings:
      if (amount := number(row['amt'])) is None:
        raise ApiError(f'OKX sends no savings amount for {row["ccy"]}')
      amounts.append((row['ccy'], amount))
    return SubaccountSnapshot(subaccount='earn', balances=total(amounts))

  async def history(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> AsyncIterable[HistoryRecord]:
    """Not supported."""
    raise NotImplementedError('OKX report history is not supported')
    yield
