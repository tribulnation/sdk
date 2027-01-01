"""The balances behind one market, from canned brokerage accounts."""

from decimal import Decimal
from types import SimpleNamespace

import pytest
from typing_extensions import Any, cast

from typed_core import PaginatedResponse
from typed_coinbase import Coinbase
from tribulnation.coinbase.core.mixin import Shared
from tribulnation.coinbase.market import SpotExchange


def account(currency: str, available: str, hold: str) -> dict[str, Any]:
  """A brokerage account row."""
  return {
    'currency': currency,
    'available_balance': {'value': Decimal(available), 'currency': currency},
    'hold': {'value': Decimal(hold), 'currency': currency},
  }


@pytest.mark.parametrize(
  ('rows', 'size'),
  [
    ([account('BTC', '0.6', '0.4')], '1'),
    ([account('BTC', '0', '0.4')], '0.4'),
    ([account('BTC', '0.6', '0')], '0.6'),
    ([], '0'),
  ],
  ids=['part in a sell', 'all in a sell', 'nothing held', 'never owned'],
)
async def test_position_counts_what_a_resting_sell_holds(
  rows: list[dict[str, Any]], size: str
):
  """A resting sell still owns its base until it fills. The quote's free part is what
  buys can use, so there the hold stays out."""

  async def page(cursor: str) -> tuple[list[dict[str, Any]], str | None]:
    """The one page of accounts."""
    return [*rows, account('USD', '100', '50')], None

  accounts = SimpleNamespace(list_paged=lambda: PaginatedResponse('', page))
  http = SimpleNamespace(accounts=accounts)
  client = SimpleNamespace(
    app=SimpleNamespace(advanced_trade=SimpleNamespace(http=http))
  )
  exchange = SpotExchange(shared=Shared(client=cast(Coinbase, client)))
  market = await exchange.market('BTC-USD')
  assert (await market.position()).size == Decimal(size)
  assert await market.available_notional() == 100
