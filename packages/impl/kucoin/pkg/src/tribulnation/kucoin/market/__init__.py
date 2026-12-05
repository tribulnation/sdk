"""KuCoin's spot and linear perpetual Market surface, Classic or Unified Trading Account."""

import os

from tribulnation.sdk.market import TradingVenue
from ..core import Hosts, new_client
from .common import Mode, Public, Shared
from .transport import OrderTransport, env_transport
from .exchanges import (
  LinearPerpExchange,
  SpotExchange,
  UtaPerpExchange,
  UtaSpotExchange,
)


class KucoinMarket(Public, TradingVenue):
  """KuCoin spot and linear perpetuals: public data, account reads and trading, on a
  Classic account or a Unified Trading Account (UTA)."""

  @classmethod
  def new(
    cls,
    api_key: str | None = None,
    api_secret: str | None = None,
    api_passphrase: str | None = None,
    *,
    public: bool | None = None,
    validate: bool = True,
    account_id: str | None = None,
    mode: Mode | None = None,
    order_transport: OrderTransport | None = None,
    hosts: Hosts | None = None,
  ):
    """Create the venue over one client.

    Credentials fall back to `KUCOIN_API_KEY`, `KUCOIN_API_SECRET` and
    `KUCOIN_API_PASSPHRASE`. A sub-account's API key trades that sub-account. One key
    serves both the spot (`api.kucoin.com`) and futures (`api-futures.kucoin.com`)
    hosts, each with its own private WebSocket connection.

    Args:
      api_key: KuCoin API key.
      api_secret: KuCoin API secret.
      api_passphrase: The passphrase chosen when creating the key.
      public: Build a credential-free client for public market data only. `None`
        decides by the credentials: public when none are passed or set, as SDK
        releases before trading support built this venue.
      validate: Validate responses against the typed client's schemas.
      account_id: Root SDK account key, the first segment of every market ID.
      mode: The account's mode: `'classic'` (separate spot and futures accounts, the
        Classic APIs) or `'unified'` (a Unified Trading Account: one account, the UTA
        API and private WebSocket). `None` detects it on the first account read or
        trade, with one `GET /api/ua/v2/account/mode`, and caches it for the client's
        life; a public client is Classic without a request. Public market data is the
        same in both modes.
      order_transport: How `place_order`, `cancel_order` and `replace_order` reach
        KuCoin: `'rest'`, or `'ws'` for the trade WebSocket (`uta.order`/`uta.cancel`
        on a UTA, `futures.order`/`futures.cancel` and `spot.sync_order`/
        `spot.sync_cancel` on Classic), falling back to REST whenever the socket is not
        logged in, and adding KuCoin's gateway `inTime`/`outTime` to the answers. `None`
        reads `KUCOIN_ORDER_TRANSPORT`, defaulting to `'rest'`. Batch placement and
        cancels, cancel-all and every read stay on REST.
      hosts: Dedicated hostnames per connection, e.g. the ones KuCoin assigns a
        colocated account (`{'rest': ..., 'futures_rest': ..., 'futures_ws': ...}`);
        the others keep their public host. `None` keeps the public hosts, or reads
        `KUCOIN_HOSTS` with a typed-kucoin release that supports overrides. Setting it
        needs such a release.

    Raises:
      AuthError: `public` is `False` and a credential is neither passed nor set.
      ValueError: `KUCOIN_ORDER_TRANSPORT` is neither `rest` nor `ws`.
    """
    if public is None:
      public = not (
        (api_key or os.environ.get('KUCOIN_API_KEY'))
        and (api_secret or os.environ.get('KUCOIN_API_SECRET'))
        and (api_passphrase or os.environ.get('KUCOIN_API_PASSPHRASE'))
      )
    client = new_client(
      api_key,
      api_secret,
      api_passphrase,
      public=public,
      validate=validate,
      hosts=hosts,
    )
    transport = order_transport if order_transport is not None else env_transport()
    return cls(
      shared=Shared(
        client=client, account_id=account_id, mode=mode, order_transport=transport
      )
    )

  async def exchanges(self) -> list[TradingVenue.ExchangeDescription]:
    """Expose explicit product identities for spot and linear perpetuals, named after
    the account mode (detected first when not given)."""
    prefix = 'Unified' if await self.shared.account_mode() == 'unified' else 'Classic'
    return [
      {'id': 'spot', 'type': 'spot', 'name': f'{prefix} Spot'},
      {'id': 'perp', 'type': 'perp', 'name': f'{prefix} Linear Perpetuals'},
    ]

  async def exchange(self, exchange_id: str, /) -> SpotExchange | LinearPerpExchange:
    """Reject unknown exchange IDs instead of redirecting them."""
    if exchange_id == 'spot':
      if await self.shared.account_mode() == 'unified':
        return UtaSpotExchange(shared=self.shared)
      else:
        return SpotExchange(shared=self.shared)
    else:
      return await self.perp_exchange(exchange_id)

  async def perp_exchange(self, exchange_id: str, /) -> LinearPerpExchange:
    """Only the perp exchange ID denotes supported perpetuals."""
    if exchange_id != 'perp':
      raise ValueError(f'Unknown KuCoin perpetual exchange: {exchange_id}')
    elif await self.shared.account_mode() == 'unified':
      return UtaPerpExchange(shared=self.shared)
    else:
      return LinearPerpExchange(shared=self.shared)
