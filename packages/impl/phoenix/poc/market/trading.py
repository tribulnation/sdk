# %% [markdown]
# # Phoenix `market` PoC: trading
#
# The order half of the SDK `market` surface over `typed_phoenix`. The rules, and how a typed-client issue is reported in `typed-client-issues.md`, are in `.agents/skills/sdk-poc/SKILL.md`.
#
# An order is an instruction for Phoenix's program, in a Solana transaction that this package signs and sends through the user's node. Phoenix has no testnet, so the cells run on a local node: a Solana virtual machine with Phoenix's real programs and copied accounts, where a key made in memory has 20,000 USDC. They refuse any other node. What they prove is the instructions, the program's answers and what is made of them; reading the orders back from Phoenix's API is in `account.py`, on public traders.

# %%
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from itertools import count
from typing_extensions import Any, Awaitable, Callable, Literal, Sequence, TypeVar
from uuid import uuid4
import asyncio
import os
import re
import time

import httpx

from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  BadRequest,
  Error,
  NetworkError,
  NotSupported,
  OpenInterestCapped,
  OrderNotFound,
  OrderRejected,
  RateLimited,
)
from tribulnation.sdk.market import Order, OrderResponse, OrderState, Settings
from tribulnation.sdk.util import wait_final
from typed_phoenix import (
  Instruction,
  OrderFilled,
  OrderPlaced,
  OrderReduced,
  OrderResidualDiscarded,
  OtherEvent,
  Phoenix,
  Receipt,
  SignedTransaction,
  TradeSummary,
)
from typed_phoenix import ApiError as VenueError
from typed_phoenix import AuthError as VenueAuthError
from typed_phoenix import NetworkError as VenueNetworkError
from typed_phoenix import OrderRejected as RejectedEvent
from typed_phoenix import RateLimited as VenueRateLimited
from typed_phoenix import ValidationError as VenueValidationError
from typed_phoenix.core.instructions import trader_account
from typed_phoenix.core.program_errors import PROGRAM_ERRORS
from typed_phoenix.schemas import ExchangeMarket

SOL = 'SOL'
T = TypeVar('T')

# %% [markdown]
# ## Surface
#
# The API calls the mapping uses. The instructions are in `contract.orders`, and signing, sending and following a transaction in `transactions`.

# %%
from sdk_dev.surface import surface

print(surface('typed_phoenix', 'Phoenix', grep=r'^exchange\.get\('))

# %% [markdown]
# ## Setup
#
# `authority` is the wallet; the key is its own or its position authority, which can trade and cannot withdraw. Only a node on this machine is accepted.

# %%
RPC_URL = os.environ['PHOENIX_POC_RPC_URL']
if httpx.URL(RPC_URL).host != '127.0.0.1':
  raise RuntimeError('These cells place orders: run them on a local node only')
client = Phoenix.new(
  private_key=os.environ['PHOENIX_POC_PRIVATE_KEY'],
  authority=os.environ['PHOENIX_POC_AUTHORITY'],
  rpc_url=RPC_URL,
)
exchange = await client.exchange.get()

# %% [markdown]
# ## Ids
#
# As in `account.py`: a resting order is `<price>:<sequence>`, an order that never rested is the signature of its transaction, and a client order id is 32 hexadecimal digits.

# %%
RESTING = re.compile(r'(\d+(?:\.\d+)?):(\d{1,20})')
SIGNATURE = re.compile(r'[1-9A-HJ-NP-Za-km-z]{64,88}')


def order_id(price: Decimal, sequence: int) -> str:
  """The id of an order that rests, from the book's sequence number."""
  return f'{price.normalize():f}:{sequence}'


def parse_id(id: str) -> tuple[Decimal, int] | None:
  """The price and sequence number of a resting order's id; `None` for a signature.

  Raises:
    ValueError: The id is neither.
  """
  if match := RESTING.fullmatch(id):
    price, sequence = Decimal(match[1]), int(match[2])
    if price > 0 and 0 < sequence < 2**64 and order_id(price, sequence) == id:
      return price, sequence
  elif SIGNATURE.fullmatch(id):
    return None
  raise ValueError(f'{id!r} is not a Phoenix order id')


