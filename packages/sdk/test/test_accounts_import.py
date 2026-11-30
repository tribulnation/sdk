"""`accounts` imports on its own from the package root."""

import subprocess
import sys


def test_accounts_imports_alone_from_the_root():
  """`from tribulnation.sdk import accounts` works in a fresh interpreter, without
  importing anything else first (the lazy stub must declare the submodule)."""
  code = 'from tribulnation.sdk import accounts; print(accounts.Kucoin.__name__)'
  out = subprocess.run(
    [sys.executable, '-c', code], capture_output=True, text=True, check=True
  )
  assert out.stdout.strip() == 'Kucoin'
