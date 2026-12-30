"""A stand-in for Solana: a node that takes signed transactions, and an exchange program that
runs the orders and cancels in them and logs its events as Phoenix's does."""

import json
import threading
from base64 import b64decode
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from struct import pack, unpack_from

from solders.pubkey import Pubkey
from solders.transaction import VersionedTransaction
from typing_extensions import Any
from typed_phoenix.core.event_log import (
  DISCARDED,
  EVENT_NAMES,
  HEADER,
  LOG,
  LOG_EVENT_LENGTHS,
  PLACED,
  REDUCED,
  REJECTED,
  SUMMARY,
)
from typed_phoenix.core.instructions import (
  COMPUTE_BUDGET,
  ETERNAL,
  discriminator,
  trader_account,
)
from typed_phoenix.core.program_errors import PROGRAM_ERRORS

Json = dict[str, Any]
Reply = Json | int
"""The `result` or `error` of a call, or the HTTP status that refuses it."""
Fault = Callable[[str, list[Any]], Reply | None]
"""What the node answers instead of the truth, or `None` to answer it."""

CODES = {name: code for code, (name, _) in PROGRAM_ERRORS[ETERNAL].items()}
"""The exchange's errors."""
DIGITS = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'
LIFE = 150
"""Blocks in which a signed transaction can land."""


def base58(data: bytes) -> str:
  """The base58 of some bytes that do not start with a zero."""
  number, text = int.from_bytes(data, 'big'), ''
  while number:
    number, digit = divmod(number, 58)
    text = DIGITS[digit] + text
  return text


def signature_of(raw: str) -> str:
  """What identifies a signed transaction, whose signature is checked."""
  transaction = VersionedTransaction.from_bytes(b64decode(raw))
  assert all(transaction.verify_with_results())
  return str(transaction.signatures[0])


def program_error(name: str) -> Json:
  """The answer to a transaction that Phoenix's program would fail."""
  code = CODES[name]
  logs = [f'Program {ETERNAL} failed: custom program error: {hex(code)}']
  return node_error({'InstructionError': [0, {'Custom': code}]}, logs)


def node_error(err: object, logs: Sequence[str] = ()) -> Json:
  """The answer to a transaction whose trial run fails."""
  data: Json = {'err': err, 'logs': list(logs)}
  return {'error': {'code': -32002, 'message': 'Simulation failed', 'data': data}}


def event(name: str, body: bytes) -> bytes:
  """An event, by the byte it starts with."""
  return bytes([EVENT_NAMES.index(name)]) + body


def summary(trader: str, *, side: int, lots: int) -> bytes:
  """What a trader account traded in all."""
  key = bytes(Pubkey.from_string(trader))
  return event(
    'TradeSummary', SUMMARY.pack(key, 0, 0, side, lots, 0, 0, lots, 0, 10**9)
  )


def placed(client: bytes, sequence: int, *, ticks: int, lots: int) -> bytes:
  """What went to rest, negative to sell."""
  return event('OrderPlaced', PLACED.pack(0, 0, sequence, 0, client, ticks, lots, 0, 0))


@dataclass(frozen=True, kw_only=True)
class Ordered:
  """An order as its instruction asks for it."""

  market: bool
  side: int
  """0 to buy, 1 to sell."""
  ticks: int
  lots: int
  post_only: bool
  client: bytes
  reduce_only: bool
  last_slot: int | None


def parse_order(data: bytes) -> Ordered:
  """Read the packet of an order. A market order always has a worst price."""
  kind, side = data[0], data[1]
  if kind == 2:
    has_price, ticks, lots = unpack_from('<BQQ', data, 2)
    assert has_price
    client, tail = data[38:54], data[54:]
  else:
    ticks, lots = unpack_from('<QQ', data, 2)
    client, tail = (data[18:34], data[35:]) if kind == 0 else (data[20:36], data[36:])
  return Ordered(
    market=kind == 2,
    side=side,
    ticks=ticks,
    lots=lots,
    post_only=kind == 0,
    client=client,
    reduce_only=data[-2] == 128,
    last_slot=int.from_bytes(tail[1:9], 'little') if tail[0] else None,
  )


