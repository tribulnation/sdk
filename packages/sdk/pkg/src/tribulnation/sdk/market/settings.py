from typing_extensions import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
  from tribulnation.aster.market.settings import Settings as AsterSettings
  from tribulnation.backpack.core import Settings as BackpackSettings
  from tribulnation.bingx.core import Settings as BingxSettings
  from tribulnation.bitget.market.impl.trading import BitgetSettings
  from tribulnation.dydx.market.impl.mixin import Settings as DydxSettings
  from tribulnation.edgex.core import Settings as EdgexSettings
  from tribulnation.evedex.market.common import Settings as EvedexSettings
  from tribulnation.extended.core import Settings as ExtendedSettings
  from tribulnation.gate.core import GateSettings
  from tribulnation.gmx.market.common import Settings as GMXSettings
  from tribulnation.grvt.market.common import Settings as GrvtSettings
  from tribulnation.gtrade.market.common import Settings as GTradeSettings
  from tribulnation.hyperliquid.core.settings import Settings as HyperliquidSettings
  from tribulnation.kraken.market.impl.perp_account import KrakenSettings
  from tribulnation.kucoin.market.orders import KucoinSettings
  from tribulnation.lighter.market.common import Settings as LighterSettings
  from tribulnation.margin_trade.core import Settings as MarginTradeSettings
  from tribulnation.nado.core import Settings as NadoSettings
  from tribulnation.okx.core import OkxSettings
  from tribulnation.ondo_perps.core import Settings as OndoPerpsSettings
  from tribulnation.pacifica.core import Settings as PacificaSettings
  from tribulnation.phoenix.core import Settings as PhoenixSettings

Settings = TypedDict(
  'Settings',
  {
    'aster': 'AsterSettings',
    'backpack': 'BackpackSettings',
    'bingx': 'BingxSettings',
    'bitget': 'BitgetSettings',
    'dydx': 'DydxSettings',
    'edgex': 'EdgexSettings',
    'evedex': 'EvedexSettings',
    'extended': 'ExtendedSettings',
    'gate': 'GateSettings',
    'gmx': 'GMXSettings',
    'grvt': 'GrvtSettings',
    'gtrade': 'GTradeSettings',
    'hyperliquid': 'HyperliquidSettings',
    'kraken': 'KrakenSettings',
    'kucoin': 'KucoinSettings',
    'lighter': 'LighterSettings',
    'margin-trade': 'MarginTradeSettings',
    'nado': 'NadoSettings',
    'okx': 'OkxSettings',
    'ondo-perps': 'OndoPerpsSettings',
    'pacifica': 'PacificaSettings',
    'phoenix': 'PhoenixSettings',
  },
  total=False,
)
"""Per-venue settings, keyed by venue implementation; each venue reads only its own key.
The functional form allows the hyphenated `margin-trade` and `ondo-perps` keys."""
