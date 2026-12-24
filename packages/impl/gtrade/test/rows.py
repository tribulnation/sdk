"""The venue's rows: recorded answers, cut to the markets used here. `position` and
`order` follow the API's schema instead, since no recording of either exists."""

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from eth_abi.abi import encode
from eth_account import Account
from eth_utils.crypto import keccak
from typing_extensions import TypeAlias

Json: TypeAlias = (
  "None | bool | int | float | str | Sequence['Json'] | Mapping[str, 'Json']"
)
"""A JSON value."""
Row = dict[str, Json]
"""One JSON object of an answer."""

TRADER: str = Account.from_key('0x' + '43' * 32).address
"""The account's address, of a made-up key."""
AGENT_KEY = '0x' + '42' * 32
"""The published mock agent key: never funded, and used against localhost only."""
AGENT: str = Account.from_key(AGENT_KEY).address
"""The address of `AGENT_KEY`."""
DIAMOND = '0xFF162c694eAA571f685030649814282eA457f169'
"""gTrade's contract on Arbitrum, the only one the client signs a call to."""
ORDER_ID = '5316911983139663'
POSITION_ID = '5316911983139601'
MARKET = 'arbitrum-usdc:BTC/USD'
"""The market ID of the BTC/USD row."""


def millis(time: datetime) -> int:
  """`time` as the Trading API writes it."""
  return int(time.timestamp() * 1000)


def market(symbol: str = 'BTC/USD', **changes: Json) -> Row:
  """The recorded BTC/USD market, renamed."""
  base, _, quote = symbol.partition('/')
  return {
    'symbol': symbol,
    'pairIndex': 0,
    'base': base,
    'quote': quote,
    'group': 'crypto',
    'groupIndex': 0,
    'feeIndex': 13,
    'isOpen': True,
    'minLeverage': '1.1',
    'maxLeverage': '200',
    'counterTrade': {'maxLeverage': '15', 'feeRateMultiplier': '0.429'},
    'minCollateralUsd': '0.50000125',
    'minPositionUsd': '0.550001375',
    'pricePrecision': 1,
    'sizePrecision': 5,
    'spreadRate': '0.0001',
    'fees': {
      'openFeeRate': '0.00035',
      'closeFeeRate': '0.00035',
      'minPositionSizeUsd': '285.715',
    },
    'funding': {
      'fundingRateLongHourly': '0.000007251211159848',
      'fundingRateShortHourly': '-0.000014654108320515034',
      'borrowingRateHourly': '0.0000022824',
      'openInterestLongUsd': '163532.32340139625',
      'openInterestShortUsd': '80919.79276446349',
      'skewUsd': '82612.53063693276',
    },
    'onlyIsolated': True,
    'collaterals': [
      {
        'symbol': 'USDC',
        'index': 3,
        'address': '0xaf88d065e77c8cC2239327C5EDb3A432268e5831',
        'decimals': 6,
      },
    ],
    **changes,
  }


def markets() -> list[Json]:
  """BTC/USD and ETH/USD, the delisted MATIC/USD, and USD/JPY, not quoted in USD."""
  return [
    market(),
    market('ETH/USD', pairIndex=1, pricePrecision=2, sizePrecision=4),
    market('MATIC/USD', pairIndex=4, maxLeverage='0.001', counterTrade=None),
    market('USD/JPY', pairIndex=22, group='forex', groupIndex=1, minLeverage='10'),
  ]


def price(symbol: str = 'BTC/USD', **changes: Json) -> Row:
  """The recorded BTC/USD price, renamed."""
  return {
    'market': symbol,
    'mark': '74504',
    'index': '75817.8',
    'updatedAt': 1794246151878,
    **changes,
  }


