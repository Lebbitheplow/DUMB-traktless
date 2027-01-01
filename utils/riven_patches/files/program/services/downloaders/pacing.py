"""Limit how fast torrents are added to the debrid service.

Debrid services no longer say whether a release is cached, so Riven adds it,
looks, and deletes it again. A long backlog turns that into hundreds of adds an
hour, which services answer by refusing everything the account sends.

Every add keeps a short distance to the one before it. Only the backlog also has
an hourly allowance, so a request made today never waits for old titles.
"""

import random
import threading
import time
from collections import deque
from datetime import datetime, timedelta

GAP = 20  # Seconds between adds. Real-Debrid blocks accounts that go faster.
BACKLOG_PER_HOUR = 90  # Half of what GAP allows.
RECENT = timedelta(days=14)
HOUR = 3600

_lock = threading.Lock()
_adds: deque = deque()
_held_until = 0.0
_current = threading.local()


class DebridRefused(Exception):
    """No torrents can be added now, whatever the release."""


def is_recent(item) -> bool:
    """Whether the movie or show that ``item`` belongs to was requested lately."""
    try:
        while getattr(item, "type", None) in ("season", "episode") and item.parent:
            item = item.parent
        requested = getattr(item, "requested_at", None)
        return bool(requested) and datetime.now() - requested < RECENT
    except Exception:  # A detached database row. Treat it as backlog.
        return False


def prioritise(item) -> None:
    """Say whether this thread's next adds are for a new request."""
    _current.recent = is_recent(item)


def hold(seconds: float) -> None:
    """Add nothing until this many seconds from now."""
    global _held_until
    with _lock:
        _held_until = max(_held_until, time.monotonic() + seconds)


def take_turn() -> None:
    """Wait for this add's turn, or raise if it is not coming any time soon."""
    recent = getattr(_current, "recent", False)
    with _lock:
        now = time.monotonic()
        if now < _held_until:
            _current.wait = _held_until - now
            raise DebridRefused("paused after a refusal")
        while _adds and now - _adds[0] >= HOUR:
            _adds.popleft()
        if not recent and len(_adds) >= BACKLOG_PER_HOUR:
            _current.wait = _adds[0] + HOUR - now
            raise DebridRefused("the backlog has used this hour's share of new torrents")
        turn = max(now, _adds[-1] + GAP) if _adds else now
        _adds.append(turn)
    time.sleep(turn - now)


def retry_at() -> datetime:
    """When the item that was just turned away should try again.

    The backlog is spread out, or thousands of items would all return at once.
    """
    wait = getattr(_current, "wait", HOUR)
    if not getattr(_current, "recent", False):
        wait += random.uniform(0, 5 * HOUR)
    return datetime.now() + timedelta(seconds=wait + 5)
