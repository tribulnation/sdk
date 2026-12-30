"""One wallet on a fake GMX: its orders, position and balances, as GMX's services and a
node of the chain show them. The client under test is real."""

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import parse_qsl

from eth_abi.abi import decode, encode
from eth_utils.crypto import keccak
from typing_extensions import Literal, NotRequired, TypeAlias, TypedDict

KEY = '0x' + '11' * 32
"""A throwaway key."""
OWNER = '0x19E7E376E7C213B7E7e7e46cc70A5dD086DAff2A'
"""Its address."""
ZERO = '0x' + '0' * 40
USD = 10**30
USDC = '0xaf88d065e77c8cC2239327C5EDb3A432268e5831'
WETH = '0x82aF49447D8a07e3bd95BD0d56f35241523fBab1'
PEPE_TOKEN = '0x25d887Ce7a35172C62FeBFD67a1856F20FaEbB00'
XAU_TOKEN = '0x0f16dFBA0242F23F4a5faDE95Cd138139DD7592F'
"""The testnet's."""
ETH_MARKET = '0x70d95587d40A2caf56bd97485aB3Eec10Bee6336'
PRICE = 1600 * 10**12
"""USD per ETH, in the contracts' format."""

PRICES = '((uint256,uint256),(uint256,uint256),(uint256,uint256))'
POSITION = f'((address,address,address),({",".join(["uint256"] * 3)},int256,int256,int256,{",".join(["uint256"] * 7)},int256,uint256),(bool))'
ORDER = f'(bytes32,((address,address,address,address,address,address,address,address[]),(uint8,uint8,{",".join(["uint256"] * 11)}),(bool,bool,bool,bool),bytes32[]))'


def selector(signature: str) -> str:
  """The first bytes of a call, in hex."""
  return '0x' + keccak(text=signature)[:4].hex()


GET_POSITIONS = selector('getAccountPositions(address,address,uint256,uint256)')
GET_ORDERS = selector('getAccountOrders(address,address,uint256,uint256)')
GET_MARKETS = selector('getMarkets(address,uint256,uint256)')
GET_PRICE_TYPES = f'address,address,{PRICES},uint256,uint256,int256,int256,bool'
GET_PRICE = selector(f'getExecutionPrice({GET_PRICE_TYPES})')


def error_data(signature: str, *values: object) -> str:
  """A contract error as the chain reports it."""
  types = signature[signature.index('(') + 1 : -1].split(',')
  return selector(signature) + encode(types, values).hex()


IMPACT = error_data(
  'PriceImpactLargerThanOrderSize(int256,uint256)', -137 * USD, 80 * USD
)
UNMET = error_data(
  'OrderNotFulfillableAtAcceptablePrice(uint256,uint256)', PRICE, PRICE - 1
)
CAPPED = error_data('MaxOpenInterestExceeded(uint256,uint256)', 2 * USD, USD)

Row: TypeAlias = dict[str, object]
"""One JSON object of an answer."""


class Addresses(TypedDict):
  """The part of a signed order that names tokens and wallets."""

  receiver: str
  market: str
  initialCollateralToken: str
  swapPath: list[str]


class Numbers(TypedDict):
  """Its amounts, as text."""

  sizeDeltaUsd: str
  initialCollateralDeltaAmount: str
  acceptablePrice: str
  executionFee: str
  triggerPrice: str


class Payload(TypedDict):
  """A signed order."""

  addresses: Addresses
  numbers: Numbers
  orderType: int
  decreasePositionSwapType: int
  isLong: bool
  dataList: list[str]


class Created(TypedDict):
  """An order of a batch."""

  orderPayload: Payload


class Cancelled(TypedDict):
  """A cancel of a batch."""

  orderKey: str


class BatchParams(TypedDict):
  """What is signed."""

  createOrderParams: list[Created]
  cancelOrderParams: list[Cancelled]
  isDelayedOrderChange: NotRequired[bool]


class Fee(TypedDict):
  """What is paid for it."""

  feeToken: str
  feeAmount: str
  feeSwapPath: list[str]


class OracleParams(TypedDict):
  """Whose prices the fee needs."""

  tokens: list[str]


class RelayParams(TypedDict):
  """How it is sent."""

  fee: Fee
  oracleParams: OracleParams
  deadline: str


class Signed(TypedDict):
  """The two of them."""

  batchParams: BatchParams
  relayParams: RelayParams


Submission = TypedDict(
  'Submission',
  {
    'mode': str,
    'requestId': str,
    'from': str,
    'signature': str,
    'eip712Data': Signed,
  },
)
"""What the client sends to `submit`."""


