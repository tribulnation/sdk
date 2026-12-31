"""Gateway wire protocol: message types, framing codec and protocol version.

Messages are tagged `msgspec.Struct`s; domain payloads (`Book`, `Trade`, ...) are the
SDK's own dataclasses, which msgspec encodes and decodes natively. The wire format is
documented in `docs/gateway-protocol.md`, with its JSON Schema beside it.
"""

from typing_extensions import (
  TYPE_CHECKING,
  Any,
  Literal,
  NotRequired,
  Sequence,
  TypedDict,
  Callable,
  cast,
)
from abc import ABC
from datetime import datetime, timedelta
from decimal import Decimal

import msgspec

from tribulnation.sdk.core import MissingData, OverflowPolicy
from tribulnation.sdk import (
  Error,
  NetworkError,
  ValidationError,
  ApiError,
  BadRequest,
  AuthError,
  RateLimited,
  OrderRejected,
  PositionLimitExceeded,
  OpenInterestCapped,
  OrderNotFound,
  LeverageNotSet,
  NotSupported,
  LogicError,
)
from tribulnation.sdk.market import (
  Book,
  CancelAfter,
  Candle,
  CandleInterval,
  Depth,
  Fees,
  NextFunding,
  Ticker,
  PerpStats,
  Trade,
  Rules,
  SpotRules,
  Balance,
  SpotBalances,
  Settings,
  Order,
  OrderResponse,
  OrderState,
  Position,
  PerpPosition,
  RemainingPositionLimit,
  Collateral,
  PerpCollateral,
  CashMargin,
  LeveragedMargin,
  FundingRate,
  FundingPayment,
  VolumeQuota,
)
from tribulnation.sdk.market.venue import ExchangeDescription
from tribulnation.sdk.impl.accounts import VenueId

PROTOCOL = 'tribulnation-gateway.v2'
"""WebSocket subprotocol naming this wire format and its version.

Clients offer it in the upgrade and the gateway selects it, so peers on different
versions fail to connect instead of misreading each other's frames. v2 (SDK 3.0, ADR
0051) splits spot from margin requests: spot markets answer `balances`, margin
markets `position`, `collateral`, `available_notional` and `collateral_id`. A peer
naming no subprotocol predates negotiation (SDK 2.17 and earlier) and speaks v1, so it
is refused like any other v1 peer.
"""


def offered_protocols(header: str | None) -> list[str]:
  """Split a `Sec-WebSocket-Protocol` request header into the offered names."""
  return [name.strip() for name in (header or '').split(',') if name.strip()]


class WireOrderShape(TypedDict):
  """Order as it crosses the wire: prices and quantities decode as `Decimal`."""

  qty: Decimal
  price: Decimal
  type: Literal['MARKET', 'LIMIT', 'POST_ONLY']
  client_order_id: NotRequired[str | None]


class AnyCollateral(ABC):
  """Decode marker for a `PerpCollateral` or a plain `Collateral` payload.

  The two are untagged dataclasses, which msgspec cannot tell apart in a union, so
  `dec_hook` picks `PerpCollateral` when the margin fields are present.
  """


AnyCollateral.register(Collateral)


class AnyRules(ABC):
  """Decode marker for a `SpotRules` or a plain `Rules` payload.

  Untagged like the collateral types: `dec_hook` picks `SpotRules` when the pair's
  `base` is present.
  """


AnyRules.register(Rules)


# Type checkers see the SDK's own types; msgspec, at runtime, sees shapes it can decode
# without importing optional venue packages (`Settings` names their TypedDicts) or
# guessing between `Order`'s `str | Decimal | float | int` prices.
if TYPE_CHECKING:
  WireSettings = Settings
  WireOrder = Order
  WireCollateral = PerpCollateral | Collateral
  WireRules = SpotRules | Rules
else:
  WireSettings = dict[str, dict[str, Any]]
  """Venue settings, carried opaquely: each venue's adapter validates its own entry."""
  WireOrder = WireOrderShape
  WireCollateral = AnyCollateral
  WireRules = AnyRules


no_settings = cast(Callable[[], WireSettings], dict)
"""Default empty settings; the plain `dict` lets the schema record the `{}` default."""


class Msg(msgspec.Struct, tag_field='tag', gc=False):
  """A wire message: its kind in `tag`, its correlation ID in `id`.

  Messages hold no reference cycles, so they skip garbage-collector tracking.
  """

  id: str
  """Correlates a reply, stream item or end with its request."""


