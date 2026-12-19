from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  AsyncGenerator,
  Sequence,
)
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import logging

from tribulnation.sdk.core import PaginatedResponse, ApiError, OverflowPolicy
from tribulnation.sdk.market import (
  Book,
  detached_books,
  Candle,
  CandleInterval,
  FundingPayment,
  FundingRate,
  NextFunding,
  Order,
  OrderResponse,
  OrderState,
  PerpCollateral,
  PerpMarket,
  PerpPosition,
  Rules,
  Fees,
  Settings,
  Trade,
)

from typed_dydx.indexer.schemas import PerpetualMarket

from tribulnation.dydx.core import wrap_exceptions
from .impl.confirm import short_term_expiry, short_term_fill, stateful_fill
from .impl import (
  CANDLE_INTERVALS,
  MarketMixin,
  candles,
  account_leverage,
  custom_imf_ppm,
  parse_book,
  trades_history,
  trades_stream,
  next_funding,
  funding_rates,
  funding_payments,
  open_orders,
  place_order,
  query_order,
  cancel_order,
  cancel_orders,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Market(MarketMixin, PerpMarket):
  CANDLE_INTERVALS = CANDLE_INTERVALS

  @property
  def market_id(self) -> str:
    return self.market

  @property
  def exchange_id(self) -> str:
    return 'perp'

  @wrap_exceptions
  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """Fetch the Indexer's full book, trimmed to `levels` when given."""
    book = parse_book(await self.indexer.data.get_order_book(self.market))
    return book if levels is None else book.limit(levels)

  @asynccontextmanager
  async def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncGenerator[AsyncIterable[Book]]:
    """Fan out the shared Indexer book; each subscriber reads its own copy, trimmed to
    `levels`."""
    async with self.subscribe_depth(
      self.market, queue_size=queue_size, overflow=overflow
    ) as stream:
      yield detached_books(stream, levels)

  async def rules(self, *, refetch: bool = False) -> Rules:
    return await self.shared.rules(self.market, refetch=refetch)

  async def fees(self, *, refetch: bool = False) -> Fees:
    """Read account fees including referral-tier, staking and market discounts."""
    return await self.shared.fees(self.perpetual_market, personal=True, refetch=refetch)

  def candles(
    self,
    interval: CandleInterval,
    start: datetime,
    end: datetime,
  ) -> PaginatedResponse[Candle]:
    self.check_candles(interval, start, end)
    return PaginatedResponse(candles(self, interval, start, end))

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    return PaginatedResponse(trades_history(self, start, end))

  async def open_orders(self) -> Sequence[OrderState]:
    return await open_orders(self)

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """Your fills on this market; `settings={'dydx': {'trades_source': ...}}` picks
    the indexer, the account's full node, or the fastest of both."""
    return trades_stream(
      self, queue_size=queue_size, overflow=overflow, settings=settings
    )

  @wrap_exceptions
  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    positions = await self.indexer.data.list_parent_positions(
      self.address,
      parent_subaccount=self.shared.parent_subaccount,
    )
    # Scope to the addressed subaccount. The parent exchange (subaccount == parent) keeps
    # the parent-aggregate view; a child exchange filters down to just that child.
    market_positions = [
      p
      for p in positions
      if p['market'] == self.market
      and p['status'] == 'OPEN'
      and (
        self.subaccount == self.shared.parent_subaccount
        or p['subaccountNumber'] == self.subaccount
      )
    ]
    if not market_positions:
      return PerpPosition()

    for p in market_positions:
      assert (Decimal(p['size']) > 0 and p['side'] == 'LONG') or (
        Decimal(p['size']) < 0 and p['side'] == 'SHORT'
      )

    signed_sizes = [Decimal(p['size']) for p in market_positions]
    net_size = sum(signed_sizes, Decimal(0))
    if net_size == 0:
      return PerpPosition()

    total_notional = sum(
      Decimal(p['size']) * Decimal(p['entryPrice']) for p in market_positions
    )
    total_size = sum(Decimal(p['size']) for p in market_positions)
    avg_entry = total_notional / total_size if total_size != 0 else Decimal(0)

    return PerpPosition(size=net_size, entry_price=avg_entry)

  async def collateral_id(self) -> str:
    """The addressed subaccount's pool: `<account_id>:perp` for the parent subaccount,
    `<account_id>:perp.<N>` for a child (isolated) one.

    Orders are placed from that subaccount and margined by its own free collateral;
    nothing moves collateral between subaccounts on placement. No request is made.
    """
    if self.subaccount == self.shared.parent_subaccount:
      return f'{self.account_id}:perp'
    else:
      return f'{self.account_id}:perp.{self.subaccount}'

  async def cached_market(self) -> PerpetualMarket:
    """This market's row of the cached market list (shared with `rules()`).

    Raises:
      ValueError: The venue does not list this market.
    """
    markets = await self.shared.load_markets()
    market = markets.get(self.market)
    if market is None:
      raise ValueError(f'Market not found: {self.market}')
    return market

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """`1 / initial margin fraction`: the larger of the market's effective one and the
    subaccount's own setting (`MsgUpdateLeverage`), as the chain margins it.

    The market's fraction is its base one scaled up by open interest (see
    `effective_imf`), from the cached market list (shared with `rules()`), which
    `rules(refetch=True)`, tickers and perpetual stats reload. The subaccount's setting
    is read from the chain on every call, so a `set_leverage()` shows once its
    transaction is in a block. `ttl` is accepted and ignored, like on every dYdX read.

    Raises:
      ValueError: The venue does not list this market.
      AuthError: No address is configured.
    """
    address = self.address
    market = await self.cached_market()
    pair = int(market['clobPairId'])
    settings = await self.call_dydx(
      lambda: self.client.chain.clob.leverage(address, number=self.subaccount)
    )
    custom = next(
      (e.custom_imf_ppm for e in settings.clob_pair_leverage if e.clob_pair_id == pair),
      None,
    )
    return account_leverage(market, custom)

  async def set_leverage(self, leverage: Decimal):
    """Set the subaccount's leverage here with a signed `MsgUpdateLeverage`.

    The chain takes a custom initial margin fraction in parts per million
    (`1_000_000 / leverage`), so only leverages with a whole ppm fraction are accepted:
    `2.5` and `8` are, `3` is refused rather than rounded. dYdX has no margin mode to
    keep: the setting belongs to the subaccount (cross for the parent, isolated for a
    child holding an isolated position), and the market's open-interest-scaled fraction
    still applies when larger. The transaction is simulated first, so the chain's
    refusals (above the market's maximum, or margin the subaccount's collateral would
    no longer cover) raise before anything is broadcast. Acceptance is not inclusion:
    `leverage()` reads the new setting once the transaction is in a block.

    Raises:
      ValueError: `leverage` is not positive, below 1, above the market's maximum, or
        not `1_000_000` divided by a whole number.
      AuthError: The client has no wallet.
    """
    market = await self.cached_market()
    ppm = custom_imf_ppm(leverage, market)
    pair = int(market['clobPairId'])
    node = self.client.node
    wrap_exceptions(node.require_wallet)()
    await self.call_dydx(
      lambda: node.update_leverage(
        {pair: ppm}, subaccount=self.subaccount, simulate=True
      )
    )
    log.info('%s: leverage set to %s', self.id, leverage)

  CONFIRM_FIRST_POLL = timedelta(milliseconds=250)
  """Confirmation's first read: about when a block holding the order is indexed."""

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Place an order; `confirm` as in `Market.place_order`.

    `MARKET` is a short-term immediate-or-cancel limit at its price, rounded to the tick
    so it never fills worse (buys down, sells up); the protocol cancels any remainder,
    so nothing rests.

    A short-term order is final once the indexer reports it `FILLED`, or has indexed a
    block past its `good_til_block` (`impl.confirm`). The default expiry is 20 blocks
    ahead: confirm short-term IOCs with a short `short_term_gtb` (e.g. 3) or a longer
    `confirm`. A stateful order is final once `FILLED` or `CANCELED`.

    Raises:
      ValueError: A `MARKET` order with a `tif` other than `IMMEDIATE_OR_CANCEL`, or
        `flags` other than `SHORT_TERM`; nothing is sent.
    """
    response = await place_order(self, order, settings=settings)
    return await self.confirm_order(order, response, settings=settings, timeout=confirm)

  async def final_fill(self, order: Order, response: OrderResponse) -> Decimal | None:
    """The order's fill once final (`impl.confirm`), else `None`."""
    if (good_til_block := short_term_expiry(response)) is not None:
      return await short_term_fill(self, response, good_til_block=good_til_block)
    else:
      return await stateful_fill(self, response)

  async def query_order(self, id: str) -> OrderState | None:
    return await query_order(self, id)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    return await cancel_order(self, id, settings=settings)

  async def cancel_orders(self, ids: Sequence[str], *, settings: Settings = {}) -> Any:
    return await cancel_orders(self, ids, settings=settings)

  @wrap_exceptions
  async def index(self, *, settings: Settings = {}) -> Decimal:
    market = await self.indexer.data.get_market(self.market)
    price = market.get('oraclePrice')
    if price is None:
      raise ApiError('Oracle price unavailable')
    return Decimal(price)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    # dYdX has no per-market margin mode: a market's collateral bucket is exactly its
    # exchange's subaccount pool, which the market inherits. Delegate to the exchange.
    from .exchange import Exchange

    exchange = Exchange(shared=self.shared, subaccount=self.subaccount)
    return await exchange.perp_collateral()

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    return await next_funding(self)

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    return PaginatedResponse(funding_rates(self, start, end))

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    return PaginatedResponse(funding_payments(self, start, end))
