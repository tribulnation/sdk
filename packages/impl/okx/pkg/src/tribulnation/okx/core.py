"""OKX client ownership, request translation and number helpers."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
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
from typed_okx import OKX
from tribulnation.sdk import SDK
from tribulnation.sdk.core import (
  ApiError,
  ManagedResource,
  MissingData,
  exception_wrapper,
)

T = TypeVar('T')
Value = TypeVar('Value', Decimal, datetime)
VenueId = Literal['okx', 'okx_testnet']
"""OKX's venue IDs: live, and demo trading as a separate venue."""

wrap_exceptions = exception_wrapper()


class OkxSettings(TypedDict, total=False):
  """OKX settings, under `settings['okx']`. Spot takes none."""

  reduce_only: bool
  """Only reduce the position on a perpetual, never open or grow one."""


def number(value: Decimal | Literal['']) -> Decimal | None:
  """The number, or `None` for OKX's empty string, which means an absent value."""
  return None if value == '' else value


def present(value: Value | Literal[''], id: str, field: str) -> Value:
  """A number or a time that the SDK cannot do without.

  Raises:
    MissingData: OKX left it empty.
  """
  if value == '':
    raise MissingData(f'OKX sends no {field} for {id}', market_id=id, field=field)
  return value


def signed(side: Literal['buy', 'sell'], qty: Decimal) -> Decimal:
  """A size as the SDK signs it: positive to buy, negative to sell."""
  return qty if side == 'buy' else -qty


@dataclass(frozen=True, kw_only=True)
class Mixin(SDK):
  """Own one client, for one account."""

  client: OKX
  demo: bool = False
  """Whether the client uses demo trading."""

  @property
  def venue_id(self) -> VenueId:
    """The venue ID of live or demo trading."""
    return 'okx_testnet' if self.demo else 'okx'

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
  async def call_okx(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Send one request, or read one page: the unit that a caller's retries repeat.

    Never place an order through it, since a retry would send a second one.
    """
    return await fn()

  async def only_row(self, fn: Callable[[], Awaitable[list[T]]]) -> T:
    """The answer of a request that OKX wraps in a list of one.

    Raises:
      ApiError: The list does not have one row.
    """
    rows = await self.call_okx(fn)
    if len(rows) != 1:
      raise ApiError(f'OKX sent {len(rows)} rows where it documents one')
    return rows[0]