def random_client_order_id() -> str:
  """A fresh client order id."""
  return uuid4().hex


def client_number(client_order_id: str) -> int:
  """The number an order carries for a client order id.

  Raises:
    ValueError: It is not 32 lowercase hexadecimal digits, or is all zeros, which is none.
  """
  if re.fullmatch(r'[0-9a-f]{32}', client_order_id):
    if number := int.from_bytes(bytes.fromhex(client_order_id), 'little'):
      return number
  raise ValueError(
    f'{client_order_id!r}: a Phoenix client order id is 32 lowercase hexadecimal digits, '
    'not all zeros'
  )


# %% [markdown]
# ## Following a transaction
#
# A signed transaction runs at most once, however often it is sent, and dies about a minute after it is signed. So a lost answer is never a guess: the same bytes are sent again until the receipt shows them, or until `expired` proves they can no longer land. A new one is never signed meanwhile.
#
# For a transaction that may have been sent before, the receipt is read first, then `expired`, and it is sent again only if neither settles it. A refusal of the node proves nothing then: the client forgets a sending after some minutes, and the answer to old bytes that did land looks like the refusal of new ones.
#
# What proves that nothing was done is returned, as an error to raise; what is raised here leaves the outcome open. So the caller can tell a dead order from an unknown one.
#
# A transaction asks for the most compute units Solana gives. With the client's default, a quarter over what a simulation used, a large market order fails on the chain when the book gains levels before it lands. Without a priority fee the limit does not change the fee. It also saves the simulation: the node runs the transaction anyway before it passes it on, and refuses one that would fail, unsent and unpaid.
#
# Equal instructions signed in the same block are one transaction, which runs once. A second `cancel_open_orders` would then answer with the receipt of the first, and an order placed in between would still rest. So each transaction asks for a slightly different limit.
#
# Only errors that Phoenix's programs name are `OrderRejected`. The rest of Solana's, such as a wallet without SOL for the fee, are `ApiError`, and a key that is not the position authority is `AuthError`. If neither the receipt nor the expiry can be read, the outcome is unknown: `NetworkError`, with the signature.

# %%
RESEND = 2.0
"""Seconds between two sendings of the same transaction."""
POLL = 0.25
"""Seconds between two reads of the receipt."""
GIVE_UP = 120.0
"""Seconds after which the outcome is left unknown; a transaction expires in about 60 to 90."""
UNITS = 1_399_000
"""Compute units a transaction may use: nearly the most Solana gives."""
numbers = count()
"""Tells apart the transactions of this process."""
PROGRAM_CODES = {
  name for codes in PROGRAM_ERRORS.values() for name, _ in codes.values()
}
"""The errors of Phoenix's own programs."""


class Expired(NetworkError):
  """The transaction never landed and never will: nothing was done, so it can be sent anew."""


def refusal(code: object, message: str) -> Error:
  """The SDK error for a transaction that failed, or would have: it changed nothing."""
  if code == 'OrderOpenInterestCapExceeded':
    return OpenInterestCapped(message)
  elif code in PROGRAM_CODES:
    return OrderRejected(message)
  elif code == 'IncorrectAuthority':
    return AuthError(message)
  else:
    return ApiError(message)


def refused(exc: VenueError, message: str) -> Error:
  """The SDK error for a call that the node refused."""
  if isinstance(exc, VenueRateLimited):
    return RateLimited(message)
  elif isinstance(exc, VenueAuthError):
    return AuthError(message)
  else:
    return refusal(exc.code, message)


async def maybe(call: Awaitable[T]) -> T | None:
  """The answer of a read; `None` when it fails, to be asked again."""
  with suppress(VenueError, VenueNetworkError, VenueValidationError):
    return await call


async def sign(instructions: Sequence[Instruction]) -> SignedTransaction:
  """Sign, without sending. No two are the same transaction."""
  units = UNITS + next(numbers) % 1000
  try:
    return await client.transactions.sign(instructions, compute_unit_limit=units)
  except VenueNetworkError as exc:
    raise NetworkError('Nothing was sent: the node could not be reached') from exc
  except VenueError as exc:
    raise refused(exc, f'Nothing was sent: {exc}') from exc


