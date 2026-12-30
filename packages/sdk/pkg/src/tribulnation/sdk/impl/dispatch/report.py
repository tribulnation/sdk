"""`ReportSDK`'s per-venue factories and its dispatch by account venue.

Wiring only, outside every venue's release evidence (ADR 0074): each method delegates
to its venue's factory module, and `dispatch` matches `account.venue` to a method.
"""

from typing_extensions import TYPE_CHECKING

from tribulnation.sdk.reporting import Report
from tribulnation.sdk.reporting.config import ProvidersConfig
from tribulnation.sdk.impl.accounts import (
  Account,
  Aster,
  Backpack,
  Binance,
  Bit2Me,
  Bitget,
  Bybit,
  Coinbase,
  Deribit,
  Dydx,
  Edgex,
  Evedex,
  Evm,
  Extended,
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
  Pacifica,
  Phoenix,
  Risex,
)
from tribulnation.sdk.impl.factories import (
  aster,
  backpack,
  binance,
  bit2me,
  bitget,
  bybit,
  coinbase,
  deribit,
  dydx,
  ethereum,
  edgex,
  evedex,
  extended,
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
  pacifica,
  phoenix,
  risex,
)

if TYPE_CHECKING:
  from tribulnation.sdk.impl.report import Config


class ReportDispatch:
  """Per-venue factories of `ReportSDK`, and the dispatch by account venue."""

  providers: ProvidersConfig | None
  config: 'Config'

  def evm(self, account: Evm, id: str) -> Report:
    """Build this venue's Report surface; see `factories.ethereum.report`."""
    return ethereum.report(account, id, providers=self.providers, config=self.config)

  def dydx(self, account: Dydx, id: str) -> Report:
    """Build this venue's Report surface; see `factories.dydx.report`."""
    return dydx.report(account, id, providers=self.providers, config=self.config)

  def binance(self, account: Binance, id: str) -> Report:
    """Build this venue's Report surface; see `factories.binance.report`."""
    return binance.report(account, id)

  def coinbase(self, account: Coinbase, id: str) -> Report:
    """Build this venue's Report surface; see `factories.coinbase.report`."""
    return coinbase.report(account, id)

  def bybit(self, account: Bybit, id: str) -> Report:
    """Build this venue's Report surface; see `factories.bybit.report`."""
    return bybit.report(account, id)

  def bitget(self, account: Bitget, id: str) -> Report:
    """Build this venue's Report surface; see `factories.bitget.report`."""
    return bitget.report(account, id)

  def mexc(self, account: Mexc, id: str) -> Report:
    """Build this venue's Report surface; see `factories.mexc.report`."""
    return mexc.report(account, id)

  def bit2me(self, account: Bit2Me, id: str) -> Report:
    """Build this venue's Report surface; see `factories.bit2me.report`."""
    return bit2me.report(account, id)

  def kucoin(self, account: Kucoin, id: str) -> Report:
    """Build this venue's Report surface; see `factories.kucoin.report`."""
    return kucoin.report(account, id)

  def deribit(self, account: Deribit, id: str) -> Report:
    """Build this venue's Report surface; see `factories.deribit.report`."""
    return deribit.report(account, id)

  def kraken(self, account: Kraken, id: str) -> Report:
    """Build this venue's Report surface; see `factories.kraken.report`."""
    return kraken.report(account, id)

  def hyperliquid(self, account: Hyperliquid, id: str) -> Report:
    """Build this venue's Report surface; see `factories.hyperliquid.report`."""
    return hyperliquid.report(account, id, config=self.config)

  def aster(self, account: Aster, id: str) -> Report:
    """Build this venue's Report surface; see `factories.aster.report`."""
    return aster.report(account, id)

  def extended(self, account: Extended, id: str) -> Report:
    """Build this venue's Report surface; see `factories.extended.report`."""
    return extended.report(account, id)

  def lighter(self, account: Lighter, id: str) -> Report:
    """Build this venue's Report surface; see `factories.lighter.report`."""
    return lighter.report(account, id)

  def margin_trade(self, account: MarginTrade, id: str) -> Report:
    """Build this venue's Report surface; see `factories.margin_trade.report`."""
    return margin_trade.report(account, id)

  def grvt(self, account: Grvt, id: str) -> Report:
    """Build this venue's Report surface; see `factories.grvt.report`."""
    return grvt.report(account, id)

  def nado(self, account: Nado, id: str) -> Report:
    """Build this venue's Report surface; see `factories.nado.report`."""
    return nado.report(account, id)

  def risex(self, account: Risex, id: str) -> Report:
    """Build this venue's Report surface; see `factories.risex.report`."""
    return risex.report(account, id)

  def edgex(self, account: Edgex, id: str) -> Report:
    """Build this venue's Report surface; see `factories.edgex.report`."""
    return edgex.report(account, id)

  def pacifica(self, account: Pacifica, id: str) -> Report:
    """Build this venue's Report surface; see `factories.pacifica.report`."""
    return pacifica.report(account, id)

  def backpack(self, account: Backpack, id: str) -> Report:
    """Build this venue's Report surface; see `factories.backpack.report`."""
    return backpack.report(account, id)

  def evedex(self, account: Evedex, id: str) -> Report:
    """Build this venue's Report surface; see `factories.evedex.report`."""
    return evedex.report(account, id)

  def okx(self, account: Okx, id: str) -> Report:
    """Build this venue's Report surface; see `factories.okx.report`."""
    return okx.report(account, id)

  def gtrade(self, account: GTrade, id: str) -> Report:
    """Build this venue's Report surface; see `factories.gtrade.report`."""
    return gtrade.report(account, id)

  def gmx(self, account: GMX, id: str) -> Report:
    """Build this venue's Report surface; see `factories.gmx.report`."""
    return gmx.report(account, id)

  def phoenix(self, account: Phoenix, id: str) -> Report:
    """Build this venue's Report surface; see `factories.phoenix.report`."""
    return phoenix.report(account, id)

  def dispatch(self, account: Account, id: str) -> Report:
    """Build the surface of the account's venue."""
    match account.venue:
      case (
        'ethereum'
        | 'arbitrum'
        | 'polygon'
        | 'bnb-chain'
        | 'base'
        | 'avalanche'
        | 'optimism'
        | 'hyperevm'
      ):
        return self.evm(account, id)
      case 'dydx' | 'dydx_testnet':
        return self.dydx(account, id)
      case 'binance':
        return self.binance(account, id)
      case 'bitget':
        return self.bitget(account, id)
      case 'mexc':
        return self.mexc(account, id)
      case 'bit2me':
        return self.bit2me(account, id)
      case 'coinbase':
        return self.coinbase(account, id)
      case 'bybit':
        return self.bybit(account, id)
      case 'hyperliquid' | 'hyperliquid_testnet':
        return self.hyperliquid(account, id)
      case 'kraken':
        return self.kraken(account, id)
      case 'kucoin':
        return self.kucoin(account, id)
      case 'deribit' | 'deribit_testnet':
        return self.deribit(account, id)
      case 'extended' | 'extended_testnet':
        return self.extended(account, id)
      case 'lighter' | 'lighter_testnet':
        return self.lighter(account, id)
      case 'aster' | 'aster_testnet':
        return self.aster(account, id)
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
      case 'pacifica' | 'pacifica_testnet':
        return self.pacifica(account, id)
      case 'backpack':
        return self.backpack(account, id)
      case 'evedex':
        return self.evedex(account, id)
      case 'okx' | 'okx_testnet':
        return self.okx(account, id)
      case 'gtrade':
        return self.gtrade(account, id)
      case 'gmx' | 'gmx_testnet':
        return self.gmx(account, id)
      case 'phoenix':
        return self.phoenix(account, id)
      case _:
        raise ValueError(f'Unsupported venue: {account.venue}')
