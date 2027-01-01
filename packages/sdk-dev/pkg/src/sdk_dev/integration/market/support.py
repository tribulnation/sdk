"""Support for market integration tests."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from tribulnation.sdk.market import Candle

from ..accounts import package_of

END = (datetime.now(timezone.utc) - timedelta(days=1)).replace(
  minute=0,
  second=0,
  microsecond=0,
)
"""A rolling, closed-hour boundary safely inside recent-history retention."""

HOUR = timedelta(hours=1)

WINDOW = 72
"""Candles in the short window: three days of hourly candles."""

STRADDLE_EXTRA = 50
"""Candles past one page in the long window, so it must straddle two pages."""


@dataclass(frozen=True, kw_only=True)
class CandleCase:
  """One market the suite fetches hourly candles from."""

  market_id: str
  """The full `<account>:<exchange>:<market>` id, minus the account segment."""
  page: int | None
  """Candles per page the implementation yields, so the long window can be sized to
  straddle two of them."""
  unordered_ohlc: bool = False
  """The venue's own candles may put `open` or `close` outside `[low, high]`, an
  accepted upstream limitation passed through unmodified (ADR 0061, RISEx only). Every
  other candle value check still applies, `low <= high` included."""


CASES: Mapping[str, Sequence[CandleCase]] = {
  'aster': [
    CandleCase(market_id='spot:BTCUSDT', page=500),
    CandleCase(market_id='perp:BTCUSDT', page=500),
  ],
  'binance': [
    CandleCase(market_id='spot:BTCUSDT', page=1000),
    CandleCase(market_id='usdm:BTCUSDT', page=1000),
  ],
  'bitget': [
    CandleCase(market_id='spot:BTCUSDT', page=999),
    CandleCase(market_id='usdt:BTCUSDT', page=198),
    CandleCase(market_id='usdc:BTCPERP', page=198),
  ],
  'bit2me': [CandleCase(market_id='spot:BTC/EUR', page=998)],
  # The retained 5000 opens fit one response; asking for 5050 cannot prove paging.
  # `xyz:SILVER` is a HIP-3 USDC-collateral market in growth mode.
  'hyperliquid': [
    CandleCase(market_id=':BTC', page=None),
    CandleCase(market_id='xyz:xyz:SILVER', page=None),
    CandleCase(market_id='spot:UBTC/USDC:142', page=None),
  ],
  'bybit': [
    CandleCase(market_id='spot:BTCUSDT', page=999),
    CandleCase(market_id='perp:BTCUSDT', page=999),
  ],
  'coinbase': [CandleCase(market_id='spot:BTC-USD', page=299)],
  'dydx': [CandleCase(market_id='perp:BTC-USD', page=999)],
  'mexc': [
    CandleCase(market_id='spot:BTCUSDT', page=500),
    CandleCase(market_id='perp:BTC_USDT', page=2000),
  ],
  'deribit': [
    CandleCase(market_id='spot:BTC_USDT', page=1000),
    CandleCase(market_id='perp:BTC_USDC-PERPETUAL', page=1000),
  ],
  'kucoin': [
    CandleCase(market_id='spot:BTC-USDT', page=1500),
    CandleCase(market_id='perp:XBTUSDTM', page=200),
  ],
  # Spot has a retained window; Futures Charts support bounded history requests.
  'kraken': [
    CandleCase(market_id='spot:XBTUSD', page=None),
    CandleCase(market_id='perp:PF_XBTUSD', page=2000),
  ],
  # A walk asks for at most 1000 opens per request (the venue serves up to 2800).
  'extended': [CandleCase(market_id='perp:BTC-USD', page=1000)],
  # Numeric market ids differ by network: BTC and ETH/USDC are 1 and 2048 on mainnet.
  'lighter': [
    CandleCase(market_id='perp:1', page=500),
    CandleCase(market_id='spot:2048', page=500),
  ],
  # One response serves the whole window (57601 one-minute candles over 40 days).
  'margin-trade': [
    CandleCase(market_id='perp:BTC', page=None),
    CandleCase(market_id='spot:PEARL/USDC', page=None),
  ],
  # Instrument names are the same on mainnet and testnet. The spot instrument was listed
  # on 2026-09-30, so fewer opens exist than one page plus the straddle extra.
  'grvt': [
    CandleCase(market_id='perp:BTC_USDT_Perp', page=1000),
    CandleCase(market_id='spot:GRVT_USDT_SpotSwap', page=None),
  ],
  # Product symbols are the same on mainnet and testnet; a walk asks for 500 per page.
  # KBTC trades too rarely for 500 hourly candles to fit the window: hours without a
  # trade have no candle, so one page reaches back months.
  'nado': [
    CandleCase(market_id='perp:BTC-PERP', page=500),
    CandleCase(market_id='spot:KBTC', page=None),
  ],
  # Market ids are the same on mainnet and testnet. One request serves up to 10,000
  # opens, so the hourly window fits one page. Some native candles break OHLC ordering
  # (ADR 0061).
  'risex': [CandleCase(market_id='perp:1', page=None, unordered_ohlc=True)],
  'edgex': [CandleCase(market_id='perp:BTCUSDC', page=1000)],
  # Symbols are the same on mainnet and testnet; the longest range per request is 4000.
  'pacifica': [
    CandleCase(market_id='perp:BTC', page=4000),
    CandleCase(market_id='spot:SOL-USDC', page=4000),
  ],
  'backpack': [
    CandleCase(market_id='perp:BTC_USDC_PERP', page=2000),
    CandleCase(market_id='spot:BTC_USDC', page=2000),
  ],
  # One request serves up to 100,000 candles, so the hourly window fits one page.
  'evedex': [CandleCase(market_id='perp:BTCUSD', page=None)],
  'okx': [
    CandleCase(market_id='spot:BTC-USDC', page=300),
    CandleCase(market_id='perp:BTC-USDT-SWAP', page=300),
    CandleCase(market_id='perp:BTC-USD_UM_XPERP-310404', page=300),
  ],
  # Demo trading lists the X-Perp under another ID.
  'okx_testnet': [
    CandleCase(market_id='spot:BTC-USDT', page=300),
    CandleCase(market_id='perp:BTC-USDT-SWAP', page=300),
  ],
  # Markets are the same on the sandbox.
  'ondo-perps': [CandleCase(market_id='perp:XAU-USD.P', page=5000)],
  'bingx': [
    CandleCase(market_id='spot:BTC-USDT', page=1000),
    CandleCase(market_id='perp:BTC-USDT', page=1000),
    CandleCase(market_id='perp:BTC-USDC', page=1000),
  ],
  # Demo trading has no spot, and no USDC contracts.
  'bingx_testnet': [CandleCase(market_id='perp:BTC-USDT', page=1000)],
  # gTrade and GMX have no candles: the case only names the market the other reads use.
  'gtrade': [CandleCase(market_id='arbitrum-usdc:arbitrum-usdc:BTC/USD', page=None)],
  'bitstamp': [
    CandleCase(market_id='spot:BTC/USD', page=1000),
    CandleCase(market_id='perp:BTC/USD-PERP', page=1000),
  ],
  'gate': [
    CandleCase(market_id='spot:BTC_USDT', page=1000),
    CandleCase(market_id='perp:BTC_USDT', page=2000),
  ],
  'gate_testnet': [
    CandleCase(market_id='spot:BTC_USDT', page=1000),
    CandleCase(market_id='perp:BTC_USDT', page=2000),
  ],
  'gmx': [
    CandleCase(
      market_id='arbitrum-usdc:arbitrum-usdc:0x47c031236e19d024b42f8AE6780E44A573170703',
      page=None,
    )
  ],
  'gmx_testnet': [
    CandleCase(
      market_id='arbitrum-sepolia-usdc:arbitrum-sepolia-usdc:0x3A83246bDDD60c4e71c91c10D9A66Fd64399bBCf',
      page=None,
    )
  ],
  'phoenix': [CandleCase(market_id='perp:SOL', page=1000)],
  # Testnet serves thousands of candles per response, so one page cannot straddle two.
  'lighter_testnet': [
    CandleCase(market_id='perp:4096', page=None),
    CandleCase(market_id='spot:4098', page=None),
  ],
}
"""The BTC market(s) to fetch per venue slug (or per network, where ids differ by
network), for every venue implementing `candles`."""


def cases_of(venue: str) -> Sequence[CandleCase]:
  """The candle cases of a router venue: its network's own, else its package's."""
  return CASES.get(venue) or CASES.get(package_of(venue), [])


@dataclass(frozen=True, kw_only=True)
class CandlesResult:
  """Result of fetching one market's hourly candles over a window."""

  pages: Sequence[Sequence[Candle]] | None = None
  failure: str | None = None
  start: datetime = END - WINDOW * HOUR
  end: datetime = END

  @property
  def candles(self) -> list[Candle]:
    """Every candle across the pages, in the order they were yielded."""
    return [candle for page in self.pages or [] for candle in page]