async def land(signed: SignedTransaction, *, new: bool) -> Receipt | Error:
  """Follow a transaction until it lands, sending it as often as it takes.

  Args:
    signed: The transaction.
    new: Whether it was never sent before, so that a refusal proves it was not sent.

  Returns:
    Its receipt, or the error that proves it did nothing and never will.

  Raises:
    NetworkError: The outcome is unknown. The message has the signature.
  """
  deadline = time.monotonic() + GIVE_UP
  send = new
  while time.monotonic() < deadline:
    if send:
      try:
        await client.transactions.send_signed(signed)
      except VenueNetworkError:
        pass  # may have been sent: only the chain can tell
      except VenueError as exc:
        if new:
          return refused(exc, f'Refused, nothing was sent: {exc}')
    again = time.monotonic() + (RESEND if send else 0)
    while (
      receipt := await maybe(client.transactions.receipt(signed))
    ) is None and time.monotonic() < again:
      await asyncio.sleep(POLL)
    if receipt is not None:
      if (error := receipt.error) is None:
        return receipt
      message = f'{signed.signature} failed on the chain and did nothing: {error}'
      return refusal(error.code, message)
    if await maybe(client.transactions.expired(signed)):
      return Expired(f'{signed.signature} expired without landing: nothing was done')
    send = True
  raise NetworkError(f'Outcome unknown: transaction {signed.signature} may still land')


# %% [markdown]
# ## `place_order`
#
# | SDK | Instruction |
# |---|---|
# | `LIMIT` | `place_limit` |
# | `POST_ONLY` | `place_limit` with `post_only='reject'` |
# | `MARKET` | `place_market`, always with the order's price as the worst one |
#
# Every order gets a client order id, a random one if the caller gives none: it is how the order is found in the events of its transaction.
#
# Phoenix does not refuse a client order id it has seen (checked below), so the process remembers the transaction of each: placing again with the same id follows the first transaction and never signs a second one. The id is free again once it is proven that the first one placed nothing: it was refused, failed on the chain, expired, or landed without placing anything. Calls that share an id wait for one another and get the same answer.
#
# What is remembered is the order as it was read, not the caller's dictionary, which may change later.
#
# The result is read from the events of the transaction. It can also match the resting orders of another trader and hold that trader's `TradeSummary`, so only the account's own summaries count, and only the `OrderPlaced` that repeats the order's own id.

# %%
LISTED = {row['symbol']: row for row in exchange['markets']}


@dataclass(frozen=True, kw_only=True)
class Terms:
  """What an order asks for."""

  symbol: str
  type: Literal['LIMIT', 'POST_ONLY', 'MARKET']
  qty: Decimal
  """Negative to sell."""
  price: Decimal
  reduce_only: bool


@dataclass(kw_only=True)
class Sent:
  """An order this process signed."""

  terms: Terms
  number: int
  """The client order id, as the events repeat it."""
  signed: SignedTransaction
  followed: bool = False
  """Whether it may have been sent."""
  result: OrderResponse | Error | None = None
  """What it did, or why it placed nothing; `None` while that is unknown."""
  lock: asyncio.Lock = field(default_factory=asyncio.Lock)
  """One call at a time follows it."""


sent: dict[str, Sent] = {}
"""By client order id."""


def reduce_only_of(settings: Settings) -> bool:
  """Whether `settings` ask for a reduce-only order.

  Raises:
    ValueError: They are not Phoenix's.
  """
  own: dict[str, Any] = dict(settings).get('phoenix') or {}  # pyright: ignore[reportAssignmentType]
  if own.keys() - {'reduce_only'} or not isinstance(
    own.get('reduce_only', False), bool
  ):
    raise ValueError(f'Phoenix takes only a boolean `reduce_only`, not {own}')
  return own.get('reduce_only', False)


def market_of(symbol: str) -> ExchangeMarket:
  """A market that takes orders on the cross account.

  Raises:
    NotSupported: It takes isolated positions only.
  """
  row = LISTED[symbol]
  if row['isolatedOnly']:
    raise NotSupported(f'Phoenix {symbol} takes isolated positions only')
  return row


