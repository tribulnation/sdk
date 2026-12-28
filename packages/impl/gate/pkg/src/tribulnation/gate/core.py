"""Gate client ownership and request translation."""

from dataclasses import dataclass
from functools import cached_property

from typing_extensions import (
  AsyncContextManager,
  Awaitable,
  Callable,
  Iterable,
  Literal,
  TypedDict,
  TypeVar,
)
from typed_gate import Gate
from tribulnation.sdk import SDK
from tribulnation.sdk.core import ManagedResource, MissingData, exception_wrapper

T = TypeVar('T')
VenueId = Literal['gate', 'gate_testnet']
"""Gate's venue IDs: live, and its testnet as a separate venue."""

wrap_exceptions = exception_wrapper()


class GateSettings(TypedDict, total=False):
  """Gate settings, under `settings['gate']`. Spot takes none."""

  reduce_only: bool
  """Only reduce the position on a perpetual, never open or grow one."""


def present(value: T | None, id: str, field: str) -> T:
  """A value that the SDK cannot do without. Gate documents most fields as optional.

  Raises:
    MissingData: Gate left it out.
  """
  if value is None:
    raise MissingData(f'Gate sends no {field} for {id}', market_id=id, field=field)
  return value


@dataclass(frozen=True, kw_only=True)
class Mixin(SDK):
  """Own one client, for one account."""

  client: Gate
  testnet: bool = False
  """Whether the client uses the testnet."""

  @property
  def venue_id(self) -> VenueId:
    """The venue ID of the live exchange or of the testnet."""
    return 'gate_testnet' if self.testnet else 'gate'

  @cached_property
  def client_resource(self) -> ManagedResource[object]:
    """Own the client, translating its errors on entry and exit."""
    return ManagedResource(
      resource=self.client, wrap_enter=wrap_exceptions, wrap_exit=wrap_exceptions
    )

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """The client owns every connection."""
    yield self.client_resource

  @SDK.method
  @wrap_exceptions
  async def call_gate(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Send one request, or read one page: the unit that a caller's retries repeat.

    Never place an order through it, since a retry would send a second one.
    """
    return await fn()
