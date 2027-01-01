"""SDK WebSocket gateway: owns venue connections and fans out streams to clients."""

from dataclasses import dataclass, field
from collections import defaultdict
from contextlib import suppress
from datetime import timedelta
import asyncio
import logging
import os
import signal
import time

import aiohttp
import msgspec
from aiohttp import web
from aiohttp.client_exceptions import ClientConnectionResetError

from tribulnation.sdk.gateway.diagnostics import memory_snapshot
from tribulnation.sdk.gateway.stream_failures import StreamFailureLog
from tribulnation.sdk import NotSupported, TradingMarkets, Market, PerpMarket
from tribulnation.sdk.market import (
  Book,
  Depth,
  OrderResponse,
  Trade,
  Exchange,
  MarketKind,
  SpotMarket,
  MarginMarket,
  is_spot,
  is_perp,
  is_margin,
  VolumeQuota,
  CashMargin,
  LeveragedMargin,
)
from tribulnation.sdk.market.types.book import reading_books_only

from . import codec
from .config import BrowserConfig
from .timings import OrderReq, OrderTimings, Timing, Watched, log as timings_log

log = logging.getLogger(__name__)
MAX_CONFIRM = 60.0
"""The longest `confirm`, in seconds, the gateway waits for an order to be final."""


def parse_confirm(confirm: float | msgspec.UnsetType) -> timedelta | None:
  """A `place_order` frame's `confirm`, in seconds, as `Market.place_order` takes it.

  Raises:
    ValueError: It is negative, not finite or above `MAX_CONFIRM`; nothing is placed.
  """
  if not isinstance(confirm, msgspec.UnsetType):
    if not 0 <= confirm <= MAX_CONFIRM:
      raise ValueError(f'confirm must be between 0 and {MAX_CONFIRM} seconds')
    return timedelta(seconds=confirm)