@dataclass(kw_only=True)
class Position:
  """A position on the chain."""

  market: str = ETH_MARKET
  collateral_token: str = USDC
  is_long: bool = True
  usd: int
  tokens: int
  collateral: int = 20_000_000
  impact: int = 0
  increased: int = 0
  decreased: int = 0

  def abi(self) -> tuple[object, ...]:
    """The contract's answer."""
    numbers = [self.usd, self.tokens, self.collateral, self.impact, *[0] * 7]
    return (
      (OWNER, self.market, self.collateral_token),
      (*numbers, self.increased, self.decreased, 0, 0),
      (self.is_long,),
    )


@dataclass(kw_only=True)
class PendingOrder:
  """An order on the chain."""

  key: str
  type: int
  market: str = ETH_MARKET
  collateral_token: str = USDC
  is_long: bool = True
  usd: int = 0
  pay: int = 0
  trigger: int = 0
  acceptable: int = PRICE
  data: list[str] = field(default_factory=list[str])

  def abi(self) -> tuple[object, ...]:
    """The contract's answer."""
    path: list[str] = []
    tokens = (self.market, self.collateral_token)
    addresses = (OWNER, OWNER, ZERO, ZERO, ZERO, *tokens, path)
    amounts = (self.usd, self.pay, self.trigger, self.acceptable, *[0] * 7)
    return (
      bytes.fromhex(self.key[2:]),
      (
        addresses,
        (self.type, 0, *amounts),
        (self.is_long, False, False, False),
        [bytes.fromhex(data[2:]) for data in self.data],
      ),
    )


MARKETS = [
  (ETH_MARKET, WETH, WETH, USDC),
  ('0x0Bb2a83F995E1E1eae9D7fDCE68Ab1ac55b2cc85', PEPE_TOKEN, WETH, USDC),
  ('0xB686BcB112660343E6d15BDb65297e110C8311c4', ZERO, USDC, USDC),
]
"""The markets that the contracts have. The last one is for swaps only."""
TOKENS: list[Row] = [
  {'symbol': 'ETH', 'address': WETH, 'decimals': 18},
  {'symbol': 'PEPE', 'address': PEPE_TOKEN, 'decimals': 18},
  {'symbol': 'USDC', 'address': USDC, 'decimals': 6},
]
"""The oracle's names, not always the API's."""

Keeper: TypeAlias = Literal['executes', 'cancels', 'waits']


def key_of(number: int) -> str:
  """An order's key."""
  return f'0x{number:064x}'