def fill(**changes: Json) -> Row:
  """A recorded row of the chain's 24-hour history: a BTC/USD long opened with USDC."""
  return {
    'date': '2026-11-09T17:48:36.000Z',
    'pair': 'BTC/USD',
    'address': '0x1111111111111111111111111111111111111111',
    'action': 'TradeOpenedMarket',
    'price': 74693.0291748152,
    'collateralPriceUsd': 0.99978936,
    'long': 1,
    'size': 1.8,
    'leverage': 171.5,
    'pnl_net': 0,
    'tx': '0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
    'collateralIndex': 3,
    'tradeIndex': 55,
    'collateralDelta': None,
    'leverageDelta': None,
    'marketPrice': None,
    'isCounterTrade': 0,
    'meta': {
      'priceImpact': {
        'positionSizeToken': 0.004133020806331105,
        'fixedSpreadP': 0.005,
        'cumulVolPriceImpactP': 0,
        'skewPriceImpactP': 0.0025409976,
        'totalPriceImpactP': 0.0075409976,
        'priceAfterImpact': 74693.0291748152,
      },
      'liqPrice': 74422.4030465149,
      'amountSentToTrader': 0,
      'percentProfit': 0,
      'source': 'solana',
      'attributionCode': 'gtrade-solana',
      'txFrom': '0x2222222222222222222222222222222222222222',
      'txTo': '0x0000000071727de22e5e9d8baf0edac6f37da032',
      'tradeFeesData': {
        'realizedTradingFeesCollateral': 0.108045,
        'realizedPnlCollateral': 0,
        'manuallyRealizedNegativePnlCollateral': 0,
        'alreadyTransferredNegativePnlCollateral': 0,
        'virtualAvailableCollateralInDiamond': 0,
        'initialAccFundingFeeP': 137405.47975880155,
        'initialAccBorrowingFeeP': 345271.1791654693,
      },
      'uiRealizedPnlData': {
        'realizedTradingFeesCollateral': 0.108045,
        'realizedOldBorrowingFeesCollateral': 0,
        'realizedNewBorrowingFeesCollateral': 0,
        'realizedFundingFeesCollateral': 0,
        'realizedPnlPartialCloseCollateral': 0,
        'pnlWithdrawnCollateral': 0,
      },
    },
    **changes,
  }


def trader_fill(**changes: Json) -> Row:
  """`fill` as a row of `TRADER`'s own history, which adds an id, a block and the P&L
  before fees."""
  return {
    **fill(address=TRADER),
    'id': 3980585,
    'block': 520640384,
    'pnl': 0,
    'tradeId': None,
    **changes,
  }


def trader_history(rows: Sequence[Json], *, next_cursor: int | None = None) -> Row:
  """One page of a trader's history."""
  return {
    'data': rows,
    'pagination': {
      'hasMore': next_cursor is not None,
      'nextCursor': next_cursor,
      'limit': 1000,
    },
  }


def trade_event(**changes: Json) -> Row:
  """A recorded `new-trade-history` event, as `TRADER`'s: a SOL/USD short closed."""
  return {
    'name': 'new-trade-history',
    'date': '2026-11-09T18:07:46.000Z',
    'pair': 'SOL/USD',
    'address': TRADER,
    'action': 'TradeClosedMarket',
    'price': 86.7177710357,
    'collateralPriceUsd': 0.99976798,
    'long': 0,
    'size': 36,
    'leverage': 50,
    'pnl_net': -11.135941,
    'tx': '0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
    'collateralIndex': '3',
    'tradeIndex': '441',
    'collateralDelta': None,
    'leverageDelta': None,
    'marketPrice': None,
    'oraclePrice': 86.717981,
    'limitIndex': None,
    'isCounterTrade': 0,
    'meta': {},
    'logIndex': 27,
    **changes,
  }


def account(
  balance: str = '100', allowance: str = '1000', fee_tier: str | None = None
) -> Row:
  """The recorded account answer, for `TRADER` with this USDC."""
  return {
    'address': TRADER,
    'balances': [
      {'collateral': 'DAI', 'balance': '0', 'allowance': '0'},
      {'collateral': 'WETH', 'balance': '0', 'allowance': '0'},
      {'collateral': 'USDC', 'balance': balance, 'allowance': allowance},
      {'collateral': 'GNS', 'balance': '0', 'allowance': '0'},
    ],
    'feeTierMultiplier': fee_tier,
    'referrer': None,
    'agents': [],
  }


