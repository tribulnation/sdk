"""Bitstamp account configuration; release evidence scopes this module to its venue."""

from typing_extensions import Literal
from dataclasses import dataclass

from .base import VenueAccount


@dataclass(frozen=True)
class Bitstamp(VenueAccount):
  """Bitstamp public market data. It takes no credentials, with or without `public`."""

  venue: Literal['bitstamp'] = 'bitstamp'

  def verify_env_vars(self):
    """Nothing to verify: no credentials are read."""
