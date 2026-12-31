"""Spot and perpetual Market objects over margin.trade coin names."""

import logging
from abc import abstractmethod
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import asyncio
import secrets
from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  ClassVar,
  Literal,
  Sequence,
)
from typed_margin_trade.exchange.cancel import CancelSpec
from typed_margin_trade.info.candle_snapshot import CandleRange
from typed_margin_trade.schemas import (
  ErrorStatus,
  FilledStatus,
  ModifySpec,
  OrderSpec,
  PerpUniverseItem,
  RestingStatus,
)
from tribulnation.sdk.core import (
  ApiError,
  MissingData,
  NotSupported,
  OrderNotFound,
  OrderRejected,
  OverflowPolicy,
  PaginatedResponse,
)
from tribulnation.sdk.market.types.rules import valid_price
from tribulnation.sdk.util import inactive_fill, wait_final, whole_leverage
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Collateral,
  Fees,
  FundingPayment,
  FundingRate,
  Market,
  NextFunding,
  Order,
  OrderResponse,
  OrderState,
  PerpCollateral,
  PerpMarket as SDKPerpMarket,
  PerpPosition,
  Rules,
  Settings,
  SpotBalances,
  SpotMarket as SDKSpotMarket,
  SpotRules,
  Trade,
)
from tribulnation.sdk.util import to_decimal
from ..core import (
  FUNDING_INTERVAL,
  MAX_SIGNIFICANT_FIGURES,
  PERP_FEE_ASSET,
  PERP_PRICE_DECIMALS,
  SPOT_ASSET_OFFSET,
  SPOT_PRICE_DECIMALS,
  Pair,
  Public,
  Settings as MarginTradeSettings,
  order_state,
  parse_book,
  parse_trade,
  tick_size,
)
from ..perps import halted
from .collateral import cross_collateral, order_size_cap, spot_balance

log = logging.getLogger(__name__)

CANDLE_WIDTHS: dict[CandleInterval, timedelta] = {
  '1m': timedelta(minutes=1),
  '5m': timedelta(minutes=5),
  '15m': timedelta(minutes=15),
  '1h': timedelta(hours=1),
  '4h': timedelta(hours=4),
  '1d': timedelta(days=1),
}
TIME_IN_FORCE: dict[str, Literal['Gtc', 'Alo', 'Ioc']] = {
  'LIMIT': 'Gtc',
  'POST_ONLY': 'Alo',
  'MARKET': 'Ioc',
}
"""`MARKET` is an IOC limit at the SDK's protection price: the venue has no market order
type, and refuses an IOC priced too far through the book with `slippage exceeded`."""
NOT_FOUND = 'order not found'
"""Part of the venue's answer for an order that no longer rests: the cancel status
`order not found`, or a modify's `cancel failed: order not found` (testnet, 2026-10-31,
for cancelled and filled orders alike)."""
POST_ONLY_REFUSED = 'Canceled due to post only'
"""A modify's answer when its post-only replacement would have crossed: the old order is
cancelled and nothing rests (testnet, 2026-10-31)."""


def time_in_force(
  order: Order, settings: MarginTradeSettings
) -> Literal['Gtc', 'Alo', 'Ioc']:
  """The order's `tif`: a `LIMIT` order's `limit_tif` setting, or its type's default."""
  if order['type'] == 'LIMIT':
    return settings.get('limit_tif', TIME_IN_FORCE['LIMIT'])
  else:
    return TIME_IN_FORCE[order['type']]


def next_settlement(now: datetime) -> datetime:
  """The next hourly funding settlement after `now`."""
  return now.replace(minute=0, second=0, microsecond=0) + FUNDING_INTERVAL


