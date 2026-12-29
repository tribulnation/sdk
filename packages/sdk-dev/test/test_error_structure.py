"""Only the SDK's own errors leave a venue package: no venue subclasses them."""

import ast
from pathlib import Path

IMPL = Path(__file__).resolve().parents[3] / 'packages/impl'
OPEN = {'Error', 'ApiError', 'OrderRejected', 'PositionLimitExceeded'}
"""The SDK errors with subclasses of their own; the others are `@final`."""


def test_no_venue_subclasses_an_sdk_error():
  """`@final` cannot cover the errors the SDK itself subclasses, so read the source."""
  found = [
    f'{path.relative_to(IMPL)}:{node.lineno} {node.name}'
    for path in IMPL.glob('*/pkg/**/*.py')
    for node in ast.walk(ast.parse(path.read_text()))
    if isinstance(node, ast.ClassDef)
    and any(ast.unparse(base).split('.')[-1] in OPEN for base in node.bases)
  ]
  assert found == []