def terms_of(symbol: str, order: Order, settings: Settings) -> Terms:
  """What an order asks for.

  Raises:
    ValueError: The settings are not Phoenix's.
    NotSupported: The market takes isolated positions only.
  """
  market_of(symbol)
  return Terms(
    symbol=symbol,
    type=order['type'],
    qty=Decimal(str(order['qty'])),
    price=Decimal(str(order['price'])),
    reduce_only=reduce_only_of(settings),
  )


def build(terms: Terms, *, client_order_id: str) -> Instruction:
  """The instruction of an order. Needs no network.

  Raises:
    BadRequest: The size is zero, the price is not positive, one is off its step, or the
      client order id is not valid.
  """
  qty, price = terms.qty, terms.price
  if not qty.is_finite() or not price.is_finite() or qty == 0 or price <= 0:
    raise BadRequest(f'A Phoenix order needs a size and a positive price: {terms}')
  side, orders = 'bid' if qty > 0 else 'ask', client.contract.orders
  try:
    number = client_number(client_order_id)
    if terms.type == 'MARKET':
      return orders.place_market(
        exchange,
        terms.symbol,
        side=side,
        size=abs(qty),
        price=price,
        reduce_only=terms.reduce_only,
        client_id=number,
      )
    else:
      return orders.place_limit(
        exchange,
        terms.symbol,
        side=side,
        size=abs(qty),
        price=price,
        post_only='reject' if terms.type == 'POST_ONLY' else None,
        reduce_only=terms.reduce_only,
        client_id=number,
      )
  except ValueError as exc:
    raise BadRequest(str(exc)) from exc


def outcome(item: Sent, receipt: Receipt) -> OrderResponse | Error:
  """What an order did, from its events; or an error, when they prove it placed nothing.

  Raises:
    ApiError: This version cannot read the events: the order may rest or have filled.
  """
  signature, events = item.signed.signature, receipt.events[0]
  names = {event.name for event in events if isinstance(event, OtherEvent)}
  if names & {'OrderPlaced', 'OrderRejected', 'TradeSummary', 'Unknown'}:
    raise ApiError(f'{signature} landed, but its events cannot be read: {names}')
  own = trader_account(client.credentials.authority or '')
  filled = sum(
    (e.size for e in events if isinstance(e, TradeSummary) and e.trader == own),
    Decimal(0),
  )
  for event in events:
    if isinstance(event, OrderPlaced) and event.client_id == item.number:
      id = order_id(event.price, event.sequence)
      return OrderResponse(id=id, filled_qty=filled, details=receipt)
  if filled or item.terms.type == 'MARKET':
    return OrderResponse(id=signature, filled_qty=filled, details=receipt)
  for event in events:
    if isinstance(event, RejectedEvent | OrderResidualDiscarded):
      if event.client_id == item.number:
        return OrderRejected(f'{signature} placed nothing: {event.reason}')
  return ApiError(
    f'{signature} landed and Phoenix placed nothing, without a reason: nothing rests or '
    'filled, and the client order id can be used again'
  )


async def follow(key: str, item: Sent) -> OrderResponse:
  """The result of a signed order, once it is known."""
  async with item.lock:
    if item.result is None:
      new, item.followed = not item.followed, True
      landed = await land(item.signed, new=new)
      item.result = outcome(item, landed) if isinstance(landed, Receipt) else landed
      if isinstance(item.result, Error):
        del sent[key]
    if isinstance(item.result, Error):
      raise item.result
    else:
      return item.result


async def place_order(
  symbol: str, order: Order, *, settings: Settings = {}
) -> OrderResponse:
  """Place an order and wait until it lands.

  Raises:
    OrderRejected: Phoenix refused it: nothing rests or filled.
    BadRequest: It is not valid, or its client order id is another order's.
    NetworkError: The outcome is unknown, unless it is `Expired` or says that nothing was
      sent. Placing it again with the same client order id finds out, and never places a
      second one.
  """
  terms = terms_of(symbol, order, settings)
  if (key := order.get('client_order_id')) is None:
    key = random_client_order_id()
  if (item := sent.get(key)) is None:
    signed = await sign([build(terms, client_order_id=key)])
    new = Sent(terms=terms, number=client_number(key), signed=signed)
    # Two calls with one id can both get here: the first to sign is the order.
    item = sent.setdefault(key, new)
  if item.terms != terms:
    raise BadRequest(f'Client order id {key} is already of another order')
  return await follow(key, item)