@dataclass(kw_only=True)
class Wallet:
  """The wallet, and how GMX treats its next orders. A test edits it."""

  usdc: int = 100_000_000
  weth: int = 0
  allowance: int = 100_000_000
  positions: list[Position] = field(default_factory=list[Position])
  orders: list[PendingOrder] = field(default_factory=list[PendingOrder])
  events: list[Row] = field(default_factory=list[Row])
  """Order events, oldest first, as the indexer has them."""
  submissions: list[Submission] = field(default_factory=list[Submission])
  """Every signed batch that reached GMX."""
  landed: list[Submission] = field(default_factory=list[Submission])
  """Those that got to the chain."""
  transactions: dict[str, str] = field(default_factory=dict[str, str])
  """The key of the order each request ID made, the last one if several."""
  statuses: dict[str, Row] = field(default_factory=dict[str, Row])
  """What `status` says instead, by request ID."""
  keeper: Keeper = 'executes'
  reason: str = UNMET
  """Why it cancels, as the contract sends it."""
  arrives: bool = True
  """Whether what is submitted gets to the chain."""
  lands_at: str | None = None
  """The call during which the first batch submitted gets to the chain, if it had not."""
  submit_status: int = 200
  """How GMX answers `submit`, whether or not the order arrives."""
  indexed: bool = True
  """Whether GMX's API knows the open orders; it can be seconds behind the chain."""
  hidden: int = 0
  """How many times `status` still does not know an order."""
  markets: list[tuple[str, str, str, str]] = field(default_factory=lambda: [*MARKETS])
  """Those that the contracts have."""
  before_positions: Callable[[], None] | None = None
  """What happens on the chain just before the positions are read."""
  read_error: Row | None = None
  """What the node answers for an execution price instead of one."""
  prices: dict[str, int] = field(
    default_factory=lambda: {
      WETH: PRICE,
      PEPE_TOKEN: 38 * 10**5,
      XAU_TOKEN: 3_647_395 * 10**9,
    }
  )
  """USD per token, in the contracts' format."""
  usdc_price: int = 10**24
  """USD per USDC, in the contracts' format."""
  fee_amount: int = 280_000
  execution_fee: int = 110_000_000_000_000
  fee_token: str | None = USDC
  fee_path: Sequence[str | None] = field(default_factory=lambda: [ETH_MARKET])
  oracle_tokens: list[str] = field(default_factory=lambda: [USDC, WETH])

  @property
  def signed(self) -> Payload:
    """The one order that was submitted, however often."""
    (only,) = {
      json.dumps(row, sort_keys=True): row for row in self.submissions
    }.values()
    (created,) = only['eip712Data']['batchParams']['createOrderParams']
    return created['orderPayload']

  @property
  def relay(self) -> RelayParams:
    """The fee and deadline of the last one."""
    return self.submissions[-1]['eip712Data']['relayParams']

  def quote(self) -> Row:
    """What GMX asks for an order or a cancel."""
    return {
      'payloadType': 'typed-data',
      'mode': 'express',
      'requestId': 'ab' * 16,
      'payload': {
        'typedData': {},
        'batchParams': {},
        'relayParams': {
          'fee': {
            'feeToken': self.fee_token,
            'feeAmount': str(self.fee_amount),
            'feeSwapPath': self.fee_path,
          },
          'oracleParams': {'tokens': self.oracle_tokens},
        },
        'relayRouterAddress': ZERO,
        'executionFeeAmount': str(self.execution_fee),
      },
    }

  def answer(self, call: str, sent: str) -> tuple[int, object]:
    """The status and body of the answer to a call about the wallet."""
    if call == self.lands_at:
      self.land(self.submissions[0])
    match call:
      case 'GET /v1/balances/wallet':
        weth: Row = {'symbol': 'WETH', 'address': WETH, 'decimals': 18}
        usdc: Row = {'symbol': 'USDC', 'address': USDC, 'decimals': 6}
        weth['balance'], usdc['balance'] = str(self.weth), str(self.usdc)
        return 200, [weth, usdc]
      case 'GET /v1/allowances':
        usdc = {'symbol': 'USDC', 'address': USDC, 'decimals': 6}
        usdc['allowance'] = str(self.allowance)
        return 200, [usdc]
      case 'GET /prices/tickers':
        return 200, [
          *(self.price(token, price) for token, price in self.prices.items()),
          self.price(USDC, self.usdc_price),
        ]
      case 'GET /tokens':
        return 200, {'tokens': TOKENS}
      case 'GET /v1/trades':
        asked = dict(parse_qsl(sent))
        market = asked.get('marketAddress')
        since, until = int(asked['since']), int(asked['until'])
        # This service leaves empty fields out.
        executed = [
          {name: value for name, value in row.items() if value is not None}
          for row in self.events
          if row['eventName'] == 'OrderExecuted'
          and market in (None, row['marketAddress'])
          and since <= int(str(row['timestamp'])) <= until
        ]
        return 200, {'trades': executed[::-1], 'nextCursor': None, 'hasMore': False}
      case 'POST /v2/orders/txns/prepare':
        return 200, self.quote()
      case 'POST /v2/orders/txns/cancel/prepare':
        if not self.indexed:
          return 404, {'status': 404, 'message': 'Order not found for account'}
        return 200, {**self.quote(), 'delayedOrderChange': {'delaySeconds': 10}}
      case 'POST /v2/orders/txns/status':
        return self.status(json.loads(sent)['requestId'])
      case 'POST /v2/orders/txns/submit':
        return self.submit(json.loads(sent))
      case 'POST /graphql':
        return 200, {'data': self.table(json.loads(sent))}
      case 'POST /rpc':
        return 200, {'jsonrpc': '2.0', 'id': 1, **self.read(json.loads(sent))}
      case _:
        raise AssertionError(f'A test asked for {call}')

  def price(self, token: str, price: int) -> Row:
    """A token's row of the oracle."""
    now = int(time.time())
    price_row = {'minPrice': str(price), 'maxPrice': str(price)}
    names = {'tokenAddress': token, 'tokenSymbol': token}
    return {**names, **price_row, 'updatedAt': now * 1000, 'timestamp': now}

  def status(self, request_id: str) -> tuple[int, object]:
    """Where an order is. GMX only shows its transaction."""
    now = datetime.now(timezone.utc).isoformat()
    row = {'requestId': request_id, 'createdAt': now, 'updatedAt': now}
    if request_id in self.statuses:
      return 200, {**row, **self.statuses[request_id]}
    elif request_id in self.transactions and self.hidden == 0:
      return 200, {
        **row,
        'status': 'relay_submitted',
        'txHash': self.transactions[request_id],
      }
    else:
      self.hidden = max(0, self.hidden - 1)
      return 404, {'error': {'message': 'Transaction not found'}}

  def submit(self, submission: Submission) -> tuple[int, object]:
    """Take a signed batch. One refused as malformed keeps a status, as at GMX."""
    self.submissions.append(submission)
    id = submission['requestId']
    if self.arrives:
      self.land(submission)
    if self.submit_status == 200:
      return 200, {'requestId': id, 'status': 'relay_accepted'}
    else:
      if self.submit_status == 400 and not self.arrives:
        self.statuses[id] = {
          'status': 'relay_failed',
          'error': {'code': 'DEADLINE_EXPIRED', 'message': 'not now'},
        }
      return self.submit_status, {'error': {'message': 'not now'}}

  def land(self, submission: Submission):
    """Put a batch on the chain, once however often the same bytes come. Another one under
    the same request ID is executed too, as at GMX."""
    if submission not in self.landed:
      self.landed.append(submission)
      batch = submission['eip712Data']['batchParams']
      for created in batch['createOrderParams']:
        self.create(submission['requestId'], created['orderPayload'])
      for cancelled in batch['cancelOrderParams']:
        self.end(cancelled['orderKey'])

  def create(self, request_id: str, payload: Payload):
    """Put an order on the chain, and let the keeper have it."""
    numbers = payload['numbers']
    key = key_of(len(self.landed))
    self.transactions[request_id] = key
    order = PendingOrder(
      key=key,
      type=payload['orderType'],
      market=payload['addresses']['market'],
      is_long=payload['isLong'],
      usd=int(numbers['sizeDeltaUsd']),
      pay=int(numbers['initialCollateralDeltaAmount']),
      acceptable=int(numbers['acceptablePrice']),
      data=payload['dataList'],
    )
    self.put(order)

  def put(self, order: PendingOrder):
    """Put an order on the chain, and let the keeper have it."""
    self.orders.append(order)
    self.event(order, 'OrderCreated')
    self.end(order.key)

  def end(self, key: str):
    """Let the keeper execute an order, cancel it, or leave it."""
    (order,) = [order for order in self.orders if order.key == key]
    if self.keeper == 'waits':
      return
    self.orders.remove(order)
    if self.keeper == 'cancels':
      self.event(order, 'OrderCancelled')
    else:
      self.execute(order)

  def execute(self, order: PendingOrder):
    """Fill an order at the oracle's price."""
    opens, now = order.type == 2, int(time.time())
    held = next((p for p in self.positions if p.is_long == order.is_long), None)
    if opens:
      tokens = order.usd // PRICE
      if held is None:
        held = Position(is_long=order.is_long, usd=0, tokens=0, collateral=0)
        self.positions.append(held)
      held.usd, held.tokens = held.usd + order.usd, held.tokens + tokens
      held.increased = now
    else:
      assert held is not None and order.usd <= held.usd
      tokens = held.tokens * order.usd // held.usd
      held.usd, held.tokens = held.usd - order.usd, held.tokens - tokens
      held.decreased = now
      if held.usd == 0:
        self.positions.remove(held)
    self.event(order, 'OrderExecuted', tokens=tokens, left=held.usd)
    # The time of the position's change, also when a second ends in between.
    self.events[-1]['timestamp'] = now

  def event(self, order: PendingOrder, name: str, *, tokens: int = 0, left: int = 0):
    """Show an order's event in the indexer."""
    empty = dict.fromkeys(NULLS)
    self.events.append(
      {
        **empty,
        'id': f'{order.key}:{len(self.events)}',
        'eventName': name,
        'account': OWNER,
        'chainId': 42161,
        'orderKey': order.key,
        'orderType': order.type,
        'marketAddress': order.market,
        'isLong': order.is_long,
        'sizeDeltaUsd': str(order.usd),
        'sizeDeltaInTokens': str(tokens) if tokens else None,
        'executionPrice': str(PRICE) if tokens else None,
        'acceptablePrice': str(order.acceptable),
        'triggerPrice': str(order.trigger),
        'positionSizeInUsd': str(left) if tokens else None,
        'positionFeeAmount': '16000' if tokens else None,
        'traderDiscountAmount': '1000' if tokens else None,
        'reasonBytes': self.reason if name == 'OrderCancelled' else None,
        'initialCollateralDeltaAmount': str(order.pay),
        'initialCollateralTokenAddress': order.collateral_token,
        'swapPath': [],
        'timestamp': int(time.time()),
        'transactionHash': order.key,
        'logIndex': len(self.events),
        'uiFeeReceiver': ZERO,
      }
    )

  def table(self, query: dict[str, object]) -> Row:
    """The indexer's answer about an order: its events by key, or itself by transaction."""
    text = json.dumps(query)
    rows = [row for row in self.events if str(row['orderKey']) in text]
    if 'createdTxnHash: ' in text or 'Order_bool_exp' in text:
      return {'Order': [order_row(rows[0])] if rows else []}
    else:
      return {'TradeAction': rows[::-1]}

  def read(self, request: dict[str, list[dict[str, str]]]) -> Row:
    """The node's answer to a call of the reader contract."""
    data = request['params'][0]['data']
    if data.startswith(GET_POSITIONS):
      if self.before_positions is not None:
        self.before_positions()
      return result(f'{POSITION}[]', [position.abi() for position in self.positions])
    elif data.startswith(GET_ORDERS):
      return result(f'{ORDER}[]', [order.abi() for order in self.orders])
    elif data.startswith(GET_MARKETS):
      return result('(address,address,address,address)[]', self.markets)
    elif not data.startswith(GET_PRICE):
      raise AssertionError(f'A test called {data[:10]}')
    elif self.read_error is not None:
      return {'error': self.read_error}
    else:
      types = '(int256,uint256,bool,int256,int256,uint256)'
      return result(types, (0, PRICE, True, 0, 0, 0))

  def priced(self, sent: Sequence[str]) -> list[int]:
    """The size of each change that the contract was asked to price."""
    datas = [
      json.loads(body)['params'][0]['data'] for body in sent if 'eth_call' in body
    ]
    asked = [data for data in datas if data.startswith(GET_PRICE)]
    types = [
      'address',
      'address',
      PRICES,
      'uint256',
      'uint256',
      'int256',
      'int256',
      'bool',
    ]
    return [decode(types, bytes.fromhex(data[10:]))[5] for data in asked]


