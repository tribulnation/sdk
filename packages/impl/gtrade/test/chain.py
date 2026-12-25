"""gTrade's contract on an Arbitrum node: it runs the calls it is sent, and the oracle
answers each order a block later, as a test says."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from eth_abi.abi import decode, encode
from eth_account import Account
from eth_account.typed_transactions.typed_transaction import TypedTransaction
from eth_utils.crypto import keccak
from hexbytes import HexBytes
from typed_gtrade.core import abi
from typed_gtrade.core.contract import FACETS
from typing_extensions import Literal, NamedTuple, cast

from .rows import AGENT_KEY, DIAMOND, Json, Row, TRADER

NOBODY = '0x' + '0' * 40
ORACLE = '0x' + 'ee' * 32
"""The hash of every transaction of the oracle."""
USDC = Decimal('0.9997333')
"""Its price in USD, as in `collaterals`."""
SLIPPAGE, EXPOSURE_LIMITS = 3, 6
"""Why the contract cancels an order."""


@dataclass(kw_only=True)
class Trade:
  """A position, or a resting order."""

  pair: int = 0
  long: bool = True
  size: Decimal = Decimal('0.001')
  collateral: int = 7_450_400
  collateral_index: int = 3
  price: Decimal = Decimal(74504)
  kind: Literal[0, 1, 2] = 0
  """A position, a limit or a stop order."""

  def row(self, index: int) -> tuple[object, ...]:
    """As the contract stores it."""
    price, size = int(self.price * 10**10), int(self.size * 10**18)
    head = (TRADER, index, self.pair, 10_000, self.long, True, self.collateral_index)
    return (*head, self.kind, self.collateral, price, 0, 0, False, size, 0)


@dataclass(kw_only=True)
class Pending:
  """A market order that waits for the oracle."""

  kind: Literal[0, 1, 8, 9] = 0
  """Open, close, increase or decrease."""
  trade: Trade = field(default_factory=Trade)
  """The one to open, or the part to close."""
  index: int = 0
  """Of the trade it changes."""
  limit: Decimal = Decimal(0)
  """The price around which it may fill."""
  block: int = 0
  answered: bool = True
  """Whether the oracle will answer."""


class Action(NamedTuple):
  """One call to the contract."""

  function: str
  values: tuple[object, ...]


def tx_hash(raw: str) -> str:
  """The hash of signed transaction bytes."""
  return '0x' + keccak(hexstr=raw).hex()


FUNCTIONS = {abi.selector(name): name for name in (*abi.TRADING, abi.MULTICALL)}


def opened(values: tuple[object, ...]) -> tuple[Trade, Pending]:
  """The order an `openTrade` places. Its size is in USDC still."""
  row = cast(tuple[int, ...], values[0])
  trade = Trade(pair=row[2], long=bool(row[4]), collateral=row[8])
  trade.size = Decimal(row[8] * row[3]) / 10**9
  return trade, Pending(trade=trade, limit=Decimal(row[9]) / 10**10)


def actions_of(data: bytes) -> list[Action]:
  """What an agent's calldata does for the trader."""
  assert data[:4] == abi.selector(abi.DELEGATED)
  trader, call = decode(['address', 'bytes'], data[4:])
  assert trader == TRADER.lower()
  calls: Sequence[bytes] = [call]
  if call[:4] == abi.selector(abi.MULTICALL):
    (calls,) = decode(['bytes[]'], call[4:])
  return [
    Action(FUNCTIONS[each[:4]], decode(abi.arguments(FUNCTIONS[each[:4]]), each[4:]))
    for each in calls
  ]