@dataclass(frozen=True, kw_only=True)
class NativeMarket(Public, Market):
  """What spot pairs and perpetuals share: books, candles, orders and fills by coin."""

  CANDLE_INTERVALS: ClassVar[frozenset[CandleInterval]] = frozenset(CANDLE_WIDTHS)

  @property
  @abstractmethod
  def coin(self) -> str:
    """The venue's coin name: `BTC`, `PEARL/USDC`."""

  @property
  @abstractmethod
  def asset(self) -> int:
    """The asset index order actions address."""

  @property
  @abstractmethod
  def sz_decimals(self) -> int:
    """Size decimals of the market."""

  @property
  @abstractmethod
  def price_decimals(self) -> int:
    """Price decimals before the size decimals are taken off."""

  @property
  def market_id(self) -> str:
    """The coin name."""
    return self.coin

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The `l2Book` snapshot (up to 20 levels per side)."""
    raw = await self.shared.call(lambda: self.client.info.l2_book(self.coin))
    return parse_book(raw, levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """Full `l2Book` snapshots from one shared subscription per coin."""
    return self.shared.stream(
      self.shared.books,
      self.coin,
      lambda: self.shared.connect_book(self.coin),
      select=lambda book: book.limit(levels) if levels else book,
      queue_size=queue_size,
      overflow=overflow,
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The market's own `takerFee`/`makerFee` from `rules().fees`: the rates fills are
    charged. `userFees` reports one account-wide rate that fills do not use.

    Raises:
      MissingData: The market publishes no rates.
    """
    fees = (await self.rules(refetch=refetch)).fees
    if fees is None:
      raise MissingData(
        'margin.trade market publishes no fee rates', market_id=self.coin, field='fees'
      )
    return fees

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Trade candles opening in `[start, end)`."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(self.candle_pages(interval, start, end))

  async def candle_pages(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[Candle]]:
    """Walk forward from `start`, past the last opening time each response reaches."""
    cursor = start
    while cursor < end:
      req: CandleRange = {
        'coin': self.coin,
        'interval': interval,
        'startTime': cursor,
        'endTime': end - timedelta(milliseconds=1),
      }
      rows = await self.shared.call(lambda: self.client.info.candle_snapshot(req))
      if not rows:
        return
      page = [
        Candle(
          time=r['t'],
          open=r['o'],
          high=r['h'],
          low=r['l'],
          close=r['c'],
          volume=r['v'],
          trades=r['n'],
        )
        for r in rows
        if start <= r['t'] < end
      ]
      if page:
        yield page
      cursor = max(r['t'] for r in rows) + CANDLE_WIDTHS[interval]

  async def query_order(self, id: str) -> OrderState | None:
    """`orderStatus` by exchange order ID. It trails placement and cancellation by
    about a second: a just-placed order reads `None`, a just-cancelled one active.

    The venue ignores `user`: it finds any account's order by ID, so a hit does not
    prove the order is this account's.
    """
    found = await self.shared.call(
      lambda: self.client.info.order_status(user=self.shared.address, oid=int(id))
    )
    if 'order' in found and found['order']['order']['coin'] == self.coin:
      entry = found['order']
      return order_state(entry['order'], active=entry['status'] == 'open')

  async def open_orders(self) -> Sequence[OrderState]:
    """Resting orders from `frontendOpenOrders`, which reflects changes at once."""
    rows = await self.shared.call(
      lambda: self.client.info.frontend_open_orders(user=self.shared.address)
    )
    return [order_state(row, active=True) for row in rows if row['coin'] == self.coin]

  @PaginatedResponse.lift
  async def trades_history(
    self, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[Trade]]:
    """This coin's fills within inclusive bounds, newest first (`userFillsByTime`)."""
    pages = self.client.info.user_fills_by_time_paged(
      self.shared.address, start_time=start, end_time=end
    )
    async for page in pages.via(self.shared.call):
      if rows := [parse_trade(f) for f in page if f['coin'] == self.coin]:
        yield rows

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """The account's fills on this coin, from one shared `userFills` subscription."""
    return self.shared.stream(
      self.shared.fills,
      self.coin,
      lambda: self.shared.connect_fills(self.coin),
      select=lambda trade: trade,
      queue_size=queue_size,
      overflow=overflow,
    )

  def random_client_order_id(self) -> str:
    """A `cloid`: `0x` and 128 random bits as 32 hex digits."""
    return f'0x{secrets.token_hex(16)}'

  def order_spec(self, order: Order, settings: Settings) -> OrderSpec:
    """The venue order for `order`.

    Raises:
      ValueError: The price is off the venue's grid (`Rules.valid_price`).
    """
    qty = to_decimal(order['qty'])
    price = to_decimal(order['price'])
    tick = tick_size(self.sz_decimals, max_decimals=self.price_decimals)
    if not valid_price(price, tick_size=tick, sig_figs=MAX_SIGNIFICANT_FIGURES):
      raise ValueError(
        f'Price {price} is off the margin.trade grid (at most '
        f'{MAX_SIGNIFICANT_FIGURES} significant figures and the tick size, or an '
        'integer): round it with Rules'
      )
    spec: OrderSpec = {
      'a': self.asset,
      'b': qty > 0,
      'p': Decimal(f'{price.normalize():f}'),
      's': abs(qty),
      'r': False,
      't': {'limit': {'tif': time_in_force(order, settings.get('margin-trade', {}))}},
    }
    if (cloid := order.get('client_order_id')) is not None:
      spec['c'] = cloid
    return spec

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """
    Place a LIMIT (`Gtc`), POST_ONLY (`Alo`) or MARKET (`Ioc` at `price`) order.

    `settings={'margin-trade': {'limit_tif': 'Ioc'}}` sends a LIMIT order with that time
    in force instead (`'Gtc'`, `'Ioc'` or `'Alo'`); other order types ignore it.

    `filled_qty` is reported for orders that fill on placement; a resting order reports
    none. `confirm` as in `Market.place_order`: a `filled` status is final (an `Ioc`
    filled in whole or in part, the rest cancelled, or another order filled in whole;
    nothing of it rests); a `resting` order is confirmed by polling `query_order`,
    which trails the venue by about a second.

    Raises:
      ValueError: The price is off the venue's grid; round it with the market's `Rules`.
      OrderRejected: The order's own status is an error (nothing rests or filled).
    """
    spec = self.order_spec(order, settings)
    result = await self.shared.call(
      lambda: self.client.exchange.order([spec], grouping='na')
    )
    if not result['statuses']:
      raise ApiError('margin.trade answered no order status', result)
    status = result['statuses'][0]
    if 'error' in status:
      raise OrderRejected(status['error'], result)
    response = placed(status)
    if 'filled' in status:
      return response
    else:
      return await wait_final(
        response, lambda: inactive_fill(self, response.id), confirm
      )

  async def replace_orders(
    self, orders: Sequence[tuple[str, Order]], *, settings: Settings = {}
  ) -> Sequence[OrderResponse | Exception]:
    """Replace in one `batchModify`; each replacement gets a new order ID.

    The venue cancels, then places each entry, and places nothing when the old order
    is gone (`cancel failed: order not found`): such an entry is placed afresh. A
    post-only replacement that would have crossed (`POST_ONLY_REFUSED`) is an
    `OrderRejected`, the old order cancelled. Any other entry error is an `ApiError`,
    since the old order may still rest. A failed request fails every entry with its
    error.
    """
    if not orders:
      return []
    modifies: list[ModifySpec] = [
      {'oid': int(id), 'order': self.order_spec(order, settings)}
      for id, order in orders
    ]
    try:
      result = await self.shared.call(
        lambda: self.client.exchange.batch_modify(modifies)
      )
    except Exception as e:
      return [e] * len(orders)
    statuses = result['statuses']
    if len(statuses) != len(orders):
      error = ApiError('margin.trade answered a status per order', result)
      return [error] * len(orders)

    async def outcome(
      status: RestingStatus | FilledStatus | ErrorStatus, order: Order
    ) -> OrderResponse | Exception:
      """The entry's response, placing it afresh when its old order was gone."""
      try:
        if 'error' not in status:
          return placed(status)
        elif NOT_FOUND in status['error']:
          return await self.place_order(order, settings=settings)
        elif POST_ONLY_REFUSED in status['error']:
          return OrderRejected(status['error'], status)
        else:
          return ApiError(status['error'], status)
      except Exception as e:
        return e

    return await asyncio.gather(
      *[outcome(status, order) for status, (_, order) in zip(statuses, orders)]
    )

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Replace one order through `replace_orders`, raising its error."""
    (result,) = await self.replace_orders([(id, order)], settings=settings)
    if isinstance(result, Exception):
      raise result
    return result

  async def cancel_orders(
    self, ids: Sequence[str], *, settings: Settings = {}
  ) -> Sequence[str | Exception]:
    """Cancel in one action: per order, `'success'` or its error.

    `order not found` is an `OrderNotFound`; any other status an `ApiError`.
    """
    if not ids:
      return []
    cancels: list[CancelSpec] = [{'a': self.asset, 'o': int(id)} for id in ids]
    result = await self.shared.call(lambda: self.client.exchange.cancel(cancels))
    statuses = result['statuses']
    if len(statuses) != len(ids):
      raise ApiError('margin.trade answered a status per cancel', result)
    return [cancelled(id, status) for id, status in zip(ids, statuses)]

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel one order.

    Raises:
      OrderNotFound: The order no longer rests (`order not found`).
      ApiError: The venue refused it otherwise.
    """
    (status,) = await self.cancel_orders([id])
    if isinstance(status, Exception):
      raise status
    return status

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel every resting order of this coin in one action."""
    return await self.cancel_orders([o.id for o in await self.open_orders()])


@dataclass(frozen=True, kw_only=True)
class SpotMarket(NativeMarket, SDKSpotMarket):
  """A spot pair, named `<base>/<quote>`, in the spot wallet (separate from perps)."""

  COMPOSES_MARGIN: ClassVar[bool] = True
  meta: Pair

  @property
  def exchange_id(self) -> str:
    """The spot exchange ID."""
    return 'spot'

  @property
  def coin(self) -> str:
    """The pair name."""
    return self.meta.pair['name']

  @property
  def asset(self) -> int:
    """`10000 + pair index`."""
    return SPOT_ASSET_OFFSET + self.meta.pair['index']

  @property
  def sz_decimals(self) -> int:
    """The base token's size decimals."""
    return self.meta.base['szDecimals']

  @property
  def price_decimals(self) -> int:
    """Spot prices take up to `8 - szDecimals` decimals."""
    return SPOT_PRICE_DECIMALS

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """The pair's own fees and precision, and its token symbols. Minimums are
    side-specific (`spotMinBuyQuoteAmount`, `spotMinSellBaseQuantity`) and stay in
    `details`; fills name their fee asset."""
    meta = (await self.shared.spot_pairs(refetch=refetch))[self.coin]
    pair = meta.pair
    return SpotRules(
      base=meta.base['name'],
      quote=meta.quote['name'],
      fee_asset=None,
      tick_size=tick_size(meta.base['szDecimals'], max_decimals=SPOT_PRICE_DECIMALS),
      sig_figs=MAX_SIGNIFICANT_FIGURES,
      step_size=Decimal(10) ** -meta.base['szDecimals'],
      fees=Fees(
        maker_buy=pair['makerFee'],
        maker_sell=pair['makerFee'],
        taker_buy=pair['takerFee'],
        taker_sell=pair['takerFee'],
      ),
      api=True,
      details=pair,
    )

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """The base and quote spot balances, from one `spotClearinghouseState`; free is
    what resting orders do not hold."""
    state = await self.shared.spot_state(ttl=ttl)
    return SpotBalances(
      base=spot_balance(state, self.meta.base['index']),
      quote=spot_balance(state, self.meta.quote['index']),
    )


