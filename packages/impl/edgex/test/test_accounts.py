"""`accounts.Edgex` resolution and the surfaces `MarketSDK` and `ReportSDK` build. The
credentials are made up, and nothing is sent."""

import pytest

from tribulnation.edgex import EdgexMarket, Report
from tribulnation.sdk import MarketSDK, ReportSDK
from tribulnation.sdk.impl import accounts

KEYS = {
  'EDGEX_ACCOUNT_ID': '42',
  'EDGEX_API_KEY': 'key',
  'EDGEX_API_SECRET': 'secret',
  'EDGEX_PASSPHRASE': 'phrase',
}
SIGNER = '0x' + '11' * 32


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch):
  """The variables an API key needs."""
  for name, value in KEYS.items():
    monkeypatch.setenv(name, value)


@pytest.mark.parametrize('missing', KEYS)
def test_a_private_account_needs_every_api_credential(
  keys: None, monkeypatch: pytest.MonkeyPatch, missing: str
):
  """The missing one is named; the signer key is optional, and `public` needs none."""
  accounts.Edgex().verify_env_vars()
  monkeypatch.delenv(missing)
  with pytest.raises(ValueError, match=missing):
    accounts.Edgex().verify_env_vars()
  accounts.Edgex(public=True).verify_env_vars()


def test_secrets_stay_out_of_repr():
  """Only the account id shows."""
  account = accounts.Edgex(
    trading_account_id='42',
    api_key='secret-1',
    api_secret='secret-2',
    passphrase='secret-3',
    signer_private_key='secret-4',
  )
  assert "trading_account_id='42'" in repr(account) and 'secret-' not in repr(account)


async def test_sdks_build_the_keys_account(keys: None, monkeypatch: pytest.MonkeyPatch):
  """The market gets the signer key; a report is not given it."""
  monkeypatch.setenv('SIGNER', SIGNER)
  account = accounts.Edgex(signer_private_key='$SIGNER')
  venue = MarketSDK({'main': account}).all['main']
  assert isinstance(venue, EdgexMarket)
  assert (venue.id, venue.venue_id) == ('main', 'edgex')
  credentials = venue.shared.client.http.credentials
  assert credentials is not None
  assert (credentials.account_id, credentials.api_key) == ('42', 'key')
  assert credentials.signer is not None
  report = ReportSDK({'main': account}).venue('main')
  assert isinstance(report, Report)
  credentials = report.shared.client.http.credentials
  assert credentials is not None and credentials.signer is None


@pytest.mark.parametrize(
  ('account', 'signs'),
  [
    (accounts.Edgex(), True),
    (accounts.Edgex(api_key='$OTHER_KEY'), False),
    (accounts.Edgex(api_key='$OTHER_KEY', signer_private_key=SIGNER), True),
    (
      accounts.Edgex(
        api_key='$OTHER_KEY', signer_private_key='$EDGEX_SIGNER_PRIVATE_KEY'
      ),
      True,
    ),
  ],
  ids=['all default', 'own key', 'own key and signer', 'own key, signer variable'],
)
async def test_the_signer_variable_goes_with_the_api_key_variable(
  keys: None, monkeypatch: pytest.MonkeyPatch, account: accounts.Edgex, signs: bool
):
  """Another account's API key does not pick up the signer in the environment."""
  monkeypatch.setenv('OTHER_KEY', 'other')
  monkeypatch.setenv('EDGEX_SIGNER_PRIVATE_KEY', SIGNER)
  venue = MarketSDK({'main': account}).all['main']
  assert isinstance(venue, EdgexMarket)
  credentials = venue.shared.client.http.credentials
  assert credentials is not None
  assert (credentials.signer is not None) is signs


async def test_a_public_account_has_no_credentials(keys: None):
  """`public` ignores the variables, and has nothing to report on."""
  account = accounts.Edgex(public=True)
  venue = MarketSDK({'pub': account}).all['pub']
  assert isinstance(venue, EdgexMarket)
  assert venue.shared.client.http.credentials is None
  with pytest.raises(ValueError, match='public'):
    ReportSDK({'pub': account}).venue('pub')