def limit(qty: str, price: str, id: str | None = None) -> Order:
  """A limit order."""
  return {
    'type': 'LIMIT',
    'qty': Decimal(qty),
    'price': Decimal(price),
    'client_order_id': id,
  }


async def attempt(call: Awaitable[T]) -> T | str:
  """The answer of a call, or its error in one line."""
  try:
    return await call
  except Error as exc:
    return f'{type(exc).__name__}: {str(exc)[:170]}'


# %% [markdown]
# ## `cancel_order` and `cancel_orders`
#
# `cancel` takes the price and sequence number of each order. The program skips one that is not there and still succeeds, so only its `OrderReduced` event proves a cancel: without it the order is `OrderNotFound`. A transaction holds 30.
#
# The id of an order that never rested is a signature. Its receipt says so, or gives the resting order if there is one, which is how an order whose outcome was unknown can be cancelled. Every id is checked before anything is sent.

# %%
BATCH = 30
"""Cancels in one transaction."""


async def receipt_of(signature: str) -> Receipt:
  """The receipt of a transaction that landed.

  Raises:
    NetworkError: The node does not know it.
  """
  signed = SignedTransaction(raw='', signature=signature, last_valid_block_height=0)
  if (receipt := await maybe(client.transactions.receipt(signed))) is None:
    raise NetworkError(
      f'The node does not know transaction {signature}: it may still land'
    )
  return receipt


def placed_in(receipt: Receipt, symbol: str) -> tuple[Decimal, int] | None:
  """The price and sequence number of the order that a transaction left resting."""
  for group in receipt.events:
    for event in group:
      if isinstance(event, OrderPlaced) and event.symbol == symbol:
        return event.price, event.sequence


async def resting(symbol: str, id: str) -> tuple[Decimal, int] | None:
  """The price and sequence number of an order; `None` when it never rested.

  Raises:
    ValueError: The id is not one of Phoenix's.
    NetworkError: It is a signature that the node does not know.
  """
  return parse_id(id) or placed_in(await receipt_of(id), symbol)


async def cancel_orders(symbol: str, ids: Sequence[str]) -> Any:
  """Cancel orders by id. Every transaction is followed to its end, whatever the others do.

  Raises:
    OrderNotFound: Some do not rest, in the message; the others are cancelled.
    ValueError: An id is not one of Phoenix's. Nothing is sent.
    Error: Some may still rest, in the message; the others are cancelled.
  """
  found = {id: await resting(symbol, id) for id in dict.fromkeys(ids)}
  there = [order for order in found.values() if order is not None]
  cancels = [
    client.contract.orders.cancel(exchange, symbol, there[start : start + BATCH])
    for start in range(0, len(there), BATCH)
  ]
  results = await asyncio.gather(
    *[land_one(cancel) for cancel in cancels], return_exceptions=True
  )
  receipts = [result for result in results if isinstance(result, Receipt)]
  failures = [result for result in results if isinstance(result, BaseException)]
  cancelled = {
    (event.price, event.sequence)
    for receipt in receipts
    for event in receipt.events[0]
    if isinstance(event, OrderReduced)
  }
  missing = [id for id, order in found.items() if order not in cancelled]
  if failures:
    unknown = any(isinstance(failure, NetworkError) for failure in failures)
    kind = NetworkError if unknown else ApiError
    reasons = '; '.join(map(str, failures))
    raise kind(
      f'Phoenix {symbol}: not proven cancelled: {missing}: {reasons}'
    ) from failures[0]
  elif missing:
    raise OrderNotFound(f'Phoenix {symbol}: no such resting orders: {missing}')
  return receipts


async def land_one(instruction: Instruction) -> Receipt:
  """Sign one instruction that is not a remembered order, and follow it.

  Raises:
    ApiError: It did nothing. Never `OrderRejected`, which would say that the order to
      cancel is gone.
  """
  landed = await land(await sign([instruction]), new=True)
  if isinstance(landed, Receipt):
    return landed
  elif isinstance(landed, OrderRejected):
    raise ApiError(*landed.args)
  else:
    raise landed


