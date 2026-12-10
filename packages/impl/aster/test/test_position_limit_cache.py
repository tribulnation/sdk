"""`remaining_position_limit` over many symbols: shared account reads and a paced allowance (ADR 0069)."""

import asyncio
import sys
from datetime import timedelta
from decimal import Decimal
from typing_extensions import Any

import pytest
from typed_aster import BadRequest as ClientBadRequest
from typed_aster.futures.account.leverage_brackets import LeverageBrackets
from typed_aster.futures.market.remaining_openable_notional_value import (
  RemainingOpenableNotionalValue,
)
from typed_aster.futures.position.risk import Risk
from tribulnation.aster import AsterMarket
from tribulnation.aster.core import ALLOWANCE_SPACING, ALLOWANCE_TTL
from tribulnation.aster.market.markets import MAX_LEVERAGE_TTL, NativeMarket, PerpMarket
from tribulnation.sdk.core import ApiError, PositionLimitExceeded
from tribulnation.sdk.market import POSITION_LIMIT_TTL, RemainingPositionLimit

SYMBOLS = [f'S{i:02d}USDT' for i in range(22)]
"""As many symbols as production's strategies poll on one account."""


def row(symbol: str) -> dict[str, Any]:
  """A flat one-way `positionRisk` row at leverage 5 under a 2000 bracket cap."""
  return {
    'symbol': symbol,
    'leverage': 5,
    'marginType': 'cross',
    'positionSide': 'BOTH',
    'positionAmt': Decimal(0),
    'entryPrice': Decimal(0),
    'notional': Decimal(0),
    'maxNotionalValue': Decimal(2000),
  }


class Venue:
  """Counts the requests `remaining_position_limit` sends to the mocked venue."""

  def __init__(self, monkeypatch: pytest.MonkeyPatch, *, allowance: str = '500'):
    self.risk_calls = 0
    self.allowance_calls: list[str] = []
    self.fail_risk = 0
    """How many coming `positionRisk` requests fail."""
    self.release = asyncio.Event()
    self.release.set()
    self.allowance = Decimal(allowance)
    self.allowance_reads: list[tuple[str, int, float]] = []
    """Each allowance request's symbol, leverage and loop time."""
    self.top: dict[str, int] = {}
    """Per symbol, a maximum leverage below the rows' 5: above it is `-4028`."""
    self.failing: set[str] = set()
    """Symbols whose allowance requests always fail."""
    self.brackets_calls = 0
    self.fail_brackets = False

    async def risk(_: Any, symbol: str | None = None, **kwargs: Any):
      """The all-symbol answer; a request for one symbol would be a per-symbol read."""
      assert symbol is None, 'per-symbol positionRisk read'
      self.risk_calls += 1
      await self.release.wait()
      if self.fail_risk:
        self.fail_risk -= 1
        raise ApiError('positionRisk failed')
      return [row(s) for s in SYMBOLS]

    async def remaining(_: Any, symbol: str, *, leverage: int, **kwargs: Any):
      """The symbol's open-interest allowance."""
      self.allowance_calls.append(symbol)
      self.allowance_reads.append((symbol, leverage, asyncio.get_running_loop().time()))
      if symbol in self.failing:
        raise ApiError('remainingOpenableNotionalValue failed')
      if leverage > self.top.get(symbol, leverage):
        raise ClientBadRequest(400, {'code': -4028, 'msg': 'Invalid leverage'})
      return {'remainingOpenableNotionalValue': self.allowance}

    async def brackets(_: Any, symbol: str, **kwargs: Any) -> list[dict[str, Any]]:
      """The symbol's brackets, its maximum leverage first."""
      self.brackets_calls += 1
      if self.fail_brackets:
        raise ApiError('leverageBracket failed')
      return [
        {
          'symbol': symbol,
          'brackets': [{'bracket': 1, 'initialLeverage': self.top.get(symbol, 5)}],
        }
      ]

    monkeypatch.setattr(Risk, 'risk', risk)
    monkeypatch.setattr(
      RemainingOpenableNotionalValue, 'remaining_openable_notional_value', remaining
    )
    monkeypatch.setattr(LeverageBrackets, 'leverage_brackets', brackets)

  @property
  def requests(self) -> int:
    """Every request sent so far."""
    return self.risk_calls + len(self.allowance_calls)