@dataclass(frozen=True, kw_only=True)
class PerpMarket(NativeMarket, SDKPerpMarket):
  """A USDC-margined perpetual, named by its coin."""

  COMPOSES_MARGIN: ClassVar[bool] = True
  meta: PerpUniverseItem

  @property
  def exchange_id(self) -> str:
    """The perpetual exchange ID."""
    return 'perp'

  @property
  def coin(self) -> str:
    """The market name."""
    return self.meta['name']

  @property
  def asset(self) -> int:
    """The universe item's `index`, not its list position."""
    return self.meta['index']

  @property
  def sz_decimals(self) -> int:
    """The market's size decimals."""
    return self.meta['szDecimals']

  @property
  def price_decimals(self) -> int:
    """Perpetual prices take up to `6 - szDecimals` decimals."""
    return PERP_PRICE_DECIMALS

  async def rules(self, *, refetch: bool = False) -> Rules:
    """The market's own `takerFee`/`makerFee`, charged in USD, and its precision.

    `api` is false for a delisted market and for one the venue halts.
    """
    item = (await self.shared.perp_universe(refetch=refetch))[self.coin]
    return Rules(
      fee_asset=PERP_FEE_ASSET,
      tick_size=tick_size(item['szDecimals'], max_decimals=PERP_PRICE_DECIMALS),
      sig_figs=MAX_SIGNIFICANT_FIGURES,
      step_size=Decimal(10) ** -item['szDecimals'],
      fees=Fees(
        maker_buy=item['makerFee'],
        maker_sell=item['makerFee'],
        taker_buy=item['takerFee'],
        taker_sell=item['takerFee'],
      ),
      api=not item.get('isDelisted', False) and not halted(item),
      details=item,
    )

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The oracle price."""
    _, ctx = (await self.shared.contexts())[self.coin]
    return ctx['oraclePx']

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """The current funding rate and premium, settled at the next full hour."""
    _, ctx = (await self.shared.contexts())[self.coin]
    return NextFunding(
      rate=ctx['funding'],
      time=next_settlement(datetime.now(timezone.utc)),
      interval=FUNDING_INTERVAL,
      premium=ctx['premium'],
    )

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Not supported: `fundingHistory` serves placeholder data only."""
    raise NotImplementedError(
      f'margin.trade serves no funding-rate history [{self.id}]'
    )

  @PaginatedResponse.lift
  async def funding_payments(
    self, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[FundingPayment]]:
    """This coin's settlements within inclusive bounds, received-positive."""
    rows = await self.shared.call(
      lambda: self.client.info.user_funding(
        self.shared.address, start_time=start, end_time=end
      )
    )
    if page := [
      FundingPayment(amount=r['delta']['usdc'], time=r['time'])
      for r in rows
      if r['delta']['coin'] == self.coin
    ]:
      yield page

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """The one-way position, flat when absent."""
    state = await self.shared.clearinghouse_state(ttl=ttl)
    for entry in state['assetPositions']:
      if (pos := entry['position'])['coin'] == self.coin:
        return PerpPosition(size=pos['szi'], entry_price=pos['entryPx'])
    return PerpPosition(size=Decimal(0), entry_price=Decimal(0))

  async def collateral_id(self) -> str:
    """The perpetual wallet, `<account_id>:perp`: it is its own account, separate from
    the spot wallet, and funds cross and isolated positions alike."""
    return f'{self.account_id}:perp'

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The account's `activeAssetData` leverage on this market, read per coin and
    shared for the caller's `ttl`."""
    data = await self.shared.asset_data(self.coin, ttl=ttl)
    return Decimal(data['leverage']['value'])

  async def set_leverage(self, leverage: Decimal):
    """Set the account's leverage on this market (`updateLeverage`), keeping its mode.

    Cross, unless the account's fresh `activeAssetData` setting is isolated or the
    market allows isolated margin only (`isolated_only`). The request is signed like
    orders, and the shared `activeAssetData` answer is dropped, so the next
    `leverage()` reads the new setting. A leverage above the market's `maxLeverage` is
    the venue's to refuse.

    Raises:
      ValueError: `leverage` is not a positive whole number.
    """
    value = whole_leverage(leverage)
    address, coin = self.shared.address, self.coin
    data = await self.shared.call(
      lambda: self.client.info.active_asset_data(user=address, coin=coin)
    )
    isolated = data['leverage']['type'] == 'isolated' or isolated_only(self.meta)
    await self.shared.call(
      lambda: self.client.exchange.update_leverage(
        asset=self.asset, is_cross=not isolated, leverage=value
      )
    )
    self.shared.reads.forget(('activeAssetData', coin))
    log.info('%s: leverage set to %s', self.id, leverage)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """The cross bucket; an isolated position's own bucket is not supported."""
    state = await self.shared.clearinghouse_state(ttl=ttl)
    for entry in state['assetPositions']:
      pos = entry['position']
      if pos['coin'] == self.coin and pos['leverage']['type'] == 'isolated':
        raise NotSupported(
          f'margin.trade isolated collateral is not supported [{self.id}]'
        )
    return cross_collateral(state)

  async def margin_funding(self, *, ttl: timedelta | None) -> Collateral:
    """The cross bucket, its free part capped by the venue's own largest order.

    The venue does not say whether a resting order lowers `withdrawable`, so an account
    with one on any perpetual is refused.

    Raises:
      NotSupported: A perpetual order rests, the market or a position is isolated, a margin
        tier or the market's maximum is below the account's leverage, or the venue answers
        no mark price.
    """
    state, data, orders, universe = await asyncio.gather(
      self.shared.clearinghouse_state(ttl=ttl),
      self.shared.asset_data(self.coin, ttl=ttl),
      self.shared.resting_orders(ttl=ttl),
      self.shared.perp_universe(),
    )
    if any('/' not in order['coin'] for order in orders):
      raise NotSupported(
        'A margin.trade margin snapshot does not support resting perpetual orders'
      )
    positions = [entry['position'] for entry in state['assetPositions']]
    modes = {data['leverage']['type'], *(p['leverage']['type'] for p in positions)}
    item = universe[self.coin]
    strict = item.get('marginMode') == 'strictIsolated'  # isolated only on Hyperliquid
    if modes != {'cross'} or isolated_only(item) or strict:
      raise NotSupported(
        f'A margin.trade margin snapshot does not support isolated margin [{self.id}]'
      )
    leverage = data['leverage']['value']
    maximum = item['maxLeverage']
    tiers = [
      int(tier['maxLeverage'])
      for name, table in self.shared.margin_tables
      if int(name) == maximum
      for tier in table['marginTiers']
    ]
    if not tiers or min(maximum, *tiers) < leverage:
      raise NotSupported(
        f'margin.trade margin tiers do not all allow {leverage}x [{self.id}]'
      )
    bucket = cross_collateral(state)
    cap = order_size_cap(
      data['maxTradeSzs'],
      position=sum((p['szi'] for p in positions if p['coin'] == self.coin), Decimal(0)),
      mark=await self.margin_mark(ttl=ttl),
      leverage=Decimal(leverage),
    )
    return replace(bucket, free_collateral=min(bucket.free_collateral, cap))

  async def margin_mark(self, *, ttl: timedelta | None) -> Decimal:
    """The mark price of `activeAssetData`, which `leverage()` reads too.

    Raises:
      NotSupported: The answer has no mark price.
    """
    mark = (await self.shared.asset_data(self.coin, ttl=ttl)).get('markPx')
    if mark is None:
      raise NotSupported(f'margin.trade answered no mark price [{self.id}]')
    return mark


def isolated_only(item: PerpUniverseItem) -> bool:
  """Whether the market refuses cross margin: `onlyIsolated`, or a `marginMode` of
  `noCross` (the Hyperliquid modes the venue's schema mirrors). `strictIsolated` only
  forbids removing margin from an open isolated position, so it allows cross."""
  return bool(item.get('onlyIsolated')) or item.get('marginMode') == 'noCross'


def placed(status: RestingStatus | FilledStatus) -> OrderResponse:
  """The response for an order resting or filled on placement."""
  if 'resting' in status:
    return OrderResponse(id=str(status['resting']['oid']), details=status)
  else:
    filled = status['filled']
    return OrderResponse(
      id=str(filled['oid']), details=status, filled_qty=filled['totalSz']
    )


def cancelled(id: str, status: str) -> str | Exception:
  """One cancel's outcome: `'success'`, or its status as an error."""
  if status == 'success':
    return status
  elif NOT_FOUND in status:
    return OrderNotFound(f'margin.trade order {id}: {status}')
  else:
    return ApiError(f'margin.trade did not cancel order {id}: {status}')