# ── Exceptions ───────────────────────────────────────────────────────────────

EXCEPTIONS: dict[str, type[Exception]] = {
  'NotImplementedError': NotImplementedError,
  'ValueError': ValueError,
  'Error': Error,
  'NetworkError': NetworkError,
  'ValidationError': ValidationError,
  'ApiError': ApiError,
  'BadRequest': BadRequest,
  'AuthError': AuthError,
  'RateLimited': RateLimited,
  'OrderRejected': OrderRejected,
  'PositionLimitExceeded': PositionLimitExceeded,
  'OpenInterestCapped': OpenInterestCapped,
  'OrderNotFound': OrderNotFound,
  'LeverageNotSet': LeverageNotSet,
  'NotSupported': NotSupported,
  'LogicError': LogicError,
}


class MissingField(msgspec.Struct, gc=False):
  """What a `MissingData` error says beyond its message."""

  market_id: str
  field: str


class WireError(TypedDict):
  """How `err`, `end` and `replace_orders` entries carry an exception."""

  error: str
  exc: str
  missing: MissingField | msgspec.UnsetType


def encode_exception(exc: Exception) -> WireError:
  """The message fields that carry an exception."""
  if exc.args:
    error = ', '.join(str(arg) for arg in exc.args if arg is not None)
  else:
    error = str(exc)
  if isinstance(exc, MissingData):
    missing = MissingField(market_id=exc.market_id, field=exc.field)
  else:
    missing = msgspec.UNSET
  return {'error': error, 'exc': type(exc).__name__, 'missing': missing}


def decode_exception(msg: 'ErrMsg | EndMsg | ReplaceResult') -> Exception:
  """Rebuild the exception a message carries."""
  error = msg.error or ''
  if msg.missing is not msgspec.UNSET:
    return MissingData(error, market_id=msg.missing.market_id, field=msg.missing.field)
  else:
    return EXCEPTIONS.get(msg.exc or '', Exception)(error)


# ── Market-level call requests ───────────────────────────────────────────────


class DepthReq(Msg, kw_only=True, tag='depth'):
  """Fetch one order book snapshot (`Market.depth`)."""

  market_id: str
  levels: int | None = None
  settings: WireSettings = msgspec.field(default_factory=no_settings)


class RulesReq(Msg, kw_only=True, tag='rules'):
  """Fetch a market's trading rules (`Market.rules`)."""

  market_id: str
  refetch: bool = False


class OpenOrdersReq(Msg, kw_only=True, tag='open_orders'):
  """List the account's open orders on a market."""

  market_id: str


class QueryOrderReq(Msg, kw_only=True, tag='query_order'):
  """Look up one order by its venue order ID."""

  market_id: str
  order_id: str


class TradesHistoryReq(Msg, kw_only=True, tag='trades_history'):
  """Fetch the account's fills in a time window."""

  market_id: str
  start: datetime
  end: datetime


class PositionReq(Msg, kw_only=True, tag='position'):
  """Fetch the account's position on a margin market."""

  market_id: str
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


class AvailableNotionalReq(Msg, kw_only=True, tag='available_notional'):
  """Fetch the notional the account can still open on a market."""

  market_id: str
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


class RemainingPositionLimitReq(Msg, kw_only=True, tag='remaining_position_limit'):
  """Fetch how much more position the venue lets the account open on a margin market."""

  market_id: str
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


class MarginReq(Msg, kw_only=True, tag='margin'):
  """Snapshot what the account can order on a market; answered by `cash_margin` or
  `leveraged_margin`."""

  market_id: str
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


class PlaceOrderReq(Msg, kw_only=True, tag='place_order'):
  """Place one order."""

  market_id: str
  order: WireOrder
  settings: WireSettings = msgspec.field(default_factory=no_settings)
  confirm: float | msgspec.UnsetType = msgspec.UNSET
  """Seconds to wait for the order to be final (`Market.place_order`'s `confirm`); left
  out of the frame when unset, so unconfirmed frames are unchanged."""


class CancelOrderReq(Msg, kw_only=True, tag='cancel_order'):
  """Cancel one order by its venue order ID."""

  market_id: str
  order_id: str
  settings: WireSettings = msgspec.field(default_factory=no_settings)


