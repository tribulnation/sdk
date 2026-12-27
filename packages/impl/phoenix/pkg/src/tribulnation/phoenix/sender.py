"""Signs Phoenix transactions, sends them through the user's node, follows each to its end,
and remembers the orders among them.

Nothing here imports `core`, which owns the sender.
"""

from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from itertools import count
import asyncio
import logging
import time

from typing_extensions import Awaitable, Literal, TypeVar
from typed_phoenix import (
  ApiError as ClientApiError,
  AuthError as ClientAuthError,
  Instruction,
  NetworkError as ClientNetworkError,
  Phoenix,
  RateLimited as ClientRateLimited,
  Receipt,
  SignedTransaction,
  ValidationError as ClientValidationError,
)
from typed_phoenix.core.instructions import ETERNAL
from typed_phoenix.core.program_errors import PROGRAM_ERRORS
from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  Error,
  NetworkError,
  OpenInterestCapped,
  OrderRejected,
  RateLimited,
  exception_wrapper,
)
from tribulnation.sdk.market import OrderResponse

log = logging.getLogger(__name__)
T = TypeVar('T')

RESEND = 2.0
"""Seconds between two sendings of the same transaction."""
POLL = 0.25
"""Seconds between two reads of its receipt."""
GIVE_UP = 120.0
"""Seconds after which the outcome is left unknown. A transaction expires in 60 to 90."""
KEEP = 24 * 3600.0
"""Seconds an order is remembered once its outcome is known."""
UNITS = 1_399_000
"""Compute units a transaction may use, nearly the most Solana gives: a market order needs
more when the book gains levels before it lands. The fee does not depend on it."""
REJECTIONS = frozenset(name for name, _ in PROGRAM_ERRORS[ETERNAL].values())
"""The errors of Phoenix's exchange program."""
numbers = count()
"""Tells apart the transactions of this process."""


class Expired(NetworkError):
  """The transaction never landed and never will: nothing was done, so it is safe to place
  the order again."""


def refusal(code: object, message: str) -> Error:
  """The error for a transaction that failed, or would have: it changed nothing. Only
  Phoenix's own errors are rejections."""
  if code == 'OrderOpenInterestCapExceeded':
    return OpenInterestCapped(message)
  elif code in REJECTIONS:
    return OrderRejected(message)
  elif code == 'IncorrectAuthority':
    return AuthError(message)
  else:
    return ApiError(message)


def refused(exc: ClientApiError, message: str) -> Error:
  """The error for a call that the node refused."""
  if isinstance(exc, ClientRateLimited):
    return RateLimited(message)
  elif isinstance(exc, ClientAuthError):
    return AuthError(message)
  else:
    return refusal(exc.code, message)


async def maybe(call: Awaitable[T]) -> T | None:
  """The answer of a read; `None` when it fails, to be asked again."""
  with suppress(ClientApiError, ClientNetworkError, ClientValidationError):
    return await call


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
  """An order that was signed here."""

  client_order_id: str
  terms: Terms
  signed: SignedTransaction
  signed_at: float = field(default_factory=time.monotonic)
  signed_on: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
  """The same by the clock on the wall."""
  followed: bool = False
  """Whether it may have been sent."""
  result: OrderResponse | Error | None = None
  """What it did, or why it placed nothing; `None` while that is unknown."""
  lock: asyncio.Lock = field(default_factory=asyncio.Lock)
  """Held by the one call that follows it."""


