"""margin.trade perpetual universe items with the trading state typed-margin-trade drops."""

from typing_extensions import NotRequired
from typed_core.validation import validator
from typed_margin_trade.schemas import PerpUniverseItem


class PerpItem(PerpUniverseItem):
  """A perpetual's `meta` universe item with the trading state typed-margin-trade drops."""

  tradingState: NotRequired[str | None]
  """`open`, or `halted` while the venue accepts no orders on the market."""
  venueHalted: NotRequired[bool | None]
  """`true` while the venue halts the market."""


PERP_ITEMS = validator(list[PerpItem])
"""Validates `meta`'s universe, keeping the trading state."""


def halted(item: PerpItem) -> bool:
  """Whether the venue halts the market: `tradingState` `halted` or `venueHalted`."""
  return item.get('tradingState') == 'halted' or bool(item.get('venueHalted'))
