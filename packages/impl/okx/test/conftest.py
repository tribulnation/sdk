"""An OKX client without a network, listing invented instruments."""

from dataclasses import dataclass, field
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_okx import OKX
from typed_okx.public.instruments import Instrument
from tribulnation.sdk.market import PerpMarket, SpotMarket
from tribulnation.okx import OkxMarket

from .trading_fakes import Trading


def instrument(**fields: Any) -> Instrument:
  """A live instrument, with OKX's empty strings where `fields` has nothing."""
  row = Instrument(
    instType='SPOT',
    seriesId='',
    instId='',
    uly='',
    groupId='1',
    instFamily='',
    category='1',
    baseCcy='',
    quoteCcy='',
    settleCcy='',
    ctVal='',
    ctMult='',
    ctValCcy='',
    optType='',
    stk='',
    listTime='',
    auctionEndTime='',
    contTdSwTime='',
    preMktSwTime='',
    openType='',
    expTime='',
    lever='',
    tickSz=Decimal('0.1'),
    lotSz=Decimal('1'),
    minSz=Decimal('1'),
    ctType='',
    alias='',
    state='live',
    ruleType='normal',
    maxLmtSz=Decimal('1000'),
    maxMktSz=Decimal('100'),
    maxLmtAmt=Decimal('20000000'),
    maxMktAmt='',
    maxTwapSz='',
    maxIcebergSz='',
    maxTriggerSz='',
    maxStopSz='',
    futureSettlement=False,
    tradeQuoteCcyList=[],
    instIdCode=1,
    instCategory='1',
    initPxLmtPct='',
    floatPxLmtPct='',
    maxPxLmtPct='',
    upcChg=[],
  )
  row.update(fields)  # pyright: ignore[reportArgumentType, reportCallIssue]
  return row


@dataclass
class Instruments:
  """Fake of `public.instruments`: serves `rows`, and records the types asked."""

  rows: list[Instrument]
  calls: list[str] = field(default_factory=list[str])

  async def __call__(self, inst_type: str) -> list[Instrument]:
    """The rows of one type."""
    self.calls.append(inst_type)
    return [row for row in self.rows if row['instType'] == inst_type]

  def add(self, **fields: Any):
    """List one more instrument."""
    self.rows.append(instrument(**fields))


@pytest.fixture
def instruments() -> Instruments:
  """A pair, a swap of 0.01 BTC and an X-Perp of 0.0001 BTC."""
  contract: dict[str, Any] = {
    'ctType': 'linear',
    'ctValCcy': 'BTC',
    'ctMult': Decimal(1),
    'lever': Decimal(50),
  }
  return Instruments(
    [
      instrument(
        instId='BTC-USDC',
        baseCcy='BTC',
        quoteCcy='USDC',
        lotSz=Decimal('0.00000001'),
        minSz=Decimal('0.00001'),
      ),
      instrument(
        **contract,
        instType='SWAP',
        instId='BTC-USDT-SWAP',
        uly='BTC-USDT',
        instFamily='BTC-USDT',
        settleCcy='USDT',
        ctVal=Decimal('0.01'),
        lotSz=Decimal('0.01'),
        minSz=Decimal('0.01'),
      ),
      instrument(
        **contract,
        instType='FUTURES',
        ruleType='xperp',
        instId='BTC-USD_UM_XPERP-310404',
        uly='BTC-USD',
        instFamily='BTC-USD_UM_XPERP',
        settleCcy='USD',
        ctVal=Decimal('0.0001'),
      ),
    ]
  )


@pytest.fixture
def client(instruments: Instruments, monkeypatch: pytest.MonkeyPatch) -> OKX:
  """A public client that lists `instruments`; tests replace the other methods they use."""
  client = OKX.new(public=True)
  monkeypatch.setattr(client.public, 'instruments', instruments)
  return client


@pytest.fixture
def trading(client: OKX, monkeypatch: pytest.MonkeyPatch) -> Trading:
  """The client's trading endpoints, for an account in futures mode."""
  trading = Trading()
  trading.install(client, monkeypatch)
  return trading


@pytest.fixture
def venue(client: OKX) -> OkxMarket:
  """The venue over the fake client."""
  return OkxMarket(client=client)


@pytest.fixture
async def spot(venue: OkxMarket) -> SpotMarket:
  """The pair."""
  return await venue.spot_market('spot:BTC-USDC')


@pytest.fixture
async def swap(venue: OkxMarket) -> PerpMarket:
  """The swap of 0.01 BTC."""
  return await venue.perp_market('perp:BTC-USDT-SWAP')


@pytest.fixture
async def xperp(venue: OkxMarket) -> PerpMarket:
  """The X-Perp of 0.0001 BTC."""
  return await venue.perp_market('perp:BTC-USD_UM_XPERP-310404')
