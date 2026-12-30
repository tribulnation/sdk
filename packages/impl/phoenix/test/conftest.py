"""The fake node, and waits shorter than against Solana."""

import socket
from collections.abc import Iterator

import pytest
from tribulnation.phoenix import sender

from .chain import Chain, serving
from .fake import Trading, Venue


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch):
  """Wait less than against Solana."""
  monkeypatch.setattr(sender, 'RESEND', 0.05)
  monkeypatch.setattr(sender, 'POLL', 0.005)
  monkeypatch.setattr(sender, 'GIVE_UP', 0.4)


@pytest.fixture(autouse=True)
def localhost_only(monkeypatch: pytest.MonkeyPatch):
  """Refuse every other host, so that no test can reach Phoenix or Solana."""
  resolve = socket.getaddrinfo

  def local(
    host: str,
    port: int | str | None,
    family: int = 0,
    type: int = 0,
    proto: int = 0,
    flags: int = 0,
  ):
    """`socket.getaddrinfo`, for this machine only."""
    if host != '127.0.0.1':
      raise OSError(f'A test tried to reach {host!r}')
    return resolve(host, port, family, type, proto, flags)

  monkeypatch.setattr(socket, 'getaddrinfo', local)


@pytest.fixture
def trading() -> Iterator[Trading]:
  """A wallet with a key, and the node its orders go through."""
  chain = Chain()
  with serving(chain) as url:
    yield Trading(venue=Venue(), chain=chain, url=url)
