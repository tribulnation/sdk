"""gTrade account snapshots, from the trader's address alone."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import asyncio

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

from .core import COLLATERAL, COLLATERAL_INDEX, Shared
from .market.common import Public, market_id, signed

USDC_SCALE = Decimal(10) ** 6
"""Units per USDC in balances, collateral and realized amounts."""
SIZE_SCALE = Decimal(10) ** 18
"""Units per base unit in a trade's size."""
PRICE_SCALE = Decimal(10) ** 10
"""Units per USD in a trade's open price."""


@dataclass(frozen=True, kw_only=True)
class Report(Public, SDKReport):
  """Snapshots of one trader: USDC in the wallet and in trades, and the positions."""

  @classmethod
  def new(
    cls,
    *,
    address: str,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a report; the reads are public, so it takes no key.

    Args:
      address: The trader's address.
      validate: Validate responses.
      account_id: Root SDK account key; defaults to the venue ID.
    """
    return cls(
      shared=Shared.new(address=address, validate=validate, account_id=account_id)
    )

  async def snapshot(self, assets: Collection[str] | None = None) -> SnapshotRecord:
    """USDC in the wallet, in open trades (collateral and realized P&L, less realized
    fees) and in resting orders, and the open positions by market ID.

    Not included: what open trades have not realized yet (P&L, funding, borrowing),
    and the wallet's other tokens. Long and short trades on one market are netted.

    Args:
      assets: Ignored: the account holds USDC only.

    Raises:
      ApiError: A market order is pending, being filled or timed out and not reclaimed:
        its USDC is in neither place.
      NotImplementedError: A trade has another collateral, a market not quoted in USD,
        or no size, as the venue's oldest ones.
    """
    address = self.shared.require_address()
    backend = self.shared.client.backend
    user, rows, markets = await asyncio.gather(
      self.shared.call(lambda: backend.trading_variables.user(address)),
      self.shared.call(lambda: backend.trades.by_trader(address)),
      self.shared.markets(),
    )
    if user['pendingMarketOrders']:
      raise ApiError(
        'A gTrade market order is pending: its USDC is in no trade or wallet'
      )
    symbols = {row['pairIndex']: symbol for symbol, row in markets.items()}
    usdc = user['collaterals'][COLLATERAL_INDEX - 1]['balance']
    positions: dict[str, list[Position]] = {}
    for row in rows:
      trade, realized = row['trade'], row['tradeFeesData']
      if trade['collateralIndex'] != COLLATERAL_INDEX:
        raise NotImplementedError('A gTrade trade is not margined in USDC')
      usdc += trade['collateralAmount']
      if trade['tradeType'] == '0':
        usdc += realized['realizedPnlCollateral']
        usdc -= realized['realizedTradingFeesCollateral']
        symbol = symbols.get(trade['pairIndex'])
        if symbol is None:
          raise NotImplementedError('A gTrade trade is on a market not quoted in USD')
        if not trade['positionSizeToken']:
          raise NotImplementedError(f'A gTrade trade on {symbol} has no size')
        size = trade['positionSizeToken'] / SIZE_SCALE
        positions.setdefault(market_id(symbol), []).append(
          Position(
            size=signed('long' if trade['long'] else 'short', size),
            avg_price=trade['openPrice'] / PRICE_SCALE,
          )
        )
    snapshot = Snapshot(
      subaccounts=[
        SubaccountSnapshot(
          balances={COLLATERAL: usdc / USDC_SCALE} if usdc else {},
          positions={
            id: merged
            for id, trades in positions.items()
            if (merged := Position.merge(trades)).size
          },
        )
      ]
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
    raise NotImplementedError('gTrade report history is not supported')
    yield