def markets() -> list[PerpMarket]:
  """One perpetual per symbol, all of one account's client."""
  shared = AsterMarket.new(public=True).shared
  return [PerpMarket(shared=shared, symbol=s) for s in SYMBOLS]


def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
  """The running loop's time, set by the test."""
  now = [1000.0]
  monkeypatch.setattr(asyncio.get_running_loop(), 'time', lambda: now[0])
  return now


async def poll(perps: list[PerpMarket], **kwargs: Any) -> list[RemainingPositionLimit]:
  """Every symbol's limit at once, as a strategy's round reads them."""
  return await asyncio.gather(*(m.remaining_position_limit(**kwargs) for m in perps))


async def test_symbols_within_the_ttl_share_one_position_read(
  monkeypatch: pytest.MonkeyPatch,
):
  """Concurrent and back-to-back reads of every symbol send one `positionRisk` request."""
  venue, now, perps = Venue(monkeypatch), clock(monkeypatch), markets()
  await poll(perps)
  for m in perps:
    now[0] += 1
    await m.remaining_position_limit()
  assert venue.risk_calls == 1


async def test_the_ttl_elapsed_reads_again(monkeypatch: pytest.MonkeyPatch):
  """An answer older than the caller's `ttl` (the default included) is read again."""
  venue, now, perps = Venue(monkeypatch), clock(monkeypatch), markets()
  await poll(perps)
  now[0] += POSITION_LIMIT_TTL.total_seconds()
  await poll(perps)
  assert venue.risk_calls == 2
  await poll(perps, ttl=timedelta(seconds=5))
  assert venue.risk_calls == 2
  now[0] += 5
  await poll(perps, ttl=timedelta(seconds=5))
  assert venue.risk_calls == 3
  await poll(perps[:1], ttl=None)
  assert venue.risk_calls == 4


async def test_concurrent_callers_join_the_request_in_flight(
  monkeypatch: pytest.MonkeyPatch,
):
  """Callers arriving while the request is out wait for it rather than sending another."""
  venue, perps = Venue(monkeypatch), markets()
  venue.release.clear()
  waiting = asyncio.ensure_future(poll(perps))
  await asyncio.sleep(0)
  await asyncio.sleep(0)
  venue.release.set()
  assert len(await waiting) == len(SYMBOLS)
  assert venue.risk_calls == 1


async def test_failures_are_not_kept(monkeypatch: pytest.MonkeyPatch):
  """Every caller of a failed request sees its error; the next read asks again."""
  venue, perps = Venue(monkeypatch), markets()
  venue.fail_risk = 1
  results = await asyncio.gather(
    *(m.remaining_position_limit() for m in perps), return_exceptions=True
  )
  assert all(isinstance(r, ApiError) for r in results)
  assert venue.risk_calls == 1
  assert len(await poll(perps)) == len(SYMBOLS)
  assert venue.risk_calls == 2


async def test_allowances_are_paced_and_reused(monkeypatch: pytest.MonkeyPatch):
  """One allowance request per 30 s for all symbols; one not read yet has no open-interest bound."""
  venue, now, perps = Venue(monkeypatch), clock(monkeypatch), markets()
  first = await poll(perps)
  assert venue.allowance_calls == [SYMBOLS[0]]
  assert first[0] == RemainingPositionLimit(long=Decimal(500), short=Decimal(500))
  assert first[1] == RemainingPositionLimit(long=Decimal(2000), short=Decimal(2000))
  now[0] += 30
  second = await poll(perps)
  assert venue.allowance_calls == SYMBOLS[:2]
  assert second[1] == first[0]