@dataclass
class Gateway:
  """Handles WebSocket connections; owns venue connections and stream subscriptions."""

  _sdk: TradingMarkets
  _markets: dict[str, Market] = field(default_factory=dict[str, Market])
  _market_locks: defaultdict[str, asyncio.Lock] = field(
    default_factory=lambda: defaultdict(asyncio.Lock)
  )
  _failures: StreamFailureLog = field(default_factory=lambda: StreamFailureLog(log))
  _timings: OrderTimings | None = None
  """Where order requests are timed, or None to not time them."""

  async def _market(self, market_id: str) -> Market:
    """Resolve and cache a market for this gateway."""
    if market_id not in self._markets:
      async with self._market_locks[market_id]:
        if market_id not in self._markets:
          self._markets[market_id] = await self._sdk.market(market_id)
    return self._markets[market_id]

  async def _perp_market(self, market_id: str) -> PerpMarket:
    """Require a perpetual market for this request."""
    mkt = await self._market(market_id)
    if not is_perp(mkt):
      raise ValueError(f'market {market_id} is not a perpetual market')
    return mkt

  async def _spot_market(self, market_id: str) -> SpotMarket:
    """Require a spot market for this request."""
    mkt = await self._market(market_id)
    if not is_spot(mkt):
      raise ValueError(f'market {market_id} is not a spot market')
    return mkt

  async def _margin_market(self, market_id: str) -> MarginMarket:
    """Require a margin or perpetual market for this request."""
    mkt = await self._market(market_id)
    if not is_margin(mkt):
      raise ValueError(f'market {market_id} is not a margin market')
    return mkt

  async def _volume_quota(self, msg: codec.VolumeQuotaReq) -> VolumeQuota | None:
    """The addressed exchange's `volume_quota`."""
    venue = await self._sdk.venue(msg.account_id)
    exchange = await venue.exchange(msg.exchange_id)
    return await exchange.volume_quota(ttl=msg.ttl)

  async def handler(self, request: web.Request) -> web.StreamResponse:
    """Serve multiplexed requests and streams on one WebSocket.

    A client must offer `codec.PROTOCOL`, or the upgrade is refused with 400. One
    offering none predates protocol negotiation and speaks v1.
    """
    offered = codec.offered_protocols(request.headers.get('Sec-WebSocket-Protocol'))
    if codec.PROTOCOL not in offered:
      reason = (
        f'gateway speaks {codec.PROTOCOL}, '
        f'client offered {", ".join(offered) or "none (v1)"}; '
        'upgrade the gateway and its clients together'
      )
      log.error('refused %s: %s', request.remote, reason)
      return web.Response(status=400, text=reason)
    ws = web.WebSocketResponse(protocols=(codec.PROTOCOL,))
    await ws.prepare(request)
    peer = request.remote
    log.debug('connect %s', peer)

    sub_tasks: dict[str, asyncio.Task[None]] = {}
    call_tasks: set[asyncio.Task[None]] = set()

    try:
      async for msg in ws:
        if msg.type == aiohttp.WSMsgType.BINARY:
          received = time.perf_counter()
          try:
            m = codec.decode_client(msg.data)
            match m:
              case codec.UnsubMsg():
                log.debug('← unsub [%s]', m.id[:8])
                task = sub_tasks.get(m.id)
                if task and not task.cancelling():
                  task.cancel()
              case (
                codec.DepthStreamReq()
                | codec.EstimatedDepthStreamReq()
                | codec.TradesStreamReq()
              ):
                log.debug('← sub   [%s]', m.id[:8])
                sub_tasks[m.id] = asyncio.create_task(self._stream(ws, m, sub_tasks))
              case _:
                log.debug('← call  [%s] %s', m.id[:8], codec.tag(m))
                if self._timings is not None and isinstance(m, OrderReq):
                  call = self._timed_call(ws, m, self._timings, received=received)
                else:
                  call = self._call(ws, m)
                task = asyncio.create_task(call)
                call_tasks.add(task)
                task.add_done_callback(call_tasks.discard)
          except Exception as e:
            log.warning('malformed message: %s', e)
            if (reply := codec.refuse_client(msg.data)) is not None:
              with suppress(ConnectionError):
                await _send(ws, reply)
        elif msg.type == aiohttp.WSMsgType.ERROR:
          break
    finally:
      tasks = [*sub_tasks.values(), *call_tasks]
      for task in tasks:
        if not task.cancelling():
          task.cancel()
      if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
      log.debug('disconnect %s', peer)

    return ws

  async def debug_memory(self, request: web.Request) -> web.Response:
    """Report memory and cached market diagnostics."""
    return web.json_response(
      memory_snapshot(
        extra={
          'gateway': {
            'markets': len(self._markets),
            'market_ids': sorted(self._markets),
          }
        },
      )
    )

  async def _stream(
    self,
    ws: web.WebSocketResponse,
    msg: codec.StreamReq,
    sub_tasks: dict[str, asyncio.Task[None]],
  ):
    """Forward a venue subscription and close it on disconnect."""
    # This task only encodes the books it reads, so it reads the shared frozen books
    # without a per-level copy each (ADR 0070).
    reading_books_only.set(True)

    async def send_end(exc: Exception | None = None) -> bool:
      """Send stream completion if the transport is still writable."""
      if ws.closed:
        return False
      try:
        if exc is None:
          log.debug('→ end   [%s]', msg.id[:8])
          await _send(ws, codec.EndMsg(id=msg.id))
        else:
          log.debug('→ end   [%s] %s', msg.id[:8], exc)
          await _send(ws, codec.EndMsg(id=msg.id, **codec.encode_exception(exc)))
        return True
      except ClientConnectionResetError:
        log.debug('stream end skipped on closing transport [%s]', msg.id[:8])
        return False
      except (BrokenPipeError, ConnectionResetError):
        log.debug('stream end skipped on closed connection [%s]', msg.id[:8])
        return False
      except Exception:
        log.exception('stream end send failed [%s]', msg.id[:8])
        return False

    try:
      match msg:
        case codec.DepthStreamReq():
          market = await self._market(msg.market_id)
          # `depth_stream`/`trades_stream` return an `AsyncContextManager`:
          # calling them just constructs it, synchronously -- the actual
          # subscribe only happens on `__aenter__` below, so a subscribe
          # failure surfaces from the `async with`, not here. This `try`
          # still matters for `self._market(...)` itself, though.
          stream_cm = market.depth_stream(
            levels=msg.levels,
            queue_size=msg.queue_size,
            overflow=msg.overflow,
            settings=msg.settings,
          )
        case codec.EstimatedDepthStreamReq():
          market = await self._market(msg.market_id)
          stream_cm = market.estimated_depth_stream()
        case codec.TradesStreamReq():
          market = await self._market(msg.market_id)
          stream_cm = market.trades_stream(
            queue_size=msg.queue_size,
            overflow=msg.overflow,
            settings=msg.settings,
          )
    except Exception as e:
      await send_end(e)
      sub_tasks.pop(msg.id, None)
      return

    end_sent = False
    cancelled = False
    try:
      stream_error: Exception | None = None
      async with stream_cm as stream:
        try:
          async for item in stream:
            if ws.closed:
              break
            log.debug('→ data  [%s]', msg.id[:8])
            if isinstance(item, Book):
              await _send(ws, codec.DepthDataMsg(id=msg.id, book=item))
            elif isinstance(item, Depth):
              await _send(ws, codec.EstimatedDepthDataMsg(id=msg.id, depth=item))
            elif isinstance(item, Trade):
              await _send(ws, codec.TradesDataMsg(id=msg.id, trade=item))
            else:
              raise RuntimeError(f'Unexpected stream item type {type(item)}')
        except asyncio.CancelledError:
          # Stop the consumer, then exit its subscription normally. Throwing
          # cancellation through a venue's decorated async generator can defer
          # its inner unsubscribe until after the owned socket has closed.
          cancelled = True
        except Exception as error:
          stream_error = error
      if stream_error is not None:
        raise stream_error
    except asyncio.CancelledError:
      cancelled = True
    except Exception as e:
      self._failures.failed(msg.id[:8], e)
      end_sent = await send_end(e)
    finally:
      sub_tasks.pop(msg.id, None)
      if not cancelled and not ws.closed and not end_sent:
        await send_end()

  async def _timed_call(
    self,
    ws: web.WebSocketResponse,
    msg: OrderReq,
    timings: OrderTimings,
    *,
    received: float,
  ):
    """`_call` an order request and record where its time went."""
    timing = Timing(received)
    await self._call(ws, msg, timing)
    market = self._markets.get(msg.market_id)
    venue = market.venue_id if market is not None else 'unresolved'
    timings.record(timing, msg, venue=venue)

  async def _call(
    self, ws: web.WebSocketResponse, msg: codec.CallReq, timing: Timing | None = None
  ):
    """Dispatch a request and encode its response or error."""
    try:
      call = self._dispatch(msg)
      resp = await (call if timing is None else Watched(call, timing))
      log.debug('→ ok    [%s]', msg.id[:8])
      await _send(ws, resp)
    except Exception as e:
      log.debug('→ err   [%s] %s', msg.id[:8], e)
      if timing is not None:
        timing.failed = True
      await _send(ws, codec.ErrMsg(id=msg.id, **codec.encode_exception(e)))

  async def _dispatch(self, msg: codec.CallReq) -> codec.ServerMsg:
    """Route a wire request to the owned SDK."""
    match msg:
      case codec.DepthReq():
        return codec.DepthResp(
          id=msg.id,
          book=await (await self._market(msg.market_id)).depth(
            levels=msg.levels, settings=msg.settings
          ),
        )
      case codec.FeesReq():
        return codec.FeesResp(
          id=msg.id,
          fees=await (await self._market(msg.market_id)).fees(refetch=msg.refetch),
        )
      case codec.LeverageReq():
        return codec.LeverageResp(
          id=msg.id,
          value=await (await self._margin_market(msg.market_id)).leverage(ttl=msg.ttl),
        )
      case codec.SetLeverageReq():
        await (await self._margin_market(msg.market_id)).set_leverage(msg.leverage)
        return codec.SetLeverageResp(id=msg.id)
      case codec.CandlesReq():
        return codec.CandlesResp(
          id=msg.id,
          candles=await (await self._market(msg.market_id)).candles(
            msg.interval, msg.start, msg.end
          ),
        )
      case codec.ExchangeReq():
        exchange = await (await self._sdk.venue(msg.account_id)).exchange(
          msg.exchange_id
        )
        return codec.ExchangeResp(
          id=msg.id,
          type=wire_kind(exchange),
          venue_id=exchange.venue_id,
        )
      case codec.TickersReq():
        exchange = await (await self._sdk.venue(msg.account_id)).exchange(
          msg.exchange_id
        )
        return codec.TickersResp(
          id=msg.id,
          tickers=dict(
            await exchange.tickers(msg.markets, settings=msg.settings, ttl=msg.ttl)
          ),
        )
      case codec.PerpStatsReq():
        perp_exchange = await (await self._sdk.venue(msg.account_id)).perp_exchange(
          msg.exchange_id
        )
        return codec.PerpStatsResp(
          id=msg.id,
          stats=dict(
            await perp_exchange.perp_stats(
              msg.markets, settings=msg.settings, ttl=msg.ttl
            )
          ),
        )
      case codec.ExchangeCollateralReq():
        exchange = await (await self._sdk.venue(msg.account_id)).margin_exchange(
          msg.exchange_id
        )
        return codec.CollateralResp(
          id=msg.id, collateral=await exchange.collateral(ttl=msg.ttl)
        )
      case codec.BalanceReq():
        spot = await (await self._sdk.venue(msg.account_id)).spot_exchange(
          msg.exchange_id
        )
        return codec.BalanceResp(
          id=msg.id, balance=await spot.balance(msg.asset, ttl=msg.ttl)
        )
      case codec.VolumeQuotaReq():
        return codec.VolumeQuotaResp(id=msg.id, quota=await self._volume_quota(msg))
      case codec.BalancesReq():
        return codec.BalancesResp(
          id=msg.id,
          balances=await (await self._spot_market(msg.market_id)).balances(ttl=msg.ttl),
        )
      case codec.CollateralIdReq():
        return codec.CollateralIdResp(
          id=msg.id,
          value=await (await self._margin_market(msg.market_id)).collateral_id(),
        )
      case codec.RulesReq():
        return codec.RulesResp(
          id=msg.id,
          rules=await (await self._market(msg.market_id)).rules(refetch=msg.refetch),
        )
      case codec.OpenOrdersReq():
        return codec.OpenOrdersResp(
          id=msg.id,
          orders=list(await (await self._market(msg.market_id)).open_orders()),
        )
      case codec.QueryOrderReq():
        return codec.QueryOrderResp(
          id=msg.id,
          order=await (await self._market(msg.market_id)).query_order(msg.order_id),
        )
      case codec.TradesHistoryReq():
        return codec.TradesHistoryResp(
          id=msg.id,
          trades=await (await self._market(msg.market_id)).trades_history(
            msg.start, msg.end
          ),
        )
      case codec.PositionReq():
        return codec.PositionResp(
          id=msg.id,
          position=await (await self._margin_market(msg.market_id)).position(
            ttl=msg.ttl
          ),
        )
      case codec.AvailableNotionalReq():
        return codec.AvailableNotionalResp(
          id=msg.id,
          value=await (await self._margin_market(msg.market_id)).available_notional(
            ttl=msg.ttl
          ),
        )
      case codec.RemainingPositionLimitReq():
        return codec.RemainingPositionLimitResp(
          id=msg.id,
          limit=await (
            await self._margin_market(msg.market_id)
          ).remaining_position_limit(ttl=msg.ttl),
        )
      case codec.MarginReq():
        margin = await (await self._market(msg.market_id)).margin(ttl=msg.ttl)
        if isinstance(margin, CashMargin):
          return codec.CashMarginResp(id=msg.id, margin=margin)
        elif isinstance(margin, LeveragedMargin):
          return codec.LeveragedMarginResp(id=msg.id, margin=margin)
        else:
          raise NotSupported(f'The gateway cannot carry a {type(margin).__name__}')
      case codec.PlaceOrderReq():
        return codec.PlaceOrderResp(
          id=msg.id,
          response=await (await self._market(msg.market_id)).place_order(
            msg.order, settings=msg.settings, confirm=parse_confirm(msg.confirm)
          ),
        )
      case codec.CancelOrderReq():
        return codec.CancelOrderResp(
          id=msg.id,
          result=await (await self._market(msg.market_id)).cancel_order(
            msg.order_id, settings=msg.settings
          ),
        )
      case codec.ReplaceOrderReq():
        return codec.ReplaceOrderResp(
          id=msg.id,
          response=await (await self._market(msg.market_id)).replace_order(
            msg.order_id, msg.order, settings=msg.settings
          ),
        )
      case codec.ReplaceOrdersReq():
        results = await (await self._market(msg.market_id)).replace_orders(
          [(e.order_id, e.order) for e in msg.orders], settings=msg.settings
        )
        return codec.ReplaceOrdersResp(
          id=msg.id, results=[_replace_result(r) for r in results]
        )
      case codec.CancelOpenOrdersReq():
        return codec.CancelOpenOrdersResp(
          id=msg.id,
          result=await (await self._market(msg.market_id)).cancel_open_orders(
            settings=msg.settings
          ),
        )
      case codec.CancelAfterReq():
        return codec.CancelAfterResp(
          id=msg.id,
          timer=await (await self._market(msg.market_id)).cancel_all_after(msg.after),
        )
      case codec.IndexReq():
        return codec.IndexResp(
          id=msg.id,
          value=await (await self._perp_market(msg.market_id)).index(
            settings=msg.settings
          ),
        )
      case codec.NextFundingReq():
        return codec.NextFundingResp(
          id=msg.id,
          rate=await (await self._perp_market(msg.market_id)).next_funding(ttl=msg.ttl),
        )
      case codec.FundingRatesReq():
        return codec.FundingRatesResp(
          id=msg.id,
          rates=await (await self._perp_market(msg.market_id)).funding_rates(
            msg.start, msg.end
          ),
        )
      case codec.FundingPaymentsReq():
        return codec.FundingPaymentsResp(
          id=msg.id,
          payments=await (await self._perp_market(msg.market_id)).funding_payments(
            msg.start, msg.end
          ),
        )
      case codec.PerpPositionReq():
        return codec.PerpPositionResp(
          id=msg.id,
          position=await (await self._perp_market(msg.market_id)).perp_position(
            ttl=msg.ttl
          ),
        )
      case codec.CollateralReq():
        return codec.CollateralResp(
          id=msg.id,
          collateral=await (await self._margin_market(msg.market_id)).collateral(
            ttl=msg.ttl
          ),
        )
      case codec.PerpCollateralReq():
        return codec.PerpCollateralResp(
          id=msg.id,
          collateral=await (await self._perp_market(msg.market_id)).perp_collateral(
            ttl=msg.ttl
          ),
        )
      case codec.ExchangePerpCollateralReq():
        venue = await self._sdk.venue(msg.account_id)
        exchange = await venue.perp_exchange(msg.exchange_id)
        return codec.PerpCollateralResp(
          id=msg.id,
          collateral=await exchange.perp_collateral(ttl=msg.ttl),
        )
      case codec.MarketsReq():
        exc = await (await self._sdk.venue(msg.account_id)).exchange(msg.exchange_id)
        return codec.MarketsResp(id=msg.id, markets=list(await exc.markets()))
      case codec.ExchangesReq():
        return codec.ExchangesResp(
          id=msg.id,
          exchanges=list(await (await self._sdk.venue(msg.account_id)).exchanges()),
        )
      case codec.VenueReq():
        venue = await self._sdk.venue(msg.account_id)
        return codec.VenueResp(id=msg.id, venue_id=venue.venue_id)
      case codec.VenuesReq():
        return codec.VenuesResp(id=msg.id, venues=list(await self._sdk.venues()))


