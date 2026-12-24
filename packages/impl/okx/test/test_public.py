"""Whose credentials a surface uses."""

import pytest
from typed_okx import OKX
from tribulnation.sdk.core import AuthError
from tribulnation.okx import OkxMarket, Report
from tribulnation.okx.market.impl.mixin import Cache

VARIABLES = ('OKX_API_KEY', 'OKX_API_SECRET', 'OKX_PASSPHRASE')


@pytest.mark.parametrize('demo', [False, True])
async def test_public_reads_no_key(monkeypatch: pytest.MonkeyPatch, demo: bool):
  """With keys in the environment, a public client still has none to sign with."""
  for name in VARIABLES:
    monkeypatch.setenv(name, 'invented')
  venue = OkxMarket.new(public=True, demo=demo)
  with pytest.raises(AuthError):
    await venue.account_config()


def test_the_environment_is_the_default(monkeypatch: pytest.MonkeyPatch):
  """A private surface takes what is omitted from it, and raises when it is not there."""
  for name in VARIABLES:
    monkeypatch.setenv(name, 'invented')
  assert Report.new(site='eea').site == 'eea'
  monkeypatch.delenv('OKX_PASSPHRASE')
  for surface in (Report, OkxMarket):
    with pytest.raises(AuthError):
      surface.new()
    surface.new(passphrase='invented')


def test_ids():
  """Demo trading is a venue of its own, and the account key defaults to the venue."""
  assert OkxMarket.new(public=True).account_id == 'okx'
  assert OkxMarket.new(public=True, demo=True).account_id == 'okx_testnet'
  venue = OkxMarket.new(public=True, account_id='mine')
  assert (venue.account_id, venue.venue_id) == ('mine', 'okx')


async def test_every_part_keeps_the_venue(client: OKX):
  """Demo trading keeps its own ID, and the account's name, down to each market."""
  venue = OkxMarket(client=client, demo=True, cache=Cache(account_id='mine'))
  for id in ('spot:BTC-USDC', 'perp:BTC-USDT-SWAP'):
    market = await venue.market(id)
    assert (market.venue_id, market.id) == ('okx_testnet', f'mine:{id}')
  assert [e['id'] for e in await venue.exchanges()] == ['spot', 'perp']
  with pytest.raises(ValueError):
    await venue.exchange('margin')
