"""Enforce the SDK layout that scopes per-venue code to its venue's evidence (ADR 0074).

Wiring files are outside every venue's release evidence, so they must hold nothing
behavioral: imports, the `Account` union, and delegations matched by venue. Per-venue
modules count only for their venue, so they must not reach into another venue.
"""

import ast
from importlib import import_module
from pathlib import Path

import pytest
from typing_extensions import Literal, get_args, get_origin, get_type_hints

from sdk_dev.release_scope import (
  SDK_IMPL,
  SHARED_MODULES,
  VENUE_MODULE_DIRS,
  WIRING,
  WIRING_DIR,
  relevant_path,
  venue_module,
  wiring,
)

ROOT = Path(__file__).resolve().parents[3]
VENUES = sorted(
  path.parent.name for path in (ROOT / 'packages/impl').glob('*/impl.toml')
)
MODULES = {venue.replace('-', '_'): venue for venue in VENUES}
DISPATCH_FILES = sorted((ROOT / WIRING_DIR).glob('*.py'))


def tree(name: str) -> ast.Module:
  """Parse one repository file."""
  return ast.parse((ROOT / name).read_text())


def docstring(node: ast.stmt) -> bool:
  """Whether a statement is a bare string (a docstring)."""
  return (
    isinstance(node, ast.Expr)
    and isinstance(node.value, ast.Constant)
    and isinstance(node.value.value, str)
  )


def imports_only(node: ast.stmt) -> bool:
  """Whether a statement imports, or is an `if TYPE_CHECKING:` block of imports."""
  if isinstance(node, (ast.Import, ast.ImportFrom)):
    return True
  else:
    return (
      isinstance(node, ast.If)
      and isinstance(node.test, ast.Name)
      and node.test.id == 'TYPE_CHECKING'
      and not node.orelse
      and all(isinstance(item, (ast.Import, ast.ImportFrom)) for item in node.body)
    )


def relative(path: Path) -> str:
  """A repository-relative POSIX path, as release scope sees it."""
  return path.relative_to(ROOT).as_posix()


@pytest.mark.parametrize('directory', [*VENUE_MODULE_DIRS, WIRING_DIR])
def test_scoped_directories_hold_only_known_modules(directory: str):
  """Every file in a scoped directory is wiring, shared, or named after a venue package."""
  for path in (ROOT / directory).iterdir():
    if path.name == '__pycache__':
      continue
    name = relative(path)
    assert path.is_file() and path.suffix == '.py', name
    if directory == WIRING_DIR:
      assert wiring(name), name
    elif name not in WIRING | SHARED_MODULES:
      assert venue_module(name) in MODULES, f'{name} names no venue package'


@pytest.mark.parametrize('name', sorted(WIRING) + [f'{WIRING_DIR}__init__.py'])
def test_package_wiring_holds_imports_and_type_aliases_only(name: str):
  """Package `__init__` wiring imports and, for accounts, builds the `Account` union."""
  body = tree(name).body
  assert body and docstring(body[0]), name
  for node in body[1:]:
    if isinstance(node, ast.Assign):
      # A type alias: a subscripted union whose only call is the pydantic discriminator.
      assert name == f'{SDK_IMPL}accounts/__init__.py'
      assert [target.id for target in node.targets if isinstance(target, ast.Name)] == [
        'Account'
      ]
      assert isinstance(node.value, ast.Subscript)
      calls = [item for item in ast.walk(node.value) if isinstance(item, ast.Call)]
      assert (
        len(calls) == 1 and ast.unparse(calls[0]) == "_pydantic.Discriminator('venue')"
      )
    else:
      assert imports_only(node), f'{name}:{node.lineno} is not an import'


def delegation(node: ast.stmt, surface: str, factories: set[str]) -> str:
  """Check `return <venue module>.<surface>(params, kw=self.attr)`; return the module."""
  assert isinstance(node, ast.Return) and isinstance(node.value, ast.Call)
  call = node.value
  assert isinstance(call.func, ast.Attribute) and call.func.attr == surface
  assert isinstance(call.func.value, ast.Name) and call.func.value.id in factories
  assert all(isinstance(arg, ast.Name) for arg in call.args)
  for keyword in call.keywords:
    value = keyword.value
    assert isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name)
    assert value.value.id == 'self' and keyword.arg == value.attr
  return call.func.value.id


def venues_of(pattern: ast.pattern) -> set[str]:
  """The venue strings a `case` pattern matches; only string literals are allowed."""
  if isinstance(pattern, ast.MatchOr):
    return {venue for item in pattern.patterns for venue in venues_of(item)}
  else:
    assert isinstance(pattern, ast.MatchValue) and isinstance(
      pattern.value, ast.Constant
    )
    assert isinstance(pattern.value.value, str)
    return {pattern.value.value}


def account_venues(account: type) -> set[str]:
  """The `venue` literals an account class accepts."""
  hint = get_type_hints(account)['venue']
  assert get_origin(hint) is Literal
  return set(get_args(hint))


