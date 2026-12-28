"""A node of the chain, for what the wallet sends by itself: it numbers, executes and logs
its transactions."""

from collections.abc import Callable
from dataclasses import dataclass, field

from eth_abi.abi import decode
from eth_account.typed_transactions.typed_transaction import TypedTransaction
from eth_utils.crypto import keccak
from hexbytes import HexBytes
from typed_gmx.core.chains import DEPLOYMENTS
from tribulnation.gmx.network import NETWORKS

from .wallet import OWNER, PendingOrder, Row, Wallet, key_of, selector

CONTRACTS = DEPLOYMENTS['arbitrum'].contracts
EMITTER = NETWORKS['gmx'].event_emitter
GWEI = 10**9
ORDER_CREATED = '0xa7427759bfd3b941f14e687e129519da3c9b0046c5b9aaa290bb1dede63753b3'
ORDER = (
  '((address,address,address,address,address,address,address[]),'
  '(uint256,uint256,uint256,uint256,uint256,uint256,uint256,uint256),'
  'uint8,uint8,bool,bool,bool,bytes32,bytes32[])'
)
MULTICALL = selector('multicall(bytes[])')
SEND_WNT = selector('sendWnt(address,uint256)')
SEND_TOKENS = selector('sendTokens(address,address,uint256)')
CREATE_ORDER = selector(f'createOrder({ORDER})')
CANCEL_ORDER = selector('cancelOrder(bytes32)')


@dataclass(frozen=True, kw_only=True)
class Sent:
  """A transaction, decoded."""

  raw: str
  hash: str
  nonce: int
  to: str
  value: int
  data: str

  @property
  def calls(self) -> dict[str, bytes]:
    """The arguments of each call it makes, by selector."""
    datas = [bytes.fromhex(self.data[2:])]
    if self.data.startswith(MULTICALL):
      (datas,) = decode(['bytes[]'], datas[0][4:])
    return {'0x' + data[:4].hex(): data[4:] for data in datas}


def decoded(raw: str) -> Sent:
  """What a signed transaction does."""
  fields = TypedTransaction.from_bytes(HexBytes(raw)).as_dict()
  return Sent(
    raw=raw,
    hash='0x' + keccak(hexstr=raw).hex(),
    nonce=fields['nonce'],
    to='0x' + HexBytes(fields['to']).hex().removeprefix('0x'),
    value=fields['value'],
    data='0x' + HexBytes(fields['data']).hex().removeprefix('0x'),
  )


def refusal(message: str, data: str | None = None) -> Row:
  """An error of the node."""
  return {'error': {'code': -32000, 'message': message, 'data': data}}