async def _send(ws: web.WebSocketResponse, msg: codec.ServerMsg):
  """Write a response on an open WebSocket."""
  if not ws.closed:
    await ws.send_bytes(codec.encode_server(msg))


def _replace_result(result: OrderResponse | Exception) -> codec.ReplaceResult:
  """Carry one `replace_orders` entry's response or error over the wire."""
  if isinstance(result, Exception):
    return codec.ReplaceResult(**codec.encode_exception(result))
  else:
    return codec.ReplaceResult(response=result)


def gateway_app(
  sdk: TradingMarkets, *, browser: BrowserConfig | None = None
) -> web.Application:
  """Own venue resources for exactly the lifetime of the gateway application."""
  timings = OrderTimings() if timings_log.isEnabledFor(logging.INFO) else None
  gateway = Gateway(sdk, _timings=timings)

  async def sdk_lifetime(app: web.Application):
    """Enter before serving and exit after request and stream cleanup."""
    try:
      async with sdk:
        yield
    finally:
      gateway._failures.close()

  app = web.Application()
  app.cleanup_ctx.append(sdk_lifetime)
  if timings is not None:

    async def timings_lifetime(app: web.Application):
      """Log the order timings while serving."""
      async with timings.reporting():
        yield

    app.cleanup_ctx.append(timings_lifetime)
  if browser is not None:

    async def auth_lifetime(app: web.Application):
      """Serve browser authentication while borrowing the entered SDK."""
      from tribulnation.sdk import MarketSDK
      from .browser import browser_lifetime

      if isinstance(sdk, MarketSDK):
        async with browser_lifetime(sdk, browser):
          yield
      else:
        yield

    app.cleanup_ctx.append(auth_lifetime)
  app.router.add_get('/', gateway.handler)
  app.router.add_get('/debug/memory', gateway.debug_memory)
  return app


