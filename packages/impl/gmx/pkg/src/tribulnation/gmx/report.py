"""GMX account snapshots, from the wallet's address alone."""

import asyncio
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from typing_extensions import AsyncIterable, Collection
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.reporting import (
  HistoryRecord,
  Position,
  Report as SDKReport,
  Snapshot,
  SnapshotRecord,
  SubaccountSnapshot,
)

from .core import Shared
from .network import COLLATERAL_DECIMALS, VenueId, scaled
from .market.account import one_position, position_of
from .market.common import Public

WETH_DECIMALS = 18
WAITING = (0, 2, 4)
"""The order types a keeper executes at once: swaps, opens and closes."""
PAYING = (1, 3, 8)
"""The resting orders that hold what they will pay: limit swaps, limit and stop opens."""


@dataclass(frozen=True, kw_only=True)
class Report(Public, SDKReport):
  """Snapshots of one wallet: its USDC and WETH, also in positions and orders, and its
  positions."""

  @classmethod
  def new(
    cls,
    *,
    venue: VenueId = 'gmx',
    address: str | None = None,
    private_key: str | None = None,
    rpc_url: str | None = None,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a report. The reads are public: a key only stands for its address.

    Args:
      venue: `gmx` for Arbitrum, `gmx_testnet` for its testnet.
      address: The wallet's address; not needed with its key.
      private_key: The wallet's own key.
      rpc_url: URL of a node of the chain; its public one by default.
      validate: Validate responses.
      account_id: Root SDK account key; defaults to the venue ID.

    Raises:
      ValueError: `address` is not that of `private_key`.
    """
    return cls(
      shared=Shared.new(
        venue=venue,
        address=address,
        private_key=private_key,
        rpc_url=rpc_url,
        validate=validate,
        account_id=account_id,
      )
    )

  async def snapshot(self, assets: Collection[str] | None = None) -> SnapshotRecord:
    """USDC and WETH in the wallet, as collateral of positions and in resting orders, and
    the positions by market ID.

    Not included: what positions have not realized yet (P&L, price impact, funding,
    borrowing), funding to claim, and the wallet's ETH and other tokens.

    Args:
      assets: Ignored: there are only these two.

    Raises:
      ApiError: A market order is pending: its USDC is in neither place.
      NotImplementedError: A position is on a market that is not served or has another
        collateral than USDC, a market has a long and a short, or a resting order holds
        another token.
    """
    shared, network = self.shared, self.shared.network
    names = {
      network.collateral_address: (network.collateral, COLLATERAL_DECIMALS),
      network.weth: ('WETH', WETH_DECIMALS),
    }
    # Orders last: one that is made meanwhile shows, and one that ends changes the rest.
    before = await shared.orders()
    wallet, rows, listings = await asyncio.gather(
      shared.balances(ttl=None), shared.positions(ttl=None), shared.markets()
    )
    orders = await shared.orders()
    keys = {row['orderKey'] for row in orders}
    if keys != {row['orderKey'] for row in before}:
      raise ApiError('A GMX order changed during the snapshot: take it again')
    amounts = defaultdict[str, int](int, {token: wallet[token] for token in names})
    for order in (row['order'] for row in orders):
      kind, token = (
        order['numbers']['orderType'],
        order['addresses']['initialCollateralToken'],
      )
      if kind in WAITING:
        raise ApiError(
          'A GMX market order is pending: its USDC is in no wallet or position'
        )
      elif kind in PAYING:
        if token not in names:
          raise NotImplementedError(f'A GMX order holds another token: {token}')
        amounts[token] += order['numbers']['initialCollateralDeltaAmount']
    positions: dict[str, Position] = {}
    for row in rows:
      listing = listings.get(row['addresses']['market'])
      if listing is None:
        raise NotImplementedError(
          f'A GMX position is on a market that is not served: {row["addresses"]}'
        )
      one_position(shared, listing, rows)
      amounts[row['addresses']['collateralToken']] += row['numbers']['collateralAmount']
      held = position_of(listing, row)
      positions[shared.market_id(listing.address)] = Position(
        size=held.size, avg_price=held.entry_price or Decimal(0)
      )
    balances = {
      names[token][0]: scaled(amount, names[token][1])
      for token, amount in amounts.items()
      if amount
    }
    snapshot = Snapshot(
      subaccounts=[SubaccountSnapshot(balances=balances, positions=positions)]
    )
    return SnapshotRecord(
      snapshot=snapshot,
      provenance={
        'source': 'api',
        'service': self.venue_id,
        'id': snapshot.time.isoformat(),
      },
    )

  async def history(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> AsyncIterable[HistoryRecord]:
    """Unsupported: the Report history surface is being retired."""
    raise NotImplementedError('GMX report history is not supported')
    yield
