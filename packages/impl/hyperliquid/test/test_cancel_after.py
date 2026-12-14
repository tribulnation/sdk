"""`cancel_all_after` over Hyperliquid's account-wide `scheduleCancel`: the signed action a
real `Exchange` client sends over a stub transport. Nothing reaches the network."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from eth_account import Account
from typing_extensions import Any, cast
from typed_hyperliquid.exchange import Exchange

from tribulnation.hyperliquid.market.impl import PerpMarketMixin, cancel_all_after
from tribulnation.sdk import ApiError, BadRequest

ACCEPTED: dict[str, Any] = {'status': 'ok', 'response': {'type': 'scheduleCancel'}}


def exchange(*answers: dict[str, Any]) -> tuple[Exchange, list[dict[str, Any]]]:
  """A testnet `Exchange` with a throwaway key, answering from `answers`, and the bodies it posted."""
  client = Exchange.http(Account.create().key.hex(), mainnet=False)
  posted: list[dict[str, Any]] = []
  replies = list(answers)

  async def answer(body: dict[str, Any]) -> dict[str, Any]:
    posted.append(body)
    return replies.pop(0)

  cast(Any, client.client).request = AsyncMock(side_effect=answer)
  return client, posted


def market(client: Exchange) -> PerpMarketMixin:
  """A market whose client's `exchange` is `client`."""
  return cast(PerpMarketMixin, SimpleNamespace(client=SimpleNamespace(exchange=client)))


async def test_arms_the_account_timer_in_epoch_milliseconds():
  """The action carries the deadline as epoch milliseconds, `after` from now."""
  client, posted = exchange(ACCEPTED)

  timer = await cancel_all_after(market(client), timedelta(seconds=60))

  assert timer.scope == 'account' and timer.min_after == timedelta(seconds=6)
  assert timer.deadline is not None
  (action,) = [body['action'] for body in posted]
  assert action.keys() == {'type', 'time'} and action['type'] == 'scheduleCancel'
  assert abs(action['time'] - timer.deadline.timestamp() * 1000) < 1


async def test_zero_clears_the_timer():
  """Zero sends the action without `time`, which clears the scheduled cancel."""
  client, posted = exchange(ACCEPTED)

  timer = await cancel_all_after(market(client), timedelta(0))

  assert timer.deadline is None
  assert [body['action'] for body in posted] == [{'type': 'scheduleCancel'}]


@pytest.mark.parametrize('seconds', [5, 4.9, -1])
async def test_below_five_seconds_is_refused_before_sending(seconds: float):
  """Hyperliquid takes a time at least 5 s ahead on arrival: 5 or closer raises, and nothing is sent."""
  client, posted = exchange()

  with pytest.raises(BadRequest):
    await cancel_all_after(market(client), timedelta(seconds=seconds))
  assert posted == []


async def test_a_refusal_raises_api_error():
  """A refused action (e.g. the volume gate) is an `ApiError`."""
  client, _ = exchange({'status': 'err', 'response': 'Cannot set scheduled cancel'})

  with pytest.raises(ApiError, match='Cannot set scheduled cancel'):
    await cancel_all_after(market(client), timedelta(seconds=60))