async def run_gateway(
  socket_path: str, sdk: TradingMarkets, *, browser: BrowserConfig | None = None
):
  """Run Gateway as a standalone process on a Unix socket.

  Blocks until SIGTERM or SIGINT, then cleans up the socket file.
  """
  app = gateway_app(sdk, browser=browser)

  runner = web.AppRunner(app, shutdown_timeout=1.0)
  await runner.setup()

  # Remove stale socket file so UnixSite can bind.
  try:
    os.unlink(socket_path)
  except FileNotFoundError:
    pass

  try:
    await web.UnixSite(runner, socket_path).start()
  except BaseException:
    await runner.cleanup()
    raise
  log.info('gateway start  unix://%s', socket_path)
  print(f'Gateway  unix://{socket_path}', flush=True)

  stop = asyncio.Event()
  loop = asyncio.get_running_loop()

  def _on_signal() -> None:
    """Request graceful shutdown, then force exit on a second signal."""
    if stop.is_set():
      log.warning('forced exit')
      loop.stop()
    else:
      stop.set()

  for sig in (signal.SIGTERM, signal.SIGINT):
    loop.add_signal_handler(sig, _on_signal)

  try:
    await stop.wait()
  finally:
    log.info('gateway shutting down')
    await runner.cleanup()
    try:
      os.unlink(socket_path)
    except FileNotFoundError:
      pass
    log.info('gateway stopped')


def wire_kind(exchange: Exchange) -> MarketKind:
  """The exchange's `kind` as `ExchangeResp.type`: told apart by class, so an exchange
  that does not implement `kind` still resolves."""
  if is_perp(exchange):
    return 'perp'
  elif is_margin(exchange):
    return 'margin'
  else:
    return 'spot'
