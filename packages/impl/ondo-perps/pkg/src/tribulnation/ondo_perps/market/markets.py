"""The Market objects, perpetual and spot; market ids are Ondo Perps' own."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  ClassVar,
  Mapping,
  NoReturn,
  Sequence,
)
from typed_ondo_perps.markets.list import PerpsMarket, SpotMarket as SpotRow
from typed_ondo_perps.schemas import FeeRate
from tribulnation.sdk.core import OverflowPolicy, PaginatedResponse
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Fees,
  FundingPayment,
  FundingRate,
  Market,
  NextFunding,
  Order,
  OrderResponse,
  OrderState,
  PerpCollateral,
  PerpMarket,
  PerpPosition,
  Rules,
  Settings,
  SpotBalances,
  SpotMarket,
  SpotRules,
  Trade,
)

from ..core import COLLATERAL, FUNDING_INTERVAL, Kind, missing
from . import books, history
from .common import Public


def parse_fees(rate: FeeRate) -> Fees:
  """Maker and taker rates, as fractions."""
  return Fees.symmetric(maker=rate['makerFee'], taker=rate['takerFee'])


def account_fees(rates: Mapping[str, FeeRate], market: str) -> Fees:
  """The account's rates in a market.

  Raises:
    MissingData: Ondo Perps sent none for the market.
  """
  if market in rates:
    return parse_fees(rates[market])
  raise missing(market, 'fees')


def standard_fees(rates: Mapping[str, FeeRate], market: str) -> Fees:
  """A market's rates in a tier, which lists only those that differ from `default`."""
  return parse_fees(rates.get(market, rates['default']))


def unsupported(what: str) -> NoReturn:
  """Refuse a call that has not been checked with a funded account.

  Raises:
    NotImplementedError: Always.
  """
  raise NotImplementedError(f'Ondo Perps {what} not supported yet')


