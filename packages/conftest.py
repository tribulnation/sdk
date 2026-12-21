"""Test setup shared by every package."""

from datetime import timedelta

import pytest

from tribulnation.sdk.util import confirm


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch):
  """Poll for `place_order`'s `confirm` every few milliseconds, so tests take no time."""
  monkeypatch.setattr(confirm, 'FIRST_POLL', timedelta(milliseconds=1))
  monkeypatch.setattr(confirm, 'MAX_POLL', timedelta(milliseconds=10))
