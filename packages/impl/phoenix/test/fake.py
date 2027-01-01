"""A stand-in for the Phoenix client: rows shaped as its answers, two markets and one
wallet."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from solders.keypair import Keypair
from solders.pubkey import Pubkey
from typing_extensions import Any
from typed_core import PaginatedResponse
from typed_core.util import Stream, StreamManager
from typed_phoenix import Phoenix
from tribulnation.phoenix import PhoenixMarket, Report
from tribulnation.phoenix.core import Shared
from tribulnation.phoenix.market.markets import PhoenixPerpMarket

from .chain import Chain

Row = dict[str, Any]

T0 = datetime(2026, 12, 23, 10, 20, tzinfo=timezone.utc)
SECOND, HOUR = timedelta(seconds=1), timedelta(hours=1)
WALLET = 'wallet'
BOOK = 2**64 - 1
KEY = Keypair.from_seed(bytes(32))
"""A key made up for the tests."""


def account(number: int) -> str:
  """A made-up Solana address."""
  return str(Pubkey.from_bytes(bytes([number] * 32)))


KEYS: Row = {
  'globalConfig': account(1),
  'perpAssetMap': account(2),
  'globalTraderIndex': [account(3)],
  'activeTraderBuffer': [account(4)],
}
"""The exchange's own accounts that orders name."""


def ui(value: str) -> Row:
  """An amount as the margin gives it."""
  return {'ui': Decimal(value)}


def market(symbol: str, **overrides: Any) -> Row:
  """A market with 2 decimals of size, a tick of 0.01 and leverage of 20, or 10 for more
  than 100 units."""
  row: Row = {
    'symbol': symbol,
    'assetId': 1,
    'marketPubkey': account(5),
    'splinePubkey': account(6),
    'marketStatus': 'active',
    'isolatedOnly': False,
    'tickSize': 100,
    'baseLotsDecimals': 2,
    'makerFee': Decimal('0.0001'),
    'takerFee': Decimal('0.0004'),
    'fundingIntervalSeconds': 3600,
    'openInterestCapBaseLots': 100_000,
    'leverageTiers': [
      {'maxLeverage': Decimal(10), 'maxSizeBaseLots': 50_000},
      {'maxLeverage': Decimal(20), 'maxSizeBaseLots': 10_000},
    ],
  }
  return row | overrides


def stats(symbol: str) -> Row:
  """A market's statistics."""
  return {
    'symbol': symbol,
    'timestamp_ms': T0,
    'oracle_price': Decimal(100),
    'mark_price': Decimal(101),
    'current_funding_rate': Decimal('0.005'),
    'open_interest': Decimal(900),
    'day_volume_base': Decimal(50),
    'day_volume_usd': Decimal(5000),
  }


def resting(price: str, sequence: int, *, side: str = 'bid', **overrides: Any) -> Row:
  """An order of 5 units that rests, 2 of them filled."""
  row: Row = {
    'orderSequenceNumber': sequence,
    'side': side,
    'priceUsd': Decimal(price),
    'initialSizeLots': 500,
    'sizeRemainingLots': 300,
    'reduceOnly': False,
    'status': 'open',
  }
  return row | overrides


def subaccount(index: int = 0, **overrides: Any) -> Row:
  """An account with 1,000 USDC, long 3 SOL."""
  position = {
    'positionValue': ui('303'),
    'liquidationPrice': ui('40.5'),
  }
  row: Row = {
    'subaccountIndex': index,
    'collateral': 1_000_000_000,
    'positions': [
      {'symbol': 'SOL', 'basePositionLots': 300, 'entryPriceUsd': Decimal(90)}
    ],
    'orders': [],
    'margin': {
      'effectiveCollateral': ui('1010'),
      'initialMargin': ui('60'),
      'maintenanceMargin': ui('30'),
      'positions': {'SOL': position},
    },
  }
  return row | overrides


def order(
  sequence: int | None, *, slot: int, created: datetime, **overrides: Any
) -> Row:
  """A buy of 5 SOL at 100: 1 filled on arrival and 2 while it rested, then cancelled an
  hour after. Without a sequence number, it never rested.

  Args:
    sequence: The number the histories give it.
    slot: Where its instruction ran.
    created: When it was sent.
  """
  row: Row = {
    'traderPdaIndex': 0,
    'traderSubaccountIndex': 0,
    'marketSymbol': 'SOL',
    'createdAt': created,
    'intended': {'baseQty': Decimal(5), 'clientOrderId': f'client-{slot}'},
    'fillBeforePlacement': {'totalBaseQtyFilled': Decimal(1)},
    'slot': slot,
    'slotIndex': 1,
    'instructionIndex': 2,
  }
  if sequence is not None:
    row['placedOrder'] = {
      'orderSequenceNumber': sequence,
      'side': 'buy',
      'price': Decimal(100),
    }
    row['currentOrderState'] = {
      'side': 'buy',
      'price': Decimal('100.00'),
      'filledBaseQty': Decimal(2),
      'orderStatus': 'cancelled',
      'cancelledAt': created + HOUR,
      'lastFillAt': None,
    }
  return row | overrides


