"""Account configuration for every venue, and the `Account` union keyed by `venue`.

Imports and the union only: each venue's account lives in its own module, scoped to
that venue's release evidence (ADR 0074), and shared code lives in `base`.
"""

from typing_extensions import Annotated as _Annotated
import pydantic as _pydantic

from .base import (
  resolve_env_var,
  resolve_url,
  RestWsUrls,
  VenueId,
  BaseAccount,
  VenueAccount,
  load_accounts,
)
from .aster import AsterUrls, Aster
from .binance import BinanceUrls, Binance
from .bit2me import Bit2Me
from .bitget import Bitget
from .bybit import Bybit
from .coinbase import Coinbase
from .deribit import Deribit
from .dydx import DydxUrls, DydxFillSource, DydxFills, DydxCreds, Dydx
from .ethereum import Evm
from .evedex import Evedex
from .extended import Extended
from .grvt import Grvt
from .hyperliquid import Hyperliquid
from .kraken import Kraken
from .kucoin import Kucoin
from .lighter import Lighter
from .margin_trade import MarginTrade
from .mexc import Mexc
from .nado import Nado
from .risex import Risex

Account = _Annotated[
  Dydx
  | Hyperliquid
  | Mexc
  | Bitget
  | Bit2Me
  | Binance
  | Bybit
  | Coinbase
  | Kraken
  | Kucoin
  | Deribit
  | Aster
  | Extended
  | Lighter
  | MarginTrade
  | Grvt
  | Nado
  | Risex
  | Evedex
  | Evm,
  _pydantic.Discriminator('venue'),
]
