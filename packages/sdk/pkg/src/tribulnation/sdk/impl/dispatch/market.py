"""`MarketSDK`'s per-venue factories and its dispatch by account venue.

Wiring only, outside every venue's release evidence (ADR 0074): each method delegates
to its venue's factory module, and `dispatch` matches `account.venue` to a method.
"""

from tribulnation.sdk.market import TradingVenue
from tribulnation.sdk.impl.accounts import (
  Account,
  Aster,
  Backpack,
  Binance,
  Bingx,
  Bit2Me,
  Bitget,
  Bitstamp,
  Bybit,
  Coinbase,
  Deribit,
  Dydx,
  Edgex,
  Evedex,
  Extended,
  Gate,
  GMX,
  Grvt,
  GTrade,
  Hyperliquid,
  Kraken,
  Kucoin,
  Lighter,
  MarginTrade,
  Mexc,
  Nado,
  Okx,
  OndoPerps,
  Pacifica,
  Phoenix,
  Risex,
)
from tribulnation.sdk.impl.factories import (
  aster,
  backpack,
  binance,
  bingx,
  bit2me,
  bitget,
  bitstamp,
  bybit,
  coinbase,
  deribit,
  dydx,
  edgex,
  evedex,
  extended,
  gate,
  gmx,
  grvt,
  gtrade,
  hyperliquid,
  kraken,
  kucoin,
  lighter,
  margin_trade,
  mexc,
  nado,
  okx,
  ondo_perps,
  pacifica,
  phoenix,
  risex,
)


class MarketDispatch:
  """Per-venue factories of `MarketSDK`, and the dispatch by account venue."""

  def aster(self, account: Aster, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.aster.market`."""
    return aster.market(account, id)

  def dydx(self, account: Dydx, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.dydx.market`."""
    return dydx.market(account, id)

  def hyperliquid(self, account: Hyperliquid, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.hyperliquid.market`."""
    return hyperliquid.market(account, id)

  def mexc(self, account: Mexc, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.mexc.market`."""
    return mexc.market(account, id)

  def binance(self, account: Binance, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.binance.market`."""
    return binance.market(account, id)

  def coinbase(self, account: Coinbase, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.coinbase.market`."""
    return coinbase.market(account, id)

  def bybit(self, account: Bybit, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.bybit.market`."""
    return bybit.market(account, id)

  def bitget(self, account: Bitget, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.bitget.market`."""
    return bitget.market(account, id)

  def bit2me(self, account: Bit2Me, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.bit2me.market`."""
    return bit2me.market(account, id)

  def kraken(self, account: Kraken, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.kraken.market`."""
    return kraken.market(account, id)

  def kucoin(self, account: Kucoin, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.kucoin.market`."""
    return kucoin.market(account, id)

  def deribit(self, account: Deribit, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.deribit.market`."""
    return deribit.market(account, id)

  def extended(self, account: Extended, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.extended.market`."""
    return extended.market(account, id)

  def lighter(self, account: Lighter, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.lighter.market`."""
    return lighter.market(account, id)

  def margin_trade(self, account: MarginTrade, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.margin_trade.market`."""
    return margin_trade.market(account, id)

  def grvt(self, account: Grvt, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.grvt.market`."""
    return grvt.market(account, id)

  def nado(self, account: Nado, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.nado.market`."""
    return nado.market(account, id)

  def risex(self, account: Risex, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.risex.market`."""
    return risex.market(account, id)

  def edgex(self, account: Edgex, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.edgex.market`."""
    return edgex.market(account, id)

  def ondo_perps(self, account: OndoPerps, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.ondo_perps.market`."""
    return ondo_perps.market(account, id)

  def pacifica(self, account: Pacifica, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.pacifica.market`."""
    return pacifica.market(account, id)

  def backpack(self, account: Backpack, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.backpack.market`."""
    return backpack.market(account, id)

  def evedex(self, account: Evedex, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.evedex.market`."""
    return evedex.market(account, id)

  def okx(self, account: Okx, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.okx.market`."""
    return okx.market(account, id)

  def bingx(self, account: Bingx, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.bingx.market`."""
    return bingx.market(account, id)

  def gtrade(self, account: GTrade, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.gtrade.market`."""
    return gtrade.market(account, id)

  def bitstamp(self, account: Bitstamp, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.bitstamp.market`."""
    return bitstamp.market(account, id)

  def gate(self, account: Gate, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.gate.market`."""
    return gate.market(account, id)

  def gmx(self, account: GMX, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.gmx.market`."""
    return gmx.market(account, id)

  def phoenix(self, account: Phoenix, id: str) -> TradingVenue:
    """Build this venue's Market surface; see `factories.phoenix.market`."""
    return phoenix.market(account, id)

  def dispatch(self, account: Account, id: str) -> TradingVenue:
    """Build the surface of the account's venue."""
    match account.venue:
      case 'aster' | 'aster_testnet':
        return self.aster(account, id)
      case 'dydx' | 'dydx_testnet':
        return self.dydx(account, id)
      case 'hyperliquid' | 'hyperliquid_testnet':
        return self.hyperliquid(account, id)
      case 'mexc':
        return self.mexc(account, id)
      case 'binance':
        return self.binance(account, id)
      case 'coinbase':
        return self.coinbase(account, id)
      case 'bybit':
        return self.bybit(account, id)
      case 'bit2me':
        return self.bit2me(account, id)
      case 'bitget':
        return self.bitget(account, id)
      case 'kraken' | 'kraken_testnet':
        return self.kraken(account, id)
      case 'kucoin':
        return self.kucoin(account, id)
      case 'deribit' | 'deribit_testnet':
        return self.deribit(account, id)
      case 'extended' | 'extended_testnet':
        return self.extended(account, id)
      case 'lighter' | 'lighter_testnet':
        return self.lighter(account, id)
      case 'margin-trade' | 'margin-trade-testnet':
        return self.margin_trade(account, id)
      case 'grvt' | 'grvt_testnet':
        return self.grvt(account, id)
      case 'nado' | 'nado_testnet':
        return self.nado(account, id)
      case 'risex' | 'risex_testnet':
        return self.risex(account, id)
      case 'edgex':
        return self.edgex(account, id)
      case 'ondo-perps' | 'ondo-perps-testnet':
        return self.ondo_perps(account, id)
      case 'pacifica' | 'pacifica_testnet':
        return self.pacifica(account, id)
      case 'backpack':
        return self.backpack(account, id)
      case 'evedex':
        return self.evedex(account, id)
      case 'okx' | 'okx_testnet':
        return self.okx(account, id)
      case 'gate' | 'gate_testnet':
        return self.gate(account, id)
      case 'bingx' | 'bingx_testnet':
        return self.bingx(account, id)
      case 'gtrade':
        return self.gtrade(account, id)
      case 'bitstamp':
        return self.bitstamp(account, id)
      case 'gmx' | 'gmx_testnet':
        return self.gmx(account, id)
      case 'phoenix':
        return self.phoenix(account, id)
      case _:
        raise ValueError(f'Unsupported venue: {account.venue}')