def position(**changes: Json) -> Row:
  """An open BTC/USD long of 0.001 at 10x."""
  return {
    'id': POSITION_ID,
    'trader': TRADER,
    'market': 'BTC/USD',
    'pairIndex': 0,
    'side': 'long',
    'size': '0.001',
    'collateral': '7.4950',
    'collateralSymbol': 'USDC',
    'leverage': '10',
    'entryPrice': '74950.1',
    'markPrice': '74504',
    'liquidationPrice': '68204.6',
    'unrealizedPnl': '-0.4461',
    'unrealizedPnlPercent': '-5.95',
    'fundingFee': '0.01',
    'borrowingFee': '0.02',
    'sl': None,
    'tp': None,
    'openedAtBlock': 401234567,
    'marginMode': 'isolated',
    'counterTrade': False,
    **changes,
  }


def order(**changes: Json) -> Row:
  """A prepared BTC/USD market buy of 0.001 at 10x."""
  now = datetime.now(timezone.utc)
  return {
    'id': ORDER_ID,
    'trader': TRADER,
    'market': 'BTC/USD',
    'side': 'long',
    'type': 'market',
    'size': '0.001',
    'price': '74950.1',
    'leverage': '10',
    'collateral': 'USDC',
    'sl': None,
    'tp': None,
    'reduceOnly': False,
    'counterTrade': False,
    'slippage': '1',
    'clientId': None,
    'status': 'prepared',
    'txHash': None,
    'expiresAt': millis(now + timedelta(minutes=1)),
    'fill': None,
    'reason': None,
    'createdAt': millis(now),
    'updatedAt': millis(now),
    **changes,
  }


def order_fill(**changes: Json) -> Row:
  """How `order` filled: its `fill` once `filled`."""
  return {
    'price': '74950.1',
    'size': '0.001',
    'collateral': '7.4950',
    'feeCollateral': '0.1',
    'txHash': '0x' + 'cd' * 32,
    'timestamp': millis(datetime.now(timezone.utc)),
    'positionId': POSITION_ID,
    **changes,
  }


def prepared(order: Row) -> Row:
  """What a write answers: `order`, and the transaction that carries it."""
  return {
    'order': order,
    'transaction': {
      'to': DIAMOND,
      'data': '0x5bfcc4f8' + '00' * 64,
      'value': '0',
      'chainId': 42161,
      'gas': '1250000',
      'expiresAt': millis(datetime.now(timezone.utc) + timedelta(minutes=1)),
    },
  }


def open_interest(*, long: str, short: str, max: str) -> Row:
  """Open interest and its cap, in USDC with ten decimals."""
  return {'long': long, 'short': short, 'max': max}


def pair_interest(**changes: Json) -> Row:
  """BTC/USD's recorded open interest in USDC trades; `changes` are of `beforeV10`."""
  before = open_interest(
    long='922368690000', short='63751120000', max='350000000000000000'
  )
  return {
    'beforeV10': {**before, **changes},
    'collateral': {
      'oiLongCollateral': '177051610501',
      'oiShortCollateral': '94641757878',
    },
    'token': {
      'oiLongToken': '3181082020671484411',
      'oiShortToken': '1763609994907792384',
    },
  }