class ReplaceOrderReq(Msg, kw_only=True, tag='replace_order'):
  """Replace one resting order (`Market.replace_order`)."""

  market_id: str
  order_id: str
  order: WireOrder
  settings: WireSettings = msgspec.field(default_factory=no_settings)


class ReplaceEntry(msgspec.Struct, kw_only=True, gc=False):
  """One `(id, order)` pair of a `replace_orders` request."""

  order_id: str
  order: WireOrder


class ReplaceOrdersReq(Msg, kw_only=True, tag='replace_orders'):
  """Replace several resting orders in one venue call (`Market.replace_orders`)."""

  market_id: str
  orders: Sequence[ReplaceEntry]
  settings: WireSettings = msgspec.field(default_factory=no_settings)


class CancelOpenOrdersReq(Msg, kw_only=True, tag='cancel_open_orders'):
  """Cancel every open order of the account on a market."""

  market_id: str
  settings: WireSettings = msgspec.field(default_factory=no_settings)


class CancelAfterReq(Msg, kw_only=True, tag='cancel_all_after'):
  """Set the venue's cancel-all timer (`Market.cancel_all_after`)."""

  market_id: str
  after: timedelta
  """Time from now to the deadline; zero disarms."""


class IndexReq(Msg, kw_only=True, tag='index'):
  """Fetch a perpetual market's index price."""

  market_id: str
  settings: WireSettings = msgspec.field(default_factory=no_settings)


class NextFundingReq(Msg, kw_only=True, tag='next_funding'):
  """Fetch a perpetual market's upcoming funding rate."""

  market_id: str
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


class FundingRatesReq(Msg, kw_only=True, tag='funding_rates'):
  """Fetch a perpetual market's historical funding rates."""

  market_id: str
  start: datetime | None = None
  end: datetime | None = None


class FundingPaymentsReq(Msg, kw_only=True, tag='funding_payments'):
  """Fetch the account's funding payments in a time window."""

  market_id: str
  start: datetime
  end: datetime


class PerpPositionReq(Msg, kw_only=True, tag='perp_position'):
  """Fetch the account's perpetual position on a market."""

  market_id: str
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


class CollateralReq(Msg, kw_only=True, tag='collateral'):
  """Fetch the margin bucket backing a margin market."""

  market_id: str
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


class BalancesReq(Msg, kw_only=True, tag='balances'):
  """Fetch a spot market's base and quote balances."""

  market_id: str
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


class CollateralIdReq(Msg, kw_only=True, tag='collateral_id'):
  """Fetch the collateral ID funding new orders on a margin market."""

  market_id: str


class PerpCollateralReq(Msg, kw_only=True, tag='perp_collateral'):
  """Fetch the perpetual margin bucket backing a market."""

  market_id: str
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


# ── Exchange-level call requests ─────────────────────────────────────────────


class ExchangePerpCollateralReq(Msg, kw_only=True, tag='exchange_perp_collateral'):
  """Fetch a perpetual exchange's margin bucket."""

  account_id: str
  """Account key addressing the venue, e.g. `\'hl\'`."""
  exchange_id: str
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


class MarketsReq(Msg, kw_only=True, tag='markets'):
  """List an exchange's market IDs."""

  account_id: str
  """Account key addressing the venue, e.g. `\'hl\'`."""
  exchange_id: str


# ── Venue-level call requests ────────────────────────────────────────────────


class ExchangesReq(Msg, kw_only=True, tag='exchanges'):
  """List a venue's exchanges."""

  account_id: str
  """Account key addressing the venue, e.g. `\'hl\'`."""


# ── SDK-level call requests ──────────────────────────────────────────────────


class VenueReq(Msg, kw_only=True, tag='venue'):
  """Resolve the venue behind an account key."""

  account_id: str
  """Account key addressing the venue, e.g. `'hl'`."""


class VenuesReq(Msg, kw_only=True, tag='venues'):
  """List the gateway's account keys."""


# ── Market-level stream requests ─────────────────────────────────────────────


class DepthStreamReq(Msg, kw_only=True, tag='depth_stream'):
  """Subscribe to order book updates; items arrive as `depth_data`."""

  market_id: str
  levels: int | None = None
  queue_size: int = 1
  overflow: OverflowPolicy = 'latest'
  settings: WireSettings = msgspec.field(default_factory=no_settings)


class EstimatedDepthStreamReq(Msg, kw_only=True, tag='estimated_depth_stream'):
  """Subscribe to depth estimates; items arrive as `estimated_depth_data`."""

  market_id: str