def trade(time: datetime, *, slot: int, **overrides: Any) -> Row:
  """A taker buy of 1 SOL."""
  row: Row = {
    'fillId': f'fill-{slot}',
    'marketSymbol': 'SOL',
    'signature': f'signature-{slot}',
    'timestamp': time,
    'slot': slot,
    'slotIndex': 1,
    'instructionIndex': 2,
    'baseLotsBefore': Decimal(9),
    'baseLotsAfter': Decimal(10),
    'baseLotsDelta': Decimal(1),
    'price': Decimal('100.10000000000001'),
    'fees': Decimal('0.04'),
    'liquidity': 'taker',
  }
  return row | overrides


def pages(*found: list[Row] | Exception) -> Callable[..., PaginatedResponse[Row, str]]:
  """A `_paged` method that answers these pages, then ends; an exception is raised."""

  def start(**kwargs: Any) -> PaginatedResponse[Row, str]:
    """Start one walk."""

    async def next(cursor: str) -> tuple[list[Row], str | None]:
      """The page at `cursor`."""
      index = int(cursor)
      page = found[index] if found else []
      if isinstance(page, Exception):
        raise page
      return page, str(index + 1) if index + 1 < len(found) else None

    return PaginatedResponse('0', next)

  return start


def answer(value: Any) -> Callable[..., Awaitable[Any]]:
  """A method that always answers `value`."""

  async def method(*args: Any, **kwargs: Any) -> Any:
    """The answer, whatever was asked."""
    return value

  return method


class Feed:
  """One channel: counts its subscriptions and gives what is pushed."""

  def __init__(self):
    self.opened = 0
    self.closed = 0
    self.queue = asyncio.Queue[Row | Exception]()

  def manager(self, *args: Any, **kwargs: Any) -> StreamManager[Row, None, None]:
    """The client's subscription; an exception pushed ends it."""

    async def messages() -> AsyncIterator[Row]:
      """What was pushed."""
      while True:
        message = await self.queue.get()
        if isinstance(message, Exception):
          raise message
        yield message

    async def unsubscribe():
      """Count the unsubscription."""
      self.closed += 1

    async def connect() -> Stream[Row, None, None]:
      """Count the subscription."""
      self.opened += 1
      return Stream(None, messages(), unsubscribe)

    return StreamManager(connect)


class Venue:
  """The fake client's parts, each to be replaced by the test that needs another."""

  def __init__(self, *accounts: Row, markets: list[Row] | None = None):
    listed = [market('SOL'), market('kBONK')] if markets is None else markets
    self.exchange = SimpleNamespace(
      get=answer({'keys': KEYS, 'markets': listed}),
      latest_stats=answer({'markets': [stats(row['symbol']) for row in listed]}),
      orderbook=answer(
        {
          'bids': [(Decimal(99), Decimal(1)), (Decimal(98), Decimal(2))],
          'asks': [(Decimal(100), Decimal(3)), (Decimal(101), Decimal(4))],
        }
      ),
    )
    self.capabilities: Row = {'riskIncreasingTrade': {'immediate': True}}
    snapshot: Row = {
      'capabilities': {'state': 'active', 'capabilities': self.capabilities},
      'makerFeeOverrideMultiplier': Decimal('0.5'),
      'takerFeeOverrideMultiplier': Decimal(1),
      'subaccounts': list(accounts),
    }
    self.trader = SimpleNamespace(
      state=answer({'snapshot': snapshot}),
      orders_v2_paged=pages(),
      trades_v2_paged=pages(),
      funding_history_paged=pages(),
    )
    self.book, self.updates = Feed(), Feed()
    self.streams = SimpleNamespace(
      l2_book=self.book.manager, trader_state=self.updates.manager
    )

  def shared(self, client: Phoenix, address: str | None) -> Shared:
    """The owner of a client whose API is this one, for one wallet."""
    vars(client).update(
      exchange=self.exchange, trader=self.trader, streams=self.streams
    )
    return Shared(client=client, address=address)

  def market(self, address: str | None = WALLET) -> PhoenixMarket:
    """The market surface over the fake API, without a key or a node."""
    return PhoenixMarket(shared=self.shared(Phoenix.new(public=True), address))

  def report(self) -> Report:
    """The report over the fake API."""
    return Report(shared=self.shared(Phoenix.new(public=True), WALLET))


@dataclass(frozen=True, kw_only=True)
class Trading:
  """A fake API, and a node on this machine that orders go through."""

  venue: Venue
  chain: Chain
  url: str

  def market(self, key: Keypair = KEY, *, wallet: str | None = None):
    """SOL with a key: a new client, which remembers nothing of the others.

    Args:
      key: The key that signs.
      wallet: The wallet, when the key is only its position authority.
    """
    wallet = wallet or str(key.pubkey())
    client = Phoenix.new(private_key=str(key), authority=wallet, rpc_url=self.url)
    return PhoenixPerpMarket(shared=self.venue.shared(client, wallet), symbol='SOL')
