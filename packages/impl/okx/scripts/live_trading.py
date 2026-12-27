"""Live OKX check: watch the streams, or place minimum-size spot orders.

Not part of the test suite and never run in CI. Run it by hand, from the repository root,
with the key in `OKX_API_KEY`, `OKX_API_SECRET` and `OKX_PASSPHRASE`:

  python packages/impl/okx/scripts/live_trading.py --site eea            # only reads
  python packages/impl/okx/scripts/live_trading.py --site global --public  # without a key
  python packages/impl/okx/scripts/live_trading.py --site eea orders     # REAL ORDERS
  python packages/impl/okx/scripts/live_trading.py --site eea cleanup    # cancels

The reads add to `sdk-dev test market okx` what it leaves out: a minute of each book, the
stream of fills, and the margin figures that spot mode must refuse. They print nothing of
the account's money.

`orders` trades `BTC-USDC` with real money: at most seven orders of up to twice the minimum
size, about 1 USDC traded in all. It rests and cancels a `POST_ONLY` order, sends a batch
with one order that is worth almost nothing, repeats a client order ID, and buys and sells back
with `MARKET`. It stops at the first answer that it does not expect. In the end it always
cancels what is open on the pair, and reads each order, the open orders and the balances
again after more than 10 seconds. Neither a signal nor a closed terminal stops that part. It
does not start with an order open on the pair.

The sale comes right after the purchase, before any check of the fills. If the run stops
between the two, or a purchase fills too little to be sold, the BTC stays in the account:
the end then says `LEFT` and how much, or that it may be left if the balances cannot be read.
`cleanup` does not sell it.

`cleanup` is for a run that died: it cancels every open order of the pair, whoever placed it.

In both, a guard on the client's HTTP requests lets nothing else through that writes.
`cancel_all_after` is not here, since it covers the whole account.
"""

import argparse
import asyncio
import signal
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_UP, Decimal
import json

from typing_extensions import Any, Awaitable, Callable, Literal, Mapping, Sequence
import httpx
from typed_core.http import HttpClient
from typed_okx.core import Site
from typed_okx.trade.schemas import Fill
from tribulnation.okx import OkxMarket
from tribulnation.okx.market.impl.errors import GONE, ID_USED, error_code
from tribulnation.sdk import Error, OrderRejected
from tribulnation.sdk.market import (
  Market,
  Order,
  OrderResponse,
  OrderState,
  PerpMarket,
  SpotMarket,
  Trade,
)

PAIR = 'BTC-USDC'
MARKETS = (f'spot:{PAIR}', 'perp:BTC-USDT-SWAP', 'perp:BTC-USD_UM_XPERP-310404')
BOOK_SECONDS = 60.0
"""How long the reads watch each book."""
LATER = 11.0
"""Seconds before the second look at an order: more than its deadline."""
RECORD_SECONDS = 60.0
"""How long to wait for a fill in OKX's records."""
MOST_ORDERS = 7
"""Every order of a run, refused ones included."""


class Stop(Exception):
  """Something is not as expected: place nothing more."""


def say(text: str):
  """Print, even if the terminal or pipe is gone: that must not stop the cleanup."""
  try:
    print(text)
  except OSError:
    pass


def expect(condition: bool, message: str):
  """Print a pass, or stop."""
  if not condition:
    raise Stop(message)
  print(f'  ok   {message}')


@dataclass
class Guarded(HttpClient):
  """Lets a request through only if it reads, cancels on the pair, or places one of a few
  small orders on it."""

  largest: Decimal = Decimal(0)
  """The largest size of an order: 0 allows none."""
  placed: list[str] = field(default_factory=list[str])
  """The client order IDs sent."""

  async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
    """Check, then send."""
    if method != 'GET':
      body: bytes = kwargs['content']
      rows = body if body.startswith(b'[') else b'[' + body + b']'
      self.check(httpx.URL(url).path, json.loads(rows))
    return await super().request(method, url, **kwargs)

  def check(self, path: str, rows: Sequence[Mapping[str, Any]]):
    """Refuse what this script does not do.

    Raises:
      RuntimeError: The request is not allowed. It was not sent.
    """
    if any(row.get('instId') != PAIR for row in rows):
      raise RuntimeError(f'The guard allows only {PAIR}: {path}')
    elif path in ('/api/v5/trade/order', '/api/v5/trade/batch-orders'):
      for row in rows:
        if row['tdMode'] != 'cash' or row['ordType'] not in ('post_only', 'ioc'):
          raise RuntimeError('The guard does not allow this kind of order')
        if not 0 < Decimal(row['sz']) <= self.largest:
          raise RuntimeError('The guard does not allow this size')
      if len(self.placed) + len(rows) > MOST_ORDERS:
        raise RuntimeError(f'The guard allows only {MOST_ORDERS} orders')
      self.placed += [row['clOrdId'] for row in rows]
    elif path not in (
      '/api/v5/trade/cancel-order',
      '/api/v5/trade/cancel-batch-orders',
    ):
      raise RuntimeError(f'The guard does not allow {path}')