class TradesStreamReq(Msg, kw_only=True, tag='trades_stream'):
  """Subscribe to the account's fills; items arrive as `trades_data`."""

  market_id: str
  queue_size: int = 1000
  overflow: OverflowPolicy = 'fail'
  settings: WireSettings = msgspec.field(default_factory=no_settings)


# ── Control ──────────────────────────────────────────────────────────────────


class UnsubMsg(Msg, kw_only=True, tag='unsub'):
  """Cancel the stream opened by the request with this `id`."""


class FeesReq(Msg, kw_only=True, tag='fees'):
  """Fetch account-specific trading fees."""

  market_id: str
  refetch: bool = False


class LeverageReq(Msg, kw_only=True, tag='leverage'):
  """Fetch the leverage the account can open at on a perpetual market."""

  market_id: str
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


class SetLeverageReq(Msg, kw_only=True, tag='set_leverage'):
  """Set the account's leverage on a perpetual market."""

  market_id: str
  leverage: Decimal


class CandlesReq(Msg, kw_only=True, tag='candles'):
  """Fetch candles in a half-open time window."""

  market_id: str
  interval: CandleInterval
  start: datetime
  end: datetime


class ExchangeReq(Msg, kw_only=True, tag='exchange'):
  """Resolve an exchange's actual product type, including qualified IDs."""

  account_id: str
  """Account key addressing the venue, e.g. `\'hl\'`."""
  exchange_id: str


class TickersReq(Msg, kw_only=True, tag='tickers'):
  """Fetch bulk tickers from an exchange."""

  account_id: str
  """Account key addressing the venue, e.g. `\'hl\'`."""
  exchange_id: str
  markets: list[str] | None = None
  settings: WireSettings = msgspec.field(default_factory=no_settings)
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


class PerpStatsReq(Msg, kw_only=True, tag='perp_stats'):
  """Fetch bulk perpetual statistics."""

  account_id: str
  """Account key addressing the venue, e.g. `\'hl\'`."""
  exchange_id: str
  markets: list[str] | None = None
  settings: WireSettings = msgspec.field(default_factory=no_settings)
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


class ExchangeCollateralReq(Msg, kw_only=True, tag='exchange_collateral'):
  """Fetch a perpetual exchange's pool, as generic collateral."""

  account_id: str
  """Account key addressing the venue, e.g. `\'hl\'`."""
  exchange_id: str
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


class VolumeQuotaReq(Msg, kw_only=True, tag='volume_quota'):
  """Fetch the account's volume quota through one of its exchanges (`Exchange.volume_quota`)."""

  account_id: str
  """Account key addressing the venue, e.g. `\'hl\'`."""
  exchange_id: str
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


class BalanceReq(Msg, kw_only=True, tag='balance'):
  """Fetch one asset's balance on a spot exchange."""

  account_id: str
  """Account key addressing the venue, e.g. `\'hl\'`."""
  exchange_id: str
  asset: str
  """Venue-native asset ID."""
  ttl: timedelta | None = None
  """How old a shared answer may be (ISO 8601 duration); null asks the venue afresh."""


# ── Message unions ───────────────────────────────────────────────────────────

CallReq = (
  DepthReq
  | FeesReq
  | LeverageReq
  | SetLeverageReq
  | CandlesReq
  | ExchangeReq
  | TickersReq
  | PerpStatsReq
  | ExchangeCollateralReq
  | BalanceReq
  | VolumeQuotaReq
  | BalancesReq
  | CollateralIdReq
  | RulesReq
  | OpenOrdersReq
  | QueryOrderReq
  | TradesHistoryReq
  | PositionReq
  | AvailableNotionalReq
  | RemainingPositionLimitReq
  | MarginReq
  | PlaceOrderReq
  | CancelOrderReq
  | ReplaceOrderReq
  | ReplaceOrdersReq
  | CancelOpenOrdersReq
  | CancelAfterReq
  | IndexReq
  | NextFundingReq
  | FundingRatesReq
  | FundingPaymentsReq
  | PerpPositionReq
  | CollateralReq
  | PerpCollateralReq
  | ExchangePerpCollateralReq
  | MarketsReq
  | ExchangesReq
  | VenueReq
  | VenuesReq
)

StreamReq = DepthStreamReq | EstimatedDepthStreamReq | TradesStreamReq

