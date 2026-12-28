"""The private failure log keeps tracebacks, without the run's credentials."""

from pathlib import Path

import pytest

from sdk_dev.failure_log import failures
from sdk_dev.integration.support import describe_exception


@pytest.fixture
def accounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
  """An accounts file with one literal secret, and two credentials in the environment."""
  monkeypatch.setenv('VENUE_API_KEY', 'key-in-env')
  monkeypatch.setenv('VENUE_PRIVATE_KEY', 'pem line one\npem line two')
  path = tmp_path / 'accounts.toml'
  path.write_text('[accounts.a]\nvenue = "kraken"\napi_secret = "secret-in-file"\n')
  return path


def test_the_traceback_is_kept_without_credentials(
  tmp_path: Path, accounts: Path, capfd: pytest.CaptureFixture[str]
):
  """Cause, source line and payload stay, for the owner only and never on a console."""
  with failures.keep(tmp_path / 'run', accounts):
    try:
      raise ValueError('key-in-env, secret-in-file, pem line one\npem line two, 7.25')
    except ValueError as error:
      describe_exception(error)
  describe_exception(ValueError('after the recording'))
  log = tmp_path / 'run.failures.log'
  text = log.read_text()
  assert 'ValueError: …, …, …\n…, 7.25' in text and 'test_failure_log.py", line' in text
  assert 'in-env' not in text and 'in-file' not in text and 'pem' not in text
  assert 'after the recording' not in text
  assert log.stat().st_mode & 0o777 == 0o600
  assert capfd.readouterr() == ('', '')


def test_an_escaped_key_is_removed(tmp_path: Path, accounts: Path):
  """A repr shows the line breaks of a PEM key as text."""
  with failures.keep(tmp_path / 'run', accounts):
    failures.add('check', repr('pem line one\npem line two'))
  assert (tmp_path / 'run.failures.log').read_text() == "check\n'…\\n…'\n\n"


@pytest.mark.parametrize('output', ['missing/run', 'n' * 250])
def test_an_unwritable_log_does_not_raise(tmp_path: Path, accounts: Path, output: str):
  """The check keeps its own outcome, and its error is not printed by a second one."""
  with failures.keep(tmp_path / output, accounts):
    failures.add('check', ValueError('bad'))