async def cancel_order(symbol: str, id: str) -> Any:
  """Cancel one order; see `cancel_orders`."""
  return await cancel_orders(symbol, [id])


# %% [markdown]
# ## `cancel_open_orders`
#
# `cancel_all`: every order of the cross account in the market, in one transaction. Stop losses and take profits stay.


# %%
async def cancel_open_orders(symbol: str) -> list[str]:
  """Cancel every resting order in a market; the ids cancelled."""
  receipt = await land_one(client.contract.orders.cancel_all(exchange, symbol))
  return [
    order_id(event.price, event.sequence)
    for event in receipt.events[0]
    if isinstance(event, OrderReduced) and event.reason == 'UserRequested'
  ]


# %% [markdown]
# ## `query_order` by signature
#
# `account.py` reads orders that rest or rested, from Phoenix's API: that is `read` here, since the local node has no API. A signature leads to one of these when its transaction left an order resting, which is what the caller of an unknown outcome has to find out. An order that never rested is read from its receipt, whose fill is final. The receipt does not have the size and price that were asked, so this last case works for the orders this process sent; after a restart the answer is `None`, and `trades_history` has the fills.
#
# A signature that the node does not know raises `NetworkError`: it may still land, so `None` would be wrong.
#
# `arrived` is what the API lacks while an order rests: how much of it filled on arrival. `open_orders` in `account.py` adds it.


# %%
Read = Callable[[str, str], Awaitable[OrderState | None]]
"""An order by market and `<price>:<sequence>` id, from the API."""


async def query_order(symbol: str, id: str, *, read: Read) -> OrderState | None:
  """An order, by either kind of id.

  Raises:
    NetworkError: It is a signature that the node does not know.
  """
  if parse_id(id) is not None:
    return await read(symbol, id)
  receipt = await receipt_of(id)
  if (placed := placed_in(receipt, symbol)) is not None:
    return await read(symbol, order_id(*placed))
  known = next((item for item in sent.values() if item.signed.signature == id), None)
  if known is not None and known.terms.symbol == symbol and receipt.error is None:
    if isinstance(result := outcome(known, receipt), OrderResponse):
      terms = known.terms
      return OrderState(
        id=id,
        price=terms.price,
        qty=terms.qty,
        filled_qty=(result.filled_qty or Decimal(0)).copy_sign(terms.qty),
        active=False,
        details=receipt,
      )


def arrived(symbol: str) -> dict[str, Decimal]:
  """What the orders of this process filled on arrival, by id."""
  return {
    result.id: result.filled_qty
    for item in sent.values()
    if item.terms.symbol == symbol
    and isinstance(result := item.result, OrderResponse)
    and result.filled_qty
  }


# %% [markdown]
# ## `place_order` with `confirm`
#
# An order that never rested is final when it lands, so its response is the answer. One that rests is read until it ends: its total fill is what filled on arrival plus what filled while it rested, both in the row that `query_order` reads in `account.py`. Still resting when the time is over, `filled_qty` is `None`.


# %%
async def confirmed(
  symbol: str, response: OrderResponse, confirm: timedelta | None, *, read: Read
) -> OrderResponse:
  """A placement response with the total fill of the order, waiting up to `confirm`."""

  async def total() -> Decimal | None:
    """The unsigned fill, once the order has ended."""
    state = await read(symbol, response.id)
    if state is not None and not state.active:
      return abs(state.filled_qty)

  if parse_id(response.id) is None:
    return response
  else:
    return await wait_final(response, total, confirm)


# %% [markdown]
# ## An order that rests
#
# Far from the market. The response has the id that cancels it and a fill of zero.

# %%
print('best prices on the local book:', await client.contract.views.bbo(exchange, SOL))
bid = await place_order(SOL, limit('0.1', '20'))
ask = await place_order(SOL, limit('-0.1', '300'))
bid.id, bid.filled_qty, ask.id, ask.filled_qty

# %% [markdown]
# ## An order that fills
#
# `MARKET` never rests, so its id is the signature, and `filled_qty` is final.

# %%
buy: Order = {'type': 'MARKET', 'qty': Decimal('0.5'), 'price': Decimal('250')}
filled = await place_order(SOL, buy)
trade = next(e for e in filled.details.events[0] if isinstance(e, TradeSummary))
filled.id, filled.filled_qty, trade.quote / trade.size, trade.fee, trade.position