def result(type: str, value: object) -> Row:
  """A contract's answer."""
  return {'result': '0x' + encode([type], [value]).hex()}


NULLS = (
  'basePnlUsd blockNumber borrowingFeeAmount collateralTokenPriceMax '
  'collateralTokenPriceMin collateralTotalCostAmount contractTriggerPrice '
  'decreasePositionSwapType executionAmountOut feeReceiverAmount fundingFeeAmount '
  'fundingFeeReceivedUsd indexTokenPriceMax indexTokenPriceMin isFundingFeeSettle '
  'liquidationFeeAmount liquidationFeeAmountForFeeReceiver '
  'minCollateralFactorForLiquidation minOutputAmount numberOfParts pnlUsd '
  'positionFeeAmountForPool positionKey positionLifecycleId positionSizeInTokens '
  'priceImpactAmount priceImpactDiffUsd priceImpactUsd proportionalPendingImpactUsd '
  'protocolFeeAmount reason shouldUnwrapNativeToken srcChainId swapFeeUsd '
  'swapImpactUsd totalImpactUsd twapGroupId uiFeeAmount uiFeeFactor'
).split()
"""The columns of an event that stay empty here."""


def order_row(event: Row) -> Row:
  """An order's own row in the indexer, from its first event."""
  names = (
    'acceptablePrice account chainId initialCollateralDeltaAmount '
    'initialCollateralTokenAddress isLong marketAddress orderType sizeDeltaUsd '
    'swapPath triggerPrice uiFeeReceiver'
  ).split()
  nulls = (
    'cancelledReason cancelledReasonBytes cancelledTxnHash executedTxnHash frozenReason '
    'frozenReasonBytes numberOfParts positionLifecycleId srcChainId twapGroupId '
    'uiFeeFactor'
  ).split()
  return {
    **dict.fromkeys(nulls),
    **{name: event[name] for name in names},
    'id': event['orderKey'],
    'createdTxnHash': event['transactionHash'],
    'callbackContract': ZERO,
    'callbackGasLimit': '0',
    'decreasePositionSwapType': 0,
    'executionFee': '0',
    'minOutputAmount': '0',
    'receiver': OWNER,
    'shouldUnwrapNativeToken': False,
    'status': 'Created',
    'updatedAtBlock': 1,
  }