def collaterals(
  *,
  interests: Sequence[Row] | None = None,
  group: Row | None = None,
  skip_fee_tier: bool = False,
) -> Row:
  """The recorded USDC state, for BTC/USD and ETH/USD: their open interest (by
  `pairIndex`), and the one group both belong to, `1`."""
  pairs = [pair_interest(), pair_interest()] if interests is None else interests
  no_group = open_interest(long='0', short='0', max='0')
  capped = open_interest(long='0', short='0', max='80000000000000000')
  groups = [no_group, capped if group is None else group]
  usdc: Row = {
    'collateralIndex': 3,
    'collateral': '0xaf88d065e77c8cC2239327C5EDb3A432268e5831',
    'symbol': 'USDC',
    'isActive': True,
    'prices': {
      'collateralPriceUsd': 0.9997333,
      'gnsPriceCollateral': 0.1349572499,
      'gnsPriceUsd': 0.1349212568,
    },
    'collateralConfig': {
      'precision': '1000000',
      'precisionDelta': '1000000000000',
      'decimals': 6,
    },
    'gToken': {
      'address': '0xd3443ee1e91aF28e5FB858Fbd0D72A63bA8046E0',
      'currentBalanceCollateral': '2333104819829',
      'maxBalanceCollateral': '2333168055503',
      'marketCap': '2333104819829',
      'lossesBurnP': '0',
    },
    'pairTradeFeeParamsOverride': [None for _ in pairs],
    'pairFlags': [
      {
        'skipBurn': True,
        'skipFeeTierMultiplier': skip_fee_tier,
        'skipFeeTierMultiplierCounterTrade': False,
      }
      for _ in pairs
    ],
    'pairSkewDepths': ['398000000000000000000' for _ in pairs],
    'fundingFees': {'pairGlobalParams': [], 'pairParams': [], 'pairData': []},
    'pairOis': pairs,
    'borrowingFees': {
      'v2': {'pairParams': [], 'pairData': []},
      'v1': {
        'pairs': [
          {
            'oi': pair,
            'feePerBlock': '0',
            'accFeeLong': '395015360875',
            'accFeeShort': '200140407854',
            'accLastUpdatedBlock': '536014147',
            'feeExponent': '1',
            'groups': [
              {
                'groupIndex': '1',
                'block': '173288863',
                'initialAccFeeLong': '0',
                'initialAccFeeShort': '0',
                'prevGroupAccFeeLong': '0',
                'prevGroupAccFeeShort': '0',
                'pairAccFeeLong': '0',
                'pairAccFeeShort': '0',
              }
            ],
            'feePerBlockCap': {'minP': '10000', 'maxP': '70000'},
          }
          for pair in pairs
        ],
        'groups': [
          {
            'oi': row,
            'feePerBlock': '15855',
            'accFeeLong': '363377441395',
            'accFeeShort': '42942184401',
            'accLastUpdatedBlock': '370108596',
            'feeExponent': '1',
          }
          for row in groups
        ],
      },
    },
  }
  return {'collaterals': [usdc]}


DEPTH_OFFSETS: Row = {
  'slot1': '5300613178351273239961173721973190964866421632391510856218531714580286013440',
  'slot2': '88343431649127312228376603688152340781794981690689239248513524102514304618000',
}
"""The recorded offsets of the depth bands: 130 to 50,000 millionths."""
NO_BANDS: Row = {
  'aboveSlot1': '0',
  'aboveSlot2': '0',
  'belowSlot1': '0',
  'belowSlot2': '0',
}
"""The depth bands of a pair whose price volume does not move, as BTC/USD's."""

ZEC_BANDS: Row = {
  'aboveSlot1': '1263313121598940935498748378476530128548934436578463738237803642348429154438',
  'aboveSlot2': '17668686329825462445675320737630468156359141726728299480742891270113211319108',
  'belowSlot1': '1263313121598940935498748378476530128548934436578463738237803642348433279283',
  'belowSlot2': '17668686329825462445675320737630468156359141726728299480742891270113211319108',
}
"""The recorded depth bands of ZEC/USD."""


