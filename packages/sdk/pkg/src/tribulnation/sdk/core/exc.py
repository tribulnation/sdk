from typing_extensions import Any, Callable, Generator, TypeVar, final
from functools import wraps
import inspect
import typed_core

Fn = TypeVar('Fn', bound=Callable[..., Any])


class Error(Exception):
  """Base SDK exception."""

  def __str__(self):
    args = self.args[0] if len(self.args) == 1 else ', '.join(map(str, self.args))
    return f'{self.__class__.__name__}({args})'


@final
class NetworkError(Error):
  """Error reaching the server."""

  def __str__(self):
    return super().__str__()


@final
class ValidationError(Error):
  """Invalid response format."""

  def __str__(self):
    return super().__str__()


class ApiError(Error):
  """Error returned by the API."""

  def __str__(self):
    return super().__str__()


@final
class MissingData(ApiError):
  """A successful venue response omitted a required field for a native market ID."""

  def __init__(self, message: str, *, market_id: str, field: str):
    """Identify the unavailable field without retaining the venue response."""
    super().__init__(message)
    self.market_id = market_id
    self.field = field


@final
class BadRequest(ApiError):
  """Bad request: invalid request, invalid input, etc."""

  def __str__(self):
    return super().__str__()


@final
class AuthError(ApiError):
  """Authentication error: invalid API key, invalid API secret, etc."""

  def __str__(self):
    return super().__str__()


@final
class RateLimited(ApiError):
  """Rate limited: the API has reached the rate limit."""

  def __str__(self):
    return super().__str__()


class OrderRejected(ApiError):
  """
  The venue answered that the order was not accepted: nothing rests and nothing filled.

  Safe to treat the order as dead, e.g. to re-send it. Ambiguous failures (network
  errors, 5xx responses, timeouts) are never `OrderRejected`: the order may have gone
  through.
  """

  def __str__(self):
    return super().__str__()


class PositionLimitExceeded(OrderRejected):
  """
  The venue refused the order because it would take the position past a limit.

  A limit on the position's size, not on collateral: e.g. the notional cap of the
  account's leverage bracket on Aster, or the margin tier limit at the current
  leverage on Hyperliquid. Free collateral does not lift it; orders that reduce the
  position are still accepted. `MarginMarket.remaining_position_limit` reads what is left
  where the venue publishes it.
  """

  def __str__(self):
    return super().__str__()


@final
class OpenInterestCapped(PositionLimitExceeded):
  """
  The venue refused the order because the market's open interest is at its cap.

  A market-wide limit, not the account's: no order that increases a position is
  accepted until the venue lifts the cap or open interest falls, e.g. Hyperliquid's
  `perpsAtOpenInterestCap` coins.
  """

  def __str__(self):
    return super().__str__()


@final
class OrderNotFound(ApiError):
  """
  The venue answered that the order doesn't exist: it filled, was cancelled, or never rested.

  Raised by cancels only where the venue says so plainly; a venue that can't tell
  returns as if the cancel succeeded. Ambiguous failures are never `OrderNotFound`.
  """

  def __str__(self):
    return super().__str__()


@final
class LeverageNotSet(Error, ValueError):
  """
  The account has no leverage set on this market, and the venue applies none by default.

  Raised by `leverage()` where the venue only reports a leverage once the account has
  set one (Bitget's unified account). Set one with `set_leverage()`; the SDK never
  guesses the venue's default. A `ValueError` too, for callers that caught the plain
  `ValueError` raised before.
  """

  def __str__(self):
    return super().__str__()


@final
class NotSupported(Error, NotImplementedError):
  """
  The market has no such feature, e.g. no cancel-all timer for `Market.cancel_all_after`.

  An answer about the market, not a failure: retrying won't help. Raised before anything
  is changed or placed. Also a `NotImplementedError`, so capability probes catching that
  still match.
  """

  def __str__(self):
    return super().__str__()


@final
class LogicError(Error):
  """Logic error: invalid assumptions, logic, or other bugs on the SDK side."""

  def __str__(self):
    return super().__str__()


def translate_exception(e: Exception) -> Error | None:
  """
  Map a `typed_core` exception to its `tribulnation.sdk.core.exc` equivalent.
  Returns `None` for exceptions outside the `typed_core` hierarchy.
  """
  if isinstance(e, typed_core.BadRequest):
    return BadRequest(*e.args)
  if isinstance(e, typed_core.AuthError):
    return AuthError(*e.args)
  if isinstance(e, typed_core.RateLimited):
    return RateLimited(*e.args)
  if isinstance(e, typed_core.ApiError):
    return ApiError(*e.args)
  if isinstance(e, typed_core.NetworkError):
    return NetworkError(*e.args)
  if isinstance(e, typed_core.ValidationError):
    return ValidationError(*e.args)
  if isinstance(e, typed_core.LogicError):
    return LogicError(*e.args)
  if isinstance(e, typed_core.Error):
    return Error(*e.args)


def exception_wrapper(
  translate: Callable[[Exception], Error | None] = translate_exception,
) -> Callable[[Fn], Fn]:
  """
  Build a decorator that funnels exceptions raised by a function through
  `translate`, dispatching on whether the function is sync, async, a
  generator, or an async generator.

  Args:
    translate: Maps a caught exception to the SDK exception to raise instead,
      or `None` to let the original exception propagate unchanged. Defaults
      to `translate_exception`, which maps `typed_core`'s exception hierarchy.
  """

  def decorator(fn: Fn) -> Fn:
    if inspect.iscoroutinefunction(fn):

      @wraps(fn)
      async def awrapper(*args: Any, **kwargs: Any):
        try:
          return await fn(*args, **kwargs)
        except Exception as e:
          mapped = translate(e)
          if mapped is None:
            raise
          raise mapped from e

      return awrapper  # pyright: ignore[reportReturnType]

    if inspect.isasyncgenfunction(fn):

      @wraps(fn)
      async def agen_wrapper(*args: Any, **kwargs: Any):
        try:
          async for item in fn(*args, **kwargs):
            yield item
        except Exception as e:
          mapped = translate(e)
          if mapped is None:
            raise
          raise mapped from e

      return agen_wrapper  # pyright: ignore[reportReturnType]

    if inspect.isgeneratorfunction(fn):

      @wraps(fn)
      def gen_wrapper(*args: Any, **kwargs: Any) -> Generator[Any, Any, Any]:
        try:
          yield from fn(*args, **kwargs)
        except Exception as e:
          mapped = translate(e)
          if mapped is None:
            raise
          raise mapped from e

      return gen_wrapper  # pyright: ignore[reportReturnType]

    if inspect.isfunction(fn) or inspect.ismethod(fn):

      @wraps(fn)
      def wrapper(*args: Any, **kwargs: Any):
        try:
          return fn(*args, **kwargs)
        except Exception as e:
          mapped = translate(e)
          if mapped is None:
            raise
          raise mapped from e

      return wrapper  # pyright: ignore[reportReturnType]

    raise ValueError(
      f'Function {fn} is not a supported callable type for exception_wrapper'
    )

  return decorator
