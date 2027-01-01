"""Remember when the debrid service will not take new torrents.

An account that is full, or a service that is down, says nothing about a
release. Riven must not blacklist it, and link health must not clear links that
cannot be replaced.
"""

from datetime import datetime

from program.services.downloaders.pacing import (  # noqa: F401 (re-exported)
    DebridRefused,
    _current,
    hold,
    retry_at,
)
from program.utils import data_dir_path

FLAG = data_dir_path / "debrid_refused.txt"
PAUSE = 10 * 60


def refused(reason: str) -> DebridRefused:
    """Stop all adds for a few minutes instead of letting every item ask."""
    FLAG.write_text(f"{datetime.now():%Y-%m-%d %H:%M:%S} {reason}\n", encoding="utf-8")
    _current.wait = PAUSE
    hold(PAUSE)
    return DebridRefused(reason)


def accepted() -> None:
    FLAG.unlink(missing_ok=True)


def is_refusing() -> bool:
    return FLAG.exists()