def guard(venue: OkxMarket) -> Guarded:
  """Put the guard on the venue's client, allowing no order yet."""
  guarded = Guarded()
  venue.client.client.http.http = guarded
  return guarded


def describe(exc: BaseException) -> str:
  """An error in one line: its class, OKX's code and its text."""
  text = ' '.join(str(exc).split())
  return f'{type(exc).__name__} code {error_code(exc)}: {text[:300]}'


async def fills_since(market: SpotMarket, start: datetime) -> Sequence[Trade]:
  """The account's fills on the pair."""
  pages = market.trades_history(start, datetime.now(timezone.utc))
  return [fill async for page in pages for fill in page]


async def attempt(name: str, check: Callable[[], Awaitable[str]]) -> bool:
  """Print what a check answers. An error does not end the run."""
  try:
    say(f'  ok   {name}: {await check()}')
  except Exception as exc:
    say(f'  FAIL {name}: {describe(exc)}')
    return False
  return True


async def watched(market: Market) -> str:
  """A minute of the streamed book, and then how far it is from a fetched one."""
  count, end = 0, time.monotonic() + BOOK_SECONDS
  async with market.depth_stream(levels=5) as books:
    async for book in books:
      count += 1
      if book.best_bid.price >= book.best_ask.price:
        raise Stop('the book is crossed')
      if time.monotonic() > end:
        fetched = await market.depth(levels=5)
        gap = abs(fetched.best_bid.price / book.best_bid.price - 1)
        return f'{count} books, the last {gap:.4%} from a fetched one'
  raise Stop('the stream ended')


async def subscribed(market: Market) -> str:
  """The account's fills, without waiting for one."""
  async with market.trades_stream():
    await asyncio.sleep(2)
  return 'subscribed'


async def refused(market: PerpMarket) -> str:
  """What spot mode does not have for a perpetual."""
  for read in (
    market.perp_collateral,
    market.collateral_id,
    market.available_notional,
    market.remaining_position_limit,
  ):
    try:
      await read()
    except NotImplementedError:
      pass
    else:
      raise Stop(f'{read.__name__} answered')
  return 'raise NotImplementedError'


async def reads(site: Site, *, public: bool) -> bool:
  """What `sdk-dev test` does not cover. False when a check failed."""
  passed: list[bool] = []
  async with OkxMarket.new(site=site, public=public) as venue:
    guard(venue)
    for id in MARKETS:
      print(f'\n== {id}')
      market = await venue.market(id)
      passed.append(await attempt('depth_stream', lambda: watched(market)))
      if not public:
        passed.append(await attempt('trades_stream', lambda: subscribed(market)))
        spot_mode = (await venue.account_config())['acctLv'] == '1'
        if spot_mode and id.startswith('perp:'):
          perp = await venue.perp_market(id)
          passed.append(await attempt('margin figures', lambda: refused(perp)))
  return all(passed)


# Orders


