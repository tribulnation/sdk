"""The streams the perpetual markets of one Kraken client share."""

from dataclasses import dataclass, field

from tribulnation.sdk.core import AuthError, Subscription
from tribulnation.sdk.market import Book
from tribulnation.kraken.core import wrap_exceptions

from typed_kraken import Kraken
from typed_kraken.schemas import FuturesExecutionTradeEvent

from .depth import BookDepth
from .perp_streams import fold_perp_books, perp_fills
from .streaming import context


@dataclass(kw_only=True)
class PerpFeeds:
  """Books and own fills over Kraken's unified WebSocket, which takes the Spot API key."""

  client: Kraken
  demo: bool = False
  """The Futures demo environment, which has no WebSocket: its streams are refused."""
  books: dict[tuple[str, BookDepth], Subscription[Book]] = field(
    default_factory=dict[tuple[str, BookDepth], Subscription[Book]]
  )
  executions: Subscription[FuturesExecutionTradeEvent] | None = None

  def check(self):
    """Refuse the demo environment, instead of streaming live data for it.

    Raises:
      NotImplementedError: On the demo environment.
    """
    if self.demo:
      raise NotImplementedError(
        'Kraken has no WebSocket for its Futures demo environment'
      )

  def book(self, symbol: str, depth: BookDepth) -> Subscription[Book]:
    """The shared book of one perpetual at one depth, created on first use."""
    self.check()
    if (symbol, depth) not in self.books:

      @wrap_exceptions
      async def subscribe() -> Subscription.Context[Book]:
        streams = self.client.futures_streams.market_data
        stream = await streams.book([symbol], depth=depth)
        return context(fold_perp_books(stream, depth), stream.unsubscribe)

      self.books[(symbol, depth)] = Subscription(subscribe)
    return self.books[(symbol, depth)]

  def fills(self) -> Subscription[FuturesExecutionTradeEvent]:
    """The shared own fills of every perpetual, created on first use; each market filters
    them by its symbol.

    Raises:
      AuthError: There is no Spot API key.
    """
    self.check()
    if self.client.spot_client.credentials is None:
      raise AuthError(
        'Kraken perpetual fills need the Spot API key of the account (`api_key` and '
        '`private_key`, or KRAKEN_API_KEY and KRAKEN_PRIVATE_KEY) with WebSocket turned '
        'on. The Futures API key cannot stream them.'
      )
    if self.executions is None:

      @wrap_exceptions
      async def subscribe() -> Subscription.Context[FuturesExecutionTradeEvent]:
        stream = await self.client.futures_streams.private.executions(
          snap_orders=False, snap_trades=False
        )
        return context(perp_fills(stream), stream.unsubscribe)

      self.executions = Subscription(subscribe)
    return self.executions