def variables(
  *,
  bands: Row = NO_BANDS,
  factor: str = '10000000000',
  exempt: bool = False,
  skew_depth: str = '0',
  interest: tuple[str, str] = ('0', '0'),
  volumes: Mapping[int, tuple[str, str]] | None = None,
  state: int = 0,
) -> Row:
  """The recorded contract parameters, for BTC/USD and ETH/USD alike; the lists that no
  code reads are empty.

  Args:
    bands: The packed depth bands.
    factor: How much recent volume counts, `1e10` for all of it.
    exempt: Whether opening is exempt from the impact of volume.
    skew_depth: The depth of the skew, in 1e18 base units.
    interest: Longs and shorts, in 1e18 base units.
    volumes: USD bought and sold in 1e18 units, by how many windows of 90 s ago.
    state: `0` when the venue takes new positions, `1` close-only, `2` paused.
  """
  long, short = interest
  pair: Row = {**pair_interest(), 'token': {'oiLongToken': long, 'oiShortToken': short}}
  answer = collaterals(interests=[pair, pair])
  assert isinstance(answer['collaterals'], list)
  usdc = answer['collaterals'][0]
  assert isinstance(usdc, dict)
  usdc['pairSkewDepths'] = [skew_depth, skew_depth]
  start = int(datetime.now(timezone.utc).timestamp()) - 1000 * 90 - 45
  windows: Row = {
    str(1000 - ago): {'oiLongUsd': bought, 'oiShortUsd': sold}
    for ago, (bought, sold) in (volumes or {}).items()
  }
  factors: Row = {
    'protectionCloseFactor': '10000000000',
    'protectionCloseFactorBlocks': '750',
    'cumulativeFactor': factor,
    'exemptOnOpen': exempt,
    'exemptAfterProtectionCloseFactor': False,
  }
  fee_split: Row = {
    'referralFeeP': '5000',
    'govFeeP': '84999',
    'triggerOrderFeeP': '0',
    'gnsOtcFeeP': '1',
    'gTokenFeeP': '15000',
    'gTokenOcFeeP': '0',
  }
  return {
    'lastRefreshed': '2026-12-24T19:47:56.599Z',
    'refreshId': 6104,
    'tradingState': state,
    'maxGainP': '1000000',
    'marketOrdersTimeoutBlocks': 200,
    'globalTradeFeeParams': fee_split,
    'borrowingFeePerBlockCap': {'minP': '10000', 'maxP': '70000'},
    'pairs': [],
    'groups': [],
    'fees': [],
    'pairInfos': {
      'maxLeverages': [0, 0],
      'pairDepthBands': [bands, bands],
      'pairFactors': [factors, factors],
      'pairCloseFeeDecays': [],
    },
    'liquidationParams': {'pairs': [], 'groups': []},
    'counterTradeSettings': [],
    **answer,
    'sssTokenBalance': '2863934905542162194460833',
    'sssLegacyTokenBalance': '65947024018473566016298',
    'sssRewardTokens': [],
    'vaultClosingFeeP': '15000',
    'maxNegativePnlOnOpenP': '400000000000',
    'blockConfirmations': 3,
    'otcConfig': {
      'treasuryShareP': '100000000000',
      'stakingShareP': '0',
      'burnShareP': '900000000000',
      'premiumP': '5000000000',
    },
    'oiWindowsSettings': {'startTs': start, 'windowsDuration': 90, 'windowsCount': 4},
    'oiWindows': [windows, windows],
    'feeTiers': {
      'tiers': [],
      'multipliers': [
        '6000',
        '1200',
        '7000',
        '7000',
        '7000',
        '5000',
        '5000',
        '8000',
        '1600',
        '2000',
        '1000',
        '5000',
        '2500',
        '4000',
        '1000',
      ],
      'currentDay': 20811,
      'stakingTiers': [
        {'feeMultiplier': '950', 'pointsThreshold': '450'},
        {'feeMultiplier': '900', 'pointsThreshold': '4500'},
        {'feeMultiplier': '850', 'pointsThreshold': '10000'},
        {'feeMultiplier': '800', 'pointsThreshold': '30000'},
        {'feeMultiplier': '750', 'pointsThreshold': '70000'},
        {'feeMultiplier': '700', 'pointsThreshold': '150000'},
        {'feeMultiplier': '600', 'pointsThreshold': '600000'},
        {'feeMultiplier': '500', 'pointsThreshold': '1000000'},
      ],
      'gnsVaultAddress': '0x4BeeF1113F968326905224D2Ca272f3032A9a9F4',
      'useGnsVaultBalance': True,
    },
    'depthBandsMapping': DEPTH_OFFSETS,
    'congestionLevels': {'low': 0.25, 'high': 3},
    'allTrades': [],
    'currentBlock': 536379965,
    'currentL1Block': None,
    'isForexOpen': False,
    'isStocksOpen': False,
    'isIndicesOpen': False,
    'isCommoditiesOpen': False,
  }