@dataclass(kw_only=True)
class Run:
  """One run of real orders on the pair."""

  venue: OkxMarket
  market: SpotMarket
  guarded: Guarded
  started: datetime
  """The pair's fills from here on are the run's."""
  held: Decimal
  """The base balance before the run."""
  ids: list[str] = field(default_factory=list[str])
  """OKX's IDs of the orders it accepted."""

  def order(
    self, type: Literal['POST_ONLY', 'MARKET'], qty: Decimal, price: Decimal
  ) -> Order:
    """An order with a client order ID of its own."""
    id = self.market.random_client_order_id()
    return {'type': type, 'qty': qty, 'price': price, 'client_order_id': id}

  def accepted(self, response: OrderResponse) -> str:
    """Remember an order's ID."""
    self.ids.append(response.id)
    return response.id

  async def show(self, name: str, id: str) -> OrderState | None:
    """Read an order by ID."""
    state = await self.market.query_order(id)
    if state is None:
      print(f'       {name}: not found')
    else:
      print(f'       {name}: active {state.active}, filled {state.filled_qty}')
    return state

  async def seen_resting(self, id: str, client_order_id: str):
    """Measure how soon a new order can be found."""
    start = time.monotonic()
    missing = 0
    while (state := await self.market.query_order(id)) is None:
      missing += 1
      if time.monotonic() - start > 10:
        raise Stop('query_order does not find the order')
      await asyncio.sleep(0.2)
    print(f'       query_order: {time.monotonic() - start:.2f} s, {missing} not found')
    expect(state.active and state.filled_qty == 0, 'the order rests')
    while client_order_id not in [
      order.details['clOrdId'] for order in await self.market.open_orders()
    ]:
      if time.monotonic() - start > 10:
        raise Stop('open_orders does not list the order')
      await asyncio.sleep(0.2)
    print(f'       open_orders: {time.monotonic() - start:.2f} s, by client order id')

  async def rest_and_cancel(self, qty: Decimal, price: Decimal):
    """Rest an order, cancel it twice, and read it at once and later."""
    print('\n== 1. rest and cancel')
    order = self.order('POST_ONLY', qty, price)
    id = self.accepted(await self.market.place_order(order))
    await self.seen_resting(id, order.get('client_order_id') or '')
    await self.market.cancel_order(id)
    try:
      await self.market.cancel_order(id)
      print('       second cancel: accepted')
    except Error as exc:
      if error_code(exc) is None:
        raise
      print(f'       second cancel: {describe(exc)}')
    await self.show('cancelled, at once', id)
    await asyncio.sleep(LATER)
    state = await self.show('cancelled, later', id)
    expect(
      state is not None and not state.active and state.filled_qty == 0,
      'the order is cancelled without a fill',
    )

  async def batch(self, qty: Decimal, price: Decimal, *, tiny: Decimal):
    """Two orders, of which one is worth almost nothing, and cancel what rests."""
    print('\n== 2. a batch, then cancel_open_orders')
    orders = [self.order('POST_ONLY', qty, price), self.order('POST_ONLY', qty, tiny)]
    results = await self.market.place_orders(orders)
    for result in results:
      if isinstance(result, OrderResponse):
        self.accepted(result)
    first, second = results
    if isinstance(first, Exception):
      raise Stop(f'the first order of the batch failed: {describe(first)}')
    if isinstance(second, OrderRejected):
      print(f'       worth almost nothing: {describe(second)}')
    elif isinstance(second, Exception):
      raise Stop(f'the second order of the batch failed: {describe(second)}')
    else:
      print('       worth almost nothing: accepted')
    await self.seen_resting(first.id, orders[0].get('client_order_id') or '')
    print(f'       cancelled {len(await self.market.cancel_open_orders())}')
    await asyncio.sleep(LATER)
    expect(not await self.market.open_orders(), 'nothing is open')

  async def repeat_id(self, qty: Decimal, price: Decimal):
    """A second order under the client order ID of one that rests."""
    print('\n== 3. a client order id twice')
    order = self.order('POST_ONLY', qty, price)
    id = self.accepted(await self.market.place_order(order))
    try:
      self.accepted(await self.market.place_order(order))
    except Error as exc:
      print(f'       second order: {describe(exc)}')
      expect(
        error_code(exc) in ID_USED and not isinstance(exc, OrderRejected),
        'OKX refuses the used id, and it is not OrderRejected',
      )
    else:
      raise Stop('OKX accepted two orders under one client order id')
    await self.market.cancel_order(id)

  async def recorded(
    self, name: str, read: Callable[[], Awaitable[Sequence[Fill]]], trade_id: str
  ):
    """Measure how soon a fill is in one of OKX's two records. A failed read does not stop the
    run."""
    start = time.monotonic()
    while time.monotonic() - start < RECORD_SECONDS:
      try:
        if trade_id in [row['tradeId'] for row in await read()]:
          print(f'       {name}: {time.monotonic() - start:.1f} s')
          return
      except Exception as exc:
        print(f'       {name}: {describe(exc)}')
      await asyncio.sleep(1)
    print(f'       {name}: not in {RECORD_SECONDS:.0f} s')

  async def bought(self) -> Decimal:
    """What the run added to the base balance, once OKX shows it. Fees are taken off. A
    failed read does not stop the run."""
    for _ in range(10):
      try:
        added = (await self.market.balances()).base.total - self.held
        if added > 0:
          return added
      except Error as exc:
        print(f'       balances: {describe(exc)}')
      await asyncio.sleep(1)
    raise Stop('the balance does not show what was bought')

  async def buy_and_sell(self, qty: Decimal):
    """Buy with `MARKET`, sell what was bought, and only then check the records."""
    print('\n== 4. buy with MARKET')
    rules = await self.market.rules()
    book = await self.market.depth(levels=1)
    if book.best_ask.qty < 5 * qty:
      print('       skipped: the best ask is too small to fill the order at once')
      return
    async with self.market.trades_stream() as stream:
      buy = await self.market.place_order(
        self.order('MARKET', qty, book.best_ask.price * Decimal('1.002')),
        confirm=timedelta(seconds=5),
      )
      self.accepted(buy)
      print(f'       confirmed filled_qty: {buy.filled_qty}')

      print('\n== 5. sell it back')
      left = min(await self.bought(), qty).quantize(rules.step_size, ROUND_DOWN)
      if rules.fixed_min_qty is not None and left < rules.fixed_min_qty:
        raise Stop(f'{left} is below the minimum size and cannot be sold')
      bid = (await self.market.depth(levels=1)).best_bid.price
      sale = await self.market.place_order(
        self.order('MARKET', -left, bid * Decimal('0.998')),
        confirm=timedelta(seconds=5),
      )
      self.accepted(sale)
      expect(buy.filled_qty == qty and sale.filled_qty == left, 'both are filled')

      print('\n== 6. the fills')
      fills: list[Trade] = []

      async def collect():
        """Every fill of the two orders, each of which can have several."""
        async for fill in stream:
          fills.append(fill)
          if sum(abs(f.qty) for f in fills) >= qty + left:
            return

      try:
        await asyncio.wait_for(collect(), 10)
      except asyncio.TimeoutError:
        raise Stop(f'the stream sent only {len(fills)} fills in 10 s') from None
    for fill in fills:
      print(f'       streamed {fill.qty}, fee {fill.fee}, maker {fill.maker}')
    trade, trade_id = self.venue.client.trade, fills[-1].id or ''
    await asyncio.gather(
      self.recorded(
        'fills', lambda: trade.fills(inst_type='SPOT', inst_id=PAIR), trade_id
      ),
      self.recorded(
        'fills_history', lambda: trade.fills_history('SPOT', inst_id=PAIR), trade_id
      ),
    )

    def facts(rows: Sequence[Trade]):
      """What the stream and the records must agree on, by trade ID."""
      return {f.id: (f.order_id, f.qty, f.price, f.fee, f.maker) for f in rows}

    expect(
      facts(await fills_since(self.market, self.started)) == facts(fills),
      'trades_history has the same fills as the stream',
    )
    for name, order in (('bought', buy), ('sold', sale)):
      await self.show(f'{name}, at once', order.id)
    await asyncio.sleep(LATER)
    for name, order in (('bought', buy), ('sold', sale)):
      await self.show(f'{name}, later', order.id)

  async def finish(self) -> bool:
    """Cancel, look again after the last deadline, and say what is left. True when nothing
    is open. Each part runs whatever the others do."""
    say('\n== end')

    async def cancel() -> str:
      """Each order by its ID: `open_orders` may miss one."""
      results = await self.market.cancel_orders(self.ids)
      failed = [
        r for r in results if isinstance(r, Error) and error_code(r) not in GONE
      ]
      if failed:
        raise failed[0]
      return f'{len(results)} orders'

    await attempt('cancel by id', cancel)
    clean = await cancel_and_check(self.market)

    async def orders() -> str:
      """Each order by its ID."""
      states = [await self.market.query_order(id) for id in self.ids]
      if any(state is not None and state.active for state in states):
        raise Stop('an order is active')
      return f'{len(states)} accepted of {len(self.guarded.placed)} sent, none active'

    async def fills() -> str:
      """What was traded."""
      rows = await fills_since(self.market, self.started)
      return f'{len(rows)} fills, net {sum((row.qty for row in rows), Decimal(0))}'

    return all(
      [clean, await attempt('orders by id', orders), await attempt('fills', fills)]
    )