# %%
async def no_api(symbol: str, id: str) -> OrderState | None:
  """The local node has no API to read a resting order from."""
  raise NotImplementedError


print(await confirmed(SOL, filled, timedelta(seconds=5), read=no_api) == filled)
print(await attempt(query_order(SOL, '1' * 88, read=no_api)))
await query_order(SOL, filled.id, read=no_api)

# %% [markdown]
# ## A market order that cannot fill at its price
#
# The worst price holds: nothing fills, nothing rests, and the answer is a fill of zero, not a rejection.

# %%
await attempt(place_order(SOL, {**buy, 'price': Decimal('20')}))

# %% [markdown]
# ## A limit order that fills in part and rests
#
# It takes the levels up to its price, and what is left rests. The response has the resting order's id and what filled on arrival.

# %%
best = next(e.price for e in filled.details.events[0] if isinstance(e, OrderFilled))
part = await attempt(place_order(SOL, limit('5000', str(best))))
if isinstance(part, OrderResponse):
  placed = next(e for e in part.details.events[0] if isinstance(e, OrderPlaced))
  print(part.id, 'filled', part.filled_qty, 'rests', placed.size, arrived(SOL))
part if isinstance(part, str) else None

# %% [markdown]
# ## Refused before sending
#
# The node runs a transaction before it passes it on. The first four fail there: nothing is sent and no fee is paid. The others never reach the node.

# %%
reduce: Settings = {'phoenix': {'reduce_only': True}}  # pyright: ignore[reportAssignmentType]
isolated = next(s for s, row in LISTED.items() if row['isolatedOnly'])
crossing: Order = {'type': 'POST_ONLY', 'qty': Decimal('0.1'), 'price': Decimal('250')}
for name, call in {
  'post-only that crosses': place_order(SOL, crossing),
  'too large for the margin': place_order(SOL, limit('50000', '20')),
  'reduce-only that would increase': place_order(SOL, buy, settings=reduce),
  'against its own order': place_order(SOL, limit('-1', str(best - 1))),
  'off the tick': place_order(SOL, limit('0.1', '20.001')),
  'zero size': place_order(SOL, limit('0', '20')),
  'not a client order id': place_order(SOL, limit('0.1', '20', 'mine')),
  'isolated-only market': place_order(isolated, limit('1', '1')),
}.items():
  print(f'{name}: {await attempt(call)}')

# %% [markdown]
# ## `cancel_order`
#
# One order, and the others stay. The second time it is not found. An order that never rested is not found either, and nothing that is not an id is sent.

# %%
if isinstance(part, OrderResponse):
  await cancel_order(SOL, part.id)
extra = await place_order(SOL, limit('0.1', '21'))
await cancel_order(SOL, extra.id)
print('again:', await attempt(cancel_order(SOL, extra.id)))
print('never rested:', await attempt(cancel_order(SOL, filled.id)))
print('a signature nobody sent:', await attempt(cancel_order(SOL, '1' * 88)))
for id in ('', '*', '21', '21:', '21:0', '0:0', f'{extra.id} '):
  try:
    await cancel_order(SOL, id)
    print('CANCELLED BY', repr(id))
  except ValueError as exc:
    print(exc)

# %% [markdown]
# ## `cancel_orders` and `cancel_open_orders`
#
# The first two orders still rest, untouched by the cancels above.

# %%
more = [await place_order(SOL, limit('0.1', price)) for price in ('22', '23')]
print(await attempt(cancel_orders(SOL, [more[0].id, extra.id])))
left = await cancel_open_orders(SOL)
sorted(left) == sorted([bid.id, ask.id, more[1].id]), await cancel_open_orders(SOL)

# %% [markdown]
# ## Reduce-only
#
# With a long open, a reduce-only sell larger than the position closes it and stops there. With nothing open it is refused.

# %%
sell: Order = {'type': 'MARKET', 'qty': Decimal('-6000'), 'price': Decimal('20')}
closed = await place_order(SOL, sell, settings=reduce)
trade = next(e for e in closed.details.events[0] if isinstance(e, TradeSummary))
print(closed.filled_qty, 'position left:', trade.position)
await attempt(place_order(SOL, sell, settings=reduce))