def zec(volumes: Mapping[int, tuple[str, str]] | None = None) -> Row:
  """`variables` with ZEC/USD's recorded parameters, before a sell of 135,226 USD on
  Arbitrum One: 35,577.56 USD had been sold in the last windows."""
  return variables(
    bands=ZEC_BANDS,
    factor='4000000000',
    skew_depth='1257000000000000000000',
    interest=('19835116328240568279', '46612520630417544998'),
    volumes={1: ('0', '35577563061902400000000')} if volumes is None else volumes,
  )


def open_trade(*, trade: Row | None = None, fees: Row | None = None) -> Row:
  """A recorded open trade as the backend holds it, unscaled: a short of pair 102 with
  1487.07 USDC. `trade` and `fees` change its `trade` and `tradeFeesData`."""
  return {
    'trade': {
      'user': TRADER,
      'index': '1820',
      'pairIndex': '102',
      'leverage': '882',
      'long': False,
      'isOpen': True,
      'collateralIndex': '3',
      'tradeType': '0',
      'collateralAmount': '1487074824',
      'openPrice': '65562961638',
      'tp': '0',
      'sl': '128680000000',
      'isCounterTrade': True,
      'positionSizeToken': '200061697776827431089',
      **(trade or {}),
    },
    'tradeInfo': {
      'createdBlock': '507126930',
      'tpLastUpdatedBlock': '507126930',
      'slLastUpdatedBlock': '507126957',
      'maxSlippageP': '0',
      'lastOiUpdateTs': 1786804300,
      'collateralPriceUsd': '99986998',
      'contractsVersion': '2',
      'lastPosIncreaseBlock': '494826305',
    },
    'liquidationParams': {
      'maxLiqSpreadP': '500000000',
      'startLiqThresholdP': '900000000000',
      'endLiqThresholdP': '750000000000',
      'startLeverage': '25000',
      'endLeverage': '60000',
    },
    'initialAccFees': {
      'accPairFee': '238134548640',
      'accGroupFee': '0',
      'block': '494826305',
    },
    'tradeFeesData': {
      'realizedTradingFeesCollateral': '364929',
      'realizedPnlCollateral': '0',
      'manuallyRealizedNegativePnlCollateral': '0',
      'alreadyTransferredNegativePnlCollateral': '0',
      'virtualAvailableCollateralInDiamond': '0',
      'initialAccFundingFeeP': '-63949434479319712360784',
      'initialAccBorrowingFeeP': '7517163268660115810320',
      **(fees or {}),
    },
    'uiRealizedPnlData': {
      'realizedTradingFeesCollateral': '364929',
      'realizedOldBorrowingFeesCollateral': '0',
      'realizedNewBorrowingFeesCollateral': '0',
      'realizedFundingFeesCollateral': '0',
      'realizedPnlPartialCloseCollateral': '0',
      'pnlWithdrawnCollateral': '0',
    },
  }