ClientMsg = CallReq | StreamReq | UnsubMsg


# ── Call responses ───────────────────────────────────────────────────────────


class DepthResp(Msg, kw_only=True, tag='depth'):
  """Order book snapshot."""

  book: Book


class RulesResp(Msg, kw_only=True, tag='rules'):
  """Market trading rules: a spot market's also name its `base` and `quote`."""

  rules: WireRules


class OpenOrdersResp(Msg, kw_only=True, tag='open_orders'):
  """Open orders of the account on a market."""

  orders: Sequence[OrderState]


class QueryOrderResp(Msg, kw_only=True, tag='query_order'):
  """The order, or null when the venue does not know it."""

  order: OrderState | None


class TradesHistoryResp(Msg, kw_only=True, tag='trades_history'):
  """Fills of the account in the requested window."""

  trades: Sequence[Trade]


class PositionResp(Msg, kw_only=True, tag='position'):
  """Spot position."""

  position: Position


class AvailableNotionalResp(Msg, kw_only=True, tag='available_notional'):
  """Notional the account can still open."""

  value: Decimal


class RemainingPositionLimitResp(Msg, kw_only=True, tag='remaining_position_limit'):
  """Remaining position limit per direction; null where no limit is known."""

  limit: RemainingPositionLimit


class CashMarginResp(Msg, kw_only=True, tag='cash_margin'):
  """A spot market's margin snapshot."""

  margin: CashMargin


class LeveragedMarginResp(Msg, kw_only=True, tag='leveraged_margin'):
  """A margin or perpetual market's margin snapshot."""

  margin: LeveragedMargin


class PlaceOrderResp(Msg, kw_only=True, tag='place_order'):
  """Acknowledgement of a placed order."""

  response: OrderResponse


class CancelOrderResp(Msg, kw_only=True, tag='cancel_order'):
  """Venue-specific cancellation result."""

  result: Any


class ReplaceOrderResp(Msg, kw_only=True, tag='replace_order'):
  """The order now resting."""

  response: OrderResponse


class ReplaceResult(msgspec.Struct, kw_only=True, gc=False):
  """One entry's outcome: the order now resting, or the error it raised."""

  response: OrderResponse | None = None
  error: str | None = None
  """The entry's error message; set exactly when `response` is null."""
  exc: str | None = None
  """The SDK exception class of `error`, when known."""
  missing: MissingField | msgspec.UnsetType = msgspec.UNSET
  """Sent only when `exc` is `MissingData`."""


class ReplaceOrdersResp(Msg, kw_only=True, tag='replace_orders'):
  """One outcome per requested entry, in request order."""

  results: Sequence[ReplaceResult]


class CancelOpenOrdersResp(Msg, kw_only=True, tag='cancel_open_orders'):
  """Venue-specific cancellation result."""

  result: Any


class CancelAfterResp(Msg, kw_only=True, tag='cancel_all_after'):
  """The timer as the call left it."""

  timer: CancelAfter


class IndexResp(Msg, kw_only=True, tag='index'):
  """Index price."""

  value: Decimal


class NextFundingResp(Msg, kw_only=True, tag='next_funding'):
  """Upcoming funding rate."""

  rate: NextFunding


class FundingRatesResp(Msg, kw_only=True, tag='funding_rates'):
  """Historical funding rates."""

  rates: Sequence[FundingRate]


class FundingPaymentsResp(Msg, kw_only=True, tag='funding_payments'):
  """Funding payments of the account."""

  payments: Sequence[FundingPayment]


class PerpPositionResp(Msg, kw_only=True, tag='perp_position'):
  """Perpetual position.

  A gateway predating `liquidation_price` omits it, which decodes as `None`; a client
  predating it ignores it (ADR 0068).
  """

  position: PerpPosition


class CollateralResp(Msg, kw_only=True, tag='collateral'):
  """Collateral bucket: perpetual margin fields are present when the bucket has them."""

  collateral: WireCollateral


class PerpCollateralResp(Msg, kw_only=True, tag='perp_collateral'):
  """Perpetual margin bucket."""

  collateral: PerpCollateral


class BalanceResp(Msg, kw_only=True, tag='balance'):
  """One spot asset's balance."""

  balance: Balance


class VolumeQuotaResp(Msg, kw_only=True, tag='volume_quota'):
  """The account's volume quota; null when the account has none."""

  quota: VolumeQuota | None


