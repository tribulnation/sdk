"""Shared base object, order settings and the market-id form."""

from dataclasses import dataclass
from decimal import Decimal

from typing_extensions import AsyncContextManager, Iterable, Literal, TypedDict
from typed_gtrade.backend.streams.new_trade_history import BackendTradeHistoryFrame
from typed_gtrade.backend_global.schemas import PersonalTrade
from typed_gtrade.backend_global.trading_history.trades import TradingHistoryTrade
from typed_gtrade.trading.schemas import Market
from tribulnation.sdk import SDK

from ..core import COLLATERAL_INDEX, EXCHANGE_ID, Shared, VenueId


class Settings(TypedDict, total=False):
  """gTrade order settings, under `settings['gtrade']`."""

  reduce_only: bool
  """Only close: refuse the order when there is no opposite position."""


@dataclass(frozen=True, kw_only=True)
class Public(SDK):
  """Share one resource owner across venue, exchange and market objects."""

  shared: Shared

  @property
  def venue_id(self) -> VenueId:
    """The venue ID, `'gtrade'`."""
    return self.shared.venue_id

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.shared.venue_id

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Enter the shared owner through the SDK lifecycle."""
    yield self.shared


def market_id(symbol: str) -> str:
  """The market ID of a venue symbol: `arbitrum-usdc:BTC/USD` for `BTC/USD`."""
  return f'{EXCHANGE_ID}:{symbol}'


def symbol_of(market_id: str) -> str:
  """The venue symbol of a market ID.

  Raises:
    ValueError: The ID does not start with `arbitrum-usdc:`.
  """
  exchange, _, symbol = market_id.partition(':')
  if exchange != EXCHANGE_ID:
    raise ValueError(
      f'gTrade market ids look like {EXCHANGE_ID}:BTC/USD: {market_id!r}'
    )
  return symbol


def listed(row: Market) -> bool:
  """Whether the market takes new positions: the venue delists one, or disables it for
  a while, by setting its maximum leverage below the minimum. `isOpen` stays true."""
  return row['maxLeverage'] >= row['minLeverage']


def is_fill(
  row: PersonalTrade | TradingHistoryTrade | BackendTradeHistoryFrame,
) -> bool:
  """Whether a history row or event trades a USD pair against USDC. Leverage updates and
  profit withdrawals carry a price without a fill."""
  return (
    row['action'].startswith(('TradeOpened', 'TradeClosed', 'TradePosSize'))
    and row['collateralIndex'] == COLLATERAL_INDEX
    and row['pair'].endswith('/USD')
  )


def signed(side: Literal['long', 'short'], size: Decimal) -> Decimal:
  """`size` signed by `side`: negative for a short."""
  return -size if side == 'short' else size