# %% [markdown]
# ## Two orders in one call, and equal orders at once
#
# `place_orders` is the SDK's default: each order is its own transaction, sent at once with the others, so each has its own result. A Solana wallet has no counter that puts its transactions in line. Two equal orders are two orders, since each has its own client order id.

# %%
batch = await asyncio.gather(
  *[attempt(place_order(SOL, limit('0.1', '20'))) for _ in range(3)],
  attempt(place_order(SOL, crossing)),
)
print([r if isinstance(r, str) else r.id for r in batch])
len(await cancel_open_orders(SOL))

# %% [markdown]
# ## The same client order id twice
#
# Phoenix takes two orders with one client id (first line). This package does not send the second: placing again gives the first order.

# %%
key = random_client_order_id()
order = limit('0.1', '20', key)
built = build(terms_of(SOL, order, {}), client_order_id=key)
direct = [await land_one(built), await land_one(built)]
print(
  'placed by the program:',
  [len([e for e in r.events[0] if isinstance(e, OrderPlaced)]) for r in direct],
)
once, twice = await place_order(SOL, order), await place_order(SOL, order)
print('placed by the package:', once.id == twice.id)
print(await attempt(place_order(SOL, limit('0.2', '20', key))))
len(await cancel_open_orders(SOL))

# %% [markdown]
# ## `replace_order` and `replace_orders`
#
# The SDK's default: cancel, then place, in two transactions. Phoenix can do both in one, which either happens whole or not at all: when the new order is refused, the old one still rests. The SDK says of `OrderRejected` that the old order is gone, so the default is kept.
#
# As in Pacifica, everything that can be checked without the network is checked before the cancel, so that a wrong size, price, setting or client order id leaves the old order resting. A client order id that was used is refused too, the old order's own included: placing it again would answer with the order just cancelled. After an unknown outcome, `place_order` with the same id finds out what became of the new order.


# %%
async def replace_order(
  symbol: str, id: str, order: Order, *, settings: Settings = {}
) -> OrderResponse:
  """Cancel, then place.

  Raises:
    BadRequest: The new order is not valid, or its client order id was used. Nothing was
      cancelled.
  """
  terms = terms_of(symbol, order, settings)
  key = order.get('client_order_id')
  build(terms, client_order_id=random_client_order_id() if key is None else key)
  if key in sent:
    raise BadRequest(f'Client order id {key} is already of another order')
  with suppress(OrderNotFound):
    await cancel_order(symbol, id)
  return await place_order(symbol, order, settings=settings)


old = await place_order(SOL, limit('0.1', '20'))
new = await replace_order(SOL, old.id, limit('0.2', '21'))
print(old.id, '->', new.id)
print(await attempt(replace_order(SOL, new.id, limit('0.2', '21.001'))))
price, sequence = parse_id(new.id) or (Decimal(0), 0)
both = [
  client.contract.orders.cancel(exchange, SOL, [(price, sequence)]),
  build(terms_of(SOL, crossing, {}), client_order_id=random_client_order_id()),
]
print('in one transaction:', await land(await sign(both), new=True))
await cancel_open_orders(SOL) == [new.id]

# %% [markdown]
# ## Coverage
#
# Status is one of `verified` (executed, real data), `empty` (executed, nothing to show), `blocked` (a typed-client issue), `not supported` (the venue has no such data) or `not attempted`. Here `verified` means on a local node with Phoenix's real programs; no order was placed on Solana.
#
# | method | status | note |
# |---|---|---|
# | `place_order` | verified | `LIMIT`, `POST_ONLY`, `MARKET`, reduce-only, `confirm`; local node |
# | `cancel_order`, `cancel_orders` | verified | by price and sequence number; local node |
# | `cancel_open_orders` | verified | one transaction; local node |
# | `replace_order`, `replace_orders` | verified | the SDK's default, after checking the new order; local node |
# | `query_order` | verified | by signature here, by `<price>:<sequence>` in `account.py` |
# | every other method | | in `public.py` and `account.py` |

# %% [markdown]
# ## Catalogue
#
# Orders return no id that the catalogue translates.