class BalancesResp(Msg, kw_only=True, tag='balances'):
  """A spot market's base and quote balances."""

  balances: SpotBalances


class CollateralIdResp(Msg, kw_only=True, tag='collateral_id'):
  """The collateral ID funding new orders on a margin market."""

  value: str


class MarketsResp(Msg, kw_only=True, tag='markets'):
  """Market IDs of an exchange."""

  markets: Sequence[str]


class ExchangesResp(Msg, kw_only=True, tag='exchanges'):
  """Exchanges of a venue."""

  exchanges: Sequence[ExchangeDescription]


class VenuesResp(Msg, kw_only=True, tag='venues'):
  """Account keys configured on the gateway."""

  venues: Sequence[str]


# ── Stream data messages ──────────────────────────────────────────────────────


class DepthDataMsg(Msg, kw_only=True, tag='depth_data'):
  """One order book update of a `depth_stream` subscription."""

  book: Book


class EstimatedDepthDataMsg(Msg, kw_only=True, tag='estimated_depth_data'):
  """One estimate of an `estimated_depth_stream` subscription."""

  depth: Depth


class TradesDataMsg(Msg, kw_only=True, tag='trades_data'):
  """One fill of a `trades_stream` subscription."""

  trade: Trade


# ── Control ───────────────────────────────────────────────────────────────────


class ErrMsg(Msg, kw_only=True, tag='err'):
  """A call failed; `exc` names the SDK exception class when known."""

  error: str
  exc: str | None = None
  missing: MissingField | msgspec.UnsetType = msgspec.UNSET
  """Sent only when `exc` is `MissingData`."""


class EndMsg(Msg, kw_only=True, tag='end'):
  """A stream ended: cleanly when `error` is null, else with that error."""

  exc: str | None = None
  error: str | None = None
  missing: MissingField | msgspec.UnsetType = msgspec.UNSET
  """Sent only when `exc` is `MissingData`."""


class FeesResp(Msg, kw_only=True, tag='fees'):
  """Account fee schedule."""

  fees: Fees


class LeverageResp(Msg, kw_only=True, tag='leverage'):
  """Account leverage on a perpetual market."""

  value: Decimal


class SetLeverageResp(Msg, kw_only=True, tag='set_leverage'):
  """The leverage was set."""


class CandlesResp(Msg, kw_only=True, tag='candles'):
  """Historical candles, preserving the SDK's value types."""

  candles: Sequence[Candle]


class ExchangeResp(Msg, kw_only=True, tag='exchange'):
  """Resolved exchange product type and venue."""

  type: Literal['spot', 'margin', 'perp']
  """The exchange's kind. `margin` (spot pairs on borrowed money, ADR 0073) is sent
  only for exchanges earlier gateways misreported as `spot`."""
  venue_id: VenueId
  """Venue the gateway-side exchange reports, e.g. `'hyperliquid'`."""


class VenueResp(Msg, kw_only=True, tag='venue'):
  """Resolved venue of an account."""

  venue_id: VenueId
  """Venue the gateway-side venue reports, e.g. `'hyperliquid'`."""


class TickersResp(Msg, kw_only=True, tag='tickers'):
  """Tickers keyed by native market ID."""

  tickers: dict[str, Ticker]


class PerpStatsResp(Msg, kw_only=True, tag='perp_stats'):
  """Perpetual statistics keyed by native market ID."""

  stats: dict[str, PerpStats]


ServerMsg = (
  DepthResp
  | FeesResp
  | LeverageResp
  | SetLeverageResp
  | CandlesResp
  | ExchangeResp
  | TickersResp
  | PerpStatsResp
  | RulesResp
  | OpenOrdersResp
  | QueryOrderResp
  | TradesHistoryResp
  | PositionResp
  | AvailableNotionalResp
  | RemainingPositionLimitResp
  | CashMarginResp
  | LeveragedMarginResp
  | PlaceOrderResp
  | CancelOrderResp
  | ReplaceOrderResp
  | ReplaceOrdersResp
  | CancelOpenOrdersResp
  | CancelAfterResp
  | IndexResp
  | NextFundingResp
  | FundingRatesResp
  | FundingPaymentsResp
  | PerpPositionResp
  | CollateralResp
  | PerpCollateralResp
  | BalanceResp
  | VolumeQuotaResp
  | BalancesResp
  | CollateralIdResp
  | MarketsResp
  | ExchangesResp
  | VenueResp
  | VenuesResp
  | DepthDataMsg
  | EstimatedDepthDataMsg
  | TradesDataMsg
  | ErrMsg
  | EndMsg
)


