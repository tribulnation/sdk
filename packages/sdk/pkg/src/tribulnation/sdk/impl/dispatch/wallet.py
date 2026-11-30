"""`WalletSDK`'s per-venue factories and its dispatch by account venue.

Wiring only, outside every venue's release evidence (ADR 0074): each method delegates
to its venue's factory module, and `dispatch` matches `account.venue` to a method.
"""

from tribulnation.sdk.wallet import Wallet
from tribulnation.sdk.impl.accounts import (
  Account,
  Binance,
  Bit2Me,
  Bitget,
  Bybit,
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
  deribit,
  kraken,
  kucoin,
  mexc,
)


class WalletDispatch:
  """Per-venue factories of `WalletSDK`, and the dispatch by account venue."""

  def binance(self, account: Binance) -> Wallet:
    """Build this venue's Wallet surface; see `factories.binance.wallet`."""
    return binance.wallet(account)

  def bitget(self, account: Bitget) -> Wallet:
    """Build this venue's Wallet surface; see `factories.bitget.wallet`."""
    return bitget.wallet(account)

  def mexc(self, account: Mexc) -> Wallet:
    """Build this venue's Wallet surface; see `factories.mexc.wallet`."""
    return mexc.wallet(account)

  def bybit(self, account: Bybit) -> Wallet:
    """Build this venue's Wallet surface; see `factories.bybit.wallet`."""
    return bybit.wallet(account)

  def bit2me(self, account: Bit2Me) -> Wallet:
    """Build this venue's Wallet surface; see `factories.bit2me.wallet`."""
    return bit2me.wallet(account)

  def kucoin(self, account: Kucoin) -> Wallet:
    """Build this venue's Wallet surface; see `factories.kucoin.wallet`."""
    return kucoin.wallet(account)

  def deribit(self, account: Deribit) -> Wallet:
    """Build this venue's Wallet surface; see `factories.deribit.wallet`."""
    return deribit.wallet(account)

  def kraken(self, account: Kraken) -> Wallet:
    """Build this venue's Wallet surface; see `factories.kraken.wallet`."""
    return kraken.wallet(account)

  def dispatch(self, account: Account) -> Wallet:
    """Build the surface of the account's venue."""
    match account.venue:
      case 'binance':
        return self.binance(account)
      case 'bitget':
        return self.bitget(account)
      case 'mexc':
        return self.mexc(account)
      case 'bybit':
        return self.bybit(account)
      case 'bit2me':
        return self.bit2me(account)
      case 'kraken':
        return self.kraken(account)
      case 'kucoin':
        return self.kucoin(account)
      case 'deribit' | 'deribit_testnet':
        return self.deribit(account)
      case _:
        raise ValueError(f'Unsupported venue: {account.venue}')