async def test_a_position_limit_refusal_reads_the_limits_again(
  monkeypatch: pytest.MonkeyPatch,
):
  """After `-5018` the positions are read again, and the allowance at its next turn, its last answer standing meanwhile."""
  venue, now, perps = Venue(monkeypatch), clock(monkeypatch), markets()
  await poll(perps[:1])
  shared = perps[0].shared
  shared.stale_limits(SYMBOLS[0])
  venue.allowance = Decimal(100)
  now[0] += 1
  limit = await perps[0].remaining_position_limit()
  assert venue.risk_calls == 2
  assert limit == RemainingPositionLimit(long=Decimal(500), short=Decimal(500))
  now[0] += 30
  limit = await perps[0].remaining_position_limit()
  assert limit == RemainingPositionLimit(long=Decimal(100), short=Decimal(100))
  assert venue.allowance_calls == [SYMBOLS[0]] * 2


async def test_place_order_refused_at_the_limit_marks_the_limits_stale(
  monkeypatch: pytest.MonkeyPatch,
):
  """`place_order` raising `PositionLimitExceeded` calls `Shared.stale_limits`."""
  perp = markets()[0]
  stale: list[str] = []

  def stale_limits(_: Any, symbol: str):
    """Record the symbol instead of marking its reads stale."""
    stale.append(symbol)

  monkeypatch.setattr(type(perp.shared), 'stale_limits', stale_limits)

  async def refuse(*args: Any, **kwargs: Any):
    raise PositionLimitExceeded('-5018')

  monkeypatch.setattr(NativeMarket, 'place_order', refuse)
  with pytest.raises(PositionLimitExceeded):
    await perp.place_order(object())  # type: ignore[arg-type]
  assert stale == [SYMBOLS[0]]


async def test_request_budget_of_a_minute_of_polling(monkeypatch: pytest.MonkeyPatch):
  """22 symbols polled every 5 s for a minute at the default `ttl` send at most 4 requests,
  and over 15 minutes every symbol gets its allowance at no more than 4 requests a minute."""
  venue, now, perps = Venue(monkeypatch), clock(monkeypatch), markets()
  start = now[0]
  for step in range(12):
    now[0] = start + 5 * step
    await poll(perps)
  assert venue.requests <= 4
  per_minute: list[int] = []
  for minute in range(1, 15):
    before = venue.requests
    for step in range(12):
      now[0] = start + 60 * minute + 5 * step
      await poll(perps)
    per_minute.append(venue.requests - before)
  assert max(per_minute) <= 4
  assert set(venue.allowance_calls) == set(SYMBOLS)


async def test_more_symbols_than_turns_all_get_their_allowance(
  monkeypatch: pytest.MonkeyPatch,
):
  """With more symbols than turns per `ALLOWANCE_TTL`, a free turn goes to the oldest
  answer asked for, so the symbols last in a round are not starved."""
  symbols = [f'S{i:02d}USDT' for i in range(50)]
  monkeypatch.setattr(sys.modules[__name__], 'SYMBOLS', symbols)
  venue, now, perps = Venue(monkeypatch), clock(monkeypatch), markets()
  start = now[0]
  for step in range(12 * 30):
    now[0] = start + 5 * step
    await poll(perps)
  assert set(venue.allowance_calls) == set(symbols)
  assert len(venue.allowance_calls) <= 2 * 30


async def test_a_full_open_interest_cap_leaves_nothing_to_open(
  monkeypatch: pytest.MonkeyPatch,
):
  """An allowance of `0` (the symbol's open-interest tier is full) leaves 0 in both directions."""
  Venue(monkeypatch, allowance='0')
  limit = await markets()[0].remaining_position_limit()
  assert limit == RemainingPositionLimit(long=Decimal(0), short=Decimal(0))