async def cancel_and_check(market: SpotMarket) -> bool:
  """Cancel what is open on the pair, and look again later. True when nothing is open."""

  async def cancel() -> str:
    """Raises unless every cancel was accepted."""
    return f'{len(await market.cancel_open_orders())} cancelled'

  async def none_open() -> str:
    """Raises when one is open."""
    if left := await market.open_orders():
      raise Stop(f'{len(left)} orders are STILL OPEN')
    return 'none'

  await attempt('cancel_open_orders', cancel)
  await asyncio.sleep(LATER)
  if await attempt('open orders', none_open):
    return True
  await attempt('cancel_open_orders', cancel)
  await asyncio.sleep(LATER)
  await attempt('open orders', none_open)
  return False


async def orders(site: Site) -> bool:
  """The run of real orders. False when it stopped or left something open."""
  async with OkxMarket.new(site=site) as venue:
    guarded = guard(venue)
    market = await venue.spot_market(f'spot:{PAIR}')
    print('\n== 0. before')
    asked = datetime.now(timezone.utc)
    [server] = await venue.client.public.time()
    answered = datetime.now(timezone.utc)
    second = timedelta(seconds=1)
    expect(asked - second < server['ts'] < answered + second, 'the clock is right')
    rules, book = await market.rules(refetch=True), await market.depth(levels=1)
    if rules.fixed_min_qty is None:
      raise Stop('the pair has no minimum size')
    minimum, bid = rules.fixed_min_qty, book.best_bid.price
    # A little over the minimum, so that what is left after the fee can be sold.
    qty = (minimum * Decimal('1.1')).quantize(rules.step_size, ROUND_UP)
    expect(not await market.open_orders(), 'no order is open on the pair')
    before = await market.balances()
    expect(before.quote.free > 3 * qty * bid, 'there is enough to buy with')
    guarded.largest = 2 * minimum
    low = rules.trunc_price(bid * Decimal('0.9'))
    tiny = rules.trunc_price(bid * Decimal('0.02'))
    run = Run(
      venue=venue,
      market=market,
      guarded=guarded,
      started=server['ts'],
      held=before.base.total,
    )
    passed = False
    try:
      await run.rest_and_cancel(minimum, low)
      await run.batch(minimum, low, tiny=tiny)
      await run.repeat_id(minimum, low)
      await run.buy_and_sell(qty)
      passed = True
    except Exception as exc:
      print(f'  STOP {describe(exc)}')
    finally:
      guarded.largest = Decimal(0)
      for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        asyncio.get_running_loop().add_signal_handler(
          sig, say, '       signal ignored: cleaning up'
        )
      clean = await run.finish()

      async def change() -> str:
        """What the run cost. Raises when more is left than the rounding of the sale."""
        try:
          after = await market.balances()
        except Error as exc:
          raise Stop(
            f'{rules.base} may be LEFT: the net of the fills above says. {describe(exc)}'
          ) from exc
        base = after.base.total - before.base.total
        quote = after.quote.total - before.quote.total
        text = f'{base} {rules.base}, {quote} {rules.quote}'
        if base >= rules.step_size:
          raise Stop(f'{text}. LEFT: {base} {rules.base} bought and NOT SOLD')
        return text

      sold = await attempt('change of the balances', change)
    return passed and clean and sold