@dataclass(kw_only=True)
class Chain:
  """One node. Every order takes `offered` on arrival and rests with what is left."""

  offered: Decimal = Decimal(0)
  """What an order can take when it arrives, at any price."""
  error: str | None = None
  """The error the program fails every transaction with."""
  drops: str | None = None
  """What the program does with an order instead of placing it: `reject` or `discard`, with
  an event that says so, or `silence`."""
  cut: bool = False
  """Whether the events are cut short, as good as a new kind that cannot be read."""
  extra: list[bytes] = field(default_factory=list[bytes])
  """Events that every order logs besides its own."""
  faults: list[Fault] = field(default_factory=list[Fault])
  calls: list[str] = field(default_factory=list[str])
  sent: list[str] = field(default_factory=list[str])
  """What was sent, repeats included, whatever became of it."""
  orders: list[Ordered] = field(default_factory=list[Ordered])
  """Every order that ran."""
  resting: dict[tuple[int, int], tuple[str, int]] = field(
    default_factory=dict[tuple[int, int], tuple[str, int]]
  )
  """The book: account and lots, by price in ticks and sequence number."""
  units: list[int] = field(default_factory=list[int])
  """The compute units that each transaction that ran asked for."""
  fees: list[int] = field(default_factory=list[int])
  """The priority fee that each of them paid, in lamports."""
  landed: dict[str, Json] = field(default_factory=dict[str, Json])
  height: int = 0
  """The finalized block, which is also the slot."""

  def count(self, method: str) -> int:
    """How often a method was called."""
    return self.calls.count(method)

  def ids(self) -> list[str]:
    """The ids of what rests, whoever's it is."""
    return [
      f'{(Decimal(ticks) / 100).normalize():f}:{sequence}'
      for ticks, sequence in self.resting
    ]

  def pass_blocks(self, blocks: int = 2 * LIFE):
    """Let what was signed until now expire."""
    self.height += blocks

  def lose(self, params: list[Any]) -> Json:
    """Say that a transaction was taken, and lose it."""
    return {'result': signature_of(params[0])}

  def fail_landed(self, params: list[Any], err: object, logs: Sequence[str]) -> Json:
    """Land a transaction that fails."""
    signature = signature_of(params[0])
    self.record(params[0], err=err, logs=logs, inner=[])
    return {'result': signature}

  def answer(self, method: str, params: list[Any]) -> Reply:
    """Answer one call, with a fault if there is one."""
    self.calls.append(method)
    if method == 'sendTransaction':
      self.sent.append(params[0])
    for fault in list(self.faults):
      if (reply := fault(method, params)) is not None:
        return reply
    return self.truth(method, params)

  def truth(self, method: str, params: list[Any]) -> Json:
    """What a node that works answers."""
    context = {'slot': self.height}
    match method:
      case 'getLatestBlockhash':
        blockhash = str(Pubkey.from_bytes(self.height.to_bytes(32, 'big')))
        value: Json = {
          'blockhash': blockhash,
          'lastValidBlockHeight': self.height + LIFE,
        }
        return {'result': {'context': context, 'value': value}}
      case 'sendTransaction':
        return self.send(params[0])
      case 'getTransaction':
        return {'result': self.landed.get(params[0])}
      case 'getSignatureStatuses':
        known: list[Json | None] = [
          {'slot': self.height} if s in self.landed else None for s in params[0]
        ]
        return {'result': {'context': context, 'value': known}}
      case 'getEpochInfo':
        return {'result': {'absoluteSlot': self.height, 'blockHeight': self.height}}
      case _:
        raise AssertionError(f'The package never calls {method}')

  def send(self, raw: str) -> Json:
    """Run a transaction, or refuse one that ran, that fails or whose block is too old."""
    signature = signature_of(raw)
    message = VersionedTransaction.from_bytes(b64decode(raw)).message
    age = self.height - int.from_bytes(bytes(message.recent_blockhash), 'big')
    if signature in self.landed:
      return node_error('AlreadyProcessed')
    elif age > LIFE:
      return node_error('BlockhashNotFound')
    elif self.error is not None:
      return program_error(self.error)
    keys = [str(key) for key in message.account_keys]
    limit, price = [
      int.from_bytes(bytes(item.data)[1:], 'little')
      for item in message.instructions
      if keys[item.program_id_index] == COMPUTE_BUDGET
    ]
    self.units.append(limit)
    self.fees.append(-(-limit * price // 10**6))
    inner = list[Json]()
    for index, item in enumerate(message.instructions):
      if keys[item.program_id_index] == ETERNAL:
        accounts = [keys[number] for number in item.accounts]
        # The fifth account of an order or a cancel is the trader's.
        events = self.execute(accounts[4], bytes(item.data))
        if self.cut:
          events = [data[:2] for data in events]
        logs: list[Json] = [
          {'programIdIndex': item.program_id_index, 'data': base58(data)}
          for data in logged(events)
        ]
        inner.append({'index': index, 'instructions': logs})
    self.record(raw, err=None, logs=[], inner=inner)
    return {'result': signature}

  def record(
    self, raw: str, *, err: object, logs: Sequence[str], inner: Sequence[Json]
  ):
    """Write a transaction in a block."""
    message = VersionedTransaction.from_bytes(b64decode(raw)).message
    self.landed[signature_of(raw)] = {
      'slot': self.height,
      'transaction': {
        'message': {
          'accountKeys': [str(key) for key in message.account_keys],
          'instructions': [
            {'programIdIndex': item.program_id_index, 'data': base58(bytes(item.data))}
            for item in message.instructions
          ],
        }
      },
      'meta': {
        'err': err,
        'logMessages': list(logs),
        'innerInstructions': list(inner),
      },
    }

  def execute(self, trader: str, data: bytes) -> list[bytes]:
    """Run one instruction of the exchange, and return its events."""
    kind, body = data[:8], data[8:]
    if kind in (
      discriminator('place_limit_order'),
      discriminator('place_market_order'),
    ):
      return self.place(trader, parse_order(body))
    elif kind == discriminator('cancel_all'):
      return self.cancel(list(self.resting), trader)
    else:
      assert kind == discriminator('cancel_orders_by_id')
      count = int.from_bytes(body[:4], 'little')
      keys = [unpack_from('<QQ', body, 4 + 20 * i + 4) for i in range(count)]
      return self.cancel([(ticks, sequence) for ticks, sequence in keys], trader)

  def place(self, trader: str, order: Ordered) -> list[bytes]:
    """Trade what is offered, and leave the rest in the book. In the last slot of an order
    nothing goes to rest, and later nothing is done, without an event that says so."""
    self.orders.append(order)
    packet = event('OrderPacket', b'')
    left = 1 if order.last_slot is None else order.last_slot - self.height
    if self.drops == 'silence' or left < 0:
      return [packet]
    elif self.drops == 'reject':
      body = REJECTED.pack(0, order.client, order.ticks, order.side, order.lots, b'Why')
      return [packet, event('OrderRejected', body)]
    elif self.drops == 'discard':
      body = DISCARDED.pack(order.client, order.ticks, order.side, order.lots, 0)
      return [packet, event('OrderResidualDiscarded', body)]
    events = [packet, *self.extra]
    taken = min(order.lots, int(self.offered * 100))
    if taken:
      events.append(summary(trader, side=order.side, lots=taken))
    if (rest := order.lots - taken) and not order.market and left:
      number = len(self.orders)
      sequence = 2**64 - 1 - number if order.side == 0 else number
      self.resting[order.ticks, sequence] = trader, rest
      signed = rest if order.side == 0 else -rest
      events.append(placed(order.client, sequence, ticks=order.ticks, lots=signed))
    return events

  def cancel(self, keys: Sequence[tuple[int, int]], trader: str) -> list[bytes]:
    """Take a trader's orders out of the book, skipping those that are not there."""
    events = list[bytes]()
    for ticks, sequence in keys:
      if (found := self.resting.get((ticks, sequence))) and found[0] == trader:
        del self.resting[ticks, sequence]
        body = REDUCED.pack(sequence, ticks, found[1], 0, 0, 0)
        events.append(event('OrderModified', body))
    return events


def logged(events: Sequence[bytes]) -> list[bytes]:
  """What the program logs for these events: the events of SOL, then their lengths."""
  header = event('Header', HEADER.pack(0, 0, b'SOL', 0, 100, 2, 0))
  batch = [header, *events]
  lengths = pack(f'<{len(batch)}H', *map(len, batch))
  head = pack('<II', 0, len(batch))
  return [LOG + head + b''.join(batch), LOG_EVENT_LENGTHS + head + lengths]


def other_account() -> str:
  """The cross account of another trader."""
  return trader_account(str(Pubkey.from_bytes(bytes([9] * 32))))


class Server(ThreadingHTTPServer):
  """Takes many connections at once, which the default of 5 waiting does not."""

  request_queue_size = 128


@contextmanager
def serving(chain: Chain) -> Iterator[str]:
  """The URL of the node, on this machine."""
  busy = threading.Lock()

  class Handler(BaseHTTPRequestHandler):
    """Answers JSON-RPC, one call at a time."""

    def do_POST(self):
      """Answer one call."""
      call = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
      with busy:
        reply = chain.answer(call['method'], call['params'])
      status, body = (reply, {}) if isinstance(reply, int) else (200, reply)
      content = json.dumps({'jsonrpc': '2.0', 'id': 1, **body}).encode()
      self.send_response(status)
      self.send_header('Content-Length', str(len(content)))
      self.end_headers()
      self.wfile.write(content)

    def log_message(self, format: str, *args: object):
      """Stay quiet."""

  server = Server(('127.0.0.1', 0), Handler)
  thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01})
  thread.start()
  yield f'http://127.0.0.1:{server.server_port}'
  server.shutdown()
  server.server_close()
  thread.join()
