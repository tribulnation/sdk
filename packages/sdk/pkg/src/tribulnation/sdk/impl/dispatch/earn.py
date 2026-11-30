"""`EarnSDK`'s per-venue factories and its dispatch by account venue.

Wiring only, outside every venue's release evidence (ADR 0074): each method delegates
to its venue's factory module, and `dispatch` matches `account.venue` to a method.
"""

from tribulnation.sdk.earn import Earn
from tribulnation.sdk.impl.accounts import (
  Account,
  Binance,
  Bit2Me,
  Bitget,
  Bybit,
  Coinbase,
  Deribit,
  Kraken,
  Kucoin,
  Mexc,
)
from tribulnation.sdk.impl.factories import (
  binance,
  bit2me,
  bitget,
  bybit,
  coinbase,
  deribit,
  kraken,
  kucoin,
  mexc,
)


class EarnDispatch:
  """Per-venue factories of `EarnSDK`, and the dispatch by account venue."""

  def binance(self, account: Binance) -> Earn:
    """Build this venue's Earn surface; see `factories.binance.earn`."""
    return binance.earn(account)

  def bitget(self, account: Bitget) -> Earn:
    """Build this venue's Earn surface; see `factories.bitget.earn`."""
    return bitget.earn(account)

  def mexc(self, account: Mexc) -> Earn:
    """Build this venue's Earn surface; see `factories.mexc.earn`."""
    return mexc.earn(account)

  def bit2me(self, account: Bit2Me) -> Earn:
    """Build this venue's Earn surface; see `factories.bit2me.earn`."""
    return bit2me.earn(account)

  def coinbase(self, account: Coinbase) -> Earn:
    """Build this venue's Earn surface; see `factories.coinbase.earn`."""
    return coinbase.earn(account)

  def kucoin(self, account: Kucoin) -> Earn:
    """Build this venue's Earn surface; see `factories.kucoin.earn`."""
    return kucoin.earn(account)

  def deribit(self, account: Deribit) -> Earn:
    """Build this venue's Earn surface; see `factories.deribit.earn`."""
    return deribit.earn(account)

  def kraken(self, account: Kraken) -> Earn:
    """Build this venue's Earn surface; see `factories.kraken.earn`."""
    return kraken.earn(account)

  def bybit(self, account: Bybit) -> Earn:
    """Build this venue's Earn surface; see `factories.bybit.earn`."""
    return bybit.earn(account)

  def dispatch(self, account: Account) -> Earn:
    """Build the surface of the account's venue."""
    match account.venue:
      case 'binance':
        return self.binance(account)
      case 'bitget':
        return self.bitget(account)
      case 'mexc':
        return self.mexc(account)
      case 'bit2me':
        return self.bit2me(account)
      case 'coinbase':
        return self.coinbase(account)
      case 'bybit':
        return self.bybit(account)
      case 'kraken':
        return self.kraken(account)
      case 'kucoin':
        return self.kucoin(account)
      case 'deribit' | 'deribit_testnet':
        return self.deribit(account)
      case _:
        raise NotImplementedError(f'Unsupported venue: {account.venue}')