# ── Framing ──────────────────────────────────────────────────────────────────


def dec_hook(type: type, obj: Any) -> Any:
  """Decode the wire types msgspec does not handle natively."""
  if type is AnyCollateral:
    perp = isinstance(obj, dict) and 'initial_margin' in obj
    return msgspec.convert(obj, PerpCollateral if perp else Collateral)
  if type is AnyRules:
    spot = isinstance(obj, dict) and 'base' in obj
    return msgspec.convert(obj, SpotRules if spot else Rules)
  raise NotImplementedError(f'Unsupported wire type {type}')


encoder = msgspec.json.Encoder()
client_decoder = msgspec.json.Decoder(ClientMsg, dec_hook=dec_hook)
server_decoder = msgspec.json.Decoder(ServerMsg, dec_hook=dec_hook)


def encode_client(msg: ClientMsg) -> bytes:
  """Serialize a client request into a JSON frame."""
  return encoder.encode(msg)


def decode_client(data: str | bytes) -> ClientMsg:
  """Validate and decode a client JSON frame.

  Raises:
    msgspec.ValidationError: if the frame does not match any client message.
  """
  return client_decoder.decode(data)


class FrameHead(msgspec.Struct):
  """What `refuse_client` reads of a frame. The rest is skipped, never built: a deeply
  nested value would overflow the stack where a venue raised the recursion limit."""

  id: str
  tag: msgspec.Raw = msgspec.Raw()


def refuse_client(data: str | bytes) -> ErrMsg | EndMsg | None:
  """The reply to a frame `decode_client` refused: `end` for a stream, `err` otherwise.

  `None` when the frame has no readable `id`. The reply does not quote the frame.
  """
  error = 'The gateway cannot read this request: unknown type or invalid fields'
  try:
    head = msgspec.json.decode(data, type=FrameHead)
  except (msgspec.DecodeError, RecursionError):
    head = None
  if head is not None:
    if bytes(head.tag).endswith(b'_stream"'):
      return EndMsg(id=head.id, error=error, exc='ValueError')
    else:
      return ErrMsg(id=head.id, error=error, exc='ValueError')


def encode_server(msg: ServerMsg) -> bytes:
  """Serialize a server reply or stream message into a JSON frame."""
  return encoder.encode(msg)


def decode_server(data: str | bytes) -> ServerMsg:
  """Validate and decode a server JSON frame.

  Raises:
    msgspec.ValidationError: if the frame does not match any server message.
  """
  return server_decoder.decode(data)


def tag(msg: Msg) -> str:
  """Read a message's wire kind."""
  return str(type(msg).__struct_config__.tag)


def schema_hook(type: type) -> dict[str, Any]:
  """Describe the wire types msgspec cannot describe natively."""
  if type is AnyCollateral:
    return {
      'anyOf': [{'$ref': '#/$defs/PerpCollateral'}, {'$ref': '#/$defs/Collateral'}]
    }
  if type is AnyRules:
    return {'anyOf': [{'$ref': '#/$defs/SpotRules'}, {'$ref': '#/$defs/Rules'}]}
  raise NotImplementedError(f'Unsupported wire type {type}')


def protocol_schema() -> dict[str, Any]:
  """Build the JSON Schema of every frame, checked in as `docs/gateway-protocol.schema.json`.

  `$defs.ClientMsg` is any frame a client sends, `$defs.ServerMsg` any frame the
  gateway sends.
  """
  (client, server, *_), defs = msgspec.json.schema_components(
    (ClientMsg, ServerMsg, PerpCollateral, Collateral, SpotRules, Rules),
    schema_hook=schema_hook,
  )
  return {
    '$schema': 'https://json-schema.org/draft/2020-12/schema',
    'title': 'Tribulnation SDK gateway protocol',
    'description': (
      f'WebSocket subprotocol {PROTOCOL}: one JSON object per binary frame. '
      'Generated by tribulnation.sdk.gateway.codec.protocol_schema; '
      'see docs/gateway-protocol.md.'
    ),
    'anyOf': [{'$ref': '#/$defs/ClientMsg'}, {'$ref': '#/$defs/ServerMsg'}],
    '$defs': {'ClientMsg': client, 'ServerMsg': server, **defs},
  }
