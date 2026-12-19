"""A fixed `ASTERUSDT` catalogue on both exchanges, so no test reads the venue's.

`MARKET` placements read the cached `rules` for the tick size. Tests that need other
symbols or filters patch the same endpoints themselves, which overrides this one.
"""

from decimal import Decimal
from unittest.mock import AsyncMock
from typing_extensions import Any
import pytest
from typed_aster.futures.market.exchange_info import ExchangeInfoEndpoint
from typed_aster.spot.market.exchange_info import ExchangeInfo as SpotExchangeInfo

TICK = Decimal('0.0001')
"""Price tick of the fixed `ASTERUSDT` symbol on both exchanges."""

FILTERS: list[dict[str, Any]] = [
  {
    'filterType': 'PRICE_FILTER',
    'tickSize': TICK,
    'minPrice': TICK,
    'maxPrice': Decimal(1000),
  },
  {
    'filterType': 'LOT_SIZE',
    'stepSize': Decimal('0.01'),
    'minQty': Decimal('0.01'),
    'maxQty': Decimal(100000),
  },
]


@pytest.fixture(autouse=True)
def catalogue(monkeypatch: pytest.MonkeyPatch):
  """Answer both `exchangeInfo` reads with `ASTERUSDT` alone."""
  common: dict[str, Any] = {
    'symbol': 'ASTERUSDT',
    'status': 'TRADING',
    'filters': FILTERS,
  }
  perp: dict[str, Any] = {**common, 'contractType': 'PERPETUAL', 'marginAsset': 'USDT'}
  spot: dict[str, Any] = {**common, 'baseAsset': 'ASTER', 'quoteAsset': 'USDT'}
  monkeypatch.setattr(
    ExchangeInfoEndpoint, 'exchange_info', AsyncMock(return_value={'symbols': [perp]})
  )
  monkeypatch.setattr(
    SpotExchangeInfo, 'exchange_info', AsyncMock(return_value={'symbols': [spot]})
  )
