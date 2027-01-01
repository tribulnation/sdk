"""Spot pairs."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import asyncio

from typing_extensions import AsyncIterator, ClassVar, Sequence
from tribulnation.sdk.core import PaginatedResponse
from tribulnation.sdk.market import SpotBalances, SpotMarket, SpotRules, Trade

from .impl import history, parse
from .impl.account import balance, check_spot_fills, check_spot_margin
from .impl.instruments import spot_rules
from .impl.market import OkxTradingMarket


@dataclass(frozen=True, kw_only=True)
class OkxSpotMarket(OkxTradingMarket, SpotMarket):
  """A pair, traded with the cash of the trading account and never with a loan."""

  COMPOSES_MARGIN: ClassVar[bool] = True

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """Fetch the pair's rules, reused for an hour unless `refetch`.

    OKX also refuses an order worth more than `details['maxLmtAmt']` USD, whatever
    `max_qty` says.
    """
    return spot_rules(await self.current(refetch=refetch))

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """Fetch the trading account's cash in both assets.

    In futures mode the same money also backs positions, whose losses lower `free` and not
    `total`. The debt of an account that borrows may be missing.
    """
    row = await self.account_balance(ttl=ttl)
    return SpotBalances(
      base=balance(row, self.instrument.base),
      quote=balance(row, self.instrument.quote),
    )

  async def margin_balances(self, *, ttl: timedelta | None) -> SpotBalances:
    """The cash that spot orders spend, for `margin()`.

    Raises:
      NotSupported: The account's modes do not serve spot orders, it owes a currency, or
        OKX does not say what its positions, a trading bonus or copy trading leave free.
    """
    config, row = await asyncio.gather(
      self.account_config(), self.account_balance(ttl=ttl)
    )
    check_spot_margin(config, row, (self.instrument.base, self.instrument.quote))
    return await self.balances(ttl=ttl)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Fetch the account's fills within `[start, end]`, newest first.

    OKX keeps 3 months, and answers with nothing before that. Fills of margin orders
    placed elsewhere on the same pair are left out.

    Raises:
      NotImplementedError: The account is in multi-currency or portfolio margin mode.
    """
    history.check_bounds(start, end)
    return PaginatedResponse(self.fill_pages(start, end))

  async def fill_pages(
    self, start: datetime, end: datetime
  ) -> AsyncIterator[Sequence[Trade]]:
    """The pair's fills, once the account's mode is known to file them as spot."""
    check_spot_fills(await self.account_config())
    async for page in history.own_fills(
      self, 'SPOT', start, end, inst_id=self.market_id
    ):
      yield [parse.trade(row, self.instrument.size) for row in page]
