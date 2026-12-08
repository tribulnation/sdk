"""The package ships a PEP 561 marker, matching its `Typing :: Typed` classifier."""

from pathlib import Path

import tribulnation.sdk


def test_package_has_py_typed_marker():
  """Without `py.typed`, mypy treats the installed package as untyped."""
  assert (Path(tribulnation.sdk.__file__).parent / 'py.typed').is_file()
