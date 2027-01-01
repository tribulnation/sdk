"""Linear swaps and X-Perps."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import asyncio

from typing_extensions import AsyncIterator, ClassVar, Literal, Sequence
from tribulnation.sdk.core import PaginatedResponse
from tribulnation.sdk.market import (
  POSITION_LIMIT_TTL,
  Collateral,
  FundingPayment,
  FundingRate,
  NextFunding,
  PerpCollateral,
  PerpMarket,
  PerpPosition,
  RemainingPositionLimit,
  Rules,
  Settings,
  Trade,
)
from tribulnation.sdk.util import whole_leverage

from tribulnation.okx.core import number, present
from .impl import account, history, limits, parse
from .impl.instruments import perp_rules
from .impl.market import OkxTradingMarket
from .impl.mixin import LEVERAGE, POSITIONS


@dataclass(frozen=True, kw_only=True)
class OkxPerpMarket(OkxTradingMarket, PerpMarket):
  """A linear swap, or an X-Perp: a future that expires in years and pays funding.

  Orders use cross margin. Nothing about its account and its orders has been seen on a
  live account: it follows OKX's documentation.
  """

  COMPOSES_MARGIN: ClassVar[bool] = True
  MARGIN_TURNS_AROUND: ClassVar[bool] = True
  """In net mode OKX margins the orders against a position by what exceeds it. See
  https://www.okx.com/help/futures-margin-calculation-rules."""

  @property
  def inst_type(self) -> Literal['SWAP', 'FUTURES']:
    """OKX's type: `FUTURES` for an X-Perp."""
    return 'FUTURES' if self.instrument.row['instType'] == 'FUTURES' else 'SWAP'

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Fetch the contract's rules, reused for an hour unless `refetch`.

    OKX also refuses an order worth more than `details['maxLmtAmt']` USD, which can be far
    below `max_qty`. `fee_asset` is `None` for an X-Perp: the account chooses it.
    """
    return perp_rules(await self.current(refetch=refetch))

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """Fetch the index price: in USDT for a swap, in USD for an X-Perp."""
    underlying = self.instrument.row['uly']
    row = await self.only_row(
      lambda: self.client.public.index_tickers(inst_id=underlying)
    )
    return present(row['idxPx'], self.market_id, 'idxPx')

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """Fetch the predicted rate of the next settlement; longs pay when it is positive.

    `premium` is OKX's premium index, from impact prices and not from the mark.
    """
    row = await self.cache.reads.read(
      ('funding', self.market_id),
      lambda: self.only_row(lambda: self.client.public.funding_rate(self.market_id)),
      ttl=ttl,
    )
    return parse.next_funding(row)

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Fetch the rates charged within `[start, end]`, newest first.

    OKX keeps 92 days, and answers with nothing before that.
    """
    history.check_bounds(start, end)
    return PaginatedResponse(history.funding_rates(self, start, end))

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Fetch the account's funding payments within `[start, end]`, newest first.

    Amounts are in the settlement currency, taken as the quote. For an X-Perp, the account
    chooses it: USD, USDC or USDG. OKX keeps 3 months, and answers with nothing before
    that.

    Raises:
      ApiError: The sign of an amount disagrees with the kind of its record.
    """
    history.check_bounds(start, end)
    return PaginatedResponse(self.funding_pages(start, end))

  async def funding_pages(
    self, start: datetime, end: datetime
  ) -> AsyncIterator[Sequence[FundingPayment]]:
    """The contract's funding bills as payments."""
    async for page in history.funding_bills(
      self, self.inst_type, start, end, inst_id=self.market_id
    ):
      yield [
        FundingPayment(amount=parse.funding_amount(row), time=row['ts']) for row in page
      ]

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Fetch the account's fills within `[start, end]`, newest first.

    OKX keeps 3 months, and answers with nothing before that.
    """
    history.check_bounds(start, end)
    return PaginatedResponse(self.fill_pages(start, end))

  async def fill_pages(
    self, start: datetime, end: datetime
  ) -> AsyncIterator[Sequence[Trade]]:
    """The contract's fills."""
    async for page in history.own_fills(
      self, self.inst_type, start, end, inst_id=self.market_id
    ):
      yield [parse.trade(row, self.instrument.size) for row in page]

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """Fetch the net position: cross and isolated, long and short, added up.

    With more than one of them there is no `liquidation_price`. Orders only change the
    cross position, so one that should close an isolated position opens a cross one beside
    it: close that on OKX. With `reduce_only`, an order never opens a position.
    """
    rows = await self.account_positions(ttl=ttl)
    return account.position(rows, self.instrument)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Fetch the cross margin pool of a swap: the balance of its settlement currency.

    `equity` includes unrealized profit and loss, and leaves out isolated positions and
    trading bots.

    Raises:
      NotSupported: The account is not in futures mode, or this is an X-Perp.
      MissingData: OKX sends no value for the equity or what is free.
    """
    account.check_perp_money(await self.account_config())
    account.settlement(self.instrument)
    return account.collateral(await self.account_balance(ttl=ttl), self.instrument)

  async def collateral_id(self) -> str:
    """The spot ID of a swap's settlement currency: in futures mode one balance backs
    both spot orders and positions.

    Raises:
      NotSupported: The account is not in futures mode, or this is an X-Perp.
    """
    account.check_perp_money(await self.account_config())
    return f'{self.account_id}:spot:{account.settlement(self.instrument)}'

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    """Fetch the free collateral times the leverage.

    Raises:
      NotSupported: The account is not in futures mode, or this is an X-Perp.
    """
    collateral = await self.perp_collateral(ttl=ttl)
    return collateral.free_collateral * await self.leverage(ttl=ttl)

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """Fetch the contract's leverage in cross margin. OKX has one before any is set.

    Raises:
      ApiError: Long and short positions have different leverages.
    """
    return account.leverage(
      await self.cross_leverage(self.market_id, ttl=ttl), self.market_id
    )

  async def set_leverage(self, leverage: Decimal) -> None:
    """Set the contract's leverage in cross margin, in whole multiples.

    For an X-Perp, OKX applies it to every future of the same underlying.

    Raises:
      ValueError: `leverage` is not whole and positive, or above the contract's maximum.
      NotSupported: The account is not in futures mode.
    """
    value = whole_leverage(leverage)
    maximum = number((await self.current()).row['lever'])
    if maximum is not None and value > maximum:
      raise ValueError(
        f'Leverage {value} is above the maximum of {self.market_id}, {maximum}'
      )
    account.check_perp_money(await self.account_config())
    try:
      await self.call_okx(
        lambda: self.client.account.set_leverage(
          {'instId': self.market_id, 'lever': Decimal(value), 'mgnMode': 'cross'}
        )
      )
    finally:
      self.cache.reads.forget((LEVERAGE, self.market_id))
      self.cache.reads.forget(POSITIONS)

  async def remaining_position_limit(
    self, *, ttl: timedelta | None = POSITION_LIMIT_TTL
  ) -> RemainingPositionLimit:
    """Fetch how much more position OKX lets the account open, per direction.

    The smaller of OKX's own remainder, in USD taken as the quote, and of the leverage
    tier less the positions and open orders of the contract's family. A flat contract
    counts at its maximum leverage, which leaves the least room. A cap on a market's whole
    open interest is not covered: OKX had set none.

    Every market is answered from the same reads of the whole account, shared for `ttl`.

    Raises:
      NotSupported: The account is not in futures mode, or cannot trade this contract.
    """
    account.check_perp_money(await self.account_config())
    family = self.instrument.row['instFamily']
    rows, positions, orders, marks, tiers = await asyncio.gather(
      self.account_instruments(self.inst_type, ttl=ttl),
      self.account_positions(ttl=ttl),
      self.pending_orders(ttl=ttl),
      self.mark_prices(self.inst_type, ttl=ttl),
      self.position_tiers(self.inst_type, family),
    )
    row = limits.account_row(rows, self.market_id)
    mark = present(marks.get(self.market_id, ''), self.market_id, 'markPx')
    return limits.remaining_position_limit(
      row,
      family=frozenset(r['instId'] for r in rows if r['instFamily'] == family),
      positions=positions,
      orders=orders,
      tiers=tiers,
      value=self.instrument.size * mark,
    )

  async def margin_funding(self, *, ttl: timedelta | None) -> Collateral:
    """The cross pool of the settlement currency, for `margin()`.

    Raises:
      NotSupported: The account's modes do not serve perpetual orders, the position is
        isolated, or the pool is not in the unit of the prices.
    """
    config, balance, positions = await asyncio.gather(
      self.account_config(),
      self.account_balance(ttl=ttl),
      self.account_positions(ttl=ttl),
    )
    account.check_perp_margin(config, balance, positions, self.instrument)
    return account.collateral(balance, self.instrument)

  async def margin_limits(self, *, ttl: timedelta | None) -> RemainingPositionLimit:
    """How much more position the account may open, for `margin()`: nothing beside a
    reduce-only order that rests on the same side.

    Raises:
      NotSupported: OKX caps the open interest of the whole market, or does not send every
        limit.
    """
    limit, orders, rows, tiers, leverage = await asyncio.gather(
      self.remaining_position_limit(ttl=ttl),
      self.pending_orders(ttl=ttl),
      self.account_instruments(self.inst_type, ttl=ttl),
      self.position_tiers(self.inst_type, self.instrument.row['instFamily']),
      self.leverage(ttl=ttl),
    )
    limits.check_caps(limits.account_row(rows, self.market_id), tiers, leverage)
    return limits.without_turning(limit, orders, self.market_id)

  async def margin_mark(self, *, ttl: timedelta | None) -> Decimal:
    """The mark price, from the answer that the limits use."""
    marks = await self.mark_prices(self.inst_type, ttl=ttl)
    return present(marks.get(self.market_id, ''), self.market_id, 'markPx')