@dataclass(kw_only=True)
class Node:
  """What the chain has of the wallet's transactions. A test edits it."""

  wallet: Wallet
  eth: int = 10**18
  gas_price: int = GWEI // 50
  nonce: int = 7
  block: int = 400_000
  mined: list[int] = field(default_factory=list[int])
  """The block of each transaction that the wallet sent, from the first with `nonce`."""
  sends: list[Sent] = field(default_factory=list[Sent])
  """Every transaction sent, as often as it was."""
  receipts: dict[str, Row] = field(default_factory=dict[str, Row])
  logs: list[Row] = field(default_factory=list[Row])
  mines: bool = True
  """Whether what is sent gets mined. A test can call `mine` later."""
  loses_reply: bool = False
  """Whether it takes a transaction and answers an error, without showing it."""
  estimate_error: str | None = None
  """The contract error with which it refuses to estimate the gas."""
  before_estimate: Callable[[], None] | None = None
  """What happens on the chain just before it refuses."""
  reverts: bool = False
  keeps_logs: bool = True
  waiting: int = 0
  """How many transactions it has that are not mined yet."""
  behind: int = 0
  """How many blocks before the last one it answers for."""
  shows_logs_until: int | None = None
  """The last block it has events of, without saying so."""
  ahead: int = 0
  """How many more reads at a block it refuses, as one behind the others does."""

  @property
  def sent(self) -> Sent:
    """The one transaction that was sent, however often."""
    (only,) = {row.raw: row for row in self.sends}.values()
    return only

  def answer(self, method: str, params: list[str | dict[str, str]]) -> Row:
    """The answer to a call that is not of a contract."""
    match method:
      case 'eth_blockNumber':
        return {'result': hex(self.block - self.behind)}
      case 'eth_gasPrice':
        return {'result': hex(self.gas_price)}
      case 'eth_getBalance':
        return self.at_block(lambda: hex(self.eth))
      case 'eth_getTransactionCount':
        if params[1] == 'pending':
          return {'result': hex(self.nonce + self.waiting)}
        until = int(str(params[1]), 16)
        later = sum(block > until for block in self.mined)
        return self.at_block(lambda: hex(self.nonce - later))
      case 'eth_getLogs' if not self.keeps_logs:
        return refusal('up to a 10 block range')
      case 'eth_getLogs':
        [asked] = params
        assert isinstance(asked, dict)
        until = min(int(asked['toBlock'], 16), self.shows_logs_until or self.block)
        return {
          'result': [
            log for log in self.logs if int(str(log['blockNumber']), 16) <= until
          ]
        }
      case 'eth_getBlockByNumber':
        return {'result': {'baseFeePerGas': hex(self.gas_price)}}
      case 'eth_estimateGas' if self.estimate_error is not None:
        if self.before_estimate is not None:
          self.before_estimate()
        return refusal('execution reverted', self.estimate_error)
      case 'eth_estimateGas':
        return {'result': hex(2_000_000)}
      case 'eth_sendRawTransaction':
        return self.take(decoded(str(params[0])))
      case 'eth_getTransactionReceipt':
        return {'result': self.receipts.get(str(params[0]))}
      case 'eth_getTransactionByHash':
        known = str(params[0]) in self.receipts and not self.loses_reply
        row: Row = {'hash': params[0], 'blockNumber': '0x1'}
        return {'result': row if known else None}
      case _:
        raise AssertionError(f'A test asked the node for {method}')

  def at_block(self, read: Callable[[], str]) -> Row:
    """A read at a block, which the node may not have yet."""
    if self.ahead:
      self.ahead -= 1
      return refusal('unsupported block number')
    return {'result': read()}

  def take(self, sent: Sent) -> Row:
    """Take a transaction, and mine it if it is its turn."""
    self.sends.append(sent)
    if self.mines and sent.hash not in self.receipts:
      if sent.nonce != self.nonce:
        return refusal('nonce too low')
      self.mine(sent)
    if self.loses_reply:
      return refusal('timeout')
    return {'result': sent.hash}

  def mine(self, sent: Sent):
    """Execute a transaction, if no other had its number."""
    if sent.nonce != self.nonce:
      return
    self.nonce += 1
    self.block += 1
    self.mined.append(self.block)
    logs: list[Row] = []
    if not self.reverts:
      for call, data in sent.calls.items():
        if call == CREATE_ORDER:
          logs.append(self.create(sent, data))
        elif call == CANCEL_ORDER:
          self.wallet.end('0x' + data.hex())
    self.logs += logs
    self.receipts[sent.hash] = {
      'status': '0x0' if self.reverts else '0x1',
      'blockNumber': hex(self.block),
      'transactionHash': sent.hash,
      'logs': logs,
    }

  def create(self, sent: Sent, data: bytes) -> Row:
    """Make the order of a transaction, and return its event."""
    ((addresses, numbers, type, _, is_long, _, _, _, marks),) = decode([ORDER], data)
    order = PendingOrder(
      key=key_of(100 + sent.nonce),
      type=type,
      market=addresses[4],
      is_long=is_long,
      usd=numbers[0],
      acceptable=numbers[3],
      data=['0x' + mark.hex() for mark in marks],
    )
    # As the contracts find them, with addresses in lower case.
    order.market = next(
      market for market in MARKETS if market.lower() == order.market.lower()
    )
    self.wallet.put(order)
    return created(order, block=self.block)


MARKETS = (
  '0x70d95587d40A2caf56bd97485aB3Eec10Bee6336',
  '0x0Bb2a83F995E1E1eae9D7fDCE68Ab1ac55b2cc85',
)
"""Those that a test orders on."""


def created(order: PendingOrder, *, block: int) -> Row:
  """The event of a new order. Its data has the order's own among much else."""
  words = [
    'ab' * 32,
    f'{len(order.data):064x}',
    *(data[2:] for data in order.data),
    '00' * 32,
  ]
  wallet = '0x' + OWNER[2:].lower().rjust(64, '0')
  return {
    'address': EMITTER,
    'topics': ['0x' + '01' * 32, ORDER_CREATED, order.key, wallet],
    'data': '0x' + ''.join(words),
    'blockNumber': hex(block),
    'transactionHash': '0x' + '02' * 32,
  }