@dataclass(frozen=True, kw_only=True)
class NativeMarket(Public, Market):
  """What perpetual and spot markets share."""

  symbol: str
  """Ondo Perps' market id (`XAU-USD.P`, `SPY-USDC`)."""
  KIND: ClassVar[Kind]
  CANDLE_INTERVALS = frozenset(history.RESOLUTIONS)

  @property
  def market_id(self) -> str:
    """Ondo Perps' market id."""
    return self.symbol

  @property
  def exchange_id(self) -> str:
    """The market's kind: `perp` or `spot`."""
    return self.KIND

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The REST book, at most 100 levels per side.

    Args:
      levels: Keep at most this many levels per side.
      settings: Unused: Ondo Perps has no depth settings.
    """
    return await books.depth(self.shared, self.symbol, self.KIND, levels=levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """The book as it changes, at most 100 levels per side, whole in every message.
    Consumers of one market share a single upstream.

    Args:
      levels: Keep at most this many levels per side.
      queue_size: Books buffered for this subscriber.
      overflow: What to do when the buffer is full.
      settings: Unused: Ondo Perps has no depth settings.
    """
    return books.depth_stream(
      self.shared,
      self.symbol,
      self.KIND,
      levels=levels,
      queue_size=queue_size,
      overflow=overflow,
    )

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Trade candles opening in `[start, end)`, oldest first, with base volume only.
    Minutes without trades are included.

    Raises:
      AuthError: The client has no API key: Ondo Perps serves candles to accounts only.
    """
    self.check_candles(interval, start, end)
    return PaginatedResponse(
      history.candles(self.shared, self.symbol, self.KIND, interval, start, end)
    )

  async def open_orders(self) -> Sequence[OrderState]:
    """Not supported yet."""
    unsupported('orders are')

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Not supported yet."""
    unsupported('orders are')

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Not supported yet."""
    unsupported('orders are')

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Not supported yet."""
    unsupported('fills are')

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """Not supported yet."""
    unsupported('fills are')


@dataclass(frozen=True, kw_only=True)
class OndoPerpMarket(NativeMarket, PerpMarket):
  """A perpetual quoted in USD, settled in USDC, on cross margin."""

  KIND = 'perp'

  async def row(self, *, refetch: bool = False) -> PerpsMarket:
    """Its listing.

    Raises:
      ValueError: Ondo Perps does not list it.
    """
    rows = await self.shared.perp_markets(refetch=refetch)
    if self.symbol in rows:
      return rows[self.symbol]
    raise ValueError(f'Unknown Ondo Perps perpetual: {self.symbol!r}')

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Price and size steps, and the fees of the lowest tier, which the sandbox does not
    publish. The smallest order is one size step. The largest position and the leverage
    brackets stay in `details`."""
    row = await self.row(refetch=refetch)
    tier = await self.shared.standard_fees(refetch=refetch)
    return Rules(
      fee_asset=COLLATERAL,
      tick_size=row['quoteIncrement'],
      step_size=row['baseIncrement'],
      fees=None if tier is None else standard_fees(tier['perpsFees'], self.symbol),
      api=row['tradingState'] == 'TRADING' and not row.get('disabled', False),
      details=row,
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's maker and taker rates in the market."""
    found = await self.shared.account_fees()
    return account_fees(found['perpsFeesByMarket'], self.symbol)

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The market's oracle price, which funding follows.

    Raises:
      MissingData: Ondo Perps sent none for the market.
    """
    prices = await self.shared.mark_prices(ttl=None)
    if self.symbol in prices:
      return prices[self.symbol]['oraclePrice']
    raise missing(self.symbol, 'index')

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """Ondo Perps' estimate for the current hour, positive when longs pay, and the full
    hour it is paid at."""
    row = await self.shared.next_funding(self.symbol, ttl=ttl)
    return NextFunding(
      rate=row['rate'], time=row['intervalEnds'], interval=FUNDING_INTERVAL
    )

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Paid hourly rates, newest first, with inclusive bounds. Each is stamped just
    after its hour, usually by seconds but at times by many minutes."""
    return PaginatedResponse(
      history.funding_rates(self.shared, self.symbol, start, end)
    )

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The account's leverage on the market."""
    return await self.shared.leverage(self.symbol, ttl=ttl)

  async def collateral_id(self) -> str:
    """The margin wallet, `<account_id>:perp`: separate from the spot wallet."""
    return f'{self.account_id}:perp'

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """Not supported yet."""
    unsupported('positions are')

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Not supported yet."""
    unsupported('margin is')

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Not supported yet."""
    unsupported('funding payments are')


@dataclass(frozen=True, kw_only=True)
class OndoSpotMarket(NativeMarket, SpotMarket):
  """A spot market against USDC."""

  KIND = 'spot'

  async def row(self, *, refetch: bool = False) -> SpotRow:
    """Its listing.

    Raises:
      ValueError: Ondo Perps does not list it.
    """
    rows = await self.shared.spot_markets(refetch=refetch)
    if self.symbol in rows:
      return rows[self.symbol]
    raise ValueError(f'Unknown Ondo Perps spot market: {self.symbol!r}')

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """As a perpetual's, with the pair's assets. `fee_asset` is `None`: a buy pays its fee
    in the asset bought, a sell in USDC."""
    row = await self.row(refetch=refetch)
    tier = await self.shared.standard_fees(refetch=refetch)
    return SpotRules(
      base=row['pair']['base'],
      quote=row['pair']['quote'],
      fee_asset=None,
      tick_size=row['quoteIncrement'],
      step_size=row['baseIncrement'],
      fees=None if tier is None else standard_fees(tier['spotFees'], self.symbol),
      api=row['tradingState'] == 'TRADING' and not row.get('disabled', False),
      details=row,
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's maker and taker rates in the market."""
    found = await self.shared.account_fees()
    return account_fees(found['spotFeesByMarket'], self.symbol)

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """Not supported yet."""
    unsupported('balances are')
