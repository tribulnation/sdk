"""Private local tracebacks of failed evidence checks; never part of the evidence."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import tomllib
import traceback

from typing_extensions import cast

CREDENTIAL = re.compile(
  'KEY|SIGNER|SECRET|TOKEN|PASS|MNEMONIC|CLIENT_ID|RPC', re.IGNORECASE
)
"""Names of the environment variables and account fields that hold a credential; a node's
RPC URL can contain one."""


def credentials(accounts: Path) -> set[str]:
  """The credentials of the environment and the accounts file, line by line."""
  config = cast(
    dict[str, dict[str, dict[str, object]]], tomllib.loads(accounts.read_text())
  )
  fields: list[tuple[str, object]] = [*os.environ.items()]
  for account in config.get('accounts', {}).values():
    fields += account.items()
  values = [str(value) for name, value in fields if CREDENTIAL.search(name)]
  # A PEM key spans lines, which a traceback may show escaped.
  lines = {line for value in values for line in re.split(r'\n|\\n', value)}
  return {line for line in lines if len(line) >= 4}


@dataclass
class FailureLog:
  """Appends tracebacks to the file of the current recording, if there is one."""

  path: Path | None = None
  accounts: Path = Path()

  @contextmanager
  def keep(self, output: Path, accounts: Path) -> Iterator[None]:
    """Record failures beside the report directory `output`, readable by its owner."""
    self.path = output.parent / f'{output.name}.failures.log'
    self.accounts = accounts
    try:
      yield
    finally:
      self.path = None

  def add(self, check: str, error: BaseException | str):
    """Append a failed check's traceback. A log that cannot be written is left out:
    raising here would change the check's outcome, or print the error."""
    if self.path is None:
      return
    if isinstance(error, BaseException):
      error = ''.join(traceback.format_exception(error))
    try:
      for value in sorted(credentials(self.accounts), key=len, reverse=True):
        error = error.replace(value, '…')
      file = os.open(self.path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
      with open(file, 'a', encoding='utf-8', errors='backslashreplace') as log:
        log.write(f'{check}\n{error}\n\n')
    except (OSError, ValueError):
      return


failures = FailureLog()
