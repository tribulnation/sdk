"""The wallet's new fills. GMX's stream does not say whose a trade is, so its list is read
again and again, and what was seen is left out."""

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

from typing_extensions import AsyncIterable, Awaitable, Callable, Sequence
from typed_gmx.schemas import Trade
from tribulnation.sdk.core import Error, Subscription

log = logging.getLogger(__name__)

POLL = 2.5
"""Seconds between two reads for new fills."""
OVERLAP = timedelta(minutes=5)
"""How far back each read goes: a fill shows seconds after its block. One that shows later
than this is missed."""
GIVE_UP_AFTER = timedelta(minutes=1)
"""How long those reads may fail before the subscribers get the error."""


def new_trades(
  read: Callable[[datetime], Awaitable[Sequence[Trade]]],
) -> Subscription[Trade]:
  """The trades that `read` gives from now on, each once.

  Args:
    read: The trades since a time, oldest first.
  """

  async def connect() -> tuple[AsyncIterable[Trade], Callable[[], Awaitable[object]]]:
    """Note what is there already."""
    checked = datetime.now(timezone.utc)
    seen = {row['id']: row['timestamp'] for row in await read(checked - OVERLAP)}

    async def rows() -> AsyncIterator[Trade]:
      """Each new one, once. A failed read loses nothing: the next one covers it."""
      nonlocal checked, seen
      while True:
        await asyncio.sleep(POLL)
        now = datetime.now(timezone.utc)
        try:
          found = await read(checked - OVERLAP)
        except Error as error:
          if now - checked > GIVE_UP_AFTER:
            raise
          log.warning('GMX trades were not read, trying again: %s', error)
        else:
          checked = now
          for row in found:
            if row['id'] not in seen:
              seen[row['id']] = row['timestamp']
              yield row
          oldest = checked - 2 * OVERLAP
          seen = {id: time for id, time in seen.items() if time >= oldest}

    async def unsubscribe():
      """Nothing is held between two reads."""

    return rows(), unsubscribe

  return Subscription[Trade].of(connect)
