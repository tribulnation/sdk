"""Account configuration for every venue, and the `Account` union keyed by `venue`.

Imports and the union only: each venue's account lives in its own module, scoped to
that venue's release evidence (ADR 0074), and shared code lives in `base`.
"""

from typing_extensions import Annotated as _Annotated
import pydantic as _pydantic

from .base import (
  resolve_env_var as resolve_env_var,
  resolve_url as resolve_url,
  RestWsUrls as RestWsUrls,
  VenueId as VenueId,
  BaseAccount as BaseAccount,
  VenueAccount as VenueAccount,
  load_accounts as load_accounts,
  configured_accounts as configured_accounts,
)
from .aster import AsterUrls as AsterUrls, Aster as Aster
from .backpack import Backpack as Backpack
from .binance import BinanceUrls as BinanceUrls, Binance as Binance
from .bingx import Bingx as Bingx
from .bit2me import Bit2Me as Bit2Me
from .bitget import Bitget as Bitget
from .bitstamp import Bitstamp as Bitstamp
from .bybit import Bybit as Bybit
from .coinbase import Coinbase as Coinbase
from .deribit import Deribit as Deribit
from .dydx import DydxUrls as DydxUrls, DydxFillSource as DydxFillSource, DydxFills as DydxFills, DydxCreds as DydxCreds, Dydx as Dydx
from .edgex import Edgex as Edgex
from .ethereum import Evm as Evm
from .evedex import Evedex as Evedex
from .extended import Extended as Extended
from .gate import Gate as Gate
from .gmx import GMX as GMX
from .grvt import Grvt as Grvt
from .gtrade import GTrade as GTrade
from .hyperliquid import Hyperliquid as Hyperliquid
from .kraken import Kraken as Kraken
from .kucoin import Kucoin as Kucoin
from .lighter import Lighter as Lighter
from .margin_trade import MarginTrade as MarginTrade
from .mexc import Mexc as Mexc
from .nado import Nado as Nado
from .okx import Okx as Okx
from .ondo_perps import OndoPerps as OndoPerps
from .pacifica import Pacifica as Pacifica
from .phoenix import Phoenix as Phoenix
from .risex import Risex as Risex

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
  | Edgex
  | Pacifica
  | Backpack
  | Evedex
  | Okx
  | Gate
  | Bingx
  | OndoPerps
  | GTrade
  | Bitstamp
  | GMX
  | Phoenix
  | Evm,
  _pydantic.Discriminator('venue'),
]