async def test_an_invalid_leverage_reads_the_allowance_at_the_maximum(
  monkeypatch: pytest.MonkeyPatch,
):
  """A `-4028` at the account's 5x under a 3x maximum reads the allowance at 3x from the
  next turn on, and never sends 5x again."""
  venue, now, perp = Venue(monkeypatch), clock(monkeypatch), markets()[0]
  venue.top[SYMBOLS[0]] = 3
  cap = RemainingPositionLimit(long=Decimal(2000), short=Decimal(2000))
  assert await perp.remaining_position_limit() == cap
  now[0] += ALLOWANCE_SPACING.total_seconds()
  allowed = RemainingPositionLimit(long=Decimal(500), short=Decimal(500))
  assert await perp.remaining_position_limit() == allowed
  now[0] += ALLOWANCE_TTL.total_seconds()
  assert await perp.remaining_position_limit() == allowed
  assert [(s, lev) for s, lev, _ in venue.allowance_reads] == [
    (SYMBOLS[0], 5),
    (SYMBOLS[0], 3),
    (SYMBOLS[0], 3),
  ]
  assert venue.brackets_calls == 2


async def test_no_maximum_leverage_leaves_only_the_bracket_cap(
  monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
  """After a `-4028`, a failing bracket read leaves no open-interest bound, logged once and
  asked again after a minute, without raising."""
  venue, now, perp = Venue(monkeypatch), clock(monkeypatch), markets()[0]
  venue.top[SYMBOLS[0]] = 3
  venue.fail_brackets = True
  cap = RemainingPositionLimit(long=Decimal(2000), short=Decimal(2000))
  for _ in range(3):
    assert await perp.remaining_position_limit() == cap
    now[0] += 30
  assert venue.brackets_calls == 2
  assert [(s, lev) for s, lev, _ in venue.allowance_reads] == [(SYMBOLS[0], 5)]
  assert sum('no maximum leverage' in r.message for r in caplog.records) == 1


async def test_a_failing_allowance_waits_its_turn(monkeypatch: pytest.MonkeyPatch):
  """A symbol whose allowance always fails takes no turn from the others: each of them
  is still read again once its answer is past `ALLOWANCE_TTL`."""
  symbols = ['S00USDT', 'S01USDT', 'S02USDT']
  monkeypatch.setattr(sys.modules[__name__], 'SYMBOLS', symbols)
  venue, now, perps = Venue(monkeypatch), clock(monkeypatch), markets()
  venue.failing.add(symbols[0])
  start = now[0]
  for step in range(12 * 45):
    now[0] = start + 5 * step
    await asyncio.gather(
      *(m.remaining_position_limit() for m in perps), return_exceptions=True
    )
  ttl, spacing = ALLOWANCE_TTL.total_seconds(), ALLOWANCE_SPACING.total_seconds()
  for symbol in symbols[1:]:
    times = [start] + [t for s, _, t in venue.allowance_reads if s == symbol]
    assert len(times) >= 4
    assert max(b - a for a, b in zip(times, times[1:])) <= ttl + 2 * spacing


async def test_a_raised_maximum_reads_the_leverage_again(
  monkeypatch: pytest.MonkeyPatch,
):
  """Once Aster raises the maximum back to the account's 5x, the next turn after the
  maximum's `MAX_LEVERAGE_TTL` reads the allowance at 5x again and uses it."""
  venue, now, perp = Venue(monkeypatch), clock(monkeypatch), markets()[0]
  venue.top[SYMBOLS[0]] = 3
  cap = RemainingPositionLimit(long=Decimal(2000), short=Decimal(2000))
  assert await perp.remaining_position_limit() == cap
  now[0] += ALLOWANCE_SPACING.total_seconds()
  allowed = RemainingPositionLimit(long=Decimal(500), short=Decimal(500))
  assert await perp.remaining_position_limit() == allowed
  venue.top[SYMBOLS[0]] = 10
  venue.allowance = Decimal(700)
  now[0] += max(MAX_LEVERAGE_TTL, ALLOWANCE_TTL).total_seconds()
  assert await perp.remaining_position_limit() == cap
  now[0] += ALLOWANCE_SPACING.total_seconds()
  raised = RemainingPositionLimit(long=Decimal(700), short=Decimal(700))
  assert await perp.remaining_position_limit() == raised
  assert [(s, lev) for s, lev, _ in venue.allowance_reads] == [
    (SYMBOLS[0], 5),
    (SYMBOLS[0], 3),
    (SYMBOLS[0], 5),
  ]