def user_variables(usdc: str = '643922367') -> Row:
  """A recorded trader's public variables, holding `usdc` millionths of a USDC."""
  return {
    'pendingMarketOrdersIds': [],
    'pendingMarketOrders': [],
    'feeTiers': {
      'traderEnrollment': {'status': 0},
      'traderInfo': {'lastDayUpdated': 0, 'trailingPoints': '0'},
      'stakingInfo': {
        'stakedGns': '0',
        'stakedVaultGns': '0',
        'bonusAmount': '0',
        'stakeTimestamp': 0,
        'feeMultiplierCache': '0',
      },
      'lastDayUpdatedPoints': '0',
      'inboundPoints': '0',
      'outboundPoints': '0',
      'expiredPoints': [],
      'unclaimedPoints': '0',
    },
    'collaterals': [
      {'balance': '1442988676905962112', 'allowance': '0', 'decimals': 18},
      {'balance': '5905715749054209', 'allowance': '0', 'decimals': 18},
      {'balance': usdc, 'allowance': '0', 'decimals': 6},
      {'balance': '1015956118326652379', 'allowance': '0', 'decimals': 18},
    ],
    'protectionCloseFactorWhitelist': False,
    'userPriceImpact': [],
    'referrer': '0x0000000000000000000000000000000000000000',
  }


def delegated(call: bytes) -> str:
  """The transaction data of a call that the agent makes for the trader."""
  return (
    '0x'
    + (
      selector('delegatedTradingAction(address,bytes)')
      + encode(['address', 'bytes'], [TRADER, call])
    ).hex()
  )


def selector(signature: str) -> bytes:
  """The four bytes that name a function."""
  return keccak(text=signature)[:4]


def close_call(price: str, *, size: str | None = None) -> bytes:
  """The contract call that closes a trade, or `size` of it, expecting this price."""
  expected = int(Decimal(price) * 10**10)
  if size is None:
    return selector('closeTradeMarket(uint32,uint64)') + encode(
      ['uint32', 'uint64'], [0, expected]
    )
  return selector('decreasePositionSize(uint32,uint120,uint24,uint64)') + encode(
    ['uint32', 'uint120', 'uint24', 'uint64'],
    [0, int(Decimal(size) * 10**6), 0, expected],
  )


RECORDED_CLOSE = (
  '0x737b84cd000000000000000000000000' + TRADER[2:].lower() + ''
  '0000000000000000000000000000000000000000000000000000000000000040'
  '0000000000000000000000000000000000000000000000000000000000000184'
  'ac9650d800000000000000000000000000000000000000000000000000000000'
  '0000002000000000000000000000000000000000000000000000000000000000'
  '0000000200000000000000000000000000000000000000000000000000000000'
  '0000004000000000000000000000000000000000000000000000000000000000'
  '000000c000000000000000000000000000000000000000000000000000000000'
  '000000449e8433d0000000000000000000000000000000000000000000000000'
  '0000000000000001000000000000000000000000000000000000000000000000'
  '00000000000003e8000000000000000000000000000000000000000000000000'
  '0000000000000000000000000000000000000000000000000000000000000000'
  '0000004436ce736b000000000000000000000000000000000000000000000000'
  '0000000000000001000000000000000000000000000000000000000000000000'
  '0001b98ed5ca2500000000000000000000000000000000000000000000000000'
  '0000000000000000000000000000000000000000000000000000000000000000'
)
"""What the venue prepared on Arbitrum One to close 0.0001 BTC of a long it showed as
0.00009999, for another trader: it stores 1% slippage on the trade, then closes all of it
expecting 48549.81. Without a size it had refused, as `PRECISION_ERROR`."""


def refusal(code: str) -> Row:
  """The Trading API's error body, with the venue's `code`."""
  return {'code': code, 'message': f'{code} from the fake venue'}


def transaction_of(row: Row) -> Row:
  """`row` and its transaction. As on the contract, one that opens or closes says only what
  it trades, so that of an equal order has the same data. A cancel names its order."""
  answer = prepared(row)
  transaction = answer['transaction']
  assert isinstance(transaction, Mapping)
  if row['status'] == 'prepared' and row['reduceOnly']:
    return answer
  elif row['status'] == 'prepared':
    fields = ('market', 'side', 'size', 'price', 'leverage', 'slippage', 'reduceOnly')
    data = keccak(text=str([row[name] for name in fields])).hex()
  else:
    data = f'{int(str(row["id"])):064x}'
  return {**answer, 'transaction': {**transaction, 'data': f'0x5bfcc4f8{data}'}}