@dataclass(kw_only=True)
class Chain:
  """The node, the contract and the oracle."""

  calls: list[tuple[str, Sequence[Json]]] = field(
    default_factory=list[tuple[str, Sequence[Json]]]
  )
  """Every JSON-RPC method called, with its parameters."""
  accepted: list[str] = field(default_factory=list[str])
  """The signed bytes it holds, in order."""
  nonce: int = 7
  """The agent's next transaction number, counting mined ones."""
  block: int = 100_000
  trades: dict[int, Trade] = field(default_factory=dict[int, Trade])
  pending: dict[int, Pending] = field(default_factory=dict[int, Pending])
  next_order: int = 9
  placed: dict[int, Pending] = field(default_factory=dict[int, Pending])
  """Every order ever placed here, by number."""
  receipts: dict[str, Row] = field(default_factory=dict[str, Row])
  logs: list[Row] = field(default_factory=list[Row])
  answers: bool = True
  """Whether the oracle answers the orders placed from now on."""
  reason: int = 0
  """Why the contract cancels what the oracle answers; 0 to fill it."""
  fill_price: Decimal = Decimal(74504)
  refuse: str | None = None
  """The error to refuse a new transaction with (`nonce too low`, ...)."""
  revert: str | None = None
  """The contract's error when a call is tried (`InsufficientCollateral`)."""
  reverts_later: bool = False
  """Revert what is sent, though it passed when tried."""
  lose_answers: bool = False
  """Take a transaction, but answer the sender with a 502."""
  late_refusal: bool = False
  """Take a transaction, but say that its number is used."""
  forget: bool = False
  """Answer a repeated transaction with a 502 too."""
  drop: bool = False
  """Answer the sender with a 502, and take nothing."""
  down: bool = False
  """Answer every call with a 502, taking nothing."""
  mining: bool = True
  """Whether what it accepted gets into a block."""
  land_at_estimate: bool = False
  """Mine what it holds back when the next call is tried."""
  blind: bool = False
  """Find no transaction by its hash."""
  lose_lookups: bool = False
  """Whether it finds no transaction by its hash, though it has its receipt."""
  lookups: int | None = None
  """How many transactions it still looks up before it answers with a 502."""
  behind: int = 0
  """How many of the next states come from an old block."""
  log_range: int | None = None
  """The widest range of blocks it searches."""
  hidden: Sequence[str] = ()
  """The events that it does not show, or shows as something else after an upgrade."""
  upgraded: Sequence[str] = ()
  """The functions whose code was replaced."""
  removed: Sequence[str] = ()

  @property
  def sent(self) -> list[str]:
    """The bytes of every send, repeats and refused ones included."""
    return [
      str(params[0]) for name, params in self.calls if name.endswith('RawTransaction')
    ]

  @property
  def orders(self) -> list[list[Action]]:
    """What each mined transaction did, in order."""
    return [
      actions_of(self.fields(raw)[1])
      for raw in self.accepted
      if tx_hash(raw) in self.receipts
    ]

  def count(self, method: str) -> int:
    """How often a method was called."""
    return [name for name, _ in self.calls].count(method)

  def fields(self, raw: str) -> tuple[int, bytes]:
    """The number and the calldata of a transaction, once its signer is checked."""
    assert Account.recover_transaction(raw) == Account.from_key(AGENT_KEY).address
    fields = TypedTransaction.from_bytes(HexBytes(raw)).as_dict()
    assert HexBytes(fields['to']) == HexBytes(DIAMOND) and fields['value'] == 0
    return int(fields['nonce']), bytes(fields['data'])

  def log(self, event: str, values: Sequence[object], *topics: int) -> Row:
    """Emit an event; `values` are its arguments that are no topics."""
    types = list(abi.arguments(event))
    indexed: dict[str, tuple[int, ...]] = {
      abi.MARKET_ORDER_INITIATED: (1, 2),
      abi.SIZE_UPDATE_INITIATED: (1, 2, 3),
      abi.MARKET_EXECUTED: (1, 2),
      abi.OPEN_CANCELED: (1, 2),
      abi.CLOSE_CANCELED: (1, 2, 3),
      abi.DECREASE_EXECUTED: (2, 3, 5),
      abi.TIMED_OUT: (1,),
    }
    kept = [name for i, name in enumerate(types) if i not in indexed[event]]
    row: Row = {
      'address': DIAMOND.lower(),
      'topics': [abi.topic(event), *(f'0x{topic:064x}' for topic in topics)],
      'data': '0x' + encode(kept, values).hex(),
      'blockNumber': hex(self.block),
      'transactionHash': ORACLE,
    }
    self.logs.append(row)
    return row

  def place(self, order: Pending) -> int:
    """Store a market order, as anybody's transaction does. Returns its number."""
    index, self.next_order = self.next_order, self.next_order + 1
    order.block = self.block
    self.pending[index] = self.placed[index] = order
    return index

  def execute(self, hash: str, data: bytes):
    """Run a transaction in the next block."""
    self.block += 1
    logs: list[Row] = []
    who = int(TRADER, 16)
    for function, values in [] if self.reverts_later else actions_of(data):
      if function == abi.OPEN_TRADE:
        trade, order = opened(values)
        trade.size = trade.size * USDC / self.fill_price
        index = self.place(order)
        ids = ((TRADER, index), True)
        logs.append(self.log(abi.MARKET_ORDER_INITIATED, ids, who, trade.pair))
      elif function in (abi.CLOSE_TRADE, abi.DECREASE_POSITION):
        assert isinstance(values[0], int) and isinstance(values[1], int)
        held, part = self.trades[values[0]], values[0]
        order = Pending(kind=1, trade=held, index=part)
        event, rest = abi.MARKET_ORDER_INITIATED, (False,)
        topics = (who, held.pair)
        if function == abi.DECREASE_POSITION:
          share = Decimal(values[1]) / held.collateral
          order.kind, order.trade = (
            9,
            Trade(
              pair=held.pair,
              long=held.long,
              size=held.size * share,
              collateral=values[1],
            ),
          )
          event, rest = abi.SIZE_UPDATE_INITIATED, (False, values[1], 0)
          topics = (who, held.pair, part)
        index = self.place(order)
        logs.append(self.log(event, ((TRADER, index), *rest), *topics))
      elif function == abi.CANCEL_AFTER_TIMEOUT:
        assert isinstance(values[0], int)
        if self.pending.pop(values[0], None) is None:
          break
        logs.append(self.log(abi.TIMED_OUT, ((TRADER, values[0]),), 0))
      elif function == abi.CANCEL_OPEN_ORDER:
        assert isinstance(values[0], int)
        del self.trades[values[0]]
      else:
        continue
      if self.pending and not self.answers:
        self.pending[max(self.pending)].answered = False
    else:
      self.finish(hash, logs, passed=not self.reverts_later)
      return
    self.finish(hash, logs, passed=False)

  def finish(self, hash: str, logs: Sequence[Row], *, passed: bool):
    """Keep the receipt of a transaction."""
    for log in logs:
      log['transactionHash'] = hash
    hidden = [abi.topic(name) for name in self.hidden]
    logs = [log for log in logs if cast(list[str], log['topics'])[0] not in hidden]
    self.receipts[hash] = {
      'status': '0x1' if passed else '0x0',
      'blockNumber': hex(self.block),
      'transactionHash': hash,
      'logs': list(logs),
    }

  def mine(self):
    """Mine every accepted transaction whose number is next."""
    found = True
    while found and self.mining:
      found = False
      for raw in self.accepted:
        number, data = self.fields(raw)
        if tx_hash(raw) not in self.receipts and number == self.nonce:
          self.nonce, found = self.nonce + 1, True
          self.execute(tx_hash(raw), data)

  def answer_orders(self):
    """A block later, the oracle answers what it will answer."""
    self.block += 1
    who = int(TRADER, 16)
    for index, order in list(self.pending.items()):
      if order.answered and order.block < self.block - 1:
        del self.pending[index]
        id, trade, price = (TRADER, index), order.trade, int(self.fill_price * 10**10)
        impact = (int(trade.size * 10**18), 0, 0, 0, 0, price)
        if order.kind == 9:
          if self.reason == 0:
            held = self.trades[order.index]
            held.size -= trade.size
            held.collateral -= trade.collateral
          decrease = (False, 0, 0, 0, 0, impact, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1)
          values = (id, self.reason, trade.pair, trade.long, 1, 1, 1, 0, decrease)
          self.log(abi.DECREASE_EXECUTED, values, 3, who, order.index)
        elif self.reason != 0 and order.kind == 0:
          self.log(abi.OPEN_CANCELED, (id, self.reason, 1), who, trade.pair)
        elif self.reason != 0:
          self.log(abi.CLOSE_CANCELED, (id, self.reason), who, trade.pair, order.index)
        else:
          at = order.index
          if order.kind == 0:
            at = self.next_trade
            self.trades[at] = trade
          else:
            del self.trades[at]
          opened = order.kind == 0
          values = (id, trade.row(at), opened, 1, price, 1, impact, 0, 0, 1)
          self.log(abi.MARKET_EXECUTED, values, who, at)

  @property
  def next_trade(self) -> int:
    """The number of the next trade."""
    return max(self.trades, default=20) + 1

  def view(self, target: str, data: bytes, block: int) -> bytes:
    """What the contract at `target` answers to a read."""
    function, values = data[:4], data[4:]
    if target.lower() != DIAMOND.lower():
      return encode(['uint256'], [block])
    elif function == abi.selector(abi.GET_TIMEOUT):
      return encode(['uint16'], [200])
    elif function == abi.selector(abi.GET_DELEGATE):
      return encode(['address'], [Account.from_key(AGENT_KEY).address])
    elif function == abi.selector(abi.FACET_ADDRESS):
      (wanted,) = decode(['bytes4'], values)
      for facet, held in FACETS[42161].items():
        for name in held:
          if abi.selector(name) == wanted and name not in self.removed:
            new = name in self.upgraded
            return encode(['address'], ['0x' + '44' * 20 if new else facet])
      return encode(['address'], [NOBODY])
    elif function == abi.selector(abi.GET_COUNTERS):
      _, kind = decode(['address', 'uint8'], values)
      trades = (self.next_trade, len(self.trades))
      counts = trades if kind == 0 else (self.next_order, len(self.pending))
      return encode(['uint32', 'uint32'], counts)
    elif function == abi.selector(abi.GET_TRADE):
      _, index = decode(['address', 'uint32'], values)
      row = Trade().row(index)
      closed = (*row[:5], False, *row[6:])
      held = self.trades.get(index)
      return encode([abi.TRADE], [closed if held is None else held.row(index)])
    else:
      ((_, index),) = decode([abi.ORDER_ID], values)
      order = self.placed.get(index, Pending())
      trade = order.trade.row(order.index)
      if order.kind == 1:
        trade = (*trade[:8], 0, *trade[9:])
      waiting = index in self.pending
      answer = (trade, TRADER, index, waiting, order.kind, order.block, 1000)
      return encode([abi.PENDING_ORDER], [answer])

  def answer(self, method: str, params: Sequence[Json]) -> Json:
    """The result of one JSON-RPC call.

    Raises:
      ConnectionError: It answers with a 502.
      ReferenceError: The contract reverts, with the error of this name.
      ValueError: It refuses, with this message.
    """
    self.calls.append((method, params))
    if self.down:
      raise ConnectionError
    first = params[0] if params else None
    if method == 'eth_call':
      assert isinstance(first, dict)
      self.mine()
      block = self.block
      if self.behind > 0:
        self.behind -= 1
        block = 1
      else:
        self.answer_orders()
        block = self.block
      (reads,) = decode(['(address,bool,bytes)[]'], HexBytes(str(first['data']))[4:])
      gone = [abi.selector(name) for name in self.removed]
      answers: list[tuple[bool, bytes]] = []
      for target, may_fail, data in reads:
        passes = data[:4] not in gone
        assert passes or may_fail
        answers.append((passes, self.view(target, data, block) if passes else b''))
      return '0x' + encode(['(bool,bytes)[]'], [answers]).hex()
    elif method == 'eth_estimateGas':
      if self.land_at_estimate:
        self.mining = True
        self.mine()
      if self.revert is not None:
        raise ReferenceError(self.revert)
      return hex(1_000_000)
    elif method == 'eth_getTransactionCount':
      return hex(self.nonce)
    elif method == 'eth_getTransactionReceipt':
      self.mine()
      return None if self.blind else self.receipts.get(str(first))
    elif method == 'eth_getTransactionByHash':
      if self.lose_lookups:
        return None
      if self.lookups is not None:
        self.lookups -= 1
        if self.lookups < 0:
          raise ConnectionError
      for raw in self.accepted:
        if tx_hash(raw) == first and not self.blind:
          data = self.fields(raw)[1]
          return {'hash': first, 'blockNumber': None, 'input': '0x' + data.hex()}
      return None
    elif method == 'eth_getLogs':
      assert isinstance(first, dict) and isinstance(first['topics'], list)
      start, end = int(str(first['fromBlock']), 16), int(str(first['toBlock']), 16)
      if self.log_range is not None and end - start >= self.log_range:
        raise ValueError('block range too wide')
      names = first['topics'][0]
      hidden = [abi.topic(name) for name in self.hidden]
      assert isinstance(names, list)
      return [
        log
        for log in self.logs
        if start <= int(str(log['blockNumber']), 16) <= end
        and isinstance(log['topics'], list)
        and log['topics'][0] in names
        and log['topics'][0] not in hidden
      ]
    elif method == 'eth_sendRawTransaction':
      raw = str(first)
      if self.drop:
        raise ConnectionError
      elif raw in self.accepted:
        if self.forget:
          raise ConnectionError
        raise ValueError('already known')
      elif self.refuse is not None:
        raise ValueError(self.refuse)
      elif self.fields(raw)[0] < self.nonce:
        raise ValueError('nonce too low: address 0x1')
      self.accepted.append(raw)
      if self.late_refusal:
        raise ValueError('nonce too low: address 0x1')
      if self.lose_answers:
        raise ConnectionError
      return tx_hash(raw)
    else:
      raise ValueError(f'the fake node does not serve {method}')
