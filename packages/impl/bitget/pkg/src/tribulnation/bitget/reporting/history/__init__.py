from ._history import History
from .spot import SpotHistory
from .futures import FuturesHistory
from .margin import MarginHistory

__all__ = [
  'FuturesHistory',
  'History',
  'MarginHistory',
  'SpotHistory',
]