@dataclass(kw_only=True)
class Sender:
  """The transactions of one key.

  A signed transaction runs at most once, however often it is sent, and expires about a
  minute later. So while its outcome is open the same bytes are sent again, and a new one is
  never signed in its place.
  """

  client: Phoenix = field(repr=False)
  sent: dict[str, Sent] = field(default_factory=dict[str, Sent])
  """Orders by client order id: those that placed something, and those whose outcome is
  unknown."""
  found: dict[str, Sent] = field(default_factory=dict[str, Sent])
  """The same orders by the signature of their transaction, and by order id."""
  settled: deque[tuple[float, Sent]] = field(default_factory=deque[tuple[float, Sent]])
  """When each outcome became known, oldest first."""

  def remember(self, order: Sent) -> Sent:
    """Keep an order before it is sent, and drop those known for over `KEEP`. Returns the
    one to follow: the first signed under its client order id."""
    while self.settled and self.settled[0][0] < time.monotonic() - KEEP:
      self.forget(self.settled.popleft()[1])
    first = self.sent.setdefault(order.client_order_id, order)
    if first is order:
      self.found[order.signed.signature] = order
      log.info(
        'Phoenix order %s: transaction %s',
        order.client_order_id,
        order.signed.signature,
      )
    return first

  def settle(self, order: Sent, result: OrderResponse | Error):
    """Note what an order did. One that placed nothing frees its client order id."""
    order.result = result
    if isinstance(result, Error):
      self.forget(order)
    else:
      self.found[result.id] = order
      self.settled.append((time.monotonic(), order))

  def forget(self, order: Sent):
    """Drop an order."""
    del self.sent[order.client_order_id]
    del self.found[order.signed.signature]
    if isinstance(order.result, OrderResponse):
      self.found.pop(order.result.id, None)

  def filled_on_arrival(self, id: str) -> Decimal:
    """What an order that rests filled before it did, unsigned; zero when it was not sent
    here."""
    order = self.found.get(id)
    if order is not None and isinstance(order.result, OrderResponse):
      return order.result.filled_qty or Decimal(0)
    else:
      return Decimal(0)

  @exception_wrapper()
  async def sign(self, instruction: Instruction) -> SignedTransaction:
    """Sign, without sending. Each asks for its own number of compute units: equal ones
    signed in the same block would be one transaction, and run once.

    Raises:
      NetworkError: The node did not answer. Nothing was sent.
      ApiError: The node refused. Nothing was sent.
    """
    units = UNITS + next(numbers) % 1000
    try:
      return await self.client.transactions.sign(instruction, compute_unit_limit=units)
    except (ClientNetworkError, ClientValidationError) as exc:
      raise NetworkError(f'Nothing was sent: {exc}') from exc
    except ClientApiError as exc:
      raise refused(exc, f'Nothing was sent: {exc}') from exc

  async def land(self, signed: SignedTransaction, *, new: bool) -> Receipt | Error:
    """Follow a transaction until it lands, sending it as often as it takes.

    Args:
      signed: The transaction.
      new: Whether it was never sent before. Then a refusal of the node proves that it was
        not sent; otherwise it proves nothing, and the receipt is read first.

    Returns:
      Its receipt, or the error that proves that it did nothing and never will.

    Raises:
      NetworkError: The outcome is unknown.
    """
    transactions = self.client.transactions
    deadline = time.monotonic() + GIVE_UP
    send = new
    while time.monotonic() < deadline:
      if send:
        try:
          await transactions.send_signed(signed)
        except ClientNetworkError:
          pass  # It may have been sent: only the chain can tell.
        except ClientApiError as exc:
          if new:
            return refused(exc, f'Refused, nothing was sent: {exc}')
      again = time.monotonic() + (RESEND if send else 0)
      while (
        receipt := await maybe(transactions.receipt(signed))
      ) is None and time.monotonic() < again:
        await asyncio.sleep(POLL)
      if receipt is not None:
        if receipt.error is None:
          return receipt
        message = (
          f'{signed.signature} failed on the chain and did nothing: {receipt.error}'
        )
        return refusal(receipt.error.code, message)
      if await maybe(transactions.expired(signed)):
        return Expired(f'{signed.signature} expired without landing: nothing was done')
      send = True
    raise NetworkError(
      f'Outcome unknown: transaction {signed.signature} may still land'
    )

  async def run(self, instruction: Instruction) -> Receipt:
    """Sign and follow an instruction that places no order.

    Raises:
      ApiError: It did nothing. Never `OrderRejected`, which would say that an order to
        cancel is gone.
      NetworkError: It did nothing if it says so; otherwise its outcome is unknown.
    """
    landed = await self.land(await self.sign(instruction), new=True)
    if isinstance(landed, OrderRejected):
      raise ApiError(*landed.args)
    elif isinstance(landed, Error):
      raise landed
    else:
      return landed

  @exception_wrapper()
  async def receipt(self, signature: str) -> Receipt:
    """The receipt of a transaction, whoever sent it.

    Raises:
      AuthError: There is no node.
      NetworkError: The node does not know it.
    """
    if self.client.transactions.node.url is None:
      raise AuthError(
        "A signature is looked up in the user's Solana node: configure its `rpc_url`"
      )
    signed = SignedTransaction(raw='', signature=signature, last_valid_block_height=0)
    receipt = await self.client.transactions.receipt(signed)
    if receipt is None:
      raise NetworkError(
        f'The node does not know transaction {signature}: it may still land'
      )
    return receipt
