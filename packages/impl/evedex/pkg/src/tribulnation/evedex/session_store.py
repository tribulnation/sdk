"""Private, identity-bound token storage and one-process session ownership."""

from pathlib import Path
from dataclasses import dataclass, field
from typing_extensions import Any
import json
import os
import stat
import tempfile

from typed_evedex.core.auth import Tokens
from pydantic import TypeAdapter, ValidationError
from typed_evedex.core.exc import AuthError


class SessionHeld(Exception):
  """Another process holds the session file's lease; `BrowserSession.lifetime` raises it
  as an `AuthError`."""


@dataclass
class SessionStore:
  """Keep renewable credentials out of configuration and reject concurrent owners."""

  path: Path
  wallet: str
  environment: str
  lease: int | None = field(default=None, init=False, repr=False)

  def acquire(self):
    """Hold an advisory lease until the owning client exits.

    Raises:
      SessionHeld: Another process holds it.
    """
    import fcntl

    if self.lease is not None:
      raise AuthError('EVEDEX session is already entered')
    self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = self.path.with_name(self.path.name + '.lock')
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
      fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
      holder = self.holder(fd)
      os.close(fd)
      raise SessionHeld(
        f'EVEDEX session file {self.path.name} is held by another process'
        + (f' (pid {holder})' if holder is not None else '')
      ) from None
    # Record the owner, so a second process can name it; best effort only.
    try:
      os.ftruncate(fd, 0)
      os.pwrite(fd, str(os.getpid()).encode(), 0)
    except OSError:
      pass
    self.lease = fd

  @staticmethod
  def holder(fd: int) -> int | None:
    """The pid the lease holder recorded in the lock file, if readable."""
    try:
      text = os.pread(fd, 32, 0).decode('ascii').strip()
      return int(text) if text.isdigit() else None
    except (OSError, UnicodeDecodeError, ValueError):
      return None

  def release(self):
    """Release the lease without deleting a lock another process may open."""
    if self.lease is not None:
      os.close(self.lease)
      self.lease = None

  def load(self) -> Tokens | None:
    """Load only a private regular file bound to this wallet and environment."""
    try:
      fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
      return
    try:
      mode = os.fstat(fd)
      if (
        not stat.S_ISREG(mode.st_mode)
        or mode.st_mode & 0o077
        or mode.st_uid != os.getuid()
      ):
        raise AuthError('EVEDEX session file must be owned by this user with mode 0600')
      with os.fdopen(fd, 'r') as stream:
        fd = -1
        data = TypeAdapter(dict[str, Any]).validate_json(stream.read())
      if (
        data.get('wallet') != self.wallet.lower()
        or data.get('environment') != self.environment
      ):
        raise AuthError(
          'EVEDEX session file belongs to a different account or environment'
        )
      pair = TypeAdapter(Tokens).validate_python(data.get('token'))
      if not all(pair.values()):
        raise ValueError
      return pair
    except (ValidationError, ValueError, TypeError, KeyError):
      raise AuthError('Invalid EVEDEX session file; remove it and reconnect') from None
    finally:
      if fd >= 0:
        os.close(fd)

  def save(self, tokens: Tokens):
    """Atomically replace and fsync a private file; never log credential contents."""
    self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix='.evedex-', dir=self.path.parent)
    try:
      with os.fdopen(fd, 'w') as stream:
        json.dump(
          {
            'wallet': self.wallet.lower(),
            'environment': self.environment,
            'token': tokens,
          },
          stream,
        )
        stream.flush()
        os.fsync(stream.fileno())
      os.replace(name, self.path)
      directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
      try:
        os.fsync(directory)
      finally:
        os.close(directory)
    finally:
      if os.path.exists(name):
        os.unlink(name)

  def clear(self):
    """Remove a revoked local pair, keeping the process lease intact."""
    self.path.unlink(missing_ok=True)