@pytest.mark.parametrize('path', DISPATCH_FILES, ids=lambda path: path.name)
def test_dispatch_is_wiring_only(path: Path):
  """A dispatch class only delegates to the matching venue's factory and matches venues."""
  name = relative(path)
  surface = path.stem
  module = import_module(f'tribulnation.sdk.impl.dispatch.{surface}')
  body = tree(name).body
  assert body and docstring(body[0])
  factories: set[str] = set()
  classes = [node for node in body[1:] if isinstance(node, ast.ClassDef)]
  for node in body[1:]:
    if (
      isinstance(node, ast.ImportFrom)
      and node.module == 'tribulnation.sdk.impl.factories'
    ):
      factories |= {alias.name for alias in node.names if alias.asname is None}
    assert isinstance(node, ast.ClassDef) or imports_only(node), f'{name}:{node.lineno}'
  if surface == '__init__':
    assert not classes
    return
  assert len(classes) == 1
  klass = classes[0]
  runtime = getattr(module, klass.name)
  assert not klass.bases and not klass.keywords and not klass.decorator_list
  assert docstring(klass.body[0])
  methods: dict[str, str] = {}
  for node in klass.body[1:]:
    if isinstance(node, ast.AnnAssign):
      assert node.value is None, f'{name}:{node.lineno} sets a default'
      continue
    assert isinstance(node, ast.FunctionDef), f'{name}:{node.lineno}'
    assert not node.decorator_list
    assert not node.args.defaults and not node.args.kw_defaults
    statements = node.body[1:] if docstring(node.body[0]) else node.body
    assert len(statements) == 1, f'{name}:{node.name} does more than delegate'
    if node.name == 'dispatch':
      continue
    target = delegation(statements[0], surface, factories)
    account = get_type_hints(getattr(runtime, node.name))['account']
    # The account class and the factory module belong to the same venue.
    assert account.__module__ == f'tribulnation.sdk.impl.accounts.{target}', node.name
    methods[node.name] = target
  dispatch = next(
    node
    for node in klass.body
    if isinstance(node, ast.FunctionDef) and node.name == 'dispatch'
  )
  match = dispatch.body[-1]
  assert isinstance(match, ast.Match) and ast.unparse(match.subject) == 'account.venue'
  *cases, default = match.cases
  assert isinstance(default.pattern, ast.MatchAs) and default.pattern.pattern is None
  assert default.guard is None and len(default.body) == 1
  assert isinstance(default.body[0], ast.Raise)
  routed: set[str] = set()
  seen: set[str] = set()
  for case in cases:
    assert case.guard is None and len(case.body) == 1
    returned = case.body[0]
    assert isinstance(returned, ast.Return) and isinstance(returned.value, ast.Call)
    call = returned.value
    assert (
      isinstance(call.func, ast.Attribute) and ast.unparse(call.func.value) == 'self'
    )
    assert call.func.attr in methods and not call.keywords
    assert all(isinstance(arg, ast.Name) for arg in call.args)
    account = get_type_hints(getattr(runtime, call.func.attr))['account']
    # Venues route only to the method whose account accepts them (a surface may leave
    # a venue's testnet unsupported), and each venue routes once.
    venues = venues_of(case.pattern)
    assert venues <= account_venues(account), call.func.attr
    assert not venues & seen, call.func.attr
    seen |= venues
    routed.add(call.func.attr)
  assert routed == set(methods)


def venue_files() -> list[tuple[str, str]]:
  """Every per-venue account and factory module, with its module name."""
  return [
    (relative(path), path.stem)
    for directory in VENUE_MODULE_DIRS
    for path in sorted((ROOT / directory).glob('*.py'))
    if relative(path) not in WIRING | SHARED_MODULES
  ]


@pytest.mark.parametrize(('name', 'module'), venue_files())
def test_venue_module_imports_only_its_venue(name: str, module: str):
  """A venue module imports no other venue's module, package or the wiring."""
  for node in ast.walk(tree(name)):
    targets: list[str] = []
    if isinstance(node, ast.ImportFrom):
      if node.level:
        package = name.removeprefix('packages/sdk/pkg/src/').rsplit('/', node.level)[0]
        base = package.replace('/', '.')
        targets = [f'{base}.{node.module}' if node.module else base]
        if node.module is None:
          targets = [f'{base}.{alias.name}' for alias in node.names]
      else:
        targets = [node.module or '']
    elif isinstance(node, ast.Import):
      targets = [alias.name for alias in node.names]
    for target in targets:
      parts = target.split('.')
      if parts[:3] == ['tribulnation', 'sdk', 'impl'] and parts[3:4] in (
        ['accounts'],
        ['factories'],
        ['dispatch'],
      ):
        assert parts[3] != 'dispatch', f'{name} imports wiring'
        assert len(parts) == 5, f'{name} imports the {parts[3]} wiring'
        assert parts[4] in {module, 'base'}, f'{name} imports another venue: {target}'
      elif parts[0] == 'tribulnation' and len(parts) > 1 and parts[1] in MODULES:
        assert parts[1] == module, f'{name} imports another venue: {target}'


@pytest.mark.parametrize(('name', 'module'), venue_files())
def test_venue_module_path_maps_to_its_venue_only(name: str, module: str):
  """Release scope counts a venue module for its own venue and no other."""
  assert [venue for venue in VENUES if relevant_path(name, venue)] == [MODULES[module]]


def test_wiring_and_shared_paths():
  """Wiring counts for no venue; shared modules and unknown files count for every one."""
  for name in [*WIRING, *map(relative, DISPATCH_FILES)]:
    assert not any(relevant_path(name, venue) for venue in VENUES), name
  for name in [
    *SHARED_MODULES,
    f'{SDK_IMPL}market.py',
    f'{SDK_IMPL}accounts/README.md',
    f'{SDK_IMPL}accounts/kucoin/nested.py',
    f'{SDK_IMPL}dispatch/data.json',
    f'{SDK_IMPL}dispatch/nested/module.py',
  ]:
    assert all(relevant_path(name, venue) for venue in VENUES), name