async def cleanup(site: Site) -> bool:
  """Cancel what a dead run left. False when something is still open."""
  async with OkxMarket.new(site=site) as venue:
    guard(venue)
    market = await venue.spot_market(f'spot:{PAIR}')
    say('\n== cleanup')
    clean = await cancel_and_check(market)
    balances = await market.balances()
    held = balances.base.free < balances.base.total
    held = held or balances.quote.free < balances.quote.total
    print(f'       money is held: {held}')
    return clean


async def main() -> bool:
  """Run one command. A signal cancels it; `orders` still cleans up, and ignores more."""
  parser = argparse.ArgumentParser(description='Live OKX check.')
  parser.add_argument(
    'command', choices=['reads', 'orders', 'cleanup'], nargs='?', default='reads'
  )
  parser.add_argument('--site', choices=['global', 'eea', 'us', 'tr'], required=True)
  parser.add_argument('--public', action='store_true', help='read without a key')
  args = parser.parse_args()
  task = asyncio.current_task()
  if task is not None:
    for sig in (signal.SIGTERM, signal.SIGHUP):
      asyncio.get_running_loop().add_signal_handler(sig, task.cancel)
  if args.command == 'orders':
    passed = await orders(args.site)
  elif args.command == 'cleanup':
    passed = await cleanup(args.site)
  else:
    passed = await reads(args.site, public=args.public)
  print('\nall passed' if passed else '\nNOT all passed: read the lines above')
  return passed


if __name__ == '__main__':
  sys.exit(0 if asyncio.run(main()) else 1)
